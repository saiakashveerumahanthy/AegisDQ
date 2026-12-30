"""Tries a fix on a private copy of the warehouse and the dbt project."""

import shutil
import time
import uuid
from dataclasses import dataclass, field

import duckdb

from aegis import warehouse
from aegis.agent.sql_safety import raw_column_for
from aegis.config import Settings
from aegis.contracts import ErrorType, IncidentEvent
from aegis.dbt_runner import run_build
from aegis.lake import open_lake
from aegis.repo import DbtRepo

MAX_CHANGED_ROWS = 0.05


@dataclass
class SandboxResult:
    problems: list[str] = field(default_factory=list)
    tests_passed: int = 0
    rows_left_out: int = 0
    seconds: float = 0.0
    branch: str = ""
    base_sha: str = ""
    commit_sha: str = ""
    diff: str = ""

    @property
    def passed(self) -> bool:
        return not self.problems


def _raw_table_of(model: str) -> tuple[str, str] | None:
    return next(((table, key) for table, (key, name) in warehouse.RAW_TABLES.items() if name == model), None)


def _compare(con: duckdb.DuckDBPyConnection, event: IncidentEvent, original_sql: str, check: dict, has_baseline: bool,
             result: SandboxResult) -> None:
    """Catch fixes that pass dbt's tests but lose rows, change columns or change values."""
    model, found = event.model_name, _raw_table_of(event.model_name)
    schema = "staging" if found else "marts"
    if has_baseline:
        after = warehouse.columns(con, schema, model)
        before = dict(con.execute(
            "select column_name, data_type from duckdb_columns() where database_name = 'baseline'"
            " and schema_name = ? and table_name = ? order by column_index", [schema, model]).fetchall())
        if after != before:
            result.problems.append(f"The columns of {model} changed. Expected {before} but got {after}")
            return
    if not found:
        return
    table, key = found

    # Rows may be left out only for a known reason: an empty value now, or already left out before.
    excused = f"select {key} from raw.{table} where false"
    if event.error_type is ErrorType.NULL_SPIKE:
        column = raw_column_for(original_sql, check.get("column") or "")
        if column and column in warehouse.columns(con, "raw", table):
            excused = f'select {key} from raw.{table} where "{column}" is null'
    if has_baseline:
        excused += (f" union all select {key} from baseline.raw.{table}"
                    f" where {key} not in (select {key} from baseline.staging.{model})")
    result.rows_left_out = con.execute(
        f"select (select count(*) from raw.{table}) - (select count(*) from staging.{model})").fetchone()[0]
    lost = con.execute(
        f"select count(distinct {key}) from raw.{table} where {key} is not null"
        f" and {key} not in (select {key} from staging.{model}) and {key} not in ({excused})").fetchone()[0]
    if lost:
        result.problems.append(f"The fix loses {lost} rows of {table} that are not known to be bad")

    if has_baseline:
        shared, changed = con.execute(
            f"with shared as (select {key} from staging.{model} intersect select {key} from baseline.staging.{model}),"
            f" changed as (select {key} from (select * from staging.{model} except select * from baseline.staging.{model})"
            f" where {key} in (select {key} from shared))"
            " select (select count(*) from shared), (select count(*) from changed)").fetchone()
        if shared and changed / shared > MAX_CHANGED_ROWS:
            result.problems.append(f"The fix changes values in {changed} of {shared} rows that were correct in the last good run")


def try_fix(settings: Settings, event: IncidentEvent, sql: str, check: dict) -> SandboxResult:
    started, repo = time.monotonic(), DbtRepo(settings.dbt_repo)
    tag = f"{event.incident_id.hex[:8]}-{uuid.uuid4().hex[:6]}"
    folder = settings.sandboxes / tag
    result = SandboxResult(branch=f"aegis/fix-{tag}", base_sha=repo.head())
    original_sql = repo.read(event.dbt_model_path)
    folder.mkdir(parents=True)
    tree = repo.open_worktree(folder / "project", result.branch)
    try:
        database, baseline = folder / "warehouse.duckdb", folder / "baseline.duckdb"
        warehouse.clone(settings.warehouse_path, database)
        has_baseline = warehouse.fetch_last_good(open_lake(settings.lake_url, settings), baseline)
        (tree / event.dbt_model_path).write_text(sql, "utf-8", newline="\n")

        build = run_build(tree, database, folder / "target", select=f"+{event.model_name}+")
        result.tests_passed = build.tests_passed
        if not build.ok:
            result.problems.append(build.summary()[:3000])
        else:
            with warehouse.connect(database) as con:
                if has_baseline:
                    con.execute(f"attach '{baseline.as_posix()}' as baseline (read_only)")
                _compare(con, event, original_sql, check, has_baseline, result)
        if result.passed:
            result.commit_sha = repo.commit(tree, f"Fix {event.model_name}: {event.error_type}\n\nIncident {event.incident_id}")
            result.diff = repo.diff(result.base_sha, result.commit_sha)
    finally:
        repo.close_worktree(tree)
        if not result.commit_sha:
            repo.delete_branch(result.branch)
        shutil.rmtree(folder, ignore_errors=True)
        result.seconds = round(time.monotonic() - started, 1)
    return result

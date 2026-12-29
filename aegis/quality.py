"""Soda data-quality checks on raw tables (warnings) and on built tables (blocking)."""

import logging
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

import duckdb
import yaml

from aegis.config import PROJECT_ROOT  # importing config first also turns Soda's usage reporting off

from soda_core.contracts import verify_contract_locally  # noqa: E402
from soda_duckdb.common.data_sources.duckdb_data_source import DuckDBDataSourceImpl  # noqa: E402

CONTRACTS = PROJECT_ROOT / "soda"
logging.getLogger("soda").setLevel(logging.ERROR)


@dataclass(frozen=True)
class Finding:
    dataset: str
    check: str
    column: str | None
    outcome: str
    detail: str

    def as_dict(self) -> dict:
        return asdict(self)


def _detail(result) -> str:
    if result.check.type == "schema":
        changed = [f"{m.column}: {m.expected_data_type} -> {m.actual_data_type}" for m in result.column_data_type_mismatches]
        return (f"missing columns {result.expected_column_names_not_actual}, "
                f"new columns {result.actual_column_names_not_expected}, changed types {changed}")
    return ", ".join(f"{k}={v}" for k, v in (result.diagnostic_metric_values or {}).items())


def _verify(con: duckdb.DuckDBPyConnection, contract: Path) -> list[Finding]:
    session = verify_contract_locally(
        data_sources=[DuckDBDataSourceImpl.from_existing_cursor(con, name="warehouse")], contract_file_path=str(contract))
    dataset = yaml.safe_load(contract.read_text("utf-8"))["dataset"].removeprefix("warehouse/")
    findings, checked = [], 0
    for verification in session.contract_verification_results:
        for result in verification.check_results:
            checked += 1
            # Soda calls a contract "ok" even when a check never ran, so only PASSED counts here.
            if not result.is_passed:
                findings.append(Finding(dataset, result.check.type, result.check.column_name,
                                        result.outcome.value, _detail(result)))
    if not checked:
        findings.append(Finding(dataset, "contract", None, "NOT_EVALUATED", session.get_errors_str()))
    return findings


def check_raw(con: duckdb.DuckDBPyConnection, baseline: dict[str, dict[str, str]] | None) -> list[Finding]:
    """`baseline` holds the raw columns of the last good run; the schema contract is made from it."""
    findings = []
    with tempfile.TemporaryDirectory() as folder:
        for table, expected in (baseline or {}).items():
            contract = Path(folder) / f"schema_{table}.yml"
            contract.write_text(yaml.safe_dump({
                "dataset": f"warehouse/raw/{table}",
                "columns": [{"name": c, "data_type": t.split("(")[0].lower()} for c, t in expected.items()],
                "checks": [{"schema": {}}],
            }, sort_keys=False), "utf-8")
            findings += _verify(con, contract)
    for contract in sorted(CONTRACTS.glob("raw_*.yml")):
        findings += _verify(con, contract)
    return findings


def check_built(con: duckdb.DuckDBPyConnection) -> list[Finding]:
    return [f for contract in sorted(CONTRACTS.glob("built_*.yml")) for f in _verify(con, contract)]

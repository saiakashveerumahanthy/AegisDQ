import subprocess
import sys
import threading
import time

import duckdb
import pytest

from aegis import quality, quarantine, warehouse
from aegis.contracts import ErrorType
from aegis.dbt_runner import run_build
from aegis.lake import open_lake
from aegis.repo import DbtRepo, MergeConflict
from aegis.source.chaos import inject


def query(path, sql):
    with duckdb.connect(str(path), read_only=True) as con:
        return con.execute(sql).fetchall()


def test_healthy_build_has_five_models_and_enough_tests(healthy, tmp_path):
    result = run_build(healthy.dbt_repo, healthy.warehouse_path, tmp_path / "t")
    assert result.ok
    assert sorted(n.name for n in result.nodes if n.kind == "model") == [
        "dim_customers", "fct_orders", "stg_customers", "stg_orders", "stg_payments"]
    assert result.tests_passed >= 12
    assert query(healthy.warehouse_path, "select count(*) from marts.fct_orders") == [(400,)]
    [(lifetime,)] = query(healthy.warehouse_path, "select sum(lifetime_value) from marts.dim_customers")
    [(paid,)] = query(healthy.warehouse_path, "select sum(amount) from raw.payments")
    assert lifetime == paid


def test_load_raw_goes_through_parquet_in_the_lake(healthy):
    lake = open_lake(healthy.lake_url, healthy)
    counts = warehouse.load_raw(healthy, lake, "run-9")
    assert counts["orders"] == 400
    assert lake.exists("raw/orders/run-9.parquet")


def test_clone_is_independent_of_production(healthy, tmp_path):
    copy = tmp_path / "copy" / "warehouse.duckdb"
    warehouse.clone(healthy.warehouse_path, copy)
    with duckdb.connect(str(copy)) as con:
        con.execute("drop table raw.orders cascade")
    assert query(healthy.warehouse_path, "select count(*) from raw.orders") == [(400,)]


@pytest.mark.parametrize("mode, error, model, evidence", [
    ("rename", ErrorType.SCHEMA_DRIFT, "stg_orders", "amount"),
    ("type", ErrorType.TYPE_MISMATCH, "stg_customers", "strptime"),
    ("nulls", ErrorType.NULL_SPIKE, "stg_payments", "not_null"),
    ("duplicates", ErrorType.DUPLICATE_PK, "stg_orders", "unique"),
])
def test_each_chaos_mode_is_classified(break_shop, mode, error, model, evidence):
    event = break_shop(mode)
    assert event.error_type is error
    assert event.dbt_model_path == f"models/staging/{model}.sql"
    assert event.asset_key == f"staging/{model}"
    assert evidence in event.error_log + event.failed_check_yaml


def test_soda_passes_on_healthy_data(healthy):
    with warehouse.connect(healthy.warehouse_path) as con:
        baseline = warehouse.raw_columns(con)
        assert quality.check_raw(con, baseline) == []
        assert quality.check_built(con) == []


@pytest.mark.parametrize("mode, dataset, kind, column", [
    ("rename", "raw/orders", "schema", None), ("type", "raw/customers", "schema", None),
    ("nulls", "raw/payments", "missing", "amount"), ("duplicates", "raw/orders", "duplicate", "order_id"),
])
def test_soda_reports_each_chaos_mode_on_raw(healthy, mode, dataset, kind, column):
    with warehouse.connect(healthy.warehouse_path) as con:
        baseline = warehouse.raw_columns(con)
    inject(healthy, mode)
    warehouse.load_raw(healthy, open_lake(healthy.lake_url, healthy), "bad")
    with warehouse.connect(healthy.warehouse_path) as con:
        findings = quality.check_raw(con, baseline)
    assert (dataset, kind, column) in [(f.dataset, f.check, f.column) for f in findings]
    if mode == "type":
        assert "signup_date" in str(findings) and "integer" in str(findings).lower()


def test_soda_blocks_on_bad_built_table(healthy):
    with warehouse.connect(healthy.warehouse_path) as con:
        con.execute("insert into marts.fct_orders select * from marts.fct_orders limit 1")
        assert ("marts/fct_orders", "duplicate") in [(f.dataset, f.check) for f in quality.check_built(con)]


def test_quarantine_keeps_rejected_rows_once(healthy):
    with warehouse.connect(healthy.warehouse_path) as con:
        assert quarantine.collect(con) == 0
        con.execute("insert into raw.orders select * from raw.orders where order_id <= 3")
        con.execute("delete from staging.stg_payments where payment_id = 7")
        assert quarantine.collect(con) == 4
        assert quarantine.collect(con) == 0
        assert con.execute("select source_table, reason, count(*) from quarantine.dead_letter_rows group by all order by all").fetchall() == [
            ("orders", "duplicate_key", 3), ("payments", "rejected_by_model", 1)]
        assert con.execute("select row_data->>'payment_id' from quarantine.dead_letter_rows where source_table='payments'").fetchall() == [("7",)]


def test_repo_branch_diff_merge_and_reset(healthy, tmp_path):
    repo, model = DbtRepo(healthy.dbt_repo), "models/staging/stg_orders.sql"
    original, base = repo.read(model), repo.head()
    tree = repo.open_worktree(tmp_path / "wt", "aegis/fix-1")
    (tree / model).write_text(original + "-- fixed\n", newline="\n")
    sha = repo.commit(tree, "fix")
    repo.close_worktree(tree)
    assert repo.read(model) == original, "main must not change before approval"
    assert "+-- fixed" in repo.diff(base, sha)
    merged = repo.merge("aegis/fix-1", "approve")
    assert repo.read(model).endswith("-- fixed\n") and repo.head() == merged
    assert repo.merge("aegis/fix-1", "approve") == merged, "merging again changes nothing"
    repo.reset_to_template()
    assert repo.read(model) == original


def test_conflicting_merge_is_refused_and_leaves_main_clean(healthy, tmp_path):
    repo, model = DbtRepo(healthy.dbt_repo), "models/staging/stg_orders.sql"
    for number in (1, 2):
        tree = repo.open_worktree(tmp_path / f"wt{number}", f"aegis/fix-{number}")
        (tree / model).write_text(f"select {number}\n", newline="\n")
        repo.commit(tree, "fix")
        repo.close_worktree(tree)
    repo.merge("aegis/fix-1", "one")
    with pytest.raises(MergeConflict):
        repo.merge("aegis/fix-2", "two")
    assert repo.read(model) == "select 1\n"


def test_dbt_waits_while_someone_reads_the_warehouse(healthy, tmp_path):
    """The control panel counts rows while the pipeline runs. That must never fail a run."""
    hold = "import duckdb, sys, time; con = duckdb.connect(sys.argv[1], read_only=True); print('ready', flush=True); time.sleep(600)"
    reader = subprocess.Popen([sys.executable, "-c", hold, str(healthy.warehouse_path)], stdout=subprocess.PIPE, text=True)
    target = tmp_path / "target"

    def leave_after_dbt_tried_to_open_it():
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not (target / "manifest.json").exists():
            time.sleep(0.1)
        time.sleep(3)  # dbt opens the warehouse right after writing its manifest
        reader.kill()

    try:
        assert reader.stdout.readline().strip() == "ready"
        threading.Thread(target=leave_after_dbt_tried_to_open_it, daemon=True).start()
        result = run_build(healthy.dbt_repo, healthy.warehouse_path, target)
    finally:
        reader.kill()
    assert result.ok, result.summary()

import pytest

from aegis import cli
from aegis.dbt_runner import run_build
from aegis.source.generator import seed_source


def test_chaos_is_refused_before_the_first_healthy_run(settings):
    seed_source(settings, customers=5, orders=10)
    with pytest.raises(SystemExit, match="healthy run"):
        cli.break_it(settings, "rename")


def test_dbt_cannot_read_files_even_if_the_sql_check_missed_it(healthy, tmp_path):
    secret = tmp_path / "secret.csv"
    secret.write_text("a\n1\n")
    model = healthy.dbt_repo / "models" / "staging" / "stg_orders.sql"
    model.write_text(f"select * from read_csv('{secret.as_posix()}')")
    result = run_build(healthy.dbt_repo, healthy.warehouse_path, tmp_path / "t", "stg_orders")
    assert not result.ok and "disabled" in result.summary().lower()

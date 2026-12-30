import uuid

import dagster as dg
import httpx
import pytest

from aegis import warehouse
from aegis.agent.drafters import RuleDrafter
from aegis.agent.graph import heal
from aegis.contracts import IncidentEvent
from aegis.lake import open_lake
from aegis.pipeline import definitions, steps
from aegis.repo import DbtRepo
from aegis.source.chaos import inject


def table(settings, sql):
    with warehouse.connect(settings.warehouse_path, read_only=True) as con:
        return con.execute(sql).fetchall()


def approve_fix(settings, event):
    outcome = heal(settings, event, [RuleDrafter()])
    assert outcome.fixed, outcome.attempts
    DbtRepo(settings.dbt_repo).merge(outcome.attempts[-1].sandbox.branch, "approve")


@pytest.fixture
def instance():
    with dg.DagsterInstance.ephemeral() as made:
        yield made


def run_pipeline(settings, instance):
    defs = definitions.build(settings)
    return defs, defs.resolve_job_def("shop_pipeline").execute_in_process(instance=instance, raise_on_error=False)


def test_pipeline_has_all_assets_and_succeeds(healthy, instance):
    defs, result = run_pipeline(healthy, instance)
    assert result.success
    made = {"/".join(e.asset_key.path) for e in result.get_asset_materialization_events()}
    assert {"raw/orders", "staging/stg_orders", "marts/fct_orders", "marts/dim_customers", "published_snapshot"} <= made


def test_failed_run_sends_the_agreed_incident(healthy, instance, monkeypatch):
    inject(healthy, "rename")
    defs, result = run_pipeline(healthy, instance)
    assert not result.success
    sent = []
    monkeypatch.setattr(definitions, "_post", lambda settings, path, body: sent.append((path, body)))
    sensor = defs.resolve_sensor_def("report_failed_runs")
    context = dg.build_run_status_sensor_context(
        "report_failed_runs", next(e for e in result.all_events if e.event_type_value == "PIPELINE_FAILURE"), instance, result.dagster_run).for_run_failure()
    sensor(context)
    sensor(context)
    [(path, body), (_, again)] = sent
    event = IncidentEvent.model_validate(body)
    assert path == "/api/v1/incidents" and body == again, "a repeated report must carry the same id"
    assert (event.asset_key, event.error_type) == ("staging/stg_orders", "SCHEMA_DRIFT")
    assert "order_total" in event.failed_check_yaml, "Soda's schema finding is included as evidence"


def test_approval_sensor_uses_the_patch_id_as_run_key(healthy, monkeypatch):
    patch = str(uuid.uuid4())
    monkeypatch.setattr(definitions, "_get", lambda settings, path: [{"patch_id": patch, "incident_id": "x", "model": "stg_orders"}])
    defs = definitions.build(healthy)
    sensor = defs.resolve_sensor_def("start_approved_backfills")
    with dg.DagsterInstance.ephemeral() as instance:
        [request] = sensor.evaluate_tick(dg.build_sensor_context(instance)).run_requests
    assert request.run_key == patch and request.tags["aegis/patch_id"] == patch


def test_sensor_waits_quietly_when_the_api_is_down(healthy, monkeypatch):
    def down(*_):
        raise httpx.ConnectError("no")
    monkeypatch.setattr(definitions, "_get", down)
    sensor = definitions.build(healthy).resolve_sensor_def("start_approved_backfills")
    with dg.DagsterInstance.ephemeral() as instance:
        tick = sensor.evaluate_tick(dg.build_sensor_context(instance))
    assert not tick.run_requests and tick.skip_message


def test_backfill_heals_quarantines_and_can_be_repeated(break_shop, healthy):
    approve_fix(healthy, break_shop("nulls"))
    missing = table(healthy, "select count(*) from raw.payments where amount is null")[0][0]
    first = steps.backfill(healthy, "stg_payments", uuid.uuid4())
    assert first.healed and first.next_incident is None
    marts = table(healthy, "select * from marts.fct_orders order by order_id")
    assert table(healthy, "select count(*) from quarantine.dead_letter_rows") == [(missing,)]
    assert steps.backfill(healthy, "stg_payments", uuid.uuid4()).healed
    assert table(healthy, "select * from marts.fct_orders order by order_id") == marts
    assert table(healthy, "select count(*) from quarantine.dead_letter_rows") == [(missing,)]


def test_backfill_with_a_second_problem_heals_the_first_and_reports_the_other(break_shop, healthy, tmp_path):
    event = break_shop("rename")
    approve_fix(healthy, event)
    inject(healthy, "nulls")
    warehouse.load_raw(healthy, open_lake(healthy.lake_url, healthy), "two")
    result = steps.backfill(healthy, "stg_orders", uuid.uuid4())
    assert result.healed
    assert result.next_incident.error_type == "NULL_SPIKE"
    good = tmp_path / "good.duckdb"
    warehouse.fetch_last_good(open_lake(healthy.lake_url, healthy), good)
    with warehouse.connect(good, read_only=True) as con:
        assert "amount" in warehouse.columns(con, "raw", "orders"), "a half-healed warehouse is never saved as good"


def test_backfill_without_a_fix_is_not_reported_as_healed(break_shop, healthy):
    break_shop("rename")
    result = steps.backfill(healthy, "stg_orders", uuid.uuid4())
    assert not result.healed and "stg_orders" in result.detail

"""Break the shop in each of the four ways and prove that approval turns the pipeline green again."""

import dagster as dg
import pytest
from fastapi.testclient import TestClient

from aegis import warehouse
from aegis.agent.drafters import RuleDrafter
from aegis.api.app import create_app
from aegis.pipeline import definitions
from aegis.source.chaos import MODES, inject

pytestmark = pytest.mark.e2e


def read(settings, sql):
    with warehouse.connect(settings.warehouse_path, read_only=True) as con:
        return con.execute(sql).fetchall()


@pytest.mark.parametrize("mode", MODES)
def test_break_heal_and_stay_green(mode, healthy, monkeypatch):
    orders_before = read(healthy, "select * exclude (paid_amount, payment_count, is_fully_paid) from marts.fct_orders order by order_id")
    customers_before = read(healthy, "select customer_id, signup_date from marts.dim_customers order by 1")
    app = create_app(healthy, drafters=[RuleDrafter()])
    with TestClient(app) as client, dg.DagsterInstance.ephemeral() as instance:
        # The sensors talk to the real API code; only the network in between is replaced.
        monkeypatch.setattr(definitions, "_post", lambda s, path, body: client.post(path, json=dict(body)).raise_for_status())
        monkeypatch.setattr(definitions, "_get", lambda s, path: client.get(path).json())
        defs = definitions.build(healthy)
        pipeline = defs.resolve_job_def("shop_pipeline")

        inject(healthy, mode)
        broken = pipeline.execute_in_process(instance=instance, raise_on_error=False)
        assert not broken.success
        failed = next(e for e in broken.all_events if e.event_type_value == "PIPELINE_FAILURE")
        defs.resolve_sensor_def("report_failed_runs")(
            dg.build_run_status_sensor_context("report_failed_runs", failed, instance, broken.dagster_run).for_run_failure())
        app.state.service.wait_until_idle(timeout=120)

        [incident] = client.get("/api/v1/incidents").json()
        assert incident["status"] == "AWAITING_APPROVAL", incident
        url = f"/api/v1/incidents/{incident['incident_id']}"
        assert client.get(url).json()["patches"][-1]["tests_passed"] >= 12
        client.post(f"{url}/approve", json={"approved_by": "tester"}).raise_for_status()

        tick = defs.resolve_sensor_def("start_approved_backfills").evaluate_tick(dg.build_sensor_context(instance))
        [request] = tick.run_requests
        healed = defs.resolve_job_def("backfill_job").execute_in_process(
            instance=instance, run_config=request.run_config, tags=dict(request.tags))
        assert healed.success
        assert client.get(url).json()["status"] == "RESOLVED"
        assert pipeline.execute_in_process(instance=instance, raise_on_error=False).success, "the next normal run is green"

    assert read(healthy, "select * exclude (paid_amount, payment_count, is_fully_paid) from marts.fct_orders order by order_id") == orders_before
    assert read(healthy, "select customer_id, signup_date from marts.dim_customers order by 1") == customers_before
    set_aside = read(healthy, "select reason, count(*) from quarantine.dead_letter_rows group by 1")
    payments = read(healthy, "select count(*) from raw.payments")[0][0]
    assert set_aside == {"rename": [], "type": [], "nulls": [("rejected_by_model", round(payments * 0.30))],
                         "duplicates": [("duplicate_key", 20)]}[mode]

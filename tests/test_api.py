import uuid

import pytest
from fastapi.testclient import TestClient

from aegis.agent.drafters import RuleDrafter
from aegis.api.app import create_app
from aegis.repo import DbtRepo

BASE = "/api/v1"


def event(**change):
    return dict(incident_id=str(uuid.uuid4()), asset_key="staging/stg_orders", dbt_model_path="models/staging/stg_orders.sql",
                error_type="SCHEMA_DRIFT", error_log="Binder Error", failed_check_yaml="model: stg_orders") | change


@pytest.fixture
def paused(healthy):
    """API whose background worker is off, for testing the inbox alone."""
    with TestClient(create_app(healthy, start_worker=False), base_url="http://127.0.0.1:8100") as client:
        yield client


def test_incident_is_accepted_and_listed(paused):
    body = event()
    reply = paused.post(f"{BASE}/incidents", json=body)
    assert reply.status_code == 202 and reply.json() == {"incident_id": body["incident_id"], "status": "OPEN", "duplicate": False}
    [row] = paused.get(f"{BASE}/incidents").json()
    assert (row["incident_id"], row["status"]) == (body["incident_id"], "OPEN")
    detail = paused.get(f"{BASE}/incidents/{body['incident_id']}").json()
    assert detail["patches"] == [] and [a["event"] for a in detail["audit"]] == ["received"]


def test_repeats_do_not_create_a_second_incident(paused):
    body = event()
    paused.post(f"{BASE}/incidents", json=body)
    same_id = paused.post(f"{BASE}/incidents", json=body).json()
    same_problem = paused.post(f"{BASE}/incidents", json=event()).json()
    assert same_id["duplicate"] and same_problem["duplicate"]
    assert same_problem["incident_id"] == body["incident_id"]
    assert len(paused.get(f"{BASE}/incidents").json()) == 1


def test_bad_requests_are_refused(paused):
    assert paused.post(f"{BASE}/incidents", json=event(error_type="X")).status_code == 422
    assert paused.get(f"{BASE}/incidents/{uuid.uuid4()}").status_code == 404
    assert paused.post(f"{BASE}/incidents/{uuid.uuid4()}/approve", json={"approved_by": "me"}).status_code == 404
    body = event()
    paused.post(f"{BASE}/incidents", json=body)
    assert paused.post(f"{BASE}/incidents/{body['incident_id']}/approve", json={"approved_by": "me"}).status_code == 409


def test_whole_flow_from_incident_to_resolved(break_shop, healthy):
    incident = break_shop("rename")
    app = create_app(healthy, drafters=[RuleDrafter()])
    with TestClient(app) as client:
        client.post(f"{BASE}/incidents", json=incident.model_dump(mode="json"))
        app.state.service.wait_until_idle(timeout=90)
        url = f"{BASE}/incidents/{incident.incident_id}"
        detail = client.get(url).json()
        assert detail["status"] == "AWAITING_APPROVAL", detail
        [patch] = detail["patches"]
        assert patch["status"] == "READY" and patch["tests_passed"] >= 12
        assert "+        select * rename (order_total as amount)" in patch["diff"]
        assert "order_total" in detail["root_cause"]
        assert client.get(f"{BASE}/backfills/pending").json() == []

        head = DbtRepo(healthy.dbt_repo).head()
        assert client.post(f"{url}/approve", json={"approved_by": "tester"}).json()["status"] == "APPROVED"
        assert DbtRepo(healthy.dbt_repo).head() != head
        assert client.post(f"{url}/approve", json={"approved_by": "tester"}).status_code == 409
        [job] = client.get(f"{BASE}/backfills/pending").json()
        assert (job["patch_id"], job["model"]) == (patch["patch_id"], "stg_orders")

        done = f"{BASE}/backfills/{patch['patch_id']}/result"
        assert client.post(done, json={"succeeded": True, "detail": "ok"}).json()["status"] == "RESOLVED"
        assert client.post(done, json={"succeeded": True, "detail": "again"}).json()["status"] == "RESOLVED"
        assert client.get(f"{BASE}/backfills/pending").json() == []
        final = client.get(url).json()
        assert final["resolved_at"] and [a["event"] for a in final["audit"]].count("resolved") == 1

        metrics = client.get("/metrics").text
        assert 'aegis_incidents_total{error_type="SCHEMA_DRIFT"} 1.0' in metrics
        assert "aegis_time_to_recover_seconds_count 1.0" in metrics
        assert "aegis_llm_tokens_total" in metrics


def test_rejecting_keeps_production_unchanged(break_shop, healthy):
    incident = break_shop("duplicates")
    app = create_app(healthy, drafters=[RuleDrafter()])
    head = DbtRepo(healthy.dbt_repo).head()
    with TestClient(app) as client:
        client.post(f"{BASE}/incidents", json=incident.model_dump(mode="json"))
        app.state.service.wait_until_idle(timeout=90)
        url = f"{BASE}/incidents/{incident.incident_id}"
        reply = client.post(f"{url}/reject", json={"approved_by": "tester", "reason": "not now"})
        assert reply.json()["status"] == "REJECTED"
        assert client.post(f"{url}/approve", json={"approved_by": "tester"}).status_code == 409
    assert DbtRepo(healthy.dbt_repo).head() == head


def test_unfixable_incident_asks_for_a_person(healthy):
    app = create_app(healthy, drafters=[RuleDrafter()])
    with TestClient(app) as client:
        body = event()  # nothing is really wrong, so no rule fits
        client.post(f"{BASE}/incidents", json=body)
        app.state.service.wait_until_idle(timeout=60)
        detail = client.get(f"{BASE}/incidents/{body['incident_id']}").json()
        assert detail["status"] == "NEEDS_HUMAN" and "No rule fits" in detail["failure_reason"]
        assert not client.post(f"{BASE}/incidents", json=event()).json()["duplicate"], "a later failure opens a new incident"


def test_unfinished_work_is_picked_up_after_a_restart(healthy):
    body = event()
    with TestClient(create_app(healthy, start_worker=False), base_url="http://127.0.0.1:8100") as client:
        client.post(f"{BASE}/incidents", json=body)
    app = create_app(healthy, drafters=[RuleDrafter()])
    with TestClient(app) as client:
        app.state.service.wait_until_idle(timeout=60)
        assert client.get(f"{BASE}/incidents/{body['incident_id']}").json()["status"] == "NEEDS_HUMAN"


def test_failed_backfill_is_reported(break_shop, healthy):
    incident = break_shop("rename")
    app = create_app(healthy, drafters=[RuleDrafter()])
    with TestClient(app) as client:
        client.post(f"{BASE}/incidents", json=incident.model_dump(mode="json"))
        app.state.service.wait_until_idle(timeout=90)
        url = f"{BASE}/incidents/{incident.incident_id}"
        client.post(f"{url}/approve", json={"approved_by": "tester"})
        patch_id = client.get(url).json()["patches"][0]["patch_id"]
        reply = client.post(f"{BASE}/backfills/{patch_id}/result", json={"succeeded": False, "detail": "disk full"})
        assert reply.json()["status"] == "HEAL_FAILED"
        assert client.get(url).json()["failure_reason"] == "disk full"


def test_pipeline_status_and_mcp_endpoint(paused, healthy):
    status = paused.get(f"{BASE}/pipeline").json()
    assert status["healthy"] is True and status["tables"]["marts.fct_orders"] == 400
    paused.post(f"{BASE}/incidents", json=event())
    assert paused.get(f"{BASE}/pipeline").json()["healthy"] is False
    reply = paused.post("/mcp", headers={"Accept": "application/json, text/event-stream"}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert reply.status_code == 200 and "inspect_schema" in reply.text

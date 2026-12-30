"""The control panel: the story it tells, the demo buttons behind it, and the page itself."""

import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from aegis.api.app import create_app
from aegis.api.demo import Demo
from aegis.api.store import Store
from aegis.ui.diff import side_by_side
from aegis.ui.story import tell

START = datetime(2026, 12, 30, 1, 0, tzinfo=timezone.utc)
BASE = "/api/v1"
IDLE = {"phase": "idle", "mode": None, "started_at": None}


def incident(status, *events, patches=(), **change):
    """An incident as the store returns it. Each event is (name, seconds after the start, detail)."""
    return dict(incident_id="i", asset_key="staging/stg_orders", error_type="SCHEMA_DRIFT", status=status, error_log="Binder Error",
                failed_check_yaml="a: b", root_cause=None, failure_reason=None, created_at=START, approved_at=None, resolved_at=None,
                patches=list(patches), audit=[dict(event=name, created_at=START + timedelta(seconds=at), detail=detail, actor="aegisdq")
                                              for name, at, detail in (("received", 0, {}), *events)]) | change


def patch(**change):
    return dict(status="READY", drafted_by="groq", original_sql="a\nold\n", patched_sql="a\nnew\n", tests_passed=14, rows_left_out=0,
                tokens_in=10, tokens_out=5) | change


def states(story):
    return {step["key"]: step["state"] for step in story["steps"]}


DRAFTED = [("diagnosing", 1, {}), ("drafted", 6, {"by": "groq", "problems": []}), ("validated", 6, {"problems": []})]
READY = [*DRAFTED, ("tested", 20, {"tests_passed": 14, "problems": []}), ("fix_ready", 20, {})]


@pytest.mark.parametrize("told, phase, active", [
    (incident("OPEN"), "writing", "write"),
    (incident("DIAGNOSING", *DRAFTED), "testing", "test"),
    (incident("AWAITING_APPROVAL", *READY, patches=[patch()]), "deciding", "decide"),
    (incident("APPROVED", *READY, ("approved", 50, {}), patches=[patch(status="MERGED")]), "repairing", "repair"),
])
def test_story_points_at_the_step_happening_now(told, phase, active):
    story = tell(told, IDLE)
    assert story["phase"] == phase
    expected = "waiting" if active == "decide" else "active"
    assert states(story)[active] == expected
    keys = list(states(story))
    assert all(states(story)[k] == "done" for k in keys[:keys.index(active)])
    assert all(states(story)[k] == "todo" for k in keys[keys.index(active) + 1:])


def test_you_are_asked_only_when_the_repair_is_saved():
    story = tell(incident("DIAGNOSING", *READY[:-1]), IDLE)  # tested, but not stored yet: approving would be refused
    assert story["phase"] == "testing" and states(story)["decide"] == "todo"


def test_story_before_the_pipeline_has_noticed():
    story = tell(None, {"phase": "running", "mode": "rename", "started_at": START})
    assert story["phase"] == "running" and states(story)["break"] == "done" and states(story)["notice"] == "active"


def test_story_goes_back_to_writing_when_a_try_fails():
    failed = incident("DIAGNOSING", *DRAFTED, ("tested", 20, {"problems": ["a test failed"]}))
    story = tell(failed, IDLE)
    assert story["phase"] == "writing" and states(story)["test"] == "todo"
    assert "try 2" in next(s for s in story["steps"] if s["key"] == "write")["text"]


def test_healed_story_separates_our_work_from_your_waiting_time():
    healed = incident("RESOLVED", *READY, ("approved", 3620, {}), ("resolved", 3645, {}), patches=[patch(status="LIVE")],
                      approved_at=START + timedelta(seconds=3620), resolved_at=START + timedelta(seconds=3645))
    story = tell(healed, IDLE)
    assert story["phase"] == "healed" and set(states(story).values()) == {"done"}
    assert (story["work_seconds"], story["waited_seconds"]) == (45, 3600)
    assert story["fix"]["tests_passed"] == 14 and story["fix"]["code"][1] == ["old", "new", True]


@pytest.mark.parametrize("told, phase, failed", [
    (incident("REJECTED", *READY, ("rejected", 30, {}), patches=[patch(status="REJECTED")]), "closed", "decide"),
    (incident("REJECTED", *DRAFTED, ("closed", 30, {}), failure_reason="The demo was reset"), "closed", "test"),
    (incident("NEEDS_HUMAN", ("diagnosing", 1, {}), ("needs_human", 9, {}), failure_reason="No rule fits"), "stuck", "write"),
    (incident("HEAL_FAILED", *READY, ("approved", 30, {}), ("heal_failed", 40, {}), patches=[patch(status="MERGED")]), "stuck", "repair"),
])
def test_story_shows_where_an_unhappy_ending_happened(told, phase, failed):
    story = tell(told, IDLE)
    assert story["phase"] == phase and states(story)[failed] == "failed"
    assert not {"active", "waiting"} & set(states(story).values())
    decided = next(s for s in story["steps"] if s["key"] == "decide")["text"]
    assert decided == {"rejected": "Rejected by aegisdq.", "approved": "Approved by aegisdq."}.get(
        next((e["event"] for e in told["audit"] if e["event"] in ("approved", "rejected")), ""), "")


def test_story_never_promises_safe_reports_when_the_problem_was_found_in_them():
    late = tell(incident("OPEN", asset_key="marts/fct_orders"), IDLE)
    assert "last correct data" not in next(s for s in late["steps"] if s["key"] == "notice")["text"]
    broken = tell(incident("HEAL_FAILED", *READY, ("approved", 30, {}), ("heal_failed", 40, {}), patches=[patch(status="MERGED")]), IDLE)
    assert "did not finish" in broken["headline"]


def test_a_reset_is_not_told_as_a_refusal():
    story = tell(incident("REJECTED", *DRAFTED, ("closed", 30, {})), IDLE)
    assert "started fresh" in story["headline"] and "still broken" not in story["summary"]


def test_diff_lines_up_changes():
    assert side_by_side("a\nold\nz\n", "a\nnew\nmore\nz\n") == [
        ["a", "a", False], ["old", "new", True], [None, "more", True], ["z", "z", False]]


class Commands:
    """Stands in for `python -m aegis.cli ...`, which needs Dagster. It waits until the test lets it finish."""

    def __init__(self, works=True, then=lambda: None):
        self.calls, self.works, self.then, self.go = [], works, then, threading.Event()

    def __call__(self, *arguments):
        self.calls.append(arguments)
        assert self.go.wait(20)
        self.then()
        return self.works, "" if self.works else "Dagster is asleep"


def event():
    return dict(incident_id=str(uuid.uuid4()), asset_key="staging/stg_orders", dbt_model_path="models/staging/stg_orders.sql",
                error_type="SCHEMA_DRIFT", error_log="Binder Error", failed_check_yaml="model: stg_orders")


@pytest.fixture
def panel(healthy):
    commands = Commands()
    app = create_app(healthy, start_worker=False, demo_command=commands)
    with TestClient(app, base_url="http://127.0.0.1:8100") as client:
        yield client, commands, app.state.demo
    commands.go.set()


def test_break_button_follows_the_run_until_the_problem_arrives(panel):
    client, commands, demo = panel
    body = event()
    commands.then = lambda: client.post(f"{BASE}/incidents", json=body)
    assert client.get(f"{BASE}/story").json()["story"] is None
    assert client.post(f"{BASE}/demo", json={"action": "break", "mode": "rename"}).status_code == 202
    assert client.get(f"{BASE}/story").json()["story"]["phase"] == "breaking"
    assert client.post(f"{BASE}/demo", json={"action": "reset"}).status_code == 409  # one thing at a time
    commands.go.set()
    demo.wait(20)
    assert commands.calls == [("chaos", "rename")]
    now = client.get(f"{BASE}/story").json()
    assert now["live_id"] == body["incident_id"] and now["story"]["phase"] == "writing" and now["demo"]["phase"] == "idle"
    assert client.post(f"{BASE}/demo", json={"action": "break", "mode": "type"}).status_code == 409  # finish this one first


def test_a_failed_demo_command_is_explained(panel):
    client, commands, demo = panel
    commands.works = False
    client.post(f"{BASE}/demo", json={"action": "reset"})
    commands.go.set()
    demo.wait(20)
    assert commands.calls == [("reset",)]
    now = client.get(f"{BASE}/story").json()["demo"]
    assert now["phase"] == "idle" and now["message"] == "Dagster is asleep"


def test_silence_after_a_break_is_reported(healthy):
    store = Store(healthy)
    store.create_tables()
    commands = Commands()
    commands.go.set()
    demo = Demo(healthy, store, commands, patience=0.1)
    demo.start("break", "rename")
    demo.wait(20)
    assert "did not report a problem" in demo.state()["message"]


def test_demo_refuses_unknown_requests_and_simple_cross_site_posts(panel):
    client, commands, _ = panel
    assert client.post(f"{BASE}/demo", json={"action": "break", "mode": "drop tables"}).status_code == 422
    assert client.post(f"{BASE}/demo", json={"action": "break"}).status_code == 422
    assert client.post(f"{BASE}/demo", content='{"action": "reset"}', headers={"Content-Type": "text/plain"}).status_code == 422
    assert commands.calls == []


def test_used_breaks_are_marked(healthy):
    from aegis.source.chaos import inject

    demo = Demo(healthy, Store(healthy), Commands())
    assert all(demo.available().values()) and len(demo.available()) == 4
    inject(healthy, "nulls")
    assert demo.available() == {"rename": True, "type": True, "nulls": False, "duplicates": True}


def test_health_is_not_green_after_a_fix_was_refused(panel, healthy):
    from aegis import warehouse
    from aegis.lake import open_lake

    client, _, _ = panel
    assert client.get(f"{BASE}/pipeline").json()["healthy"]
    client.post(f"{BASE}/incidents", json=event())
    client.app.state.service.store.close_open("refused")
    status = client.get(f"{BASE}/pipeline").json()
    assert status["open_incidents"] == 0 and not status["healthy"]
    warehouse.publish_last_good(healthy, open_lake(healthy.lake_url, healthy))  # a later healthy run
    assert client.get(f"{BASE}/pipeline").json()["healthy"]


def test_page_is_served_and_loads_nothing_from_outside(panel):
    client, _, _ = panel
    page = client.get("/")
    assert page.status_code == 200 and "AegisDQ" in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]
    for name, kind in (("app.js", "javascript"), ("style.css", "css")):
        assert f"/static/{name}" in page.text
        asset = client.get(f"/static/{name}")
        assert asset.status_code == 200 and kind in asset.headers["content-type"]
        assert "http://" not in asset.text.replace("http://www.w3.org", "") and "https://" not in asset.text
    assert client.get("/static/../app.py").status_code == 404


def test_page_does_not_open_the_warehouse_again_when_nothing_changed(panel, healthy, monkeypatch):
    from aegis import warehouse

    client, _, _ = panel
    opened, connect = [], warehouse.connect
    monkeypatch.setattr(warehouse, "connect", lambda *a, **k: opened.append(1) or connect(*a, **k))
    first = client.get(f"{BASE}/pipeline").json()
    assert client.get(f"{BASE}/pipeline").json() == first and len(opened) == 1
    with connect(healthy.warehouse_path) as con:
        con.execute("delete from marts.fct_orders where order_id = (select min(order_id) from marts.fct_orders)")
    assert client.get(f"{BASE}/pipeline").json()["tables"]["marts.fct_orders"] == first["tables"]["marts.fct_orders"] - 1

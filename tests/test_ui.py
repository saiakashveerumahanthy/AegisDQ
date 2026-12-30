import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from streamlit.testing.v1 import AppTest

from aegis.config import PROJECT_ROOT
from aegis.ui.diff import side_by_side

ID = "11111111-1111-1111-1111-111111111111"
INCIDENT = dict(incident_id=ID, asset_key="staging/stg_orders", dbt_model_path="models/staging/stg_orders.sql",
                error_type="SCHEMA_DRIFT", error_log="Binder Error <b>x</b>", failed_check_yaml="a: b", status="AWAITING_APPROVAL",
                root_cause="The column 'amount' is now called 'order_total'.", failure_reason=None,
                created_at="2026-12-30T01:00:00+00:00", approved_at=None, resolved_at=None)
PATCH = dict(patch_id="p", attempt=1, drafted_by="rules", status="READY", original_sql="select *\nfrom a\n",
             patched_sql="select * rename (x as y)\nfrom a\n", diff="--- a\n+++ b\n", tests_passed=20, rows_left_out=0,
             sandbox_seconds=12.0, problems=[], tokens_in=0, tokens_out=0, cost_usd=0.0, root_cause="r")


@pytest.fixture
def api(monkeypatch):
    posts = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, body):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self):
            self._reply({
                "/api/v1/pipeline": {"healthy": False, "open_incidents": 1, "tables": {"marts.fct_orders": 5000}, "note": ""},
                "/api/v1/incidents": [INCIDENT],
                f"/api/v1/incidents/{ID}": INCIDENT | {"patches": [PATCH], "audit": [
                    {"event": "received", "actor": "pipeline", "created_at": INCIDENT["created_at"], "detail": {}}]},
            }[self.path])

        def do_POST(self):
            posts.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self._reply(INCIDENT | {"status": "APPROVED"})

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("AEGIS_API_URL", f"http://127.0.0.1:{server.server_port}")
    yield posts
    server.shutdown()


def open_panel():
    return AppTest.from_file(str(PROJECT_ROOT / "aegis" / "ui" / "app.py"), default_timeout=30).run()


def test_panel_explains_the_problem_and_approves(api):
    panel = open_panel()
    assert not panel.exception
    text = " ".join(str(m.value) for m in panel.markdown)
    assert "order_total" in text and "rename (x as y)" in text
    [button] = [b for b in panel.button if "Approve" in b.label]
    button.click().run()
    assert not panel.exception
    [(path, body)] = api
    assert path == f"/api/v1/incidents/{ID}/approve" and body["approved_by"]


def test_panel_says_so_when_the_api_is_down(monkeypatch):
    monkeypatch.setenv("AEGIS_API_URL", "http://127.0.0.1:9")
    panel = open_panel()
    assert not panel.exception and "not reachable" in panel.error[0].value


def test_diff_marks_changes_and_escapes_html():
    html = side_by_side("a\nold\n", "a\nnew <script>\n")
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert html.count('class="removed"') == 1 and html.count('class="added"') == 1


def test_times_are_shown_in_the_viewers_time_zone():
    from aegis.ui.times import short_time

    assert short_time("2026-12-29T20:38:13+00:00", "Asia/Calcutta") == "30 Dec, 02:08:13"
    assert short_time("2026-12-29T20:38:13+00:00", None)

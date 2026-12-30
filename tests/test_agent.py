import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import duckdb
import pytest
from mcp import Client

from aegis.agent.drafters import Draft, GroqDrafter, RuleDrafter
from aegis.agent.graph import default_drafters, heal
from aegis.repo import DbtRepo
from aegis.tools import build_mcp_server

ORDERS = "models/staging/stg_orders.sql"


def call(settings, name, **arguments):
    async def go():
        async with Client(build_mcp_server(settings)) as client:
            result = await client.call_tool(name, arguments)
            return result.is_error, result.structured_content
    return asyncio.run(go())


def test_mcp_server_offers_exactly_three_read_only_tools(healthy):
    async def go():
        async with Client(build_mcp_server(healthy)) as client:
            return (await client.list_tools()).tools
    tools = asyncio.run(go())
    assert sorted(t.name for t in tools) == ["get_dbt_lineage", "inspect_schema", "sample_rows"]
    assert all(t.annotations.read_only_hint for t in tools)


def test_mcp_tools_answer_and_hide_personal_data(healthy):
    _, lineage = call(healthy, "get_dbt_lineage", model="stg_orders")
    assert lineage["parents"] == ["raw.orders"]
    assert set(lineage["children"]) == {"fct_orders"}
    _, schema = call(healthy, "inspect_schema", table="raw.orders")
    assert schema["columns"]["amount"].startswith("DECIMAL") and schema["removed"] == schema["added"] == []
    _, sample = call(healthy, "sample_rows", table="raw.customers", limit=3)
    assert len(sample["rows"]) == 3
    assert {r["email"] for r in sample["rows"]} == {"(hidden)"} and sample["rows"][0]["signup_date"].startswith("2026-")


@pytest.mark.parametrize("table", ["raw.orders; drop table raw.orders", "information_schema.tables", "nope.nope"])
def test_mcp_tools_refuse_unknown_tables(healthy, table):
    is_error, _ = call(healthy, "sample_rows", table=table, limit=3)
    assert is_error


@pytest.mark.parametrize("mode, words", [
    ("rename", "rename (order_total as amount)"), ("type", "strptime(cast(signup_date as varchar)"),
    ("nulls", "amount is not null"), ("duplicates", "partition by order_id"),
])
def test_rules_heal_every_chaos_mode_in_the_sandbox(break_shop, healthy, mode, words):
    event = break_shop(mode)
    before = DbtRepo(healthy.dbt_repo).head()
    outcome = heal(healthy, event, [RuleDrafter()])
    assert outcome.fixed, outcome.attempts
    attempt = outcome.attempts[-1]
    assert words in attempt.sql and words in attempt.sandbox.diff
    assert attempt.sandbox.tests_passed >= 12
    assert outcome.root_cause
    assert DbtRepo(healthy.dbt_repo).head() == before, "production must wait for approval"
    assert not any(healthy.sandboxes.iterdir()), "sandbox files are cleaned up"
    with duckdb.connect(str(healthy.warehouse_path), read_only=True) as con:
        assert con.execute("select count(*) from marts.fct_orders").fetchone() == (400,)


class Scripted:
    """Stands in for a language model that gives a fixed list of answers."""
    name = "scripted"

    def __init__(self, *answers):
        self.answers, self.feedback = list(answers), []

    def draft(self, evidence, feedback):
        self.feedback.append(list(feedback))
        return Draft("guess", self.answers.pop(0)(evidence.model_sql), self.name)


def test_bad_fixes_are_caught_and_fed_back(break_shop, healthy):
    """Each of these would pass dbt's own tests, or is unsafe."""
    event = break_shop("rename")
    source = "{{ source('raw', 'orders') }}"
    drops_rows = lambda sql: sql.replace(f"* from {source}", f"* rename (order_total as amount) from {source} where status <> 'cancelled'")
    wrong_values = lambda sql: sql.replace(f"* from {source}", f"*, customer_id as amount from {source}")
    unsafe = lambda sql: "drop table raw.orders"
    drafter = Scripted(drops_rows, wrong_values, unsafe)
    outcome = heal(healthy, event, [drafter] * 3)
    assert not outcome.fixed
    problems = [" ".join(a.problems) for a in outcome.attempts]
    assert "loses" in problems[0] and "rows of orders" in problems[0]
    assert "values" in problems[1]
    assert "SELECT" in problems[2]
    assert [len(f) for f in drafter.feedback] == [0, 1, 2]


def test_filling_missing_amounts_with_zero_is_refused(break_shop, healthy):
    event = break_shop("nulls")
    invent = Scripted(lambda sql: sql.replace("cast(amount as", "cast(coalesce(amount, 0) as"))
    outcome = heal(healthy, event, [invent])
    assert not outcome.fixed and "values" in " ".join(outcome.attempts[0].problems)


def test_a_second_fix_works_on_top_of_the_first(break_shop, healthy, tmp_path):
    repo = DbtRepo(healthy.dbt_repo)
    first = heal(healthy, break_shop("rename"), [RuleDrafter()])
    repo.merge(first.attempts[-1].sandbox.branch, "approve")
    second = heal(healthy, break_shop("duplicates"), [RuleDrafter()])
    assert second.fixed, second.attempts
    assert "rename (order_total as amount)" in second.attempts[-1].sql


@pytest.fixture
def fake_groq():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        reply = {"root_cause": "amount was renamed", "sql": "select 1 as order_id"}
        status = 200

        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            body = json.dumps({"id": "1", "object": "chat.completion", "created": 1, "model": "m",
                               "choices": [{"index": 0, "finish_reason": "stop", "message": {
                                   "role": "assistant", "content": json.dumps(self.reply)}}],
                               "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}).encode()
            self.send_response(self.status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", requests, Handler
    server.shutdown()


def test_groq_is_asked_first_and_rules_are_the_safety_net(break_shop, healthy, fake_groq):
    url, requests, _ = fake_groq
    event = break_shop("rename")
    cfg = healthy.model_copy(update={"groq_api_key": "test-key", "max_attempts": 2})
    drafters = default_drafters(cfg)
    assert [d.name for d in drafters] == ["groq", "rules"]
    outcome = heal(cfg, event, [GroqDrafter(cfg, base_url=url), drafters[1]])
    assert outcome.fixed and [a.drafted_by for a in outcome.attempts] == ["groq", "rules"]
    assert (outcome.attempts[0].tokens_in, outcome.attempts[0].tokens_out) == (100, 20)
    prompt = json.dumps(requests[0])
    assert "order_total" in prompt and "test-key" not in prompt


def test_groq_failure_does_not_stop_healing(break_shop, healthy, fake_groq):
    url, _, handler = fake_groq
    handler.status = 400
    cfg = healthy.model_copy(update={"groq_api_key": "test-key"})
    outcome = heal(cfg, break_shop("nulls"), [GroqDrafter(cfg, base_url=url), RuleDrafter()])
    assert outcome.fixed and outcome.attempts[0].problems


def test_without_a_key_only_rules_are_used(healthy):
    assert [d.name for d in default_drafters(healthy)] == ["rules"]

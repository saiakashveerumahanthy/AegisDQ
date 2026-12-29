"""The healing agent: diagnose -> draft -> validate -> test, repeated until a fix works or tries run out."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypedDict

import yaml
from langgraph.graph import END, START, StateGraph
from mcp import Client

from aegis.agent.drafters import Draft, Drafter, Evidence, GroqDrafter, RuleDrafter
from aegis.agent.sandbox import SandboxResult, try_fix
from aegis.agent.sql_safety import find_problems
from aegis.config import Settings
from aegis.contracts import IncidentEvent
from aegis.repo import DbtRepo
from aegis.tools import build_mcp_server
from aegis.warehouse import RAW_TABLES

log = logging.getLogger(__name__)


@dataclass
class Attempt:
    drafted_by: str
    root_cause: str = ""
    sql: str = ""
    problems: list[str] = field(default_factory=list)
    sandbox: SandboxResult | None = None
    tokens_in: int = 0
    tokens_out: int = 0

    @property
    def passed(self) -> bool:
        return self.sandbox is not None and self.sandbox.passed


@dataclass
class Outcome:
    fixed: bool
    root_cause: str
    original_sql: str
    attempts: list[Attempt]


class State(TypedDict, total=False):
    evidence: Evidence
    draft: Draft | None
    attempts: list[Attempt]


def default_drafters(settings: Settings) -> list[Drafter]:
    """One drafter per try. The model goes first when there is a key; the rules are the last try."""
    if not settings.groq_api_key:
        return [RuleDrafter()]  # rules always give the same answer, so one try is enough
    groq = GroqDrafter(settings)
    return [groq] * max(1, settings.max_attempts - 1) + [RuleDrafter()]


async def _gather(settings: Settings, event: IncidentEvent) -> Evidence:
    """Collect facts through the MCP tools."""
    model = event.model_name
    check = yaml.safe_load(event.failed_check_yaml)
    evidence = Evidence(event, DbtRepo(settings.dbt_repo).read(event.dbt_model_path), check if isinstance(check, dict) else {})
    evidence.raw_table, evidence.key = next(((t, key) for t, (key, name) in RAW_TABLES.items() if name == model), (None, None))
    async with Client(build_mcp_server(settings)) as client:
        async def ask(tool: str, **arguments) -> dict:
            result = await client.call_tool(tool, arguments)
            if result.is_error:
                log.warning("Tool %s failed: %s", tool, result.content)
                return {}
            return result.structured_content

        evidence.lineage = await ask("get_dbt_lineage", model=model)
        if evidence.raw_table:
            table = f"raw.{evidence.raw_table}"
            evidence.schema = await ask("inspect_schema", table=table)
            evidence.rows_now = (await ask("sample_rows", table=table)).get("rows", [])
            evidence.rows_before = (await ask("sample_rows", table=table, snapshot="last_good")).get("rows", [])
    return evidence


def heal(settings: Settings, event: IncidentEvent, drafters: list[Drafter] | None = None,
         on_step: Callable[[str, dict], None] = lambda step, detail: None) -> Outcome:
    drafters = default_drafters(settings) if drafters is None else drafters

    def diagnose(state: State) -> State:
        on_step("diagnosing", {})
        return {"evidence": asyncio.run(_gather(settings, event)), "attempts": []}

    def draft(state: State) -> State:
        drafter = drafters[len(state["attempts"])]
        attempt = Attempt(drafter.name)
        feedback = [" ".join(a.problems) for a in state["attempts"]]
        made = None
        try:
            made = drafter.draft(state["evidence"], feedback)
            if made is None:
                attempt.problems.append("No rule fits this problem")
        except Exception as error:  # an outside service may fail in any way; the next try goes on
            log.warning("Drafter %s failed", drafter.name, exc_info=True)
            attempt.problems.append(f"Could not get a draft: {type(error).__name__}")
        if made:
            attempt.root_cause, attempt.sql = made.root_cause, made.sql
            attempt.tokens_in, attempt.tokens_out = made.tokens_in, made.tokens_out
        on_step("drafted", {"by": drafter.name, "problems": attempt.problems})
        return {"draft": made, "attempts": [*state["attempts"], attempt]}

    def validate(state: State) -> State:
        attempt = state["attempts"][-1]
        attempt.problems += find_problems(state["evidence"].model_sql, attempt.sql)
        on_step("validated", {"problems": attempt.problems})
        return {"attempts": state["attempts"]}

    def test(state: State) -> State:
        attempt = state["attempts"][-1]
        attempt.sandbox = try_fix(settings, event, attempt.sql, state["evidence"].check)
        attempt.problems += attempt.sandbox.problems
        on_step("tested", {"tests_passed": attempt.sandbox.tests_passed, "seconds": attempt.sandbox.seconds,
                           "problems": attempt.problems})
        return {"attempts": state["attempts"]}

    def next_try(state: State) -> str:
        return "draft" if len(state["attempts"]) < len(drafters) else END

    graph = StateGraph(State)
    for step in (diagnose, draft, validate, test):
        graph.add_node(step.__name__, step)
    graph.add_edge(START, "diagnose")
    graph.add_edge("diagnose", "draft")
    graph.add_conditional_edges("draft", lambda s: "validate" if s["draft"] else next_try(s), ["validate", "draft", END])
    graph.add_conditional_edges("validate", lambda s: next_try(s) if s["attempts"][-1].problems else "test", ["test", "draft", END])
    graph.add_conditional_edges("test", lambda s: END if s["attempts"][-1].passed else next_try(s), ["draft", END])
    final = graph.compile().invoke({}, {"recursion_limit": 4 * len(drafters) + 5})

    attempts = final["attempts"]
    fixed = attempts[-1].passed
    return Outcome(fixed, attempts[-1].root_cause if fixed else "", final["evidence"].model_sql, attempts)

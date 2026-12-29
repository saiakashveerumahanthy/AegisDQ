"""Numbers for Prometheus, and optional traces for Langfuse."""

import logging
import os

from prometheus_client import CollectorRegistry, Counter, Histogram

from aegis.agent.graph import Attempt, Outcome
from aegis.config import Settings
from aegis.contracts import IncidentEvent

log = logging.getLogger(__name__)


class Metrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        made = {"registry": self.registry}
        self.incidents = Counter("aegis_incidents", "Incidents received", ["error_type"], **made)
        self.outcomes = Counter("aegis_diagnoses", "Finished diagnoses", ["result"], **made)
        self.tokens = Counter("aegis_llm_tokens", "Language model tokens used", ["direction"], **made)
        self.cost = Counter("aegis_llm_cost_usd", "Language model cost in US dollars", **made)
        self.sandbox = Histogram("aegis_sandbox_seconds", "Time to test one fix", buckets=(5, 10, 20, 30, 60, 120, 300), **made)
        self.recovery = Histogram("aegis_time_to_recover_seconds", "From incident to healed table (MTTR)",
                                  buckets=(30, 60, 90, 120, 300, 900, 3600, 14400, 86400), **made)


def cost_usd(settings: Settings, attempt: Attempt) -> float:
    return (attempt.tokens_in * settings.llm_usd_per_million_input
            + attempt.tokens_out * settings.llm_usd_per_million_output) / 1_000_000


def trace_to_langfuse(settings: Settings, event: IncidentEvent, outcome: Outcome) -> None:
    """Send token use to Langfuse, only when its keys are set. Row data and SQL are not sent."""
    if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")):
        return
    try:
        from langfuse import get_client

        client = get_client()
        with client.start_as_current_observation(name="heal-incident", as_type="agent", metadata={
                "incident_id": str(event.incident_id), "error_type": event.error_type, "fixed": outcome.fixed}):
            for attempt in outcome.attempts:
                with client.start_as_current_observation(
                        name=f"draft-{attempt.drafted_by}", as_type="generation",
                        model=settings.llm_model if attempt.drafted_by == "groq" else attempt.drafted_by,
                        usage_details={"input": attempt.tokens_in, "output": attempt.tokens_out},
                        cost_details={"total": cost_usd(settings, attempt)}):
                    pass
        client.flush()
    except Exception:
        log.warning("Langfuse is not reachable; healing continues", exc_info=True)

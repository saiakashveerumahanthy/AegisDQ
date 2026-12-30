"""Connects the incident inbox, the healing agent and the approval step."""

import logging
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import duckdb

from aegis import warehouse
from aegis.agent.drafters import Drafter
from aegis.agent.graph import heal
from aegis.api.observability import Metrics, cost_usd, trace_to_langfuse
from aegis.api.store import Store, WrongState
from aegis.config import Settings
from aegis.contracts import IncidentEvent
from aegis.lake import open_lake
from aegis.repo import DbtRepo

log = logging.getLogger(__name__)


class Service:
    def __init__(self, settings: Settings, drafters: list[Drafter] | None = None):
        self.settings, self.drafters = settings, drafters
        self.store, self.metrics, self.repo = Store(settings), Metrics(), DbtRepo(settings.dbt_repo)
        self._worker: ThreadPoolExecutor | None = None
        self._busy, self._changed = 0, threading.Condition()
        self._counted = (None, {})  # version of the warehouse file, rows per table

    def start(self, with_worker: bool = True) -> None:
        self.store.create_tables()
        if with_worker:
            shutil.rmtree(self.settings.sandboxes, ignore_errors=True)  # left behind by a crash
            self._worker = ThreadPoolExecutor(1, "healer")
            for incident_id in self.store.unfinished():
                self._queue(incident_id)

    def stop(self) -> None:
        if self._worker:
            self._worker.shutdown(wait=False, cancel_futures=True)

    def _queue(self, incident_id: UUID) -> None:
        if self._worker:
            with self._changed:
                self._busy += 1
            self._worker.submit(self._heal, incident_id)

    def wait_until_idle(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        with self._changed:
            while self._busy:
                if not self._changed.wait(deadline - time.monotonic()):
                    raise TimeoutError("The healing agent is still working")

    def receive(self, event: IncidentEvent) -> tuple[dict, bool]:
        row, repeat = self.store.receive(event)
        if not repeat:
            self.metrics.incidents.labels(event.error_type).inc()
            self._queue(event.incident_id)
        return row, repeat

    def _heal(self, incident_id: UUID) -> None:
        try:
            event = self.store.start_diagnosis(incident_id)
            outcome = heal(self.settings, event, self.drafters, lambda step, detail: self.store.note(incident_id, step, detail))
            reason = "" if outcome.fixed else "\n".join(p for a in outcome.attempts for p in a.problems)
            self.store.finish_diagnosis(incident_id, outcome.original_sql, outcome.attempts, outcome.root_cause,
                                        lambda a: cost_usd(self.settings, a), reason)
            self.metrics.outcomes.labels("fix_ready" if outcome.fixed else "needs_human").inc()
            for attempt in outcome.attempts:
                self.metrics.tokens.labels("input").inc(attempt.tokens_in)
                self.metrics.tokens.labels("output").inc(attempt.tokens_out)
                self.metrics.cost.inc(cost_usd(self.settings, attempt))
                if attempt.sandbox:
                    self.metrics.sandbox.observe(attempt.sandbox.seconds)
            trace_to_langfuse(self.settings, event, outcome)
        except WrongState as error:
            log.info("Skipping incident %s: %s", incident_id, error)
        except Exception as error:
            log.exception("Healing incident %s failed", incident_id)
            self.store.finish_diagnosis(incident_id, "", [], "", lambda a: 0, f"Internal error: {type(error).__name__}: {error}")
            self.metrics.outcomes.labels("needs_human").inc()
        finally:
            with self._changed:
                self._busy -= 1
                self._changed.notify_all()

    def approve(self, incident_id: UUID, actor: str) -> dict:
        return self.store.approve(incident_id, actor, lambda patch: self.repo.merge(
            patch["branch"], f"Approve fix for incident {incident_id}\n\nApproved by: {actor}"))

    def finish_backfill(self, patch_id: UUID, succeeded: bool, detail: str) -> dict:
        row, changed = self.store.finish_backfill(patch_id, succeeded, detail)
        if changed and succeeded:
            self.metrics.recovery.observe((row["resolved_at"] - row["created_at"]).total_seconds())
        return row

    def _still_broken(self) -> bool:
        """True when a problem was closed without a repair and no healthy run has finished since."""
        unhealed = self.store.last_unhealed()
        if unhealed is None:
            return False
        good = open_lake(self.settings.lake_url, self.settings).modified(warehouse.LAST_GOOD_KEY)
        return good is None or good < unhealed

    def _warehouse_version(self) -> tuple:
        path = self.settings.warehouse_path
        files = [f.stat() for f in (path, path.with_name(path.name + ".wal")) if f.exists()]
        return tuple((f.st_mtime_ns, f.st_size) for f in files)

    def _count_rows(self) -> dict[str, int]:
        with warehouse.connect(self.settings.warehouse_path, read_only=True, wait_seconds=2) as con:
            tables = con.execute("select table_schema, table_name from information_schema.tables"
                                 " where table_schema in ('raw', 'staging', 'marts', 'quarantine') order by all").fetchall()
            return {f"{s}.{t}": con.execute(f'select count(*) from "{s}"."{t}"').fetchone()[0] for s, t in tables}

    def pipeline_status(self) -> dict:
        """Row counts of every table, plus whether anything is currently broken."""
        open_incidents = self.store.open_count()
        healthy = open_incidents == 0 and not self._still_broken()
        status = {"healthy": False, "open_incidents": open_incidents, "tables": {}, "note": ""}
        if not self.settings.warehouse_path.exists():
            return status | {"note": "The pipeline has not run yet"}
        try:
            version = self._warehouse_version()
            if version != self._counted[0]:  # reading keeps the pipeline waiting, so do it only after a change
                self._counted = version, self._count_rows()
            status["tables"] = self._counted[1]
        except duckdb.IOException:
            return status | {"healthy": healthy, "note": "The pipeline is writing right now"}
        return status | {"healthy": healthy and "marts.fct_orders" in status["tables"]}

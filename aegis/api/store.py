"""All reads and writes of incidents, patches and the audit log in Postgres."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from aegis.agent.graph import Attempt
from aegis.config import Settings
from aegis.contracts import IncidentEvent

_IS_OPEN = "status in ('OPEN', 'DIAGNOSING', 'AWAITING_APPROVAL', 'APPROVED')"


class NotFound(Exception):
    pass


class WrongState(Exception):
    pass


class Store:
    def __init__(self, settings: Settings):
        self.settings = settings

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self.settings.postgres_url(self.settings.meta_db), row_factory=dict_row)

    def create_tables(self) -> None:
        with self._connect() as conn:
            conn.execute((Path(__file__).parent / "schema.sql").read_text("utf-8"))

    @staticmethod
    def _audit(conn, incident_id: UUID, event: str, actor: str = "aegisdq", detail: dict | None = None) -> None:
        conn.execute("insert into audit_logs (incident_id, event, actor, detail) values (%s, %s, %s, %s)",
                     [incident_id, event, actor, Jsonb(detail or {})])

    @staticmethod
    def _incident(conn, incident_id: UUID, lock: bool = False) -> dict:
        row = conn.execute("select * from incidents where incident_id = %s" + (" for update" if lock else ""),
                           [incident_id]).fetchone()
        if row is None:
            raise NotFound(f"No incident {incident_id}")
        return row

    def receive(self, event: IncidentEvent) -> tuple[dict, bool]:
        """Save a new incident. Returns the stored incident and whether it was a repeat."""
        values = event.model_dump(mode="json")
        with self._connect() as conn:
            row = conn.execute(
                "insert into incidents (incident_id, asset_key, dbt_model_path, error_type, error_log, failed_check_yaml)"
                " values (%(incident_id)s, %(asset_key)s, %(dbt_model_path)s, %(error_type)s, %(error_log)s,"
                " %(failed_check_yaml)s) on conflict do nothing returning *", values).fetchone()
            if row:
                self._audit(conn, event.incident_id, "received", "pipeline", {"error_type": event.error_type})
                return row, False
            row = conn.execute(
                "select * from incidents where incident_id = %(incident_id)s"
                f" or (dbt_model_path = %(dbt_model_path)s and error_type = %(error_type)s and {_IS_OPEN})"
                " order by (incident_id = %(incident_id)s) desc limit 1", values).fetchone()
            if row is None:  # the matching incident was closed a moment ago
                raise WrongState("The incident changed at the same time, please send it again")
            return row, True

    def list_incidents(self, limit: int = 100) -> list[dict]:
        with self._connect() as conn:
            return conn.execute(
                "select i.*, (select max(a.created_at) from audit_logs a where a.incident_id = i.incident_id and a.event = 'fix_ready')"
                " as ready_at from incidents i order by i.created_at desc limit %s", [limit]).fetchall()

    def detail(self, incident_id: UUID) -> dict:
        with self._connect() as conn:
            return self._incident(conn, incident_id) | {
                "patches": conn.execute("select * from patches where incident_id = %s order by attempt", [incident_id]).fetchall(),
                "audit": conn.execute("select * from audit_logs where incident_id = %s order by audit_id", [incident_id]).fetchall(),
            }

    def unfinished(self) -> list[UUID]:
        with self._connect() as conn:
            rows = conn.execute("select incident_id from incidents where status in ('OPEN', 'DIAGNOSING') order by created_at")
            return [r["incident_id"] for r in rows]

    def open_count(self) -> int:
        with self._connect() as conn:
            return conn.execute(f"select count(*) as n from incidents where {_IS_OPEN}").fetchone()["n"]

    def last_unhealed(self) -> datetime | None:
        """When the newest incident arrived that was closed without a repair."""
        with self._connect() as conn:
            return conn.execute("select max(created_at) as at from incidents"
                                " where status in ('REJECTED', 'NEEDS_HUMAN', 'HEAL_FAILED')").fetchone()["at"]

    def start_diagnosis(self, incident_id: UUID) -> IncidentEvent:
        with self._connect() as conn:
            row = self._incident(conn, incident_id, lock=True)
            if row["status"] not in ("OPEN", "DIAGNOSING"):
                raise WrongState(f"Incident is {row['status']}")
            conn.execute("update incidents set status = 'DIAGNOSING' where incident_id = %s", [incident_id])
            return IncidentEvent(**{name: row[name] for name in IncidentEvent.model_fields})

    def note(self, incident_id: UUID, event: str, detail: dict) -> None:
        with self._connect() as conn:
            self._audit(conn, incident_id, event, detail=detail)

    def finish_diagnosis(self, incident_id: UUID, original_sql: str, attempts: list[Attempt], root_cause: str,
                         cost: Callable[[Attempt], float], failure_reason: str = "") -> None:
        """Save every try. The incident then waits for approval, or for a person if nothing worked."""
        fixed = bool(attempts) and attempts[-1].passed
        status = "AWAITING_APPROVAL" if fixed else "NEEDS_HUMAN"
        with self._connect() as conn:
            for number, a in enumerate(attempts, 1):
                box = a.sandbox
                conn.execute(
                    "insert into patches (incident_id, attempt, drafted_by, root_cause, original_sql, patched_sql, diff, status,"
                    " problems, tests_passed, rows_left_out, sandbox_seconds, branch, commit_sha, tokens_in, tokens_out, cost_usd)"
                    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    [incident_id, number, a.drafted_by, a.root_cause, original_sql, a.sql, box.diff if box else "",
                     "READY" if a.passed else "FAILED", Jsonb(a.problems), box.tests_passed if box else 0,
                     box.rows_left_out if box else 0, box.seconds if box else 0, box.branch if box else "",
                     box.commit_sha if box else "", a.tokens_in, a.tokens_out, cost(a)])
            conn.execute("update incidents set status = %s, root_cause = %s, failure_reason = %s"
                         " where incident_id = %s and status = 'DIAGNOSING'",
                         [status, root_cause or None, failure_reason or None, incident_id])
            self._audit(conn, incident_id, "fix_ready" if fixed else "needs_human", detail={"reason": failure_reason})

    def approve(self, incident_id: UUID, actor: str, merge: Callable[[dict], str]) -> dict:
        """Merge the tested fix. If the merge fails, nothing is saved and the incident keeps waiting."""
        with self._connect() as conn:
            row = self._incident(conn, incident_id, lock=True)
            if row["status"] != "AWAITING_APPROVAL":
                raise WrongState(f"Only incidents waiting for approval can be approved; this one is {row['status']}")
            patch = conn.execute("select * from patches where incident_id = %s and status = 'READY'", [incident_id]).fetchone()
            merge_sha = merge(patch)
            conn.execute("update patches set status = 'MERGED', merge_sha = %s where patch_id = %s", [merge_sha, patch["patch_id"]])
            conn.execute("update incidents set status = 'APPROVED', approved_at = now() where incident_id = %s", [incident_id])
            self._audit(conn, incident_id, "approved", actor, {"merge": merge_sha})
            return self._incident(conn, incident_id)

    def reject(self, incident_id: UUID, actor: str, reason: str) -> dict:
        with self._connect() as conn:
            row = self._incident(conn, incident_id, lock=True)
            if row["status"] != "AWAITING_APPROVAL":
                raise WrongState(f"Only incidents waiting for approval can be rejected; this one is {row['status']}")
            conn.execute("update patches set status = 'REJECTED' where incident_id = %s and status = 'READY'", [incident_id])
            conn.execute("update incidents set status = 'REJECTED', failure_reason = %s where incident_id = %s", [reason, incident_id])
            self._audit(conn, incident_id, "rejected", actor, {"reason": reason})
            return self._incident(conn, incident_id)

    def close_open(self, reason: str) -> int:
        """Close every open incident, used when the demo is reset."""
        with self._connect() as conn:
            rows = conn.execute(f"update incidents set status = 'REJECTED', failure_reason = %s where {_IS_OPEN}"
                                " returning incident_id", [reason]).fetchall()
            for row in rows:
                self._audit(conn, row["incident_id"], "closed", detail={"reason": reason})
            return len(rows)

    def pending_backfills(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "select p.patch_id, p.incident_id, i.dbt_model_path from patches p join incidents i using (incident_id)"
                " where p.status = 'MERGED' and i.status = 'APPROVED' order by i.approved_at").fetchall()
        return [{"patch_id": r["patch_id"], "incident_id": r["incident_id"],
                 "model": r["dbt_model_path"].rsplit("/", 1)[-1].removesuffix(".sql")} for r in rows]

    def finish_backfill(self, patch_id: UUID, succeeded: bool, detail: str) -> tuple[dict, bool]:
        """Record the backfill result once. Returns the incident and whether anything changed."""
        with self._connect() as conn:
            patch = conn.execute("select * from patches where patch_id = %s", [patch_id]).fetchone()
            if patch is None:
                raise NotFound(f"No patch {patch_id}")
            row = self._incident(conn, patch["incident_id"], lock=True)
            if row["status"] != "APPROVED":
                return row, False
            if succeeded:
                conn.execute("update patches set status = 'LIVE' where patch_id = %s", [patch_id])
                conn.execute("update incidents set status = 'RESOLVED', resolved_at = now() where incident_id = %s", [row["incident_id"]])
            else:
                conn.execute("update incidents set status = 'HEAL_FAILED', failure_reason = %s where incident_id = %s",
                             [detail, row["incident_id"]])
            self._audit(conn, row["incident_id"], "resolved" if succeeded else "heal_failed", "pipeline", {"detail": detail})
            return self._incident(conn, row["incident_id"]), True

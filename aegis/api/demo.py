"""The demo buttons: break the data, run the pipeline, start fresh. One at a time, in the background."""

import logging
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone

import psycopg

from aegis.api.store import Store, WrongState
from aegis.config import Settings
from aegis.source.chaos import MODES

log = logging.getLogger(__name__)
_WORKING = ("OPEN", "DIAGNOSING", "APPROVED")


def run_command(*arguments: str) -> tuple[bool, str]:
    """Run the same command the terminal uses. A separate process keeps its DuckDB connection away from ours."""
    try:
        done = subprocess.run([sys.executable, "-m", "aegis.cli", *arguments], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return False, "It took longer than 5 minutes, so it was stopped."
    lines = (done.stderr if done.returncode else done.stdout).strip().splitlines()
    if done.returncode:
        log.error("aegis.cli %s failed: %s", " ".join(arguments), done.stderr)
    return done.returncode == 0, lines[-1] if lines else ""


class Demo:
    def __init__(self, settings: Settings, store: Store, command: Callable[..., tuple[bool, str]] = run_command, patience: float = 150):
        self.settings, self.store, self.command, self.patience = settings, store, command, patience
        self._lock, self._thread = threading.Lock(), None
        self._state = {"phase": "idle", "mode": None, "started_at": None, "message": ""}

    def state(self) -> dict:
        with self._lock:
            return dict(self._state)

    def _set(self, **change) -> None:
        with self._lock:
            self._state.update(change)

    def available(self) -> dict[str, bool]:
        """Which ways of breaking the data can be used now. Each works once until the data is reset."""
        with psycopg.connect(self.settings.postgres_url(self.settings.source_db)) as conn:
            return {mode: conn.execute(check).fetchone()[0] for mode, (check, _, _) in MODES.items()}

    def start(self, action: str, mode: str | None = None) -> None:
        """action is 'break', 'run' or 'reset'."""
        known = {i["incident_id"]: i["status"] for i in self.store.list_incidents()}
        if any(status in _WORKING for status in known.values()):
            raise WrongState("AegisDQ is in the middle of a repair. Wait until it has finished.")
        if action != "reset" and "AWAITING_APPROVAL" in known.values():
            raise WrongState("A repair is waiting for your decision. Approve or reject it first.")
        with self._lock:
            if self._state["phase"] != "idle":
                raise WrongState("The last button you pressed is still working.")
            self._state = {"phase": {"break": "breaking", "run": "refreshing", "reset": "resetting"}[action], "mode": mode,
                           "started_at": datetime.now(timezone.utc), "message": ""}
        self._thread = threading.Thread(target=self._work, args=(action, mode, set(known)), daemon=True)
        self._thread.start()

    def wait(self, timeout: float) -> None:
        self._thread.join(timeout)

    def _work(self, action: str, mode: str | None, known: set) -> None:
        message = "Something went wrong inside AegisDQ. The details are in the aegis-api log."
        try:
            worked, said = self.command("chaos", mode) if action == "break" else self.command(action)
            message = "" if worked else said or message
            if worked and action == "break":
                self._set(phase="running")
                message = self._wait_for_problem(known)
        except Exception:
            log.exception("The demo action %s failed", action)
        finally:
            self._set(phase="idle", message=message)

    def _wait_for_problem(self, known: set) -> str:
        deadline = time.monotonic() + self.patience
        while time.monotonic() < deadline:
            if any(i["incident_id"] not in known for i in self.store.list_incidents()):
                return ""
            time.sleep(0.3)
        return "The data was broken, but the pipeline did not report a problem in time. Look at the last run in Dagster."

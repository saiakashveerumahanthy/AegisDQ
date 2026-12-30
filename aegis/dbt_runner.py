"""Runs dbt as a separate program and turns its result files into simple objects."""

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

TIMEOUT_SECONDS = 300
# dbt gets only what it needs. API keys and database passwords are never passed on.
_PASS_THROUGH = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "LANG", "PATHEXT", "COMSPEC")


@dataclass(frozen=True)
class Node:
    name: str
    kind: str  # "model" or "test"
    status: str
    message: str
    details: dict  # this node's entry in dbt's manifest

    @property
    def failed(self) -> bool:
        return self.status in ("error", "fail", "runtime error")


@dataclass(frozen=True)
class BuildResult:
    nodes: list[Node]
    manifest: dict
    crash: str = ""

    @classmethod
    def from_artifacts(cls, run_results: dict, manifest: dict) -> "BuildResult":
        nodes = []
        for item in run_results["results"]:
            details = manifest["nodes"][item["unique_id"]]
            nodes.append(Node(details["name"], details["resource_type"], str(item["status"]),
                              item.get("message") or "", details))
        return cls(nodes, manifest)

    @property
    def failures(self) -> list[Node]:
        return [n for n in self.nodes if n.failed]

    @property
    def ok(self) -> bool:
        return not self.crash and bool(self.nodes) and all(n.status in ("success", "pass") for n in self.nodes)

    @property
    def tests_passed(self) -> int:
        return sum(n.kind == "test" and n.status == "pass" for n in self.nodes)

    def summary(self) -> str:
        if self.crash:
            return self.crash
        lines = [f"{n.kind} {n.name}: {n.status}. {n.message.strip()}" for n in self.failures]
        return "\n".join(lines) or f"{len(self.nodes)} steps passed, {self.tests_passed} of them tests"


def _dbt(project: Path, database: Path, target: Path, *arguments: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k.upper() in _PASS_THROUGH}
    env |= {"AEGIS_DUCKDB_PATH": str(database), "DO_NOT_TRACK": "1", "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
            "PYTHONIOENCODING": "utf-8"}
    command = [sys.executable, "-m", "dbt.cli.main", "--no-use-colors", "--log-path", str(target / "logs"), *arguments,
               "--project-dir", str(project), "--profiles-dir", str(project), "--target-path", str(target)]
    return subprocess.run(command, cwd=project, env=env, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=TIMEOUT_SECONDS)


def parse(project: Path, target: Path) -> None:
    """Write manifest.json, which Dagster needs to list the models."""
    done = _dbt(project, target / "unused.duckdb", target, "parse")
    if done.returncode:
        raise RuntimeError(f"dbt parse failed:\n{done.stdout[-3000:]}{done.stderr[-3000:]}")


def run_build(project: Path, database: Path, target: Path, select: str | None = None) -> BuildResult:
    shutil.rmtree(target, ignore_errors=True)  # never read results left by an older run
    target.mkdir(parents=True)
    try:
        done = _dbt(project, database, target, "build", *(["--select", select] if select else []))
    except subprocess.TimeoutExpired:
        return BuildResult([], {}, f"dbt did not finish within {TIMEOUT_SECONDS} seconds")
    results, manifest = target / "run_results.json", target / "manifest.json"
    if not (results.exists() and manifest.exists()):
        return BuildResult([], {}, f"dbt stopped before building anything:\n{done.stdout[-3000:]}{done.stderr[-1000:]}")
    return BuildResult.from_artifacts(json.loads(results.read_text("utf-8")), json.loads(manifest.read_text("utf-8")))

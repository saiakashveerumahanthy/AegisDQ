"""What the pipeline does, written as plain functions so it can be tested without Dagster."""

import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid5

import yaml

from aegis import failures, quality, quarantine, warehouse
from aegis.config import Settings
from aegis.contracts import ErrorType, IncidentEvent
from aegis.dbt_runner import BuildResult, run_build
from aegis.lake import open_lake

# Turns a Dagster run id into an incident id, so reporting the same run twice gives the same id.
_NAMESPACE = UUID("6f0a4f52-6d0e-4b43-9a53-0c1d7f2f6a11")
_SODA_ERRORS = {"missing": ErrorType.NULL_SPIKE, "duplicate": ErrorType.DUPLICATE_PK, "schema": ErrorType.SCHEMA_DRIFT}


def incident_id_for(run_id: str) -> UUID:
    return uuid5(_NAMESPACE, run_id)


def raw_warnings(settings: Settings) -> list[quality.Finding]:
    """Compare raw data with the last good run. These are clues, they never stop the pipeline."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        good, baseline = Path(folder) / "good.duckdb", None
        if warehouse.fetch_last_good(open_lake(settings.lake_url, settings), good):
            with warehouse.connect(good, read_only=True) as con:
                baseline = warehouse.raw_columns(con)
        with warehouse.connect(settings.warehouse_path) as con:
            return quality.check_raw(con, baseline)


def describe_failure(settings: Settings, result: BuildResult, run_id: str) -> IncidentEvent | None:
    return failures.describe(result, incident_id_for(run_id), raw_warnings(settings))


@dataclass
class Published:
    problems: list[quality.Finding]
    quarantined: int = 0

    def incident(self, run_id: str) -> IncidentEvent | None:
        for finding in self.problems:
            if error := _SODA_ERRORS.get(finding.check):
                return IncidentEvent(
                    incident_id=incident_id_for(run_id), asset_key=finding.dataset,
                    dbt_model_path=f"models/{finding.dataset}.sql", error_type=error, error_log=finding.detail,
                    failed_check_yaml=yaml.safe_dump(finding.as_dict(), sort_keys=False))
        return None


def check_and_publish(settings: Settings) -> Published:
    """Final Soda checks. Only a warehouse that passes everything is saved as "last good"."""
    with warehouse.connect(settings.warehouse_path) as con:
        problems = quality.check_built(con)
        if problems:
            return Published(problems)
        quarantined = quarantine.collect(con)
    warehouse.publish_last_good(settings, open_lake(settings.lake_url, settings))
    return Published([], quarantined)


@dataclass
class BackfillOutcome:
    healed: bool
    detail: str
    next_incident: IncidentEvent | None = None


def _depends_on(manifest: dict, model: str) -> set[str]:
    """The model and every model built from it."""
    found, waiting = set(), [model]
    while waiting:
        name = waiting.pop()
        found.add(name)
        key = next(k for k, n in manifest["nodes"].items() if n["resource_type"] == "model" and n["name"] == name)
        waiting += [n["name"] for n in manifest["nodes"].values()
                    if n["resource_type"] == "model" and key in n["depends_on"]["nodes"] and n["name"] not in found]
    return found


def _model_name(node, manifest: dict) -> str:
    if node.kind == "model":
        return node.name
    return manifest["nodes"].get(node.details.get("attached_node"), {}).get("name", "")


def backfill(settings: Settings, model: str, run_id) -> BackfillOutcome:
    """Rebuild every table with the approved fix. Tables are replaced whole, so repeating is safe."""
    result = run_build(settings.dbt_repo, settings.warehouse_path, settings.home / "targets" / "backfill")
    if result.crash:
        return BackfillOutcome(False, result.crash)
    if result.ok:
        published = check_and_publish(settings)
        if published.problems:
            return BackfillOutcome(False, "; ".join(f"{p.dataset} {p.check}: {p.detail}" for p in published.problems))
        return BackfillOutcome(True, f"{result.summary()}. {published.quarantined} rows newly quarantined")

    built = any(n.kind == "model" and n.name == model and n.status == "success" for n in result.nodes)
    affected = _depends_on(result.manifest, model)
    if not built or any(_model_name(n, result.manifest) in affected for n in result.failures):
        return BackfillOutcome(False, result.summary()[:4000])
    # The approved fix works, but something unrelated is broken as well: report that separately.
    return BackfillOutcome(True, f"{model} is healed; another problem was found", describe_failure(settings, result, str(run_id)))

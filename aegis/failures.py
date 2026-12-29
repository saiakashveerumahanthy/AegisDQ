"""Turns a failed dbt build into the agreed IncidentEvent."""

from collections.abc import Iterable
from uuid import UUID

import yaml

from aegis.contracts import ErrorType, IncidentEvent
from aegis.dbt_runner import BuildResult, Node

_TEST_ERRORS = {"not_null": ErrorType.NULL_SPIKE, "unique": ErrorType.DUPLICATE_PK}
_MISSING_COLUMN = ("not found in from clause", "does not have a column", "not found")
_WRONG_TYPE = ("no function matches", "conversion error", "could not convert", "cannot compare", "could not parse",
               "cannot cast", "type mismatch")


def _classify(node: Node) -> ErrorType | None:
    if node.kind == "test":
        return _TEST_ERRORS.get((node.details.get("test_metadata") or {}).get("name"))
    message = node.message.lower()
    if any(text in message for text in _WRONG_TYPE):
        return ErrorType.TYPE_MISMATCH
    if any(text in message for text in _MISSING_COLUMN):
        return ErrorType.SCHEMA_DRIFT
    return None


def _model_of(node: Node, manifest: dict) -> dict | None:
    if node.kind == "model":
        return node.details
    return manifest["nodes"].get(node.details.get("attached_node"))


def describe(result: BuildResult, incident_id: UUID, raw_findings: Iterable = ()) -> IncidentEvent | None:
    """Describe the first failure we know how to name. None means a person must look at the logs."""
    for node in result.failures:
        error, model = _classify(node), _model_of(node, result.manifest)
        if error is None or model is None:
            continue
        check = {"model": model["name"], "check": node.name if node.kind == "test" else "model must build"}
        if node.kind == "test":
            check |= {"test": node.details["test_metadata"]["name"], "column": node.details.get("column_name")}
        findings = [f.as_dict() for f in raw_findings]
        if findings:
            check["raw_data_warnings"] = findings
        return IncidentEvent(
            incident_id=incident_id, asset_key=f"{model['schema']}/{model['name']}",
            dbt_model_path=model["original_file_path"].replace("\\", "/"), error_type=error,
            error_log=node.message.strip(), failed_check_yaml=yaml.safe_dump(check, sort_keys=False),
        )
    return None

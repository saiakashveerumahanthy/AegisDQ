"""Turns an incident and its audit log into a story anyone can follow."""

from datetime import datetime

from aegis.ui.diff import side_by_side

PROBLEMS = {"SCHEMA_DRIFT": "A column was renamed or removed", "TYPE_MISMATCH": "A column changed its type",
            "NULL_SPIKE": "Too many values are empty", "DUPLICATE_PK": "Some rows were delivered twice"}
AUTHORS = {"rules": "the built-in rules", "groq": "the AI model"}
STEPS = {"break": "The data breaks", "notice": "The pipeline notices", "write": "AegisDQ writes a repair",
         "test": "The repair is tested", "decide": "You decide", "repair": "The real tables are repaired"}
_ORDER = list(STEPS)

# phase -> (headline, one sentence under it)
HEADLINES = {
    "breaking": ("Breaking the shop's data on purpose", "In a real company this happens by accident, usually at night."),
    "running": ("The broken data is on its way", "The pipeline is copying it and checking it. Watch where it stops."),
    "writing": ("The pipeline stopped. AegisDQ is looking for the cause",
                "It reads the error, compares the data with the last good copy, and writes a repair."),
    "testing": ("AegisDQ is testing its repair on a private copy", "The real tables are not touched during the test."),
    "deciding": ("The repair works. It needs your yes", "Nothing real has changed yet. That happens only if you approve."),
    "repairing": ("Approved. The real tables are being repaired", "Every table is rebuilt with the repair and checked again."),
    "healed": ("Healed. The data is correct again", "The repair is in place, so the same change can't break the pipeline again."),
    "closed": ("Closed without a repair", "Nothing real was changed. The incoming data stays broken until you start fresh."),
    "reset": ("Closed when the demo was started fresh", "The broken data was replaced, so this repair was no longer needed."),
    "stuck": ("This one needs a person", "AegisDQ found no repair that passes every check, and it doesn't guess."),
    "failed": ("The repair did not finish", "The repair worked on the private copy but not on the real tables. A person must look at it."),
}
_PHASE = {"break": "breaking", "notice": "running", "write": "writing", "test": "testing", "decide": "deciding", "repair": "repairing"}
_ENDED = {"REJECTED": "closed", "NEEDS_HUMAN": "stuck", "HEAL_FAILED": "stuck"}


def _follow(audit: list[dict]) -> tuple[str, int, dict[str, datetime]]:
    """Read the audit log. Returns the step reached, how many repairs were written, and when each step was finished."""
    step, tries, finished = "write", 0, {}
    for entry in audit:
        event, failed = entry["event"], bool(entry["detail"].get("problems"))
        if event == "received":
            finished["notice"] = entry["created_at"]
        elif event == "diagnosing":  # also happens again after a restart
            step, tries = "write", 0
        elif event in ("drafted", "validated", "tested"):
            tries += event == "drafted"
            done, after = ("test", "test") if event == "tested" else ("write", "test")
            step = "write" if failed else after
            if not failed:
                finished[done] = entry["created_at"]
        elif event == "fix_ready":  # saved, so it can be approved now
            step = "decide"
        elif event == "approved":
            step, finished["decide"] = "repair", entry["created_at"]
        elif event == "resolved":
            step, finished["repair"] = "", entry["created_at"]
    return step, tries, finished


def _texts(incident: dict | None, fix: dict | None, step: str, tries: int) -> dict[str, str]:
    if incident is None:
        return {}
    texts = {"break": PROBLEMS[incident["error_type"]] + ".",
             "notice": "It stopped before the reports, so they keep the last correct data."
                       if incident["asset_key"].startswith("staging/") else "It stopped and raised the alarm."}
    if step == "write" and tries:
        texts["write"] = f"The last idea did not pass, so it was thrown away. This is try {tries + 1}."
    for entry in incident["audit"]:
        if entry["event"] in ("approved", "rejected"):
            texts["decide"] = f"{entry['event'].capitalize()} by {entry['actor']}."
    if fix:
        texts["write"] = f"Written by {fix['author']}" + (f", on try {tries}." if tries > 1 else ".")
        texts["test"] = f"{fix['tests_passed']} checks passed on a private copy."
    return texts


def _fix(incident: dict) -> dict | None:
    ready = [p for p in incident["patches"] if p["status"] != "FAILED"]
    if not ready:
        return None
    patch = ready[-1]
    return {"author": AUTHORS.get(patch["drafted_by"], patch["drafted_by"]), "tests_passed": patch["tests_passed"],
            "rows_left_out": patch["rows_left_out"], "tokens": patch["tokens_in"] + patch["tokens_out"],
            "code": side_by_side(patch["original_sql"], patch["patched_sql"])}


def tell(incident: dict | None, demo: dict) -> dict:
    """The whole story so far. Without an incident, it is the part before the pipeline has noticed."""
    if incident is None:
        step, tries, finished, fix, status = "notice" if demo["phase"] == "running" else "break", 0, {}, None, ""
    else:
        (step, tries, finished), fix, status = _follow(incident["audit"]), _fix(incident), incident["status"]
    phase = "healed" if status == "RESOLVED" else _ENDED.get(status) or _PHASE[step]
    texts, reached = _texts(incident, fix, step, tries), _ORDER.index(step) if step else len(_ORDER)
    now = "failed" if status in _ENDED else "waiting" if step == "decide" else "active"
    steps = [{"key": key, "title": title, "text": texts.get(key, ""), "finished_at": finished.get(key),
              "state": "done" if i < reached else now if i == reached else "todo"}
             for i, (key, title) in enumerate(STEPS.items())]

    was_reset = phase == "closed" and incident["audit"][-1]["event"] == "closed"
    headline, summary = HEADLINES["reset" if was_reset else "failed" if status == "HEAL_FAILED" else phase]
    story = {"phase": phase, "headline": headline, "summary": summary, "steps": steps, "fix": fix, "incident": None,
             "started_at": incident["created_at"] if incident else demo["started_at"], "work_seconds": None, "waited_seconds": None}
    if incident:
        story["incident"] = {name: incident[name] for name in (
            "incident_id", "asset_key", "error_type", "root_cause", "failure_reason", "error_log", "failed_check_yaml")}
        if status == "RESOLVED" and "test" in finished:
            waited = (incident["approved_at"] - finished["test"]).total_seconds()
            story["waited_seconds"] = round(waited)
            story["work_seconds"] = round((incident["resolved_at"] - incident["created_at"]).total_seconds() - waited)
    return story

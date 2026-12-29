"""AegisDQ control panel. Start with: streamlit run aegis/ui/app.py"""

import sys
from datetime import datetime
from pathlib import Path

import httpx
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # streamlit only adds this file's folder
from aegis.config import Settings  # noqa: E402
from aegis.ui.diff import side_by_side  # noqa: E402

API = Settings().api_url + "/api/v1"
PROBLEMS = {"SCHEMA_DRIFT": "A column was renamed or removed", "TYPE_MISMATCH": "A column changed its type",
            "NULL_SPIKE": "Too many empty values", "DUPLICATE_PK": "Rows were delivered twice"}
STATUS = {"OPEN": "🟠 Received", "DIAGNOSING": "🔎 Finding a fix", "AWAITING_APPROVAL": "✋ Waiting for your approval",
          "APPROVED": "🔧 Repairing the tables", "RESOLVED": "✅ Healed", "REJECTED": "⛔ Closed without a fix",
          "NEEDS_HUMAN": "🆘 Needs a person", "HEAL_FAILED": "🆘 Repair failed"}
STEPS = {"received": "The pipeline reported a problem", "diagnosing": "Looking for the cause", "drafted": "Wrote a possible fix",
         "validated": "Checked that the fix is safe SQL", "tested": "Tested the fix on a private copy", "fix_ready": "Fix is ready for approval",
         "needs_human": "No working fix found", "approved": "Fix approved and merged", "rejected": "Fix rejected",
         "resolved": "Tables repaired", "heal_failed": "Repair failed", "closed": "Closed"}

st.set_page_config(page_title="AegisDQ", page_icon="🛡️", layout="wide")


def call(method: str, path: str, body: dict | None = None):
    return httpx.request(method, API + path, json=body, timeout=60).raise_for_status().json()


def short_time(value: str) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%d %b, %H:%M:%S")


def decide(incident_id: str, action: str, name: str) -> None:
    try:
        call("POST", f"/incidents/{incident_id}/{action}", {"approved_by": name or "local user"})
    except httpx.HTTPStatusError as error:
        st.session_state["problem"] = error.response.json().get("detail", str(error))
    except httpx.HTTPError as error:
        st.session_state["problem"] = f"The AegisDQ service is not reachable: {error}"


def show_health() -> None:
    status = call("GET", "/pipeline")
    if status["healthy"]:
        st.success("**Everything is healthy.** The shop tables are up to date.")
    elif status["note"]:
        st.info(status["note"])
    else:
        st.error(f"**The pipeline needs attention.** Open problems: {status['open_incidents']}. The last good tables stay in use.")
    tables = status["tables"]
    names = {"marts.fct_orders": "Orders", "marts.dim_customers": "Customers", "raw.payments": "Payments received",
             "quarantine.dead_letter_rows": "Rows in quarantine"}
    for column, (table, label) in zip(st.columns(len(names)), names.items()):
        column.metric(label, f"{tables.get(table, 0):,}")


def show_patch(patch: dict) -> None:
    author = {"rules": "built-in rules", "groq": "the AI model"}.get(patch["drafted_by"], patch["drafted_by"])
    for column, (label, value) in zip(st.columns(4), {
            "Tests passed": patch["tests_passed"], "Rows set aside": f"{patch['rows_left_out']:,}",
            "Test time": f"{patch['sandbox_seconds']:.0f} s", "AI tokens": f"{patch['tokens_in'] + patch['tokens_out']:,}"}.items()):
        column.metric(label, value)
    st.caption(f"Written by {author}, try {patch['attempt']}")
    st.markdown(side_by_side(patch["original_sql"], patch["patched_sql"]), unsafe_allow_html=True)


@st.fragment(run_every=3)
def panel() -> None:
    if problem := st.session_state.pop("problem", None):
        st.error(problem)
    try:
        show_health()
        incidents = call("GET", "/incidents")
    except httpx.HTTPError as error:
        st.error(f"The AegisDQ service is not reachable at {API}. Is it running? ({type(error).__name__})")
        return
    st.subheader("Problems")
    if not incidents:
        st.write("No problems so far.")
        return
    labels = {i["incident_id"]: f"{STATUS[i['status']]} | {PROBLEMS[i['error_type']]} in {i['asset_key']} | {short_time(i['created_at'])}"
              for i in incidents}
    chosen = st.selectbox("Choose a problem", labels, format_func=labels.get, key="chosen")
    incident = call("GET", f"/incidents/{chosen}")

    st.markdown(f"### {STATUS[incident['status']]}")
    st.markdown(f"**What happened:** {incident['root_cause'] or PROBLEMS[incident['error_type']]}")
    if incident["failure_reason"]:
        st.warning(incident["failure_reason"])
    if incident["resolved_at"]:
        took = datetime.fromisoformat(incident["resolved_at"]) - datetime.fromisoformat(incident["created_at"])
        st.markdown(f"**Time to recover:** {took.total_seconds():.0f} seconds")
    if ready := [p for p in incident["patches"] if p["status"] != "FAILED"]:
        show_patch(ready[-1])
    if incident["status"] == "AWAITING_APPROVAL":
        name = st.text_input("Your name", "local user", key="name")
        approve, reject, _ = st.columns([1, 1, 4])
        approve.button("Approve & Merge", type="primary", on_click=decide, args=(chosen, "approve", name))
        reject.button("Reject", on_click=decide, args=(chosen, "reject", name))
    with st.expander("History"):
        for entry in incident["audit"]:
            st.write(f"{short_time(entry['created_at'])}: {STEPS.get(entry['event'], entry['event'])} ({entry['actor']})")
    with st.expander("Technical details"):
        st.code(incident["error_log"], language=None)
        st.code(incident["failed_check_yaml"], language="yaml")


st.title("🛡️ AegisDQ")
st.caption("Finds broken data, writes a fix, tests it safely, and waits for your approval.")
panel()

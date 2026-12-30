"""Command line: python -m aegis.cli init | run | chaos MODE | demo MODE | status | reset"""

import argparse
import sys
import time

import httpx

from aegis.config import Settings
from aegis.source.chaos import MODES, ChaosError, inject

DONE = {"RESOLVED", "REJECTED", "NEEDS_HUMAN", "HEAL_FAILED"}


def start_pipeline(settings: Settings) -> str:
    from dagster_graphql import DagsterGraphQLClient

    return DagsterGraphQLClient(settings.dagster_host, port_number=settings.dagster_port).submit_job_execution("shop_pipeline")


def wait_for_run(settings: Settings, run_id: str, timeout: float = 180) -> bool:
    from dagster import DagsterRunStatus
    from dagster_graphql import DagsterGraphQLClient

    client, deadline = DagsterGraphQLClient(settings.dagster_host, port_number=settings.dagster_port), time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = client.get_run_status(run_id)
        if status in (DagsterRunStatus.SUCCESS, DagsterRunStatus.FAILURE, DagsterRunStatus.CANCELED):
            return status is DagsterRunStatus.SUCCESS
        time.sleep(1)
    raise SystemExit("The pipeline run did not finish in time")


def api(settings: Settings, method: str, path: str, body: dict | None = None):
    return httpx.request(method, f"{settings.api_url}/api/v1{path}", json=body, timeout=60).raise_for_status().json()


def break_it(settings: Settings, mode: str) -> str:
    from aegis.lake import open_lake
    from aegis.warehouse import LAST_GOOD_KEY

    if not open_lake(settings.lake_url, settings).exists(LAST_GOOD_KEY):
        raise SystemExit("There has been no healthy run yet to compare with. Run 'make run' first.")
    try:
        print(f"Broken on purpose: {inject(settings, mode)}.")
    except ChaosError as error:
        raise SystemExit(str(error)) from None
    return start_pipeline(settings)


def demo(settings: Settings, mode: str) -> None:
    """Break the data, wait for the fix, approve it, and time every step."""
    known = {i["incident_id"] for i in api(settings, "GET", "/incidents")}
    started = time.monotonic()
    break_it(settings, mode)
    approved, seen, incident = None, None, {}
    while time.monotonic() - started < 300:
        incident = next((i for i in api(settings, "GET", "/incidents") if i["incident_id"] not in known), {})
        status = incident.get("status")
        if status and status != seen:
            print(f"{time.monotonic() - started:6.1f}s  {status}", flush=True)
            seen = status
        if status == "AWAITING_APPROVAL":
            print(f"         {incident['root_cause']}")
            patch = api(settings, "GET", f"/incidents/{incident['incident_id']}")["patches"][-1]
            print(f"         {patch['tests_passed']} dbt tests passed in the sandbox, {patch['rows_left_out']} rows set aside")
            api(settings, "POST", f"/incidents/{incident['incident_id']}/approve", {"approved_by": "demo"})
            approved = time.monotonic()
        if status in DONE:
            break
        time.sleep(0.5)
    if incident.get("status") != "RESOLVED":
        raise SystemExit(f"Not healed: {incident.get('failure_reason') or incident.get('status') or 'no incident arrived'}")
    print(f"Healed {time.monotonic() - approved:.0f} seconds after approval, {time.monotonic() - started:.0f} seconds after the break.")


def reset(settings: Settings) -> None:
    from aegis import dbt_runner, warehouse
    from aegis.api.store import Store
    from aegis.repo import DbtRepo
    from aegis.source.generator import seed_source

    closed = Store(settings).close_open("The demo was reset")
    seed_source(settings)
    DbtRepo(settings.dbt_repo).reset_to_template()
    dbt_runner.parse(settings.dbt_repo, settings.home / "manifest")
    if settings.warehouse_path.exists():
        with warehouse.connect(settings.warehouse_path) as con:
            con.execute("drop schema if exists quarantine cascade")
    print(f"Fresh data and starting models are back. {closed} open incidents closed.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="aegis")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="first-time setup, safe to repeat")
    commands.add_parser("run", help="run the pipeline and wait")
    commands.add_parser("reset", help="put clean data and the starting models back, then run")
    commands.add_parser("status", help="show table sizes and open problems")
    for name, text in (("chaos", "break the data and start the pipeline"), ("demo", "break, approve and heal, with timings")):
        commands.add_parser(name, help=text).add_argument("mode", choices=MODES)
    options, settings = parser.parse_args(), Settings()

    if options.command == "init":
        from aegis.bootstrap import prepare

        prepare(settings)
        print("AegisDQ is set up.")
    elif options.command == "chaos":
        break_it(settings, options.mode)
        print("The pipeline is running and will fail. Open the control panel to see the fix.")
    elif options.command == "demo":
        demo(settings, options.mode)
    elif options.command == "status":
        for key, value in api(settings, "GET", "/pipeline").items():
            print(f"{key}: {value}")
    else:
        if options.command == "reset":
            reset(settings)
        if not wait_for_run(settings, start_pipeline(settings)):
            sys.exit("The pipeline run failed. Open the control panel for details.")
        print("The pipeline finished. All checks passed.")


if __name__ == "__main__":
    main()

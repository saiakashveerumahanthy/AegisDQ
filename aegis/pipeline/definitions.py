"""Dagster: the assets, the job that builds them, and the two sensors that start healing."""

import os
import shutil
import sys
import time
from collections.abc import Mapping
from pathlib import Path

import dagster as dg
import httpx
from dagster_dbt import DbtCliResource, dbt_assets

from aegis import warehouse
from aegis.config import Settings
from aegis.contracts import IncidentEvent
from aegis.dbt_runner import BuildResult
from aegis.lake import open_lake
from aegis.pipeline import steps

PATCH_TAG = "aegis/patch_id"


def _post(settings: Settings, path: str, body: Mapping) -> None:
    """Send to the API, trying again for about 40 seconds in case it is restarting."""
    for attempt in range(8):
        try:
            httpx.post(f"{settings.api_url}{path}", json=dict(body), timeout=5).raise_for_status()
            return
        except (httpx.TransportError, httpx.HTTPStatusError) as error:
            refused = isinstance(error, httpx.HTTPStatusError) and error.response.status_code < 500 and error.response.status_code != 409
            if refused or attempt == 7:
                raise
            time.sleep(1)


def _get(settings: Settings, path: str) -> list[dict]:
    return httpx.get(f"{settings.api_url}{path}", timeout=5).raise_for_status().json()


def _failure(description: str, incident: IncidentEvent | None) -> dg.Failure:
    metadata = {"incident": dg.MetadataValue.json(incident.model_dump(mode="json"))} if incident else {}
    return dg.Failure(description=description[:4000], metadata=metadata, allow_retries=False)


def build(settings: Settings) -> dg.Definitions:
    os.environ["AEGIS_DUCKDB_PATH"] = str(settings.warehouse_path)
    manifest = settings.home / "manifest" / "manifest.json"
    if not manifest.exists():
        raise RuntimeError("AegisDQ is not set up yet. Run: python -m aegis.cli init")
    dbt = DbtCliResource(project_dir=str(settings.dbt_repo), profiles_dir=str(settings.dbt_repo),
                         dbt_executable=shutil.which("dbt", path=str(Path(sys.executable).parent)) or "dbt")

    @dg.multi_asset(name="load_raw", group_name="raw", can_subset=False, specs=[
        dg.AssetSpec(["raw", name], group_name="raw", description=f"{name} copied from the shop database")
        for name in warehouse.RAW_TABLES])
    def load_raw(context: dg.AssetExecutionContext):
        counts = warehouse.load_raw(settings, open_lake(settings.lake_url, settings), context.run_id)
        for finding in steps.raw_warnings(settings):
            context.log.warning("Raw data looks different: %s", finding.as_dict())
        for name, rows in counts.items():
            yield dg.MaterializeResult(asset_key=["raw", name], metadata={"rows": rows})

    @dbt_assets(manifest=manifest, name="shop_models")
    def shop_models(context: dg.AssetExecutionContext, dbt: DbtCliResource):
        run = dbt.cli(["build"], context=context, raise_on_error=False,
                      target_path=settings.home / "targets" / context.run_id)
        yield from run.stream()
        if not (run.target_path / "run_results.json").exists():
            raise _failure("dbt stopped before building anything; see the run log", None)
        result = BuildResult.from_artifacts(run.get_artifact("run_results.json"), run.get_artifact("manifest.json"))
        shutil.rmtree(run.target_path, ignore_errors=True)
        if not result.ok:
            raise _failure(result.summary(), steps.describe_failure(settings, result, context.run_id))

    @dg.asset(deps=[["marts", "dim_customers"], ["marts", "fct_orders"]], group_name="marts",
              description="Final Soda checks, quarantine of rejected rows, and the saved good copy")
    def published_snapshot(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
        published = steps.check_and_publish(settings)
        if published.problems:
            raise _failure(f"Soda checks failed: {published.problems}", published.incident(context.run_id))
        return dg.MaterializeResult(metadata={"newly_quarantined_rows": published.quarantined})

    # DuckDB accepts one writer at a time, so all steps run one after another in one process.
    pipeline = dg.define_asset_job("shop_pipeline", selection=dg.AssetSelection.all(), executor_def=dg.in_process_executor)

    @dg.op(config_schema={"model": str})
    def rebuild_with_fix(context: dg.OpExecutionContext) -> None:
        outcome = steps.backfill(settings, context.op_config["model"], context.run_id)
        if not outcome.healed:
            raise _failure(outcome.detail, None)
        patch_id = context.run_tags.get(PATCH_TAG)
        if patch_id:
            _post(settings, f"/api/v1/backfills/{patch_id}/result", {"succeeded": True, "detail": outcome.detail})
        context.log.info(outcome.detail)
        if outcome.next_incident:
            raise _failure(outcome.detail, outcome.next_incident)

    @dg.job(name="backfill_job", executor_def=dg.in_process_executor)
    def backfill_job():
        rebuild_with_fix()

    @dg.run_failure_sensor(name="report_failed_runs", minimum_interval_seconds=5,
                           default_status=dg.DefaultSensorStatus.RUNNING)
    def report_failed_runs(context: dg.RunFailureSensorContext):
        """Tell the healing service about a failed run."""
        for event in context.get_step_failure_events():
            details = event.step_failure_data.user_failure_data
            incident = details.metadata.get("incident") if details else None
            if incident:
                _post(settings, "/api/v1/incidents", incident.value)
                return
        patch_id = context.dagster_run.tags.get(PATCH_TAG)
        if patch_id:
            _post(settings, f"/api/v1/backfills/{patch_id}/result",
                  {"succeeded": False, "detail": f"Backfill run failed: {context.failure_event.message}"[:5000]})
        else:
            context.log.warning("Run %s failed for a reason AegisDQ cannot heal; a person must check it", context.dagster_run.run_id)

    @dg.sensor(name="start_approved_backfills", job=backfill_job, minimum_interval_seconds=5,
               default_status=dg.DefaultSensorStatus.RUNNING)
    def start_approved_backfills(_: dg.SensorEvaluationContext):
        """Start one backfill per approved fix. Dagster never starts the same run_key twice."""
        try:
            waiting = _get(settings, "/api/v1/backfills/pending")
        except httpx.HTTPError as error:
            return dg.SkipReason(f"The API is not reachable: {error}")
        if not waiting:
            return dg.SkipReason("No approved fixes are waiting")
        return [dg.RunRequest(run_key=p["patch_id"], tags={PATCH_TAG: p["patch_id"]},
                              run_config={"ops": {"rebuild_with_fix": {"config": {"model": p["model"]}}}}) for p in waiting]

    return dg.Definitions(assets=[load_raw, shop_models, published_snapshot], jobs=[pipeline, backfill_job],
                          sensors=[report_failed_runs, start_approved_backfills], resources={"dbt": dbt})

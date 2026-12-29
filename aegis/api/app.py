"""The web service: receives incidents, serves the control panel, and hosts the MCP tools at /mcp."""

import logging
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from aegis.agent.drafters import Drafter
from aegis.api.service import Service
from aegis.api.store import NotFound, WrongState
from aegis.config import Settings
from aegis.contracts import IncidentEvent
from aegis.repo import MergeConflict
from aegis.tools import build_mcp_server


class Decision(BaseModel):
    approved_by: str = Field(min_length=1, max_length=100)
    reason: str = Field("", max_length=1000)


class BackfillResult(BaseModel):
    succeeded: bool
    detail: str = Field("", max_length=5000)


def create_app(settings: Settings | None = None, drafters: list[Drafter] | None = None, start_worker: bool = True) -> FastAPI:
    logging.basicConfig(level=logging.INFO)
    settings = settings or Settings()
    service = Service(settings, drafters)
    mcp = build_mcp_server(settings)
    mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        service.start(start_worker)
        async with mcp.session_manager.run():
            yield
        service.stop()

    app = FastAPI(title="AegisDQ", lifespan=lifespan)
    app.state.service = service

    @app.exception_handler(NotFound)
    def not_found(_: Request, error: NotFound):
        return JSONResponse({"detail": str(error)}, 404)

    @app.exception_handler(WrongState)
    def wrong_state(_: Request, error: WrongState):
        return JSONResponse({"detail": str(error)}, 409)

    @app.exception_handler(MergeConflict)
    def conflict(_: Request, error: MergeConflict):
        return JSONResponse({"detail": f"The model changed since this fix was tested, so it was not merged. {error}"}, 409)

    @app.post("/api/v1/incidents", status_code=202)
    def receive(event: IncidentEvent) -> dict:
        row, repeat = service.receive(event)
        return {"incident_id": row["incident_id"], "status": row["status"], "duplicate": repeat}

    @app.get("/api/v1/incidents")
    def incidents() -> list[dict]:
        return service.store.list_incidents()

    @app.get("/api/v1/incidents/{incident_id}")
    def incident(incident_id: UUID) -> dict:
        return service.store.detail(incident_id)

    @app.post("/api/v1/incidents/{incident_id}/approve")
    def approve(incident_id: UUID, decision: Decision) -> dict:
        return service.approve(incident_id, decision.approved_by)

    @app.post("/api/v1/incidents/{incident_id}/reject")
    def reject(incident_id: UUID, decision: Decision) -> dict:
        return service.store.reject(incident_id, decision.approved_by, decision.reason)

    @app.get("/api/v1/backfills/pending")
    def pending() -> list[dict]:
        return service.store.pending_backfills()

    @app.post("/api/v1/backfills/{patch_id}/result")
    def backfill_result(patch_id: UUID, result: BackfillResult) -> dict:
        return service.finish_backfill(patch_id, result.succeeded, result.detail)

    @app.get("/api/v1/pipeline")
    def pipeline() -> dict:
        return service.pipeline_status()

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(generate_latest(service.metrics.registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    app.mount("/", mcp_app)  # serves /mcp
    return app

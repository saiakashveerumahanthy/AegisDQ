"""The web service: receives incidents, serves the control panel, and hosts the MCP tools at /mcp."""

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field, model_validator

from aegis.agent.drafters import Drafter
from aegis.api.demo import Demo, run_command
from aegis.api.service import Service
from aegis.api.store import NotFound, WrongState
from aegis.config import Settings
from aegis.contracts import IncidentEvent
from aegis.repo import MergeConflict
from aegis.source.chaos import MODES
from aegis.tools import build_mcp_server
from aegis.ui.story import tell

PAGE = Path(__file__).resolve().parents[1] / "ui" / "static"


class Decision(BaseModel):
    approved_by: str = Field(min_length=1, max_length=100)
    reason: str = Field("", max_length=1000)


class BackfillResult(BaseModel):
    succeeded: bool
    detail: str = Field("", max_length=5000)


class DemoAction(BaseModel):
    action: Literal["break", "run", "reset"]
    mode: Literal[tuple(MODES)] | None = None

    @model_validator(mode="after")
    def _break_needs_a_mode(self):
        if (self.action == "break") != (self.mode is not None):
            raise ValueError("'break' needs a mode, the other actions must not have one")
        return self


def create_app(settings: Settings | None = None, drafters: list[Drafter] | None = None, start_worker: bool = True,
               demo_command=run_command) -> FastAPI:
    logging.basicConfig(level=logging.INFO)
    settings = settings or Settings()
    service = Service(settings, drafters)
    demo = Demo(settings, service.store, demo_command)
    mcp = build_mcp_server(settings)
    mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        service.start(start_worker)
        async with mcp.session_manager.run():
            yield
        service.stop()

    app = FastAPI(title="AegisDQ", lifespan=lifespan)
    app.state.service, app.state.demo = service, demo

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

    @app.get("/api/v1/story")
    def story(incident_id: UUID | None = None) -> dict:
        """What the page shows: the demo action under way, the chosen or open incident, and all past ones."""
        now, history = demo.state(), service.store.list_incidents()
        live = next((i["incident_id"] for i in history if i["status"] in ("OPEN", "DIAGNOSING", "AWAITING_APPROVAL", "APPROVED")), None)
        if now["phase"] in ("breaking", "running") and not live:
            told = tell(None, now)
        else:
            chosen = incident_id or live
            told = tell(service.store.detail(chosen), now) if chosen else None
        return {"demo": now, "live_id": live, "story": told, "history": history}

    @app.get("/api/v1/demo")
    def demo_choices() -> dict:
        return {"available": demo.available()}

    @app.post("/api/v1/demo", status_code=202)
    def demo_start(request: DemoAction) -> dict:
        demo.start(request.action, request.mode)
        return demo.state()

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(PAGE / "index.html", headers={
            "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'", "Cache-Control": "no-cache"})

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(generate_latest(service.metrics.registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    app.mount("/static", StaticFiles(directory=PAGE))
    app.mount("/", mcp_app)  # serves /mcp
    return app

"""The local web backend: `lasagnastack-web`, then open http://127.0.0.1:8200.

    POST /api/runs                  multipart: clips/stills/music files, brief, optional
                                    skill and name -> {run_id}
    GET  /api/runs/{id}/events      Server-Sent Events: {"kind": "a2ui", "message": ...}
                                    and {"kind": "status", "status": ...}
    POST /api/runs/{id}/actions     an A2UI action payload from the review card
    GET  /api/runs/{id}/{file}      preview.mp4 / final.mp4 for the run
    GET  /                          the built frontend (frontend/dist), if present

Binds to 127.0.0.1 only: there's no auth, and it reads and writes local files.
"""

import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from lasagnastack_agent.agent.run import run_reel
from lasagnastack_agent.capcut_mcp.media import kind_of
from lasagnastack_agent.common.logging import configure_logging
from lasagnastack_agent.common.settings import Settings, get_settings
from lasagnastack_agent.web.runs import RunManager, Runner

logger = logging.getLogger(__name__)

FRONTEND_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"


def create_app(settings: Settings, runner: Runner = run_reel) -> FastAPI:
    app = FastAPI(title="LasagnaStack Agent")
    manager = RunManager(settings, runner)
    app.state.runs = manager
    origins = [o.strip() for o in settings.web_cors_origins.split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"]
        )

    @app.post("/api/runs")
    async def start_run(
        files: Annotated[list[UploadFile], File(description="Clips, stills and music.")],
        brief: Annotated[str, Form(min_length=1)],
        name: Annotated[str, Form()] = "",
        skill: Annotated[str, Form()] = "",
    ) -> dict[str, str]:
        if runner is run_reel and not settings.gemini_api_key:
            raise HTTPException(400, "Set LSA_GEMINI_API_KEY in .env and restart the server.")
        shoot = settings.data_root_dir / "shoots" / f"shoot_{uuid4().hex[:8]}"
        shoot.mkdir(parents=True)
        for upload in files:
            filename = Path(upload.filename or "").name
            try:
                kind_of(Path(filename))
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            with (shoot / filename).open("wb") as out:
                while chunk := await upload.read(1 << 20):
                    out.write(chunk)
        (shoot / "brief.txt").write_text(brief, encoding="utf-8")
        skill_path = None
        if skill.strip():
            skill_path = shoot / "skill.md"
            skill_path.write_text(skill, encoding="utf-8")
        run = manager.start(shoot, name.strip() or "Reel", skill_path)
        return {"run_id": run.id}

    @app.get("/api/runs/{run_id}/events")
    async def events(run_id: str) -> StreamingResponse:
        try:
            manager.get(run_id)
        except KeyError as exc:
            raise HTTPException(404, "no such run") from exc

        async def sse() -> AsyncIterator[str]:
            async for item in manager.stream(run_id):
                yield f"data: {json.dumps(item)}\n\n"

        return StreamingResponse(
            sse(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.post("/api/runs/{run_id}/actions")
    async def act(run_id: str, action: dict[str, Any]) -> dict[str, bool]:
        try:
            manager.act(run_id, action)
        except KeyError as exc:
            raise HTTPException(404, "no such run") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.get("/api/runs/{run_id}/{filename}")
    async def run_file(run_id: str, filename: str) -> FileResponse:
        try:
            path = manager.get(run_id).files.get(filename)
        except KeyError as exc:
            raise HTTPException(404, "no such run") from exc
        if path is None or not path.is_file():
            raise HTTPException(404, "no such file")
        return FileResponse(path, media_type="video/mp4")

    if FRONTEND_DIST.is_dir():
        app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
    return app


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    uvicorn.run(create_app(settings), host=settings.web_host, port=settings.web_port)


if __name__ == "__main__":
    main()

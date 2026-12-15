"""The local web backend: `lasagnastack-web`, then open http://127.0.0.1:8200.

    POST /api/sessions                    {name?, skill?} -> {session_id}
    GET  /api/sessions/{id}               {busy}; 404 once the server has restarted
    PUT  /api/sessions/{id}/settings      {name?, skill?}
    POST /api/sessions/{id}/files         multipart clips/stills/music -> {names}
    POST /api/sessions/{id}/messages      {text}: starts the editor's turn (409 if busy)
    POST /api/sessions/{id}/actions       an A2UI action from a chat surface
    GET  /api/sessions/{id}/events        Server-Sent Events: the transcript, then live
    GET  /api/sessions/{id}/preview.mp4   the current cut
    GET  /                                the built frontend (client/dist), if present

Event items: user, files, assistant, delta (streamed, not replayed), activity, a2ui,
preview, error, status.

Binds to 127.0.0.1 only: there's no auth, and it reads and writes local files.
"""

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import uvicorn
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from lasagnastack_agent.agent import providers
from lasagnastack_agent.agent.chat import ChatEngine
from lasagnastack_agent.agent.launcher import managed_specialists
from lasagnastack_agent.capcut_mcp.media import kind_of
from lasagnastack_agent.common.logging import configure_logging
from lasagnastack_agent.common.settings import Settings, get_settings
from lasagnastack_agent.server.conversations import Conversations

logger = logging.getLogger(__name__)

CLIENT_DIST = Path(__file__).resolve().parents[3] / "client" / "dist"


class NewSession(BaseModel):
    name: str = ""
    skill: str = ""


class SessionSettings(BaseModel):
    name: str | None = None
    skill: str | None = None


class UserMessage(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)


def create_app(settings: Settings, engine: ChatEngine | None = None) -> FastAPI:
    """`engine` is injectable so tests can run a scripted LLM instead of Gemini."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await conversations.engine.close()

    # Keys the configured models need; with an injected engine (tests) there are none.
    missing = [] if engine is not None else providers.missing_keys(settings)
    if missing:
        logger.warning(f"{' and '.join(missing)} not set: the editor can't reply until they are")
    conversations = Conversations(engine or ChatEngine(settings))
    app = FastAPI(title="LasagnaStack Agent", lifespan=lifespan)
    app.state.conversations = conversations
    origins = [o.strip() for o in settings.web_cors_origins.split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"]
        )

    def known(session_id: str) -> None:
        try:
            conversations.get(session_id)
        except KeyError as exc:
            raise HTTPException(404, "no such conversation") from exc

    @app.post("/api/sessions")
    async def new_session(body: NewSession) -> dict[str, str]:
        conversation = await conversations.create(body.name, body.skill)
        return {"session_id": conversation.id}

    @app.get("/api/sessions/{session_id}")
    async def session(session_id: str) -> dict[str, Any]:
        known(session_id)
        return {"session_id": session_id, "busy": conversations.get(session_id).busy}

    @app.put("/api/sessions/{session_id}/settings")
    async def update_settings(session_id: str, body: SessionSettings) -> dict[str, bool]:
        known(session_id)
        await conversations.update_settings(session_id, body.name, body.skill)
        return {"ok": True}

    @app.post("/api/sessions/{session_id}/files")
    async def upload(
        session_id: str,
        files: Annotated[list[UploadFile], File(description="Clips, stills and music.")],
    ) -> dict[str, list[str]]:
        known(session_id)
        folder = conversations.uploads_dir(session_id)
        folder.mkdir(parents=True, exist_ok=True)
        names = []
        for upload_file in files:
            filename = Path(upload_file.filename or "").name
            try:
                kind_of(Path(filename))
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            with (folder / filename).open("wb") as out:
                while chunk := await upload_file.read(1 << 20):
                    out.write(chunk)
            names.append(filename)
        conversations.uploaded(session_id, names)
        return {"names": names}

    @app.post("/api/sessions/{session_id}/messages")
    async def message(session_id: str, body: UserMessage) -> dict[str, bool]:
        known(session_id)
        if missing:
            raise HTTPException(400, f"Set {' and '.join(missing)} in .env and restart the server.")
        try:
            conversations.send(session_id, body.text.strip())
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/sessions/{session_id}/actions")
    async def act(session_id: str, action: dict[str, Any]) -> dict[str, bool]:
        known(session_id)
        try:
            conversations.choose(session_id, action)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.get("/api/sessions/{session_id}/events")
    async def events(session_id: str) -> StreamingResponse:
        known(session_id)

        async def sse() -> AsyncIterator[str]:
            async for item in conversations.follow(session_id):
                yield f"data: {json.dumps(item)}\n\n"

        return StreamingResponse(
            sse(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.get("/api/sessions/{session_id}/preview.mp4")
    async def preview_file(session_id: str) -> FileResponse:
        known(session_id)
        path = conversations.get(session_id).preview_path
        if path is None or not path.is_file():
            raise HTTPException(404, "no preview yet")
        return FileResponse(path, media_type="video/mp4")

    if CLIENT_DIST.is_dir():
        app.mount("/", StaticFiles(directory=CLIENT_DIST, html=True), name="client")
    return app


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    with managed_specialists(settings) as effective:
        uvicorn.run(create_app(effective), host=settings.web_host, port=settings.web_port)


if __name__ == "__main__":
    main()

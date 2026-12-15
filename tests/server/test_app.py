"""The web backend over real HTTP, with the scripted conversation (tests/server/scenario.py)."""

import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from lasagnastack_agent.common.settings import Settings
from lasagnastack_agent.server import a2ui_messages
from lasagnastack_agent.server.app import create_app
from tests.server import scenario


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@pytest.fixture
def server(settings: Settings) -> Iterator[str]:
    port = free_port()
    app = create_app(settings, scenario.engine(settings))
    instance = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    for _ in range(100):
        if instance.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    instance.should_exit = True
    thread.join(timeout=10)


Items = list[dict[str, Any]]


def read_until(base: str, session_id: str, done: Callable[[Items], bool]) -> Items:
    """Follows the event stream (transcript first) until `done(items)`."""
    items: Items = []
    with httpx.stream("GET", f"{base}/api/sessions/{session_id}/events", timeout=120) as response:
        for line in response.iter_lines():
            if line.startswith("data: "):
                items.append(json.loads(line[6:]))
                if done(items):
                    break
    return items


def idle_count(n: int) -> Callable[[Items], bool]:
    return lambda items: sum(i == {"kind": "status", "busy": False} for i in items) >= n


def test_chat_end_to_end(server: str, settings: Settings, landscape: Path, portrait: Path) -> None:
    session_id = httpx.post(f"{server}/api/sessions", json={"name": "Hana Don"}).json()[
        "session_id"
    ]
    files = [("files", (p.name, p.read_bytes(), "video/mp4")) for p in (landscape, portrait)]
    uploaded = httpx.post(f"{server}/api/sessions/{session_id}/files", files=files, timeout=30)
    assert uploaded.json() == {"names": ["landscape.mp4", "portrait.mp4"]}

    send = httpx.post(
        f"{server}/api/sessions/{session_id}/messages",
        json={"text": "Make me a reel, cosy and upbeat."},
    )
    assert send.status_code == 200
    busy = httpx.post(f"{server}/api/sessions/{session_id}/messages", json={"text": "again"})
    assert busy.status_code == 409

    items = read_until(server, session_id, idle_count(1))
    kinds = [i["kind"] for i in items]
    assert kinds[:2] == ["files", "user"]
    user = items[1]
    assert user["files"] == ["landscape.mp4", "portrait.mp4"]
    activity = [i["text"] for i in items if i["kind"] == "activity"]
    assert "Analysing your footage" in activity and "Director: add clip" in activity
    assert any(i["kind"] == "assistant" and "first cut" in i["text"] for i in items)

    # The choice arrives as an A2UI v1.0 surface with a button per title.
    a2ui = [i["message"] for i in items if i["kind"] == "a2ui"]
    created = [m["createSurface"] for m in a2ui if "createSurface" in m]
    assert created and created[0]["catalogId"] == a2ui_messages.CATALOG_ID
    buttons = [
        c for m in a2ui if "updateComponents" in m for c in m["updateComponents"]["components"]
        if c["component"] == "Button"
    ]  # fmt: skip
    assert [b["action"]["event"]["context"]["option"] for b in buttons] == scenario.TITLES

    preview = [i for i in items if i["kind"] == "preview"][-1]
    assert preview["name"] == "Hana Don" and len(preview["clips"]) == 2
    assert preview["clips"][0]["caption"] == "Best don in Soho"
    video = httpx.get(server + preview["url"])
    assert video.status_code == 200 and video.headers["content-type"] == "video/mp4"

    # Clicking a title is an A2UI action; it becomes the next message.
    surface_id = created[0]["surfaceId"]
    action = {"name": "choose", "surfaceId": surface_id, "context": {"option": scenario.TITLES[1]}}
    assert httpx.post(f"{server}/api/sessions/{session_id}/actions", json=action).status_code == 200
    items = read_until(server, session_id, idle_count(2))
    assert {"kind": "a2ui", "message": a2ui_messages.delete(surface_id)} in items
    assert {"kind": "user", "text": scenario.TITLES[1], "files": []} in items
    assert [i for i in items if i["kind"] == "preview"][-1]["overlays"] == [scenario.TITLES[1]]

    # A free-form request the editor handles itself.
    httpx.post(
        f"{server}/api/sessions/{session_id}/messages", json={"text": "Slow the second clip down."}
    )
    items = read_until(server, session_id, idle_count(3))
    last_preview = [i for i in items if i["kind"] == "preview"][-1]
    assert last_preview["clips"][1]["duration_s"] == 3.0  # 1.5 s at half speed.
    assert last_preview["url"] != preview["url"]  # Re-rendered after the edit.
    assert not [i for i in items if i["kind"] == "error"]


def test_errors(server: str) -> None:
    session_id = httpx.post(f"{server}/api/sessions", json={}).json()["session_id"]
    bad = [("files", ("notes.exe", b"x", "application/octet-stream"))]
    assert httpx.post(f"{server}/api/sessions/{session_id}/files", files=bad).status_code == 400
    assert httpx.get(f"{server}/api/sessions/chat_nope").status_code == 404
    assert httpx.get(f"{server}/api/sessions/{session_id}/preview.mp4").status_code == 404
    unknown = {"name": "launch", "surfaceId": "x", "context": {}}
    assert (
        httpx.post(f"{server}/api/sessions/{session_id}/actions", json=unknown).status_code == 400
    )
    update = {"skill": "Always open with the dish.", "name": "X"}
    assert httpx.put(f"{server}/api/sessions/{session_id}/settings", json=update).status_code == 200


def test_real_engine_needs_a_key(settings: Settings) -> None:
    from fastapi.testclient import TestClient

    with TestClient(create_app(settings)) as client:  # The real Gemini engine, no key.
        session_id = client.post("/api/sessions", json={}).json()["session_id"]
        response = client.post(f"/api/sessions/{session_id}/messages", json={"text": "hi"})
    assert response.status_code == 400 and "LSA_GEMINI_API_KEY" in response.text

"""The web backend end to end over HTTP, with the fake runner instead of agents."""

import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from lasagnastack_agent.common.settings import Settings
from lasagnastack_agent.web import ui
from lasagnastack_agent.web.app import create_app
from tests.web.fake_runner import calls, fake_run_reel


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@pytest.fixture
def server(settings: Settings) -> Any:
    port = free_port()
    config = uvicorn.Config(
        create_app(settings, runner=fake_run_reel), host="127.0.0.1", port=port, log_level="error"
    )
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    for _ in range(100):
        if instance.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    instance.should_exit = True
    thread.join(timeout=5)


def _start(base: str, landscape: Path, portrait: Path, **form: str) -> str:
    files = [("files", (p.name, p.read_bytes(), "video/mp4")) for p in (landscape, portrait)]
    response = httpx.post(
        f"{base}/api/runs", files=files, data={"brief": "Hana Don, Soho", **form}, timeout=30
    )
    response.raise_for_status()
    run_id: str = response.json()["run_id"]
    return run_id


def _events(base: str, run_id: str, until: Any) -> list[dict[str, Any]]:
    """Reads the SSE stream until `until(items)` is true (or the stream ends)."""
    items: list[dict[str, Any]] = []
    with httpx.stream("GET", f"{base}/api/runs/{run_id}/events", timeout=60) as response:
        for line in response.iter_lines():
            if line.startswith("data: "):
                items.append(json.loads(line[6:]))
                if until(items):
                    break
    return items


def _surfaces(items: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    return [i["message"][key] for i in items if i["kind"] == "a2ui" and key in i["message"]]


def test_run_with_revise_then_approve(
    server: str, settings: Settings, landscape: Path, portrait: Path
) -> None:
    run_id = _start(server, landscape, portrait, name="Hana Don", skill="Be bold.")
    waiting = lambda items: any(i.get("status") == "waiting" for i in items)  # noqa: E731

    items = _events(server, run_id, waiting)
    assert {s["surfaceId"] for s in _surfaces(items, "createSurface")} == {
        ui.PROGRESS,
        ui.REVIEW,
    }
    assert all(
        m.get("version") == "1.0" for m in (i["message"] for i in items if i["kind"] == "a2ui")
    )
    review_data = [d for d in _surfaces(items, "updateDataModel") if d["surfaceId"] == ui.REVIEW][
        -1
    ]
    preview = httpx.get(server + review_data["value"]["previewUrl"])
    assert preview.status_code == 200 and preview.headers["content-type"] == "video/mp4"
    assert calls[-1]["brief"] == "Hana Don, Soho"
    assert calls[-1]["skill"] is not None

    # Revising needs notes.
    empty = {"name": ui.REVISE_ACTION, "surfaceId": ui.REVIEW, "context": {"feedback": " "}}
    assert httpx.post(f"{server}/api/runs/{run_id}/actions", json=empty).status_code == 409
    revise = {**empty, "context": {"feedback": "Swap the order."}}
    assert httpx.post(f"{server}/api/runs/{run_id}/actions", json=revise).status_code == 200

    # A second review card follows; approve it.
    items = _events(
        server, run_id, lambda items: sum(i.get("status") == "waiting" for i in items) == 2
    )
    approve = {"name": ui.APPROVE_ACTION, "surfaceId": ui.REVIEW, "context": {}}
    assert httpx.post(f"{server}/api/runs/{run_id}/actions", json=approve).status_code == 200

    items = _events(server, run_id, lambda items: False)  # Replays everything, then ends.
    assert items[-1]["kind"] == "a2ui"
    statuses = [i["status"] for i in items if i["kind"] == "status"]
    assert statuses == ["waiting", "running", "waiting", "running", "done"]
    result_components = [
        c
        for u in _surfaces(items, "updateComponents")
        if u["surfaceId"] == ui.RESULT
        for c in u["components"]
    ]
    texts = " ".join(str(c.get("text", "")) for c in result_components)
    assert "Saved to CapCut" in texts and "Swap the order." in texts
    video = next(c for c in result_components if c["component"] == "Video")
    assert httpx.get(server + video["url"]).status_code == 200
    assert any(settings.capcut_drafts_dir.iterdir())
    assert httpx.post(f"{server}/api/runs/{run_id}/actions", json=approve).status_code == 409


def test_rejects_unsupported_uploads(server: str) -> None:
    response = httpx.post(
        f"{server}/api/runs",
        files=[("files", ("notes.exe", b"x", "application/octet-stream"))],
        data={"brief": "x"},
    )
    assert response.status_code == 400
    assert httpx.get(f"{server}/api/runs/run_nope/events").status_code == 404


def test_real_runner_needs_a_key(settings: Settings, landscape: Path) -> None:
    from fastapi.testclient import TestClient

    client = TestClient(create_app(settings))  # The real run_reel, and no key set.
    response = client.post(
        "/api/runs",
        files=[("files", (landscape.name, landscape.read_bytes(), "video/mp4"))],
        data={"brief": "x"},
    )
    assert response.status_code == 400 and "LSA_GEMINI_API_KEY" in response.text

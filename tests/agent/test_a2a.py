"""The contract over a real A2A hop: the critic runs behind an A2A server (uvicorn, a
thread here, another process in real life), the editor reaches it by URL, and the
conversation comes out the same. Nothing is mocked between the two: HTTP, the agent card,
A2A messages, ADK's executor and RemoteA2aAgent are all real."""

import asyncio
import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from google.adk.a2a.utils.agent_to_a2a import to_a2a

from lasagnastack_agent.agent import contracts, delegation, specialists
from lasagnastack_agent.agent.chat import ChatEngine
from lasagnastack_agent.common.settings import Settings
from tests.agent.fakes import FakeVideoModel, ScriptedLlm
from tests.agent.test_agents import MARKERS, _say, _scripts


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def serving(app: object, port: int) -> Iterator[None]:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))  # type: ignore[arg-type]
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "A2A server didn't start"
        time.sleep(0.05)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_critic_over_a2a(settings: Settings, shoot: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ids: list[str] = []
    scripts = _scripts(shoot, ids)
    llm = ScriptedLlm(
        model="fake-model", scripts=scripts, markers=MARKERS, position={}, requests=[]
    )
    video = FakeVideoModel()

    original_apply = contracts.apply_result

    def spy(editor_state: object, result: object) -> None:
        original_apply(editor_state, result)  # type: ignore[arg-type]
        if not ids and isinstance(result, contracts.EditResult) and result.draft:
            ids.append(result.draft.draft_id)

    monkeypatch.setattr(contracts, "apply_result", spy)

    wire: list[tuple[str, str, str]] = []
    original_call = delegation.AdkTransport.call

    async def record(
        self: delegation.AdkTransport, name: str, request: str, tool_context: object
    ) -> str:
        reply = await original_call(self, name, request, tool_context)  # type: ignore[arg-type]
        wire.append((name, request, reply))
        return reply

    monkeypatch.setattr(delegation.AdkTransport, "call", record)

    port = free_port()
    critic = specialists.build_specialist("critic", settings, llm, video)
    remote_settings = settings.model_copy(
        update={"remote_specialists": f"critic=http://127.0.0.1:{port}"}
    )

    async def conversation() -> tuple[ChatEngine, str]:
        engine = ChatEngine(remote_settings, video_model=video, model=llm)
        try:
            session_id = await engine.new_session(uploads_dir=shoot, skill="Always say 'don'.")
            turn = await _say(engine, session_id, "Make me a reel, cosy and upbeat.")
            assert not [i for i in turn if i.kind == "error"], turn
            activity = [i.text for i in turn if i.kind == "activity"]
            assert "Critic is reviewing the cut" in activity
            # The critic's own tool calls happened in the server, out of this turn's sight.
            assert "Critic: update clip" not in activity
            assert "Director: add clip" in activity  # The director is still in-process.
            return engine, session_id
        finally:
            await engine.close()

    with serving(to_a2a(critic, host="127.0.0.1", port=port), port):
        engine, session_id = asyncio.run(conversation())

    # The critic ran in another process, yet its work is in the cost report: it came back in
    # the result (5 scripted model calls at 1000/100/10 tokens, 4 tool calls).
    critic_usage = engine.reports[session_id].agents["critic"]
    assert (critic_usage.model_calls, critic_usage.tool_calls) == (5, 4)
    assert (critic_usage.input_tokens, critic_usage.output_tokens) == (5000, 500)
    assert engine.reports[session_id].agents["director"].tool_calls == 6  # In-process: plugin.

    # The critic's request and result crossed the wire as contract messages...
    critic_wire = [(req, reply) for name, req, reply in wire if name == "critic"]
    assert len(critic_wire) == 1
    request = contracts.decode_request("critic", critic_wire[0][0])
    assert isinstance(request, contracts.CriticRequest)
    assert request.context.skill == "Always say 'don'." and request.context.draft_id == ids[0]
    result = contracts.decode_result("critic", critic_wire[0][1])
    assert isinstance(result, contracts.EditResult)
    assert result.summary == "Sped up clip 2."
    assert result.draft and result.draft.draft_id == ids[0]

    # ...the server-side critic worked from the request alone (its prompt has the skill)...
    critic_prompts = [i for i in llm.instructions if MARKERS["critic"] in i]
    assert critic_prompts and all("Always say 'don'." in p for p in critic_prompts)

    # ...and its edit landed in the shared draft.
    spec = json.loads((settings.data_root_dir / "drafts" / ids[0] / "draft.json").read_text())
    assert spec["clips"][1]["speed"] == 1.5


def test_unknown_remote_specialist_is_refused(settings: Settings) -> None:
    bad = settings.model_copy(update={"remote_specialists": "painter=http://127.0.0.1:1"})
    with pytest.raises(ValueError, match="painter"):
        delegation.build_transport(bad, "fake-model", FakeVideoModel())


def test_remote_specialists_setting_parses(settings: Settings) -> None:
    s = settings.model_copy(
        update={"remote_specialists": "critic=http://a:1/, stylist = http://b:2"}
    )
    assert s.remote_specialist_urls == {"critic": "http://a:1", "stylist": "http://b:2"}
    assert settings.model_copy(update={"remote_specialists": ""}).remote_specialist_urls == {}


def test_serve_specialist_publishes_its_agent_card(settings: Settings) -> None:
    from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
    from starlette.testclient import TestClient

    from lasagnastack_agent.agent import a2a_server

    keyed = settings.model_copy(update={"gemini_api_key": "test-key"})
    app = a2a_server.create_app("critic", keyed, "127.0.0.1", 8302)
    with TestClient(app) as client:  # type: ignore[arg-type]  # Runs the lifespan: routes mount there.
        response = client.get(AGENT_CARD_WELL_KNOWN_PATH)
    assert response.status_code == 200
    card = response.json()
    assert card["name"] == "critic"
    assert "Reviews the current draft" in card["description"]
    with pytest.raises(ValueError, match="unknown specialist"):
        a2a_server.create_app("painter", keyed, "127.0.0.1", 1)

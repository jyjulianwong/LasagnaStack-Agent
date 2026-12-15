"""Model providers: parsing, building, keys, pricing; and the editor running on an
OpenRouter model through ADK's LiteLlm, offline (a fake LiteLLM client)."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from google.adk.models.lite_llm import LiteLlm, LiteLLMClient
from litellm import ChatCompletionMessageToolCall, Choices, Message, ModelResponse
from litellm.types.utils import Function, Usage

from lasagnastack_agent.agent import providers, toolkit
from lasagnastack_agent.agent.chat import ChatEngine
from lasagnastack_agent.common.settings import Settings
from tests.agent.fakes import FakeVideoModel

OPENROUTER_MODEL = "openrouter/anthropic/claude-sonnet-4.5"


def test_parse() -> None:
    assert providers.parse("gemini-2.5-flash").full_name == "gemini/gemini-2.5-flash"
    assert providers.parse("gemini/gemini-2.5-pro").model_id == "gemini-2.5-pro"
    ref = providers.parse(OPENROUTER_MODEL)
    assert (ref.provider.name, ref.model_id) == ("openrouter", "anthropic/claude-sonnet-4.5")
    with pytest.raises(ValueError, match="unknown model provider"):
        providers.parse("anthropic/claude-sonnet-4.5")


def test_build(settings: Settings) -> None:
    keyed = settings.model_copy(update={"openrouter_api_key": "sk-or-test"})
    assert providers.build("gemini/gemini-2.5-flash", keyed) == "gemini-2.5-flash"
    model = providers.build(OPENROUTER_MODEL, keyed)
    assert isinstance(model, LiteLlm)
    assert model.model == OPENROUTER_MODEL


def test_missing_keys_and_video_model(settings: Settings) -> None:
    assert providers.missing_keys(settings) == ["LSA_GEMINI_API_KEY"]
    mixed = settings.model_copy(update={"agent_model": OPENROUTER_MODEL})
    assert providers.missing_keys(mixed) == ["LSA_GEMINI_API_KEY", "LSA_OPENROUTER_API_KEY"]
    keyed = mixed.model_copy(update={"gemini_api_key": "g", "openrouter_api_key": "o"})
    assert providers.missing_keys(keyed) == []
    providers.check_video_model(keyed)
    with pytest.raises(ValueError, match="can't watch video"):
        providers.check_video_model(keyed.model_copy(update={"video_model": OPENROUTER_MODEL}))


def test_cost() -> None:
    assert providers.cost("gemini/gemini-2.5-flash", 1_000_000, 0, 0) == pytest.approx(0.30)
    assert providers.cost("gemini-2.5-flash", 0, 1_000_000, 0) == pytest.approx(2.50)
    # Priced from LiteLLM's table via the underlying model's name.
    assert providers.cost("openrouter/openai/gpt-4o-mini", 1_000_000, 0, 0) > 0
    assert providers.cost(OPENROUTER_MODEL, 1_000_000, 0, 0) > 0
    assert providers.cost("openrouter/nobody/unknown-model", 1000, 1000, 0) == 0.0
    assert providers.cost("fake-model", 1000, 1000, 0) == 0.0


class FakeLiteLLMClient(LiteLLMClient):
    """Answers like an OpenAI-compatible API: one tool call, then a reply."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def acompletion(self, model: str, messages: Any, tools: Any, **kwargs: Any) -> Any:
        self.calls.append({"model": model, "messages": messages, "tools": tools, **kwargs})
        usage = Usage(prompt_tokens=2000, completion_tokens=50, total_tokens=2050)
        if len(self.calls) == 1:
            call = ChatCompletionMessageToolCall(
                id="call_1", type="function", function=Function(name="list_catalog", arguments="{}")
            )
            message = Message(role="assistant", content=None, tool_calls=[call])
            return ModelResponse(
                choices=[Choices(message=message, finish_reason="tool_calls")], usage=usage
            )
        message = Message(role="assistant", content="There are 12 fonts to choose from.")
        return ModelResponse(choices=[Choices(message=message, finish_reason="stop")], usage=usage)


def test_editor_on_openrouter_through_litellm(settings: Settings, tmp_path: Path) -> None:
    keyed = settings.model_copy(
        update={"agent_model": OPENROUTER_MODEL, "openrouter_api_key": "sk-or-test"}
    )
    model = providers.build(keyed.agent_model, keyed)
    assert isinstance(model, LiteLlm)
    client = FakeLiteLLMClient()
    model.llm_client = client

    async def conversation() -> tuple[list[Any], ChatEngine, str]:
        engine = ChatEngine(keyed, video_model=FakeVideoModel(), model=model, streaming=False)
        try:
            session_id = await engine.new_session(uploads_dir=tmp_path)
            items = [i async for i in engine.send(session_id, "What fonts can you use?")]
            return items, engine, session_id
        finally:
            await engine.close()

    items, engine, session_id = asyncio.run(conversation())

    assert [i.text for i in items if i.kind == "message"] == ["There are 12 fonts to choose from."]
    assert not [i for i in items if i.kind == "error"]
    first, second = client.calls
    assert first["model"] == OPENROUTER_MODEL and first["api_key"] == "sk-or-test"

    # Every editor tool reached the provider as an OpenAI-style function, schema intact.
    tools = {t["function"]["name"]: t["function"] for t in first["tools"]}
    expected = {
        *toolkit.EDITOR_TOOLS, "set_brief", "list_uploads", "analyse_footage", "watch_video",
        "offer_choices", "director", "critic", "stylist", "captioner",
    }  # fmt: skip
    assert set(tools) == expected
    caption = tools["set_caption"]["parameters"]
    assert caption["type"] == "object" and "font" in caption["properties"]
    assert set(caption["required"]) >= {"draft_id", "clip_id", "text"}

    # The MCP tool ran, and its result went back to the model.
    tool_results = [m for m in second["messages"] if m.get("role") == "tool"]
    assert tool_results and "bebas_neue" in json.dumps(tool_results[0]["content"])

    report = engine.reports[session_id]
    assert report.agent_model == OPENROUTER_MODEL
    assert report.agents["editor"].input_tokens == 4000
    assert report.agents["editor"].cost_usd > 0  # Priced via LiteLLM's table.


class FakeStreamingClient(LiteLLMClient):
    """The same exchange, streamed as OpenAI-style chunks (how the web app runs)."""

    def __init__(self) -> None:
        self.calls = 0

    async def acompletion(self, model: str, messages: Any, tools: Any, **kwargs: Any) -> Any:
        from litellm.types.utils import (
            ChatCompletionDeltaToolCall,
            Delta,
            ModelResponseStream,
            StreamingChoices,
        )

        assert kwargs.get("stream") is True
        self.calls += 1
        if self.calls == 1:
            call = ChatCompletionDeltaToolCall(
                id="call_1",
                type="function",
                index=0,
                function=Function(name="list_catalog", arguments="{}"),
            )
            chunks = [
                ModelResponseStream(choices=[StreamingChoices(delta=Delta(tool_calls=[call]))]),
                ModelResponseStream(
                    choices=[StreamingChoices(delta=Delta(), finish_reason="tool_calls")]
                ),
            ]
        else:
            chunks = [
                ModelResponseStream(choices=[StreamingChoices(delta=Delta(content=piece))])
                for piece in ("There are ", "12 fonts.")
            ] + [
                ModelResponseStream(choices=[StreamingChoices(delta=Delta(), finish_reason="stop")])
            ]

        async def stream() -> Any:
            for chunk in chunks:
                yield chunk

        return stream()


def test_editor_on_openrouter_streaming(settings: Settings, tmp_path: Path) -> None:
    keyed = settings.model_copy(
        update={"agent_model": OPENROUTER_MODEL, "openrouter_api_key": "sk-or-test"}
    )
    model = providers.build(keyed.agent_model, keyed)
    assert isinstance(model, LiteLlm)
    client = FakeStreamingClient()
    model.llm_client = client

    async def conversation() -> list[Any]:
        engine = ChatEngine(keyed, video_model=FakeVideoModel(), model=model)  # Streaming.
        try:
            session_id = await engine.new_session(uploads_dir=tmp_path)
            return [i async for i in engine.send(session_id, "What fonts can you use?")]
        finally:
            await engine.close()

    items = asyncio.run(conversation())
    assert not [i for i in items if i.kind == "error"], items
    assert [i.text for i in items if i.kind == "activity"] == ["Editing: list catalog"]
    assert "".join(i.text for i in items if i.kind == "delta") == "There are 12 fonts."
    assert [i.text for i in items if i.kind == "message"] == ["There are 12 fonts."]

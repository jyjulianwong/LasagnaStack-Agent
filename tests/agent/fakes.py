"""Offline stand-ins for Gemini: a scripted LLM for the agents, and a canned video model."""

import json
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import BaseModel

from lasagnastack_agent.agent.models import (
    ClipAnalysis,
    OverallAssessment,
    PreviewReview,
    Segment,
)

# A step is either text, or (tool name, args built from the latest tool result).
Step = str | tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]


class ScriptedLlm(BaseLlm):
    """Plays each agent's script in order. Which agent is asking comes from the system
    instruction's opening words, since an LlmRequest doesn't carry the agent name."""

    scripts: dict[str, list[Step]]
    markers: dict[str, str]
    position: dict[str, int] = {}
    requests: list[str] = []
    instructions: list[str] = []
    first_messages: dict[str, list[str]] = {}  # Per agent: the user message at each call.

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        instruction = str(llm_request.config.system_instruction or "")
        agent = next(name for name, marker in self.markers.items() if marker in instruction)
        self.requests.append(agent)
        self.instructions.append(instruction)
        first_user = next((c for c in llm_request.contents if c.role == "user"), None)
        self.first_messages.setdefault(agent, []).append(
            "".join(p.text or "" for p in (first_user.parts or [])) if first_user else ""
        )
        index = self.position.get(agent, 0)
        self.position[agent] = index + 1
        step = self.scripts[agent][index]
        usage = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=1000, candidates_token_count=100, thoughts_token_count=10
        )
        if isinstance(step, str):
            part = types.Part(text=step)
        else:
            name, make_args = step
            part = types.Part(
                function_call=types.FunctionCall(name=name, args=make_args(_latest(llm_request)))
            )
        yield LlmResponse(content=types.Content(role="model", parts=[part]), usage_metadata=usage)


def _latest(llm_request: LlmRequest) -> dict[str, Any]:
    """The most recent tool result's JSON (MCP results unwrapped), or {}."""
    for content in reversed(llm_request.contents):
        for part in reversed(content.parts or []):
            response = part.function_response
            if response is None or response.response is None:
                continue
            payload = response.response
            structured = payload.get("structuredContent") or payload.get("structured_content")
            if isinstance(structured, dict):
                return dict(structured.get("result", structured))
            for block in payload.get("content") or []:
                try:
                    return dict(json.loads(block["text"]))
                except (KeyError, TypeError, ValueError):
                    continue
            return dict(payload)
    return {}


class FakeVideoModel:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def generate[T: BaseModel](self, video: Path, prompt: str, schema: type[T]) -> T:
        self.calls.append(schema.__name__)
        if schema is ClipAnalysis:
            return schema.model_validate(
                ClipAnalysis(
                    overall_assessment=OverallAssessment(
                        usability="high", primary_subject="test card", lighting="even", issues=[]
                    ),
                    segments=[
                        Segment(
                            id="seg_1",
                            start_s=0.0,
                            end_s=99.0,  # Past the clip's end: analyse() must clamp it.
                            shot_type="detail_closeup",
                            description="A colourful test pattern.",
                            subject_position="center",
                            vertical_crop_safe=True,
                            audio="silence",
                            aesthetic_score=7,
                            hook_potential=8,
                            best_use="hook",
                        )
                    ],
                ).model_dump()
            )
        if schema is PreviewReview:
            return schema.model_validate(
                PreviewReview(
                    summary="Plays fine.", strengths=["hook"], problems=["1.0s: slow"]
                ).model_dump()
            )
        raise AssertionError(f"unexpected schema {schema}")

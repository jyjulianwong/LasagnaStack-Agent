"""The specialists: director, critic, stylist, captioner. The receiving side of the contract.

    request in      the first message is a `contracts` request, as one JSON document
    ──────────      (everything below is built from it; nothing is read from session state)
    prompt          the system instruction is rendered from the request (`*_tokens`)
    task            the model's user message is just the request's `task` (`show_task_only`),
                    so the context isn't sent twice
    work            the model loops over its own tools (a filtered CapCut MCP connection)
    ──────────
    result out      the final message is a `contracts` result, as one JSON document:
                    for the three that edit, assembled from their own tool results
                    (`report_edit`); for the captioner, its structured model output

So a specialist behaves the same wherever it runs: inside the editor's process (wrapped
in ADK's AgentTool), or behind an A2A server (`lasagnastack-agent serve-specialist`).
What tools each may call and what each is told live here and in `toolkit.py`; what
crosses the line lives only in `contracts.py`.
"""

import json
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from lasagnastack_agent.agent import contracts, toolkit
from lasagnastack_agent.agent.contracts import (
    CaptionerRequest,
    CaptionerResult,
    CriticRequest,
    DirectorRequest,
    DraftSnapshot,
    EditResult,
    SpecialistRequest,
    StylistRequest,
    Usage,
)
from lasagnastack_agent.agent.video_model import VideoModel
from lasagnastack_agent.common.settings import Settings

# --- Reading the request ---


def message_text(ctx: ReadonlyContext) -> str:
    content = ctx.user_content
    return "".join(p.text or "" for p in (content.parts or [])) if content else ""


def request_of[R: SpecialistRequest](ctx: ReadonlyContext, name: str, kind: type[R]) -> R:
    request = contracts.decode_request(name, message_text(ctx))
    if not isinstance(request, kind):
        raise contracts.ContractError(f"{name} was sent a {type(request).__name__}")
    return request


def common_tokens(request: SpecialistRequest) -> dict[str, str]:
    context = request.context
    return {
        "SKILL": context.skill or "(none)",
        "BRIEF": context.brief or "(not given yet)",
        "DRAFT_ID": context.draft_id or "(no draft yet)",
        "DRAFT_NAME": context.project_name,
    }


def director_tokens(request: DirectorRequest) -> dict[str, str]:
    return {**common_tokens(request), "FOOTAGE": toolkit.footage_json(request.footage)}


def critic_tokens(request: CriticRequest) -> dict[str, str]:
    return {
        **common_tokens(request),
        "FOOTAGE": toolkit.footage_json(request.footage),
        "MAX_ROUNDS": str(request.max_rounds),
    }


def stylist_tokens(request: StylistRequest) -> dict[str, str]:
    music = "\n".join(f"- {path}" for path in request.music)
    return {**common_tokens(request), "MUSIC": music or "None uploaded: don't add any audio."}


def captioner_tokens(request: CaptionerRequest) -> dict[str, str]:
    edit = {
        "timeline": request.timeline,
        "footage": json.loads(toolkit.footage_json(request.footage)),
    }
    return {**common_tokens(request), "EDIT": json.dumps(edit, separators=(",", ":"))}


# --- Model-call hooks ---


def show_task_only(name: str) -> Any:
    """`before_model_callback`: the model's user message becomes the request's `task`.
    The rest of the request is already in its system instruction."""

    def before_model(
        callback_context: CallbackContext, llm_request: LlmRequest
    ) -> LlmResponse | None:
        original = message_text(callback_context)
        task = contracts.decode_request(name, original).task or "Go ahead."
        for index, content in enumerate(llm_request.contents):
            if (
                content.role == "user"
                and "".join(p.text or "" for p in content.parts or []) == original
            ):
                llm_request.contents[index] = types.Content(
                    role="user", parts=[types.Part(text=task)]
                )
                break
        return None

    return before_model


def report_edit(callback_context: CallbackContext) -> types.Content:
    """`after_agent_callback` of the editing specialists: the result message.

    The draft is read off this specialist's own MCP tool results, never off shared state:
    the latest timeline any CapCut tool returned, and where `save_draft` put it. The
    summary is the model's last reply.
    """
    draft_id: str | None = None
    timeline: dict[str, Any] | None = None
    saved_path: str | None = None
    summary = ""
    usage = Usage()
    for event in callback_context.session.events:
        if meta := (None if event.partial else event.usage_metadata):
            usage.model_calls += 1
            usage.input_tokens += meta.prompt_token_count or 0
            usage.output_tokens += meta.candidates_token_count or 0
            usage.thinking_tokens += meta.thoughts_token_count or 0
        usage.tool_calls += len(event.get_function_calls())
        for response in event.get_function_responses():
            payload = toolkit.tool_payload(response.response)
            if not payload:
                continue
            if isinstance(payload.get("draft_id"), str) and "clips" in payload:
                draft_id, timeline = payload["draft_id"], payload
            if response.name == "save_draft":
                saved_path = payload.get("capcut_path") or payload.get("local_path")
        if event.author == callback_context.agent_name and not event.partial and event.content:
            parts = event.content.parts or []
            text = "".join(p.text or "" for p in parts if not p.thought)
            if text and not event.get_function_calls():
                summary = text
    snapshot = (
        DraftSnapshot(draft_id=draft_id, timeline=timeline, saved_path=saved_path)
        if draft_id and timeline is not None
        else None
    )
    result = EditResult(summary=summary or "(no summary given)", draft=snapshot, usage=usage)
    return types.Content(role="model", parts=[types.Part(text=contracts.encode(result))])


# --- The four specialists ---


def build_specialist(
    name: str, settings: Settings, llm: BaseLlm | str, video_model: VideoModel
) -> LlmAgent:
    contract = contracts.CONTRACTS[name]
    common: dict[str, Any] = {
        "name": name,
        "model": llm,
        "description": contract.description,
        "before_model_callback": show_task_only(name),
    }
    match name:
        case "director":
            return LlmAgent(
                **common,
                instruction=lambda ctx: toolkit.prompt(
                    "director", **director_tokens(request_of(ctx, name, DirectorRequest))
                ),
                tools=[toolkit.capcut_toolset(settings, toolkit.DIRECTOR_TOOLS)],
                after_agent_callback=report_edit,
            )
        case "critic":
            watch_video = toolkit.make_watch_video(
                settings,
                video_model,
                allowed_dirs=lambda tool_context: [],  # Previews only, from render_preview.
                brief=lambda tool_context: request_of(
                    tool_context, name, CriticRequest
                ).context.brief,
            )
            return LlmAgent(
                **common,
                instruction=lambda ctx: toolkit.prompt(
                    "critic", **critic_tokens(request_of(ctx, name, CriticRequest))
                ),
                tools=[toolkit.capcut_toolset(settings, toolkit.CRITIC_TOOLS), watch_video],
                after_agent_callback=report_edit,
            )
        case "stylist":
            return LlmAgent(
                **common,
                instruction=lambda ctx: toolkit.prompt(
                    "stylist", **stylist_tokens(request_of(ctx, name, StylistRequest))
                ),
                tools=[toolkit.capcut_toolset(settings, toolkit.STYLIST_TOOLS)],
                after_agent_callback=report_edit,
            )
        case "captioner":
            return LlmAgent(
                **common,
                instruction=lambda ctx: toolkit.prompt(
                    "captioner", **captioner_tokens(request_of(ctx, name, CaptionerRequest))
                ),
                output_schema=CaptionerResult,
            )
    raise contracts.ContractError(f"unknown specialist {name!r}")


def build_specialists(
    settings: Settings, llm: BaseLlm | str, video_model: VideoModel
) -> dict[str, LlmAgent]:
    return {
        name: build_specialist(name, settings, llm, video_model) for name in contracts.CONTRACTS
    }

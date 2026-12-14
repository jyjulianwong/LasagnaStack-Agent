"""Runs the agent graph on a folder of clips and reports what it cost.

Every run gets a workspace, `<data_root>/runs/<run_id>/`, holding normalised clips,
the analysis cache, `inventories.json`, `events.jsonl` (every ADK event, for
debugging), `post_caption.txt` and `report.json` (duration, tokens and estimated
cost per agent, the v1-comparable numbers).
"""

import json
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from google.adk.events import Event
from google.adk.models import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, Field

from lasagnastack_agent.agent import agents, footage
from lasagnastack_agent.agent.approval import ApprovalHook
from lasagnastack_agent.agent.video_model import GeminiVideoModel, VideoModel
from lasagnastack_agent.common.settings import Settings

logger = logging.getLogger(__name__)

APP_NAME = "lasagnastack_agent"

# USD per million tokens: (input, output, thinking). Unknown models report 0.
PRICING: dict[str, tuple[float, float, float]] = {
    "gemini-2.5-pro": (1.25, 10.00, 10.00),
    "gemini-2.5-flash-lite": (0.10, 0.40, 0.40),
    "gemini-2.5-flash": (0.30, 2.50, 2.50),
}


class AgentUsage(BaseModel):
    seconds: float = 0.0
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    tool_calls: int = 0
    cost_usd: float = 0.0


class RunReport(BaseModel):
    run_id: str
    started_at: datetime
    seconds: float
    agent_model: str
    video_model: str
    draft_id: str | None
    saved_path: str | None
    review_rounds: int
    agents: dict[str, AgentUsage] = Field(default_factory=dict)
    video_calls: AgentUsage = Field(default_factory=AgentUsage)
    total_cost_usd: float = 0.0


class RunResult(BaseModel):
    workspace: str
    draft_id: str | None
    saved_path: str | None
    post_caption: str | None
    report: RunReport


def cost(model: str, input_tokens: int, output_tokens: int, thinking_tokens: int) -> float:
    price = next((p for name, p in PRICING.items() if model.endswith(name)), (0.0, 0.0, 0.0))
    return (
        input_tokens * price[0] + output_tokens * price[1] + thinking_tokens * price[2]
    ) / 1_000_000


async def run_reel(
    settings: Settings,
    clips_dir: Path,
    *,
    skill_path: Path | None = None,
    name: str | None = None,
    video_model: VideoModel | None = None,
    model: str | BaseLlm | None = None,
    on_event: Callable[[Event], None] | None = None,
    approve: ApprovalHook | None = None,
    run_id: str | None = None,
) -> RunResult:
    clips_dir = clips_dir.expanduser().resolve()
    brief = footage.find_brief(clips_dir)
    skill = skill_path.read_text(encoding="utf-8") if skill_path else ""
    if settings.gemini_api_key and not os.environ.get("GOOGLE_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = settings.gemini_api_key

    started = datetime.now(UTC)
    run_id = run_id or f"{started:%Y%m%d_%H%M%S}_{uuid4().hex[:4]}"
    workspace = settings.data_root_dir / "runs" / run_id
    workspace.mkdir(parents=True)
    vm = video_model or GeminiVideoModel(settings.video_model, settings.gemini_api_key)

    workflow = agents.build_workflow(settings, vm, model, approve)
    sessions = InMemorySessionService()
    runner = Runner(app_name=APP_NAME, node=workflow, session_service=sessions)
    session = await sessions.create_session(
        app_name=APP_NAME,
        user_id="local",
        state={
            agents.CLIPS_DIR: str(clips_dir),
            agents.WORKSPACE: str(workspace),
            agents.BRIEF: brief,
            agents.SKILL: skill,
            agents.DRAFT_NAME: name or clips_dir.name,
            agents.PREVIOUS_ISSUES: [],
        },
    )

    model_name = settings.agent_model if model is None or isinstance(model, str) else model.model
    usage: dict[str, AgentUsage] = {}
    first_seen: dict[str, float] = {}
    t0 = time.monotonic()
    with (workspace / "events.jsonl").open("w", encoding="utf-8") as log:
        try:
            async for event in runner.run_async(
                user_id="local",
                session_id=session.id,
                new_message=types.Content(role="user", parts=[types.Part(text="Edit the reel.")]),
            ):
                log.write(event.model_dump_json(exclude_none=True) + "\n")
                _account(event, usage, first_seen, model_name)
                if on_event:
                    on_event(event)
        finally:
            await runner.close()

    final = await sessions.get_session(app_name=APP_NAME, user_id="local", session_id=session.id)
    state: dict[str, Any] = dict(final.state) if final else {}
    draft_id = state.get(agents.DRAFT_ID)
    summary = json.loads(state.get(agents.DRAFT_SUMMARY) or "{}")
    caption = state.get(agents.POST_CAPTION)
    caption_text = caption.get("caption") if isinstance(caption, dict) else None
    if caption_text:
        (workspace / "post_caption.txt").write_text(caption_text, encoding="utf-8")

    video_usage = getattr(vm, "usage", None)
    video = AgentUsage()
    if video_usage is not None:
        video = AgentUsage(
            model_calls=video_usage.calls,
            input_tokens=video_usage.input_tokens,
            output_tokens=video_usage.output_tokens,
            thinking_tokens=video_usage.thinking_tokens,
            cost_usd=cost(
                settings.video_model,
                video_usage.input_tokens,
                video_usage.output_tokens,
                video_usage.thinking_tokens,
            ),
        )
    report = RunReport(
        run_id=run_id,
        started_at=started,
        seconds=round(time.monotonic() - t0, 1),
        agent_model=model_name,
        video_model=settings.video_model,
        draft_id=draft_id,
        saved_path=state.get(agents.SAVED_PATH) or summary.get("last_saved_path"),
        review_rounds=int(state.get(agents.REVIEW_ROUND, 0)),
        agents=usage,
        video_calls=video,
        total_cost_usd=round(sum(u.cost_usd for u in usage.values()) + video.cost_usd, 4),
    )
    (workspace / "report.json").write_text(report.model_dump_json(indent=2))
    return RunResult(
        workspace=str(workspace),
        draft_id=draft_id,
        saved_path=report.saved_path,
        post_caption=caption_text,
        report=report,
    )


def step_name(event: Event) -> str:
    """The workflow node that produced an event ("footage", "critic"...).

    Function nodes author events as the workflow itself, so the node path is the
    reliable name: "reel_editor@1/critic@2" -> "critic".
    """
    path = getattr(event.node_info, "path", None) if event.node_info else None
    if path:
        return str(path).rsplit("/", 1)[-1].split("@", 1)[0]
    return event.author or "unknown"


def _account(
    event: Event, usage: dict[str, AgentUsage], first_seen: dict[str, float], model: str
) -> None:
    if event.author == "user":
        return
    author = step_name(event)
    entry = usage.setdefault(author, AgentUsage())
    first_seen.setdefault(author, event.timestamp)
    entry.seconds = round(event.timestamp - first_seen[author], 1)
    if event.get_function_calls():
        entry.tool_calls += len(event.get_function_calls())
    meta = event.usage_metadata
    if meta is not None and not event.partial:
        entry.model_calls += 1
        entry.input_tokens += meta.prompt_token_count or 0
        entry.output_tokens += meta.candidates_token_count or 0
        entry.thinking_tokens += meta.thoughts_token_count or 0
        entry.cost_usd = round(
            cost(model, entry.input_tokens, entry.output_tokens, entry.thinking_tokens), 6
        )

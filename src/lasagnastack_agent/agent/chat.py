"""Conversations with the editor: what the web app and the terminal both talk to.

`ChatEngine.send()` runs one turn and yields what happens, as it happens:

    delta     a piece of the editor's reply, streamed
    message   the editor's whole reply (after its deltas)
    activity  a tool call by the editor or any specialist ("Director: add_clip")
    choices   the editor offered clickable options (offer_choices)
    error     the turn failed

Specialists run inside AgentTool calls, so their events never reach the runner's
stream. A plugin sees every tool and model call at every depth instead: it reports
activity live and counts tokens per agent for the cost report. It finds the turn it
belongs to through a context variable set for the turn's task (nested runs inherit it).
"""

import asyncio
import contextvars
import json
import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

# Where StreamingMode is defined; ADK's public run_config module doesn't re-export it
# explicitly, which strict mypy rejects.
from google.adk.agents._streaming_mode import StreamingMode
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.run_config import RunConfig
from google.adk.apps import App
from google.adk.events import Event, EventActions
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from pydantic import BaseModel, Field

from lasagnastack_agent.agent import agents, providers
from lasagnastack_agent.agent import state as keys
from lasagnastack_agent.agent.contracts import Usage
from lasagnastack_agent.agent.video_model import GeminiVideoModel, VideoModel
from lasagnastack_agent.common.settings import Settings

logger = logging.getLogger(__name__)

APP_NAME = "lasagnastack_agent"
USER = "local"

# How tool calls read in the chat.
LABELS = {
    "set_brief": "Noting the brief",
    "list_uploads": "Looking at your uploads",
    "analyse_footage": "Analysing your footage",
    "watch_video": "Watching the cut",
    "offer_choices": "Offering options",
    "director": "Director is cutting the reel",
    "critic": "Critic is reviewing the cut",
    "stylist": "Stylist is styling and saving",
    "captioner": "Writing the post caption",
    "render_preview": "Rendering a preview",
    "save_draft": "Saving to CapCut",
    "create_draft": "Starting a new draft",
}


class TurnItem(BaseModel):
    kind: str
    text: str = ""
    agent: str = ""
    tool: str = ""
    question: str = ""
    options: list[str] = Field(default_factory=list)


class AgentUsage(BaseModel):
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    tool_calls: int = 0
    cost_usd: float = 0.0


class SessionReport(BaseModel):
    session_id: str
    agent_model: str
    video_model: str
    turns: int = 0
    seconds: float = 0.0
    agents: dict[str, AgentUsage] = Field(default_factory=dict)
    # The video model is shared by every conversation on this server, so this counts
    # all of them; exact when there's one (the CLI).
    video_calls: AgentUsage = Field(default_factory=AgentUsage)
    total_cost_usd: float = 0.0


def activity_label(agent: str, tool: str) -> str:
    if tool in LABELS:
        return LABELS[tool]
    who = agent.capitalize() if agent and agent != "editor" else "Editing"
    return f"{who}: {tool.replace('_', ' ')}"


# The current turn: where the plugin sends activity, and whose usage it counts.
_turn: contextvars.ContextVar[tuple[Callable[[TurnItem], None], dict[str, AgentUsage]] | None] = (
    contextvars.ContextVar("lasagnastack_turn", default=None)
)


class TurnPlugin(BasePlugin):
    def __init__(self, model_name: str) -> None:
        super().__init__(name="lasagnastack_turn")
        self.model_name = model_name

    async def before_tool_callback(
        self, *, tool: BaseTool, tool_args: dict[str, Any], tool_context: ToolContext
    ) -> dict[str, Any] | None:
        turn = _turn.get()
        if turn is None:
            return None
        emit, usage = turn
        agent = tool_context.agent_name
        usage.setdefault(agent, AgentUsage()).tool_calls += 1
        emit(
            TurnItem(
                kind="activity", agent=agent, tool=tool.name, text=activity_label(agent, tool.name)
            )
        )
        if tool.name == "offer_choices":
            emit(
                TurnItem(
                    kind="choices",
                    question=str(tool_args.get("question", "")),
                    options=[str(o) for o in tool_args.get("options", [])][:5],
                )
            )
        return None

    async def after_model_callback(
        self, *, callback_context: CallbackContext, llm_response: LlmResponse
    ) -> LlmResponse | None:
        turn = _turn.get()
        meta = llm_response.usage_metadata
        if turn is None or meta is None or llm_response.partial:
            return None
        entry = turn[1].setdefault(callback_context.agent_name, AgentUsage())
        entry.model_calls += 1
        entry.input_tokens += meta.prompt_token_count or 0
        entry.output_tokens += meta.candidates_token_count or 0
        entry.thinking_tokens += meta.thoughts_token_count or 0
        entry.cost_usd = round(
            providers.cost(
                self.model_name, entry.input_tokens, entry.output_tokens, entry.thinking_tokens
            ),
            6,
        )
        return None


class ChatEngine:
    def __init__(
        self,
        settings: Settings,
        video_model: VideoModel | None = None,
        model: str | BaseLlm | None = None,
        streaming: bool = True,
    ) -> None:
        providers.configure_environment(settings)
        self.settings = settings
        if video_model is None:
            providers.check_video_model(settings)
            ref = providers.parse(settings.video_model)
            video_model = GeminiVideoModel(ref.model_id, ref.provider.api_key(settings))
        self.video_model = video_model
        self.model_name = (
            settings.agent_model if model is None or isinstance(model, str) else model.model
        )
        self.streaming = streaming
        self.sessions = InMemorySessionService()
        self.runner = Runner(
            app=App(
                name=APP_NAME,
                root_agent=agents.build_editor(
                    settings, self.video_model, model, on_remote_usage=self._record_remote_usage
                ),
                plugins=[TurnPlugin(self.model_name)],
            ),
            session_service=self.sessions,
        )
        self.usage: dict[str, dict[str, AgentUsage]] = {}
        self.reports: dict[str, SessionReport] = {}

    def _record_remote_usage(self, agent: str, used: Usage) -> None:
        """A specialist ran in another process: its calls come back in its result, since
        `TurnPlugin` only sees this one."""
        turn = _turn.get()
        if turn is None:
            return
        entry = turn[1].setdefault(agent, AgentUsage())
        entry.model_calls += used.model_calls
        entry.tool_calls += used.tool_calls
        entry.input_tokens += used.input_tokens
        entry.output_tokens += used.output_tokens
        entry.thinking_tokens += used.thinking_tokens
        entry.cost_usd = round(
            providers.cost(
                self.model_name, entry.input_tokens, entry.output_tokens, entry.thinking_tokens
            ),
            6,
        )

    def session_dir(self, session_id: str) -> Path:
        return self.settings.data_root_dir / "sessions" / session_id

    async def new_session(
        self,
        *,
        uploads_dir: Path | None = None,
        brief: str = "",
        name: str = "",
        skill: str = "",
    ) -> str:
        """A new conversation. Uploads go to its own folder unless one is given (the CLI's)."""
        session_id = f"chat_{uuid4().hex[:8]}"
        folder = self.session_dir(session_id)
        folder.mkdir(parents=True, exist_ok=True)
        uploads = uploads_dir or folder / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        await self.sessions.create_session(
            app_name=APP_NAME,
            user_id=USER,
            session_id=session_id,
            state={
                keys.UPLOADS_DIR: str(uploads.resolve()),
                keys.WORKSPACE: str(folder / "work"),
                keys.BRIEF: brief,
                keys.DRAFT_NAME: name,
                keys.SKILL: skill,
            },
        )
        self.usage[session_id] = {}
        self.reports[session_id] = SessionReport(
            session_id=session_id,
            agent_model=self.model_name,
            video_model=self.settings.video_model,
        )
        return session_id

    def uploads_dir(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "uploads"

    async def state(self, session_id: str) -> dict[str, Any]:
        session = await self.sessions.get_session(
            app_name=APP_NAME, user_id=USER, session_id=session_id
        )
        if session is None:
            raise KeyError(session_id)
        return dict(session.state)

    async def update_state(self, session_id: str, delta: dict[str, Any]) -> None:
        """Settings changed outside the chat (e.g. the account skill in the web app)."""
        session = await self.sessions.get_session(
            app_name=APP_NAME, user_id=USER, session_id=session_id
        )
        if session is None:
            raise KeyError(session_id)
        await self.sessions.append_event(
            session, Event(author="user", actions=EventActions(state_delta=delta))
        )

    async def send(self, session_id: str, text: str) -> AsyncIterator[TurnItem]:
        """One turn of the conversation, yielded as it happens."""
        await self.state(session_id)  # Fails fast on an unknown session.
        queue: asyncio.Queue[TurnItem | None] = asyncio.Queue()
        usage = self.usage[session_id]
        loop = asyncio.get_running_loop()
        started = loop.time()

        async def run() -> None:
            _turn.set((queue.put_nowait, usage))
            config = RunConfig(
                streaming_mode=StreamingMode.SSE if self.streaming else StreamingMode.NONE
            )
            log_path = self.session_dir(session_id) / "events.jsonl"
            log = None
            try:
                log = log_path.open("a", encoding="utf-8")
                async for event in self.runner.run_async(
                    user_id=USER,
                    session_id=session_id,
                    new_message=types.Content(role="user", parts=[types.Part(text=text)]),
                    run_config=config,
                ):
                    log.write(event.model_dump_json(exclude_none=True) + "\n")
                    if event.author != "editor" or not event.content or not event.content.parts:
                        continue
                    if event.get_function_calls() or event.get_function_responses():
                        continue
                    reply = "".join(p.text or "" for p in event.content.parts if not p.thought)
                    if not reply:
                        continue
                    queue.put_nowait(
                        TurnItem(kind="delta" if event.partial else "message", text=reply)
                    )
            except Exception as exc:
                logger.exception("turn failed", extra={"data": {"session_id": session_id}})
                queue.put_nowait(TurnItem(kind="error", text=f"{type(exc).__name__}: {exc}"))
            finally:
                if log is not None:
                    log.close()
                queue.put_nowait(None)  # Always: the consumer waits for it.

        task = asyncio.create_task(run(), context=contextvars.copy_context())
        try:
            while (item := await queue.get()) is not None:
                yield item
        finally:
            await task
            self._update_report(session_id, loop.time() - started)

    def _update_report(self, session_id: str, seconds: float) -> None:
        report = self.reports[session_id]
        report.turns += 1
        report.seconds = round(report.seconds + seconds, 1)
        report.agents = self.usage[session_id]
        vu = getattr(self.video_model, "usage", None)
        if vu is not None:
            report.video_calls = AgentUsage(
                model_calls=vu.calls,
                input_tokens=vu.input_tokens,
                output_tokens=vu.output_tokens,
                thinking_tokens=vu.thinking_tokens,
                cost_usd=round(
                    providers.cost(
                        self.settings.video_model,
                        vu.input_tokens,
                        vu.output_tokens,
                        vu.thinking_tokens,
                    ),
                    6,
                ),
            )
        report.total_cost_usd = round(
            sum(u.cost_usd for u in report.agents.values()) + report.video_calls.cost_usd, 4
        )
        path = self.session_dir(session_id) / "report.json"
        path.write_text(json.dumps(report.model_dump(), indent=2))

    async def close(self) -> None:
        await self.runner.close()

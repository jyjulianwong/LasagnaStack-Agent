"""Chat sessions for the web app: transcript, live stream, uploads and the preview.

Each conversation keeps a transcript of what the browser shows (messages, uploads,
activity, A2UI surfaces, previews), so a reload replays it before following live.
Streamed reply deltas go to live listeners only; the whole reply is kept.

After each turn, if the editor changed the draft, the preview is re-rendered and
pushed with the timeline, so the right-hand panel always shows the current cut.

Local-only by design: one process, state in memory.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lasagnastack_agent.agent import agents
from lasagnastack_agent.agent.chat import ChatEngine
from lasagnastack_agent.capcut_mcp import preview
from lasagnastack_agent.capcut_mcp.store import DraftStore
from lasagnastack_agent.server import a2ui_messages

logger = logging.getLogger(__name__)

Item = dict[str, Any]


@dataclass
class Conversation:
    id: str
    transcript: list[Item] = field(default_factory=list)
    listeners: list[asyncio.Queue[Item]] = field(default_factory=list)
    busy: bool = False
    pending_uploads: list[str] = field(default_factory=list)
    preview_path: Path | None = None
    previewed_at: str | None = None  # The draft's updated_at when last rendered.
    surfaces: int = 0
    task: asyncio.Task[None] | None = None


class Conversations:
    def __init__(self, engine: ChatEngine) -> None:
        self.engine = engine
        self.store = DraftStore(engine.settings.data_root_dir)
        self.all: dict[str, Conversation] = {}

    async def create(self, name: str = "", skill: str = "") -> Conversation:
        session_id = await self.engine.new_session(name=name, skill=skill)
        conversation = Conversation(id=session_id)
        self.all[session_id] = conversation
        return conversation

    def get(self, session_id: str) -> Conversation:
        if session_id not in self.all:
            raise KeyError(session_id)
        return self.all[session_id]

    async def update_settings(self, session_id: str, name: str | None, skill: str | None) -> None:
        self.get(session_id)
        delta: dict[str, Any] = {}
        if name is not None:
            delta[agents.DRAFT_NAME] = name
        if skill is not None:
            delta[agents.SKILL] = skill
        if delta:
            await self.engine.update_state(session_id, delta)

    def uploads_dir(self, session_id: str) -> Path:
        return self.engine.uploads_dir(session_id)

    def uploaded(self, session_id: str, names: list[str]) -> None:
        conversation = self.get(session_id)
        conversation.pending_uploads += names
        self._emit(conversation, {"kind": "files", "names": names})

    def send(self, session_id: str, text: str) -> None:
        conversation = self.get(session_id)
        if conversation.busy:
            raise RuntimeError("the editor is still working on your last message")
        conversation.busy = True
        files, conversation.pending_uploads = conversation.pending_uploads, []
        self._emit(conversation, {"kind": "user", "text": text, "files": files})
        self._emit(conversation, {"kind": "status", "busy": True})
        # The editor learns about new uploads with the message that follows them.
        message = text if not files else f"{text}\n\n(I've just uploaded: {', '.join(files)})"
        conversation.task = asyncio.create_task(self._turn(conversation, message))

    def choose(self, session_id: str, action: dict[str, Any]) -> None:
        """An A2UI action from a choices surface: the pick becomes the next message."""
        conversation = self.get(session_id)
        if action.get("name") != a2ui_messages.CHOOSE_ACTION:
            raise ValueError(f"unknown action {action.get('name')!r}")
        option = str((action.get("context") or {}).get("option") or "").strip()
        if not option:
            raise ValueError("no option chosen")
        surface_id = str(action.get("surfaceId") or "")
        if surface_id:
            self._emit(conversation, {"kind": "a2ui", "message": a2ui_messages.delete(surface_id)})
        self.send(session_id, option)

    async def follow(self, session_id: str) -> Any:
        """The transcript so far, then live items, until the client goes away."""
        conversation = self.get(session_id)
        queue: asyncio.Queue[Item] = asyncio.Queue()
        for past in conversation.transcript:
            queue.put_nowait(past)
        conversation.listeners.append(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            conversation.listeners.remove(queue)

    # --- internals ---

    def _emit(self, conversation: Conversation, item: Item, keep: bool = True) -> None:
        if keep:
            conversation.transcript.append(item)
        for queue in conversation.listeners:
            queue.put_nowait(item)

    async def _turn(self, conversation: Conversation, text: str) -> None:
        # Choice cards go after the reply that introduces them, not mid-turn.
        cards: list[Item] = []
        try:
            async for item in self.engine.send(conversation.id, text):
                if item.kind == "delta":
                    self._emit(conversation, {"kind": "delta", "text": item.text}, keep=False)
                elif item.kind == "message":
                    self._emit(conversation, {"kind": "assistant", "text": item.text})
                elif item.kind == "activity":
                    self._emit(
                        conversation,
                        {
                            "kind": "activity",
                            "text": item.text,
                            "agent": item.agent,
                            "tool": item.tool,
                        },
                    )
                elif item.kind == "choices" and item.options:
                    conversation.surfaces += 1
                    surface_id = f"choices_{conversation.surfaces}"
                    cards += [
                        {"kind": "a2ui", "message": message}
                        for message in a2ui_messages.choices(
                            surface_id, item.question, item.options
                        )
                    ]
                elif item.kind == "error":
                    self._emit(conversation, {"kind": "error", "text": item.text})
            for card in cards:
                self._emit(conversation, card)
            await self._refresh_preview(conversation)
        except Exception as exc:
            logger.exception("turn failed", extra={"data": {"session_id": conversation.id}})
            self._emit(conversation, {"kind": "error", "text": f"{type(exc).__name__}: {exc}"})
        finally:
            conversation.busy = False
            self._emit(conversation, {"kind": "status", "busy": False})

    async def _refresh_preview(self, conversation: Conversation) -> None:
        state = await self.engine.state(conversation.id)
        draft_id = state.get(agents.DRAFT_ID)
        if not draft_id:
            return
        spec = self.store.load(draft_id)
        stamp = spec.updated_at.isoformat()
        if stamp != conversation.previewed_at and spec.clips:
            rendered = await asyncio.to_thread(
                preview.render, spec, self.store.draft_dir(spec.id) / "chat-preview"
            )
            conversation.preview_path = Path(rendered.path)
            conversation.previewed_at = stamp
        starts = spec.clip_starts()
        self._emit(
            conversation,
            {
                "kind": "preview",
                "url": f"/api/sessions/{conversation.id}/preview.mp4?v={stamp}"
                if conversation.preview_path
                else None,
                "name": spec.name,
                "duration_s": round(spec.duration_s, 2),
                "clips": [
                    {
                        "index": i,
                        "source": Path(clip.source_path).name,
                        "start_s": round(start, 2),
                        "duration_s": round(clip.duration_s, 2),
                        "caption": clip.caption.text if clip.caption else None,
                        "transition": clip.transition_out,
                    }
                    for i, (clip, start) in enumerate(zip(spec.clips, starts, strict=True))
                ],
                "overlays": [o.text for o in spec.overlays],
                "audio": [Path(a.source_path).name for a in spec.audio],
                "saved_path": state.get(agents.SAVED_PATH),
            },
        )

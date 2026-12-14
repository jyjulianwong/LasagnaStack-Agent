"""In-process registry of agent runs, each streaming A2UI messages to the browser.

Local-only by design (one process, state in memory): a run lives as long as the
server. Every message a run emits is kept, so a browser that connects late (or
reloads) replays the whole run before following it live.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from google.adk.events import Event

from lasagnastack_agent.agent.approval import ApprovalDecision, ApprovalHook, ApprovalRequest
from lasagnastack_agent.agent.run import RunResult, step_name
from lasagnastack_agent.capcut_mcp import preview
from lasagnastack_agent.capcut_mcp.store import DraftStore
from lasagnastack_agent.common.settings import Settings
from lasagnastack_agent.web import ui

logger = logging.getLogger(__name__)

Status = Literal["running", "waiting", "done", "failed"]
# run_reel's shape, injectable so tests can run the web layer without any agents.
Runner = Callable[..., Awaitable[RunResult]]

# What each workflow step is called on screen.
STEP_LABELS = {
    "footage": "Analysing footage",
    "director": "Director",
    "critic": "Critic",
    "review_gate": "Review",
    "approval": "Your review",
    "stylist": "Stylist",
    "captioner": "Post caption",
}


@dataclass
class Run:
    id: str
    name: str
    status: Status = "running"
    steps: list[str] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)
    listeners: list[asyncio.Queue[dict[str, Any] | None]] = field(default_factory=list)
    decision: asyncio.Future[ApprovalDecision] | None = None
    files: dict[str, Path] = field(default_factory=dict)  # Served at /api/runs/<id>/<name>.
    task: asyncio.Task[None] | None = None


class RunManager:
    def __init__(self, settings: Settings, runner: Runner) -> None:
        self.settings = settings
        self.runner = runner
        self.runs: dict[str, Run] = {}

    def start(self, clips_dir: Path, name: str, skill_path: Path | None) -> Run:
        run = Run(id=f"run_{uuid4().hex[:8]}", name=name)
        self.runs[run.id] = run
        self._send_progress(run, first=True)
        run.task = asyncio.create_task(self._execute(run, clips_dir, skill_path))
        return run

    def get(self, run_id: str) -> Run:
        if run_id not in self.runs:
            raise KeyError(run_id)
        return self.runs[run_id]

    def act(self, run_id: str, action: dict[str, Any]) -> None:
        """An A2UI action from the review card."""
        run = self.get(run_id)
        if run.decision is None or run.decision.done():
            raise ValueError("this run isn't waiting for a review")
        name = action.get("name")
        context = action.get("context") or {}
        if name == ui.APPROVE_ACTION:
            run.decision.set_result(ApprovalDecision(decision="approve"))
        elif name == ui.REVISE_ACTION:
            feedback = str(context.get("feedback") or "").strip()
            if not feedback:
                raise ValueError("write some notes for the editor first")
            run.decision.set_result(ApprovalDecision(decision="revise", feedback=feedback))
        else:
            raise ValueError(f"unknown action {name!r}")

    async def stream(self, run_id: str) -> Any:
        """Every message so far, then live ones until the run ends."""
        run = self.get(run_id)
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        for past in run.history:
            queue.put_nowait(past)
        if run.status in ("done", "failed"):
            queue.put_nowait(None)
        else:
            run.listeners.append(queue)
        try:
            while (item := await queue.get()) is not None:
                yield item
        finally:
            if queue in run.listeners:
                run.listeners.remove(queue)

    # --- internals ---

    def _emit(self, run: Run, item: dict[str, Any]) -> None:
        run.history.append(item)
        for queue in run.listeners:
            queue.put_nowait(item)

    def _send(self, run: Run, messages: list[ui.Message]) -> None:
        for message in messages:
            self._emit(run, {"kind": "a2ui", "message": message})

    def _set_status(self, run: Run, status: Status) -> None:
        run.status = status
        self._emit(run, {"kind": "status", "status": status})

    def _send_progress(self, run: Run, first: bool = False) -> None:
        label = {
            "running": "Working…",
            "waiting": "Waiting for your review",
            "done": "Finished",
            "failed": "Failed",
        }[run.status]
        self._send(run, ui.progress(run.name, label, run.steps, first=first))

    def _on_event(self, run: Run, event: Event) -> None:
        step = STEP_LABELS.get(step_name(event), step_name(event))
        line = None
        calls = [c.name for c in event.get_function_calls() if c.name]
        if isinstance(event.output, str):
            line = f"**{step}**: {event.output}"
        elif calls:
            line = f"**{step}**: {', '.join(calls)}"
        elif event.content and event.content.parts and not event.partial:
            # An agent's closing words for its step (e.g. the director's summary).
            text = "".join(part.text or "" for part in event.content.parts).strip()
            if text and not event.get_function_responses() and not text.startswith("{"):
                line = f"**{step}**: {text[:400]}"
        if line:
            run.steps.append(line)
            self._send_progress(run)

    def _approval_hook(self, run: Run) -> ApprovalHook:
        async def ask(request: ApprovalRequest) -> ApprovalDecision:
            run.files["preview.mp4"] = Path(request.preview_path)
            run.decision = asyncio.get_running_loop().create_future()
            url = f"/api/runs/{run.id}/preview.mp4?v={len(run.history)}"
            self._send(
                run,
                ui.review(
                    url,
                    request.duration_s,
                    request.clip_count,
                    request.review_rounds,
                    request.issues_fixed,
                ),
            )
            # Status last, so a client reacting to "waiting" already has the card.
            run.status = "waiting"
            self._send_progress(run)
            self._set_status(run, "waiting")
            decision = await run.decision
            self._send(run, [ui.delete(ui.REVIEW)])
            run.steps.append(
                "**You**: approved the cut"
                if decision.decision == "approve"
                else f"**You**: asked for changes: {decision.feedback}"
            )
            self._set_status(run, "running")
            self._send_progress(run)
            return decision

        return ask

    async def _execute(self, run: Run, clips_dir: Path, skill_path: Path | None) -> None:
        try:
            result = await self.runner(
                self.settings,
                clips_dir,
                skill_path=skill_path,
                name=run.name,
                on_event=lambda event: self._on_event(run, event),
                approve=self._approval_hook(run),
            )
            final_url = await self._final_preview(run, result)
            self._set_status(run, "done")
            self._send_progress(run)
            self._send(run, ui.result(result.saved_path, final_url, result.post_caption))
        except Exception as exc:
            logger.exception("run failed", extra={"data": {"run_id": run.id}})
            self._set_status(run, "failed")
            self._send_progress(run)
            self._send(run, ui.failure(f"{type(exc).__name__}: {exc}"))
        finally:
            for queue in list(run.listeners):
                queue.put_nowait(None)

    async def _final_preview(self, run: Run, result: RunResult) -> str | None:
        """The styled cut, rendered after the stylist's changes."""
        if not result.draft_id:
            return None
        try:
            store = DraftStore(self.settings.data_root_dir)
            spec = store.load(result.draft_id)
            rendered = await asyncio.to_thread(
                preview.render, spec, store.draft_dir(spec.id) / "final"
            )
        except Exception:
            logger.warning("final preview failed", exc_info=True)
            return None
        run.files["final.mp4"] = Path(rendered.path)
        return f"/api/runs/{run.id}/final.mp4"

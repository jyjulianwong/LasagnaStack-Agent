"""A stand-in for run_reel: no agents, but a real draft, preview and approval round trip.

Used by the backend tests, and by `python -m tests.web.fake_runner` (the frontend's
end-to-end test server): the UI path is exercised without a Gemini key.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from google.adk.events import Event
from google.genai import types

from lasagnastack_agent.agent.approval import ApprovalHook, ApprovalRequest
from lasagnastack_agent.agent.run import RunReport, RunResult
from lasagnastack_agent.capcut_mcp import preview
from lasagnastack_agent.capcut_mcp.media import kind_of, probe
from lasagnastack_agent.capcut_mcp.models import Clip, DraftSpec
from lasagnastack_agent.capcut_mcp.store import DraftStore
from lasagnastack_agent.capcut_mcp.writer import CapCutWriter
from lasagnastack_agent.common.settings import Settings

calls: list[dict[str, Any]] = []


def _event(author: str, text: str) -> Event:
    return Event(author=author, content=types.Content(role="model", parts=[types.Part(text=text)]))


async def fake_run_reel(
    settings: Settings,
    clips_dir: Path,
    *,
    skill_path: Path | None = None,
    name: str | None = None,
    on_event: Callable[[Event], None] | None = None,
    approve: ApprovalHook | None = None,
    **_: Any,
) -> RunResult:
    videos = [p for p in sorted(clips_dir.iterdir()) if _is_video(p)]
    spec = DraftSpec(
        name=name or "Reel",
        clips=[
            Clip(
                source_path=str(p),
                source_duration_s=probe(p).duration_s or 1.0,
                source_start_s=0,
                source_end_s=min(1.0, probe(p).duration_s or 1.0),
            )
            for p in videos
        ],
    )
    store = DraftStore(settings.data_root_dir)
    store.create(spec)
    calls.append({"brief": (clips_dir / "brief.txt").read_text(), "skill": skill_path})
    on_event = on_event or (lambda e: None)
    on_event(
        Event(
            author="director",
            content=types.Content(
                role="model",
                parts=[types.Part(function_call=types.FunctionCall(name="add_clip", args={}))],
            ),
        )
    )
    on_event(_event("director", "First cut done."))

    decisions = []
    while approve is not None:
        rendered = await asyncio.to_thread(preview.render, spec, store.draft_dir(spec.id) / "p")
        decision = await approve(
            ApprovalRequest(
                draft_id=spec.id,
                preview_path=rendered.path,
                duration_s=spec.duration_s,
                clip_count=len(spec.clips),
                review_rounds=1,
                issues_fixed=[["tightened the hook"]],
                timeline=spec.summary(),
            )
        )
        decisions.append(decision)
        if decision.decision == "approve":
            break
        spec.clips.reverse()  # "Acting on the notes."
        store.save(spec)

    saved = CapCutWriter(
        settings.data_root_dir, settings.capcut_drafts_dir, settings.capcut_app_version
    ).save(spec)
    store.save(spec)
    return RunResult(
        workspace=str(settings.data_root_dir),
        draft_id=spec.id,
        saved_path=saved.capcut_path or saved.local_path,
        post_caption=f"Caption for {spec.name}. Notes: "
        + "; ".join(d.feedback for d in decisions if d.feedback),
        report=RunReport(
            run_id="fake",
            started_at=datetime.now(UTC),
            seconds=0.0,
            agent_model="fake",
            video_model="fake",
            draft_id=spec.id,
            saved_path=saved.capcut_path,
            review_rounds=1,
        ),
    )


def _is_video(path: Path) -> bool:
    try:
        return kind_of(path) == "video"
    except ValueError:
        return False


if __name__ == "__main__":
    # The frontend e2e test's backend: real web app, fake agents, throwaway folders.
    import sys
    import tempfile

    import uvicorn

    from lasagnastack_agent.web.app import create_app

    root = Path(tempfile.mkdtemp())
    (root / "capcut").mkdir()
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_root_dir=root / "data",
        capcut_drafts_dir=root / "capcut",
    )
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8299
    uvicorn.run(create_app(settings, runner=fake_run_reel), host="127.0.0.1", port=port)

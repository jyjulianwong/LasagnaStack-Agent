"""The editor: the one conversational agent, and the owner of the conversation's state.

    editor (LlmAgent: the one you chat with)
    ├── own tools      set_brief, list_uploads, analyse_footage, watch_video,
    │                  offer_choices, and the CapCut MCP tools (small edits it
    │                  makes itself: "slow the hook", "swap clips 2 and 3")
    └── specialists    director, critic, stylist, captioner: delegation tools, one per
                       contract in contracts.py (see delegation.py)

You talk to the editor like any assistant. It decides what to do: ask about the
brief, analyse new footage, hand a full first cut to the director, make a requested
change itself, get the critic to tighten things, or style and save when you're happy.

The editor holds the state (`state.py`). A specialist is handed a typed request built from
it and returns a typed result the editor applies back: the specialists never see or write
the editor's state (contracts.py, delegation.py, specialists.py).

Instructions are callables, not strings: ADK treats `{name}` in a string instruction
as a state placeholder, and the prompts embed JSON.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.base_llm import BaseLlm
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from lasagnastack_agent.agent import delegation, footage, providers, state, toolkit
from lasagnastack_agent.agent.models import ClipInventory
from lasagnastack_agent.agent.video_model import VideoModel
from lasagnastack_agent.capcut_mcp.media import VIDEO_EXTENSIONS, probe
from lasagnastack_agent.common.settings import Settings


def remember_draft(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, tool_response: Any
) -> dict[str, Any] | None:
    """After each of the editor's own CapCut tool calls: keep the draft id and its latest
    timeline in state. (Specialists' work comes back through their results instead.)"""
    payload = toolkit.tool_payload(tool_response)
    if payload and isinstance(payload.get("draft_id"), str) and "clips" in payload:
        tool_context.state[state.DRAFT_ID] = payload["draft_id"]
        tool_context.state[state.DRAFT_SUMMARY] = json.dumps(payload)
    if payload and tool.name == "save_draft":
        tool_context.state[state.SAVED_PATH] = payload.get("capcut_path") or payload.get(
            "local_path"
        )
    return None


def build_editor(
    settings: Settings,
    video_model: VideoModel,
    model: str | BaseLlm | None = None,
    transport: delegation.Transport | None = None,
    on_remote_usage: delegation.OnRemoteUsage | None = None,
) -> LlmAgent:
    llm = model if model is not None else providers.build(settings.agent_model, settings)
    if transport is None:
        transport = delegation.build_transport(settings, llm, video_model)

    # --- the editor's own tools ---

    def set_brief(brief: str, project_name: str, tool_context: ToolContext) -> dict[str, Any]:
        """Record the creator's brief and the project's name, for you and every specialist.

        Args:
            brief: Everything known about the shoot and the edit wanted: the place, what was
                ordered, scores, mood, must-haves. Rewrite it whole when it changes.
            project_name: Short name shown in CapCut, e.g. "Hana Don".
        """
        tool_context.state[state.BRIEF] = brief
        tool_context.state[state.DRAFT_NAME] = project_name
        return {"saved": True}

    def list_uploads(tool_context: ToolContext) -> list[dict[str, Any]]:
        """List the media files the creator has uploaded to this conversation."""
        files = []
        for path in toolkit.uploads(tool_context.state):
            info = probe(path)
            files.append(
                {
                    "path": str(path),
                    "type": info.media_type,
                    "duration_s": info.duration_s,
                    "size": f"{info.width}x{info.height}" if info.width else None,
                }
            )
        return files

    async def analyse_footage(tool_context: ToolContext) -> dict[str, Any]:
        """Analyse every uploaded file: usable segments per video, with shot type, scores and
        crop safety. Needed before the director can cut. Re-run after new uploads (cached)."""
        media = toolkit.uploads(tool_context.state)
        if not any(p.suffix.lower() in VIDEO_EXTENSIONS for p in media):
            return {"error": "no video uploaded yet: ask the creator to attach their clips"}
        workspace = Path(tool_context.state[state.WORKSPACE])

        def run() -> list[ClipInventory]:
            inventories = footage.ingest_paths(media, workspace)
            return footage.analyse(
                inventories,
                workspace,
                video_model,
                settings.video_model,
                settings.analyse_max_workers,
                cache_dir=settings.data_root_dir / "cache",
            )

        inventories = await asyncio.to_thread(run)
        tool_context.state[state.FOOTAGE] = toolkit.footage_json(inventories)
        return {
            "files": [
                {
                    "path": i.source_path,
                    "type": i.media_type,
                    "duration_s": i.duration_s,
                    "usability": i.analysis.overall_assessment.usability if i.analysis else None,
                    "segments": [
                        f"{s.start_s:.1f}-{s.end_s:.1f}s {s.shot_type}: {s.description} "
                        f"(hook {s.hook_potential}/10, looks {s.aesthetic_score}/10)"
                        for s in (i.analysis.segments if i.analysis else [])
                    ],
                }
                for i in inventories
            ]
        }

    watch_video = toolkit.make_watch_video(
        settings,
        video_model,
        allowed_dirs=lambda tool_context: [p.parent for p in toolkit.uploads(tool_context.state)],
        brief=lambda tool_context: tool_context.state.get(state.BRIEF) or "",
    )

    def offer_choices(question: str, options: list[str]) -> dict[str, Any]:
        """Show the creator clickable options in the chat, e.g. three hook ideas. Then end your
        turn: their pick arrives as their next message.

        Args:
            question: One short line, e.g. "Which opening?".
            options: 2-5 short, self-contained options.
        """
        return {"shown": True, "options": options[:5]}

    def editor_instruction(ctx: ReadonlyContext) -> str:
        return toolkit.prompt(
            "editor",
            UPLOADS=", ".join(p.name for p in toolkit.uploads(ctx.state)) or "(nothing yet)",
            ANALYSED="yes" if ctx.state.get(state.FOOTAGE) else "no",
            TIMELINE=ctx.state.get(state.DRAFT_SUMMARY) or "(no draft yet)",
            SAVED=ctx.state.get(state.SAVED_PATH) or "(not saved yet)",
            SKILL=ctx.state.get(state.SKILL) or "(none)",
            BRIEF=ctx.state.get(state.BRIEF) or "(not given yet)",
            FOOTAGE=ctx.state.get(state.FOOTAGE) or "[]",
            DRAFT_ID=ctx.state.get(state.DRAFT_ID) or "(no draft yet)",
            DRAFT_NAME=ctx.state.get(state.DRAFT_NAME) or "Reel",
            MAX_ROUNDS=str(settings.review_max_rounds),
        )

    return LlmAgent(
        name="editor",
        model=llm,
        description="A short-form video editor you can talk to.",
        instruction=editor_instruction,
        tools=[
            set_brief,
            list_uploads,
            analyse_footage,
            watch_video,
            offer_choices,
            *delegation.delegation_tools(settings, transport, on_remote_usage),
            toolkit.capcut_toolset(settings, toolkit.EDITOR_TOOLS),
        ],
        after_tool_callback=remember_draft,
    )

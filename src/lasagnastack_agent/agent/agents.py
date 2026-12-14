"""The agent graph: LasagnaStack's pipeline, rebuilt as agents that edit through tools.

An ADK `Workflow` (the graph engine that replaces the deprecated Sequential/Loop agents):

    START → footage → director → critic → review_gate ─"again"→ critic
                                                      └"done"──→ approval ─"revise"→ critic
                                                                          └"approved"→ stylist → captioner

    footage      function node, no LLM: ingest + analyse (footage.py)
    director     LlmAgent + CapCut MCP: builds the first cut in a real draft
    critic       LlmAgent + CapCut MCP + watch_preview: renders, watches, fixes
    review_gate  function node: back to the critic until it approves or
                 LSA_REVIEW_MAX_ROUNDS is reached
    approval     function node: a human approves the cut, or sends notes back to
                 the critic (approval.py); skipped when no one is asked
    stylist      LlmAgent + CapCut MCP: fonts, colours, animations, transitions,
                 music; saves the draft into CapCut
    captioner    LlmAgent, structured output: the Instagram post caption

The order is fixed (it's the order an editor works in), but every step decides for
itself what to do with its tools: which clips, how many edits, when it's good enough.
That is the difference from v1, where each stage returned one JSON blob for code to
apply. The critic now watches a rendered preview instead of only reading JSON.

Instructions are callables, not strings: ADK treats `{name}` in a string instruction
as a state placeholder, and the prompts embed JSON.
"""

import asyncio
import json
import os
import sys
from importlib import resources
from pathlib import Path
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.agents.context import Context
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models import BaseLlm
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.mcp_tool import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams
from google.adk.tools.tool_context import ToolContext
from google.adk.workflow import START, Workflow
from mcp import StdioServerParameters

from lasagnastack_agent.agent import footage
from lasagnastack_agent.agent.approval import ApprovalHook, ApprovalRequest
from lasagnastack_agent.agent.models import ClipInventory, PostCaption, PreviewReview
from lasagnastack_agent.agent.video_model import VideoModel
from lasagnastack_agent.capcut_mcp import preview
from lasagnastack_agent.capcut_mcp.store import DraftStore
from lasagnastack_agent.common.settings import Settings

# Session state keys shared by the agents (and set up by run.py).
CLIPS_DIR = "clips_dir"
WORKSPACE = "workspace"
BRIEF = "brief_text"
SKILL = "skill_text"
DRAFT_NAME = "draft_name"
FOOTAGE = "footage"
MUSIC = "music"
DRAFT_ID = "draft_id"
DRAFT_SUMMARY = "draft_summary"
REVIEW_ROUND = "review_round"
REVIEW_APPROVED = "review_approved"
PREVIOUS_ISSUES = "previous_issues"
HUMAN_FEEDBACK = "human_feedback"
POST_CAPTION = "post_caption"
SAVED_PATH = "saved_path"

DIRECTOR_TOOLS = [
    "list_catalog",
    "probe_media",
    "create_draft",
    "get_draft",
    "add_clip",
    "update_clip",
    "move_clip",
    "remove_clip",
    "set_caption",
    "remove_caption",
    "add_overlay",
    "update_overlay",
    "remove_overlay",
    "validate_draft",
]
CRITIC_TOOLS = [t for t in DIRECTOR_TOOLS if t != "create_draft"] + ["render_preview"]
STYLIST_TOOLS = [
    "list_catalog",
    "get_draft",
    "update_clip",
    "set_caption",
    "update_overlay",
    "add_audio",
    "update_audio",
    "validate_draft",
    "save_draft",
]


def prompt(name: str, **tokens: str) -> str:
    text = resources.files("lasagnastack_agent.agent.prompts").joinpath(f"{name}.md").read_text()
    for key, value in tokens.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def capcut_toolset(settings: Settings, tool_filter: list[str]) -> McpToolset:
    """The CapCut MCP server as a stdio subprocess, running from this same environment."""
    env = {
        **os.environ,
        "LSA_DATA_ROOT_DIR": str(settings.data_root_dir),
        "LSA_CAPCUT_DRAFTS_DIR": str(settings.capcut_drafts_dir),
        "LSA_CAPCUT_APP_VERSION": settings.capcut_app_version,
        "LSA_MEDIA_ROOT_DIRS": settings.media_root_dirs,
        "LSA_CAPCUT_MCP_TRANSPORT": "stdio",
        "LSA_LOG_LEVEL": "WARNING",
    }
    return McpToolset(
        connection_params=StdioConnectionParams(
            server_params=StdioServerParameters(
                command=sys.executable,
                args=["-m", "lasagnastack_agent.capcut_mcp.server"],
                env=env,
            ),
            timeout=120.0,  # render_preview and save_draft run ffmpeg / copy media.
        ),
        tool_filter=tool_filter,
    )


def tool_payload(response: Any) -> dict[str, Any] | None:
    """The JSON object an MCP tool returned, from ADK's dump of the CallToolResult."""
    if not isinstance(response, dict) or response.get("isError") or response.get("is_error"):
        return None
    structured = response.get("structuredContent") or response.get("structured_content")
    if isinstance(structured, dict):
        inner = structured.get("result", structured)
        return inner if isinstance(inner, dict) else None
    for block in response.get("content") or []:
        text = block.get("text") if isinstance(block, dict) else None
        if text:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
    return None


def remember_draft(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, tool_response: Any
) -> dict[str, Any] | None:
    """After every CapCut tool call: keep the draft id and its latest timeline in state."""
    payload = tool_payload(tool_response)
    if payload and isinstance(payload.get("draft_id"), str) and "clips" in payload:
        tool_context.state[DRAFT_ID] = payload["draft_id"]
        tool_context.state[DRAFT_SUMMARY] = json.dumps(payload)
    if payload and tool.name == "save_draft":
        tool_context.state[SAVED_PATH] = payload.get("capcut_path") or payload.get("local_path")
    return None


def footage_json(inventories: list[ClipInventory]) -> str:
    """Compact JSON for prompts: what the director needs, nothing it doesn't."""
    return json.dumps(
        [i.model_dump(exclude_none=True, exclude={"scene_cut_times_s"}) for i in inventories],
        separators=(",", ":"),
    )


def build_workflow(
    settings: Settings,
    video_model: VideoModel,
    model: str | BaseLlm | None = None,
    approve: ApprovalHook | None = None,
) -> Workflow:
    llm = model if model is not None else settings.agent_model

    async def footage_node(ctx: Context) -> str:
        """Ingest + analyse every file in the clips folder; inventories go into state."""
        clips_dir, workspace = Path(ctx.state[CLIPS_DIR]), Path(ctx.state[WORKSPACE])
        inventories = await asyncio.to_thread(footage.ingest, clips_dir, workspace)
        inventories = await asyncio.to_thread(
            footage.analyse,
            inventories,
            workspace,
            video_model,
            settings.video_model,
            settings.analyse_max_workers,
        )
        (workspace / "inventories.json").write_text(
            json.dumps([i.model_dump() for i in inventories], indent=2)
        )
        ctx.state[FOOTAGE] = footage_json(inventories)
        ctx.state[MUSIC] = json.dumps(
            [i.source_path for i in inventories if i.media_type == "audio"]
        )
        ctx.state[REVIEW_ROUND] = 0
        ctx.state[REVIEW_APPROVED] = False
        videos = sum(i.media_type == "video" for i in inventories)
        segments = sum(len(i.analysis.segments) for i in inventories if i.analysis)
        return (
            f"Analysed {videos} clips into {segments} usable segments"
            f" ({len(inventories) - videos} stills/audio files)."
        )

    footage_node.__name__ = "footage"

    def review_gate(ctx: Context) -> None:
        """Back to the critic until it approves, or the round cap ships the cut as-is."""
        ctx.state[REVIEW_ROUND] = int(ctx.state.get(REVIEW_ROUND, 0)) + 1
        done = (
            ctx.state.get(REVIEW_APPROVED) or ctx.state[REVIEW_ROUND] >= settings.review_max_rounds
        )
        ctx.route = "done" if done else "again"

    async def approval(ctx: Context) -> str:
        """Ask a human to approve the cut, with a fresh preview to watch."""
        if approve is None:
            ctx.route = "approved"
            return "No reviewer: cut approved automatically."
        store = DraftStore(settings.data_root_dir)
        spec = store.load(ctx.state[DRAFT_ID])
        rendered = await asyncio.to_thread(
            preview.render, spec, store.draft_dir(spec.id) / "preview"
        )
        spec.last_preview_path = rendered.path
        store.save(spec)
        decision = await approve(
            ApprovalRequest(
                draft_id=spec.id,
                preview_path=rendered.path,
                duration_s=round(spec.duration_s, 3),
                clip_count=len(spec.clips),
                review_rounds=int(ctx.state.get(REVIEW_ROUND, 0)),
                issues_fixed=list(ctx.state.get(PREVIOUS_ISSUES) or []),
                timeline=spec.summary(),
            )
        )
        if decision.decision == "approve":
            ctx.route = "approved"
            return "Cut approved by the reviewer."
        ctx.state[HUMAN_FEEDBACK] = decision.feedback or "Make it better."
        ctx.state[REVIEW_APPROVED] = False
        ctx.state[REVIEW_ROUND] = 0  # A fresh set of rounds to act on the notes.
        ctx.route = "revise"
        return f"Reviewer asked for changes: {decision.feedback}"

    def common(ctx: ReadonlyContext) -> dict[str, str]:
        return {
            "SKILL": ctx.state.get(SKILL) or "(none)",
            "BRIEF": ctx.state.get(BRIEF, ""),
            "FOOTAGE": ctx.state.get(FOOTAGE, "[]"),
            "DRAFT_ID": ctx.state.get(DRAFT_ID, "(not created yet)"),
        }

    def director_instruction(ctx: ReadonlyContext) -> str:
        return prompt("director", DRAFT_NAME=ctx.state.get(DRAFT_NAME, "Reel"), **common(ctx))

    def critic_instruction(ctx: ReadonlyContext) -> str:
        issues = ctx.state.get(PREVIOUS_ISSUES) or []
        previous = (
            "\n".join(f"Round {n + 1}: {'; '.join(round_)}" for n, round_ in enumerate(issues))
            or "None: this is the first review."
        )
        return prompt(
            "critic",
            ROUND=str(int(ctx.state.get(REVIEW_ROUND, 0)) + 1),
            MAX_ROUNDS=str(settings.review_max_rounds),
            PREVIOUS_ISSUES=previous,
            HUMAN_FEEDBACK=ctx.state.get(HUMAN_FEEDBACK) or "None.",
            **common(ctx),
        )

    def stylist_instruction(ctx: ReadonlyContext) -> str:
        music = json.loads(ctx.state.get(MUSIC) or "[]")
        listed = "\n".join(f"- {path}" for path in music) or "None: don't add any audio."
        return prompt("stylist", MUSIC=listed, **common(ctx))

    def captioner_instruction(ctx: ReadonlyContext) -> str:
        edit = {
            "timeline": json.loads(ctx.state.get(DRAFT_SUMMARY) or "{}"),
            "footage": json.loads(ctx.state.get(FOOTAGE) or "[]"),
        }
        return prompt("captioner", EDIT=json.dumps(edit, separators=(",", ":")), **common(ctx))

    async def watch_preview(preview_path: str, tool_context: ToolContext) -> dict[str, Any]:
        """Watch a preview rendered by render_preview and report how the cut plays.

        Args:
            preview_path: The `path` returned by render_preview.
        """
        path = Path(preview_path).expanduser().resolve()
        if not path.is_relative_to(settings.data_root_dir.resolve()) or not path.is_file():
            return {"error": "pass the path returned by render_preview"}
        review = await asyncio.to_thread(
            video_model.generate,
            path,
            prompt("watch", BRIEF=tool_context.state.get(BRIEF, "")),
            PreviewReview,
        )
        return review.model_dump()

    def record_review(
        approved: bool, issues: list[str], tool_context: ToolContext
    ) -> dict[str, Any]:
        """Record this round's verdict. Call exactly once, as the last step of a round.

        Args:
            approved: True if the draft passes every criterion (ends the review).
            issues: One precise line per issue fixed this round; empty when approving.
        """
        if issues:
            tool_context.state[PREVIOUS_ISSUES] = [
                *tool_context.state.get(PREVIOUS_ISSUES, []),
                issues,
            ]
        tool_context.state[REVIEW_APPROVED] = approved  # Read by review_gate.
        return {"recorded": True, "approved": approved}

    director = LlmAgent(
        name="director",
        model=llm,
        description="Builds the first cut of the reel in a CapCut draft.",
        instruction=director_instruction,
        tools=[capcut_toolset(settings, DIRECTOR_TOOLS)],
        after_tool_callback=remember_draft,
    )
    critic = LlmAgent(
        name="critic",
        model=llm,
        description="Renders, watches and fixes the draft until it passes review.",
        instruction=critic_instruction,
        tools=[capcut_toolset(settings, CRITIC_TOOLS), watch_preview, record_review],
        after_tool_callback=remember_draft,
    )
    stylist = LlmAgent(
        name="stylist",
        model=llm,
        description="Styles text and transitions, adds music, and saves into CapCut.",
        instruction=stylist_instruction,
        tools=[capcut_toolset(settings, STYLIST_TOOLS)],
        after_tool_callback=remember_draft,
    )
    captioner = LlmAgent(
        name="captioner",
        model=llm,
        description="Writes the Instagram post caption.",
        instruction=captioner_instruction,
        output_schema=PostCaption,
        output_key=POST_CAPTION,
    )
    return Workflow(
        name="reel_editor",
        description="Turns a folder of raw clips and a brief into a styled CapCut draft.",
        edges=[
            (START, footage_node, director, critic, review_gate),
            (review_gate, {"again": critic, "done": approval}),
            (approval, {"revise": critic, "approved": stylist}),
            (stylist, captioner),
        ],
    )

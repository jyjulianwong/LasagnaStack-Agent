"""The editor: one conversational agent, with specialists it can call as tools.

    editor (LlmAgent: the one you chat with)
    ├── own tools      set_brief, list_uploads, analyse_footage, watch_video,
    │                  offer_choices, and the CapCut MCP tools (small edits it
    │                  makes itself: "slow the hook", "swap clips 2 and 3")
    └── specialists    AgentTools, each an LlmAgent with its own CapCut MCP tools:
        ├── director   builds a cut from the analysed footage and brief
        ├── critic     renders, watches and fixes the cut, a few rounds
        ├── stylist    fonts, colours, animations, transitions, music; saves
        └── captioner  the Instagram post caption

You talk to the editor like any assistant. It decides what to do: ask about the
brief, analyse new footage, hand a full first cut to the director, make a requested
change itself, get the critic to tighten things, or style and save when you're happy.
A specialist sees the editor's session state (brief, footage, draft id) and writes
back to it, so the draft carries through the conversation.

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
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.base_llm import BaseLlm
from google.adk.tools.agent_tool import AgentTool
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.mcp_tool import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams
from google.adk.tools.tool_context import ToolContext
from mcp import StdioServerParameters

from lasagnastack_agent.agent import footage, providers
from lasagnastack_agent.agent.models import ClipInventory, PostCaption, PreviewReview
from lasagnastack_agent.agent.video_model import VideoModel
from lasagnastack_agent.capcut_mcp.media import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS, probe
from lasagnastack_agent.common.settings import Settings

# Session state keys.
UPLOADS_DIR = "uploads_dir"  # Where this conversation's media lives.
WORKSPACE = "workspace"  # Normalised clips etc. for this conversation.
BRIEF = "brief_text"
SKILL = "skill_text"
DRAFT_NAME = "draft_name"
FOOTAGE = "footage"
DRAFT_ID = "draft_id"
DRAFT_SUMMARY = "draft_summary"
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
# The editor's own CapCut tools. Not delete_draft: deleting stays a deliberate act
# outside the chat.
EDITOR_TOOLS = [
    *DIRECTOR_TOOLS,
    "render_preview",
    "add_audio",
    "update_audio",
    "remove_audio",
    "save_draft",
    "list_drafts",
    "import_capcut_draft",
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


def uploads(state: Any) -> list[Path]:
    return footage.list_media(Path(state.get(UPLOADS_DIR) or "/nonexistent"))


def build_editor(
    settings: Settings,
    video_model: VideoModel,
    model: str | BaseLlm | None = None,
) -> LlmAgent:
    llm = model if model is not None else providers.build(settings.agent_model, settings)

    def context(state: Any) -> dict[str, str]:
        return {
            "SKILL": state.get(SKILL) or "(none)",
            "BRIEF": state.get(BRIEF) or "(not given yet)",
            "FOOTAGE": state.get(FOOTAGE) or "[]",
            "DRAFT_ID": state.get(DRAFT_ID) or "(no draft yet)",
            "DRAFT_NAME": state.get(DRAFT_NAME) or "Reel",
            "MAX_ROUNDS": str(settings.review_max_rounds),
        }

    # --- the editor's own tools ---

    def set_brief(brief: str, project_name: str, tool_context: ToolContext) -> dict[str, Any]:
        """Record the creator's brief and the project's name, for you and every specialist.

        Args:
            brief: Everything known about the shoot and the edit wanted: the place, what was
                ordered, scores, mood, must-haves. Rewrite it whole when it changes.
            project_name: Short name shown in CapCut, e.g. "Hana Don".
        """
        tool_context.state[BRIEF] = brief
        tool_context.state[DRAFT_NAME] = project_name
        return {"saved": True}

    def list_uploads(tool_context: ToolContext) -> list[dict[str, Any]]:
        """List the media files the creator has uploaded to this conversation."""
        files = []
        for path in uploads(tool_context.state):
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
        media = uploads(tool_context.state)
        if not any(p.suffix.lower() in VIDEO_EXTENSIONS for p in media):
            return {"error": "no video uploaded yet: ask the creator to attach their clips"}
        workspace = Path(tool_context.state[WORKSPACE])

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
        tool_context.state[FOOTAGE] = footage_json(inventories)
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

    async def watch_video(path: str, question: str, tool_context: ToolContext) -> dict[str, Any]:
        """Watch a video and report on it: a preview from render_preview, or an uploaded clip.

        Args:
            path: The `path` from render_preview, or an uploaded file's path.
            question: What to look for, e.g. "does the hook land?" or "how does it play?".
        """
        resolved = Path(path).expanduser().resolve()
        allowed = [
            settings.data_root_dir.resolve(),
            *(p.parent for p in uploads(tool_context.state)),
        ]
        if not resolved.is_file() or not any(resolved.is_relative_to(a) for a in allowed):
            return {"error": "pass a path from render_preview or list_uploads"}
        review = await asyncio.to_thread(
            video_model.generate,
            resolved,
            prompt("watch", BRIEF=tool_context.state.get(BRIEF) or "(none)", QUESTION=question),
            PreviewReview,
        )
        return review.model_dump()

    def offer_choices(question: str, options: list[str]) -> dict[str, Any]:
        """Show the creator clickable options in the chat, e.g. three hook ideas. Then end your
        turn: their pick arrives as their next message.

        Args:
            question: One short line, e.g. "Which opening?".
            options: 2-5 short, self-contained options.
        """
        return {"shown": True, "options": options[:5]}

    # --- specialists ---

    def music(state: Any) -> str:
        found = [p for p in uploads(state) if p.suffix.lower() in AUDIO_EXTENSIONS]
        return "\n".join(f"- {p}" for p in found) or "None uploaded: don't add any audio."

    director = LlmAgent(
        name="director",
        model=llm,
        description=(
            "Builds a complete cut of the reel from the analysed footage and the brief, in a new "
            "draft (or reworks the current one if asked). Put any specific wishes in the request."
        ),
        instruction=lambda ctx: prompt("director", **context(ctx.state)),
        tools=[capcut_toolset(settings, DIRECTOR_TOOLS)],
        after_tool_callback=remember_draft,
    )
    critic = LlmAgent(
        name="critic",
        model=llm,
        description=(
            "Reviews the current draft by rendering and watching it, and fixes what it finds. "
            "Put the creator's notes, if any, in the request: they come first."
        ),
        instruction=lambda ctx: prompt("critic", **context(ctx.state)),
        tools=[capcut_toolset(settings, CRITIC_TOOLS), watch_video],
        after_tool_callback=remember_draft,
    )
    stylist = LlmAgent(
        name="stylist",
        model=llm,
        description=(
            "Styles the cut (fonts, colours, text animations, transitions, music) and saves it "
            "into CapCut. Put style wishes in the request."
        ),
        instruction=lambda ctx: prompt("stylist", MUSIC=music(ctx.state), **context(ctx.state)),
        tools=[capcut_toolset(settings, STYLIST_TOOLS)],
        after_tool_callback=remember_draft,
    )
    captioner = LlmAgent(
        name="captioner",
        model=llm,
        description="Writes the Instagram post caption for the finished reel.",
        instruction=lambda ctx: prompt(
            "captioner",
            EDIT=json.dumps(
                {
                    "timeline": json.loads(ctx.state.get(DRAFT_SUMMARY) or "{}"),
                    "footage": json.loads(ctx.state.get(FOOTAGE) or "[]"),
                },
                separators=(",", ":"),
            ),
            **context(ctx.state),
        ),
        output_schema=PostCaption,
        output_key=POST_CAPTION,
    )

    def editor_instruction(ctx: ReadonlyContext) -> str:
        return prompt(
            "editor",
            UPLOADS=", ".join(p.name for p in uploads(ctx.state)) or "(nothing yet)",
            ANALYSED="yes" if ctx.state.get(FOOTAGE) else "no",
            TIMELINE=ctx.state.get(DRAFT_SUMMARY) or "(no draft yet)",
            SAVED=ctx.state.get(SAVED_PATH) or "(not saved yet)",
            **context(ctx.state),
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
            AgentTool(director),
            AgentTool(critic),
            AgentTool(stylist),
            AgentTool(captioner),
            capcut_toolset(settings, EDITOR_TOOLS),
        ],
        after_tool_callback=remember_draft,
    )

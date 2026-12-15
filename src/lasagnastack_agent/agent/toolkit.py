"""Plumbing shared by the editor and the specialists: prompts, the CapCut MCP tools and
which agent may call which, and the video-watching tool.

Nothing here knows about the editor's session state except `uploads()`, which the editor
side uses; specialists get what they need from their request (`contracts.py`).
"""

import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable
from importlib import resources
from pathlib import Path
from typing import Any

from google.adk.tools.mcp_tool import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams
from google.adk.tools.tool_context import ToolContext
from mcp import StdioServerParameters

from lasagnastack_agent.agent import footage, state
from lasagnastack_agent.agent.models import ClipInventory, PreviewReview
from lasagnastack_agent.agent.video_model import VideoModel
from lasagnastack_agent.capcut_mcp.media import AUDIO_EXTENSIONS
from lasagnastack_agent.common.settings import Settings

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


def footage_json(inventories: list[ClipInventory]) -> str:
    """Compact JSON for prompts: what the director needs, nothing it doesn't."""
    return json.dumps(
        [i.model_dump(exclude_none=True, exclude={"scene_cut_times_s"}) for i in inventories],
        separators=(",", ":"),
    )


def uploads(editor_state: Any) -> list[Path]:
    """The conversation's media files (editor side: reads the editor's state)."""
    return footage.list_media(Path(editor_state.get(state.UPLOADS_DIR) or "/nonexistent"))


def music_paths(editor_state: Any) -> list[str]:
    return [str(p) for p in uploads(editor_state) if p.suffix.lower() in AUDIO_EXTENSIONS]


WatchVideo = Callable[[str, str, ToolContext], Awaitable[dict[str, Any]]]


def make_watch_video(
    settings: Settings,
    video_model: VideoModel,
    *,
    allowed_dirs: Callable[[ToolContext], list[Path]],
    brief: Callable[[ToolContext], str],
) -> WatchVideo:
    """The `watch_video` tool. Where it may read and what brief it judges against are
    passed in, so the editor can use its state and the critic its request."""

    async def watch_video(path: str, question: str, tool_context: ToolContext) -> dict[str, Any]:
        """Watch a video and report on it: a preview from render_preview, or an uploaded clip.

        Args:
            path: The `path` from render_preview, or an uploaded file's path.
            question: What to look for, e.g. "does the hook land?" or "how does it play?".
        """
        resolved = Path(path).expanduser().resolve()
        allowed = [settings.data_root_dir.resolve(), *allowed_dirs(tool_context)]
        if not resolved.is_file() or not any(resolved.is_relative_to(a) for a in allowed):
            return {"error": "pass a path from render_preview or list_uploads"}
        review = await asyncio.to_thread(
            video_model.generate,
            resolved,
            prompt("watch", BRIEF=brief(tool_context) or "(none)", QUESTION=question),
            PreviewReview,
        )
        return review.model_dump()

    return watch_video

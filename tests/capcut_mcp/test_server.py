"""End-to-end through the MCP protocol, with an in-memory client as an agent would use."""

import asyncio
import json
from pathlib import Path
from typing import Any

from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult, TextContent

from lasagnastack_agent.capcut_mcp.server import build_server
from lasagnastack_agent.common.settings import Settings

EXPECTED_TOOLS = {
    "list_catalog",
    "probe_media",
    "create_draft",
    "list_drafts",
    "get_draft",
    "add_clip",
    "update_clip",
    "move_clip",
    "remove_clip",
    "set_caption",
    "remove_caption",
    "add_overlay",
    "remove_overlay",
    "validate_draft",
    "save_draft",
}


class Session:
    """Collects (tool, arguments) calls and runs them in one MCP session."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def run(self, steps: list[tuple[str, dict[str, Any]]]) -> tuple[set[str], list[CallToolResult]]:
        async def go() -> tuple[set[str], list[CallToolResult]]:
            server = build_server(self.settings)
            async with create_connected_server_and_client_session(server._mcp_server) as client:
                tools = {tool.name for tool in (await client.list_tools()).tools}
                results = [await client.call_tool(name, args) for name, args in steps]
                return tools, results

        return asyncio.run(go())


def _json(result: CallToolResult) -> Any:
    assert not result.isError, _text(result)
    if result.structuredContent is not None:
        content = result.structuredContent
        return content.get("result", content)
    return json.loads(_text(result))


def _text(result: CallToolResult) -> str:
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


def test_build_a_reel_end_to_end(settings: Settings, landscape: Path, portrait: Path) -> None:
    _, (created,) = Session(settings).run([("create_draft", {"name": "Test Reel"})])
    draft_id = _json(created)["draft_id"]

    tools, results = Session(settings).run(
        [
            ("probe_media", {"path": str(portrait)}),
            (
                "add_clip",
                {
                    "draft_id": draft_id,
                    "source_path": str(landscape),
                    "source_start_s": 0,
                    "source_end_s": 2,
                    "crop_mode": "right_third",
                    "transition_out": "dissolve",
                },
            ),
            (
                "add_clip",
                {
                    "draft_id": draft_id,
                    "source_path": str(portrait),
                    "source_start_s": 0,
                    "source_end_s": 1,
                    "index": 0,
                },
            ),
        ]
    )
    assert tools == EXPECTED_TOOLS
    probe = _json(results[0])
    assert (probe["width"], probe["height"]) == (1080, 1920)
    clips = _json(results[2])["clips"]
    assert [clip["source"] for clip in clips] == [str(portrait), str(landscape)]
    assert clips[1]["timeline_start_s"] == 1.0

    landscape_id = clips[1]["clip_id"]
    _, results = Session(settings).run(
        [
            ("update_clip", {"draft_id": draft_id, "clip_id": landscape_id, "speed": 2.0}),
            ("move_clip", {"draft_id": draft_id, "clip_id": landscape_id, "index": 0}),
            (
                "set_caption",
                {"draft_id": draft_id, "clip_id": landscape_id, "text": "Hi", "font": "anton"},
            ),
            ("add_overlay", {"draft_id": draft_id, "text": "TITLE", "start_s": 0, "end_s": 2}),
            ("validate_draft", {"draft_id": draft_id}),
            ("save_draft", {"draft_id": draft_id}),
            ("list_drafts", {}),
        ]
    )
    summary = _json(results[3])
    assert summary["duration_s"] == 2.0
    assert summary["clips"][0]["caption"]["end_s"] == 1.0  # Defaults to the clip's end.
    validation = _json(results[4])
    assert validation["ok"] is True
    saved = _json(results[5])
    assert saved["capcut_path"].startswith(str(settings.capcut_drafts_dir))
    assert Path(saved["capcut_path"], "draft_info.json").is_file()
    assert _json(results[6])[0]["last_saved_path"] == saved["capcut_path"]


def test_errors_come_back_as_tool_errors(settings: Settings, landscape: Path) -> None:
    _, (created,) = Session(settings).run([("create_draft", {"name": "Bad"})])
    draft_id = _json(created)["draft_id"]
    _, results = Session(settings).run(
        [
            ("get_draft", {"draft_id": "draft_00000000"}),
            ("probe_media", {"path": "/nope.txt"}),
            (
                "add_clip",
                {
                    "draft_id": draft_id,
                    "source_path": str(landscape),
                    "source_start_s": 2,
                    "source_end_s": 1,
                },
            ),
            ("save_draft", {"draft_id": draft_id}),
            ("set_caption", {"draft_id": draft_id, "clip_id": "clip_x", "text": "x"}),
        ]
    )
    assert all(result.isError for result in results)
    assert "no draft" in _text(results[0])
    assert "not an .mp4" in _text(results[1])
    assert "must be after" in _text(results[2])
    assert "no clips" in _text(results[3])
    assert "no clip" in _text(results[4])

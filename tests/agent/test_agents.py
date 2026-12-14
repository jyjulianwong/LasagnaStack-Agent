"""The whole agent graph, offline: scripted LLM, canned video model, real MCP server."""

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from lasagnastack_agent.agent import agents
from lasagnastack_agent.agent.approval import ApprovalDecision, ApprovalRequest
from lasagnastack_agent.agent.run import run_reel
from lasagnastack_agent.common.settings import Settings
from tests.agent.fakes import FakeVideoModel, ScriptedLlm, Step


@pytest.fixture
def shoot(tmp_path: Path, landscape: Path, portrait: Path, still: Path, music: Path) -> Path:
    folder = tmp_path / "Hana Don"
    folder.mkdir()
    for source in (landscape, portrait, still, music):
        shutil.copy(source, folder / source.name)
    (folder / "brief.txt").write_text("Hana Don, Soho. Cosy, upbeat. Score 9/10.")
    (folder / "notes.md").write_text("ignored: not media, not the brief")
    return folder


def _clip(n: int) -> Any:
    return lambda r: {"draft_id": r["draft_id"], "clip_id": r["clips"][n]["clip_id"]}


def _scripts(shoot: Path, ids: list[str]) -> dict[str, list[Step]]:
    """`ids` fills with the draft id once the director creates it (see remember_draft)."""

    def add(name: str, start: float, end: float, **extra: Any) -> Step:
        return (
            "add_clip",
            lambda r: {
                "draft_id": r["draft_id"],
                "source_path": str(shoot / name),
                "source_start_s": start,
                "source_end_s": end,
                **extra,
            },
        )

    return {
        "director": [
            ("create_draft", lambda r: {"name": "Hana Don"}),
            add("landscape.mp4", 0, 2, crop_mode="right_third"),
            add("portrait.mp4", 0, 1.5),
            add("still.png", 0, 1, zoom_end=1.1),
            ("set_caption", lambda r: {**_clip(0)(r), "text": "Best don in Soho"}),
            (
                "add_overlay",
                lambda r: {"draft_id": r["draft_id"], "text": "HANA DON", "start_s": 0, "end_s": 3},
            ),
            ("validate_draft", lambda r: {"draft_id": r["draft_id"]}),
            "Hook on the pattern, build, close on the still.",
        ],
        "critic": [
            # Round 1: watch, fix, record.
            ("render_preview", lambda r: {"draft_id": ids[0], "width": 180}),
            ("watch_preview", lambda r: {"preview_path": r["path"]}),
            ("get_draft", lambda r: {"draft_id": ids[0]}),
            ("update_clip", lambda r: {**_clip(1)(r), "speed": 1.5}),
            ("record_review", lambda r: {"approved": False, "issues": ["sped up clip 2"]}),
            "Fixed the slow middle.",
            # Round 2: approve.
            ("record_review", lambda r: {"approved": True, "issues": []}),
            "Approved.",
            # After the human asks for changes: make them, approve.
            ("record_review", lambda r: {"approved": True, "issues": ["acted on notes"]}),
            "Notes done.",
        ],
        "stylist": [
            ("get_draft", lambda r: {"draft_id": ids[0]}),
            (
                "set_caption",
                lambda r: {
                    **_clip(0)(r),
                    "text": "Best don in Soho",
                    "font": "anton",
                    "border_color": "#000000",
                },
            ),
            ("update_clip", lambda r: {**_clip(0)(r), "transition_out": "dissolve"}),
            (
                "add_audio",
                lambda r: {
                    "draft_id": r["draft_id"],
                    "source_path": str(shoot / "music.mp3"),
                    "fade_out_s": 1,
                },
            ),
            ("save_draft", lambda r: {"draft_id": r["draft_id"]}),
            "Warm, punchy Anton captions.",
        ],
        "captioner": [json.dumps({"caption": "Hana Don is the real deal. #soho"})],
    }


MARKERS = {
    "director": "creative video director",
    "critic": "harsh but fair",
    "stylist": "motion designer",
    "captioner": "Instagram post caption",
}


def test_full_run_offline(settings: Settings, shoot: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    draft_ids: list[str] = []
    scripts = _scripts(shoot, draft_ids)
    llm = ScriptedLlm(
        model="fake-model", scripts=scripts, markers=MARKERS, position={}, requests=[]
    )
    video = FakeVideoModel()

    original = agents.remember_draft

    def spy(tool: Any, args: Any, tool_context: Any, tool_response: Any) -> Any:
        result = original(tool, args, tool_context, tool_response)
        if agents.DRAFT_ID in tool_context.state and not draft_ids:
            draft_ids.append(tool_context.state[agents.DRAFT_ID])
        return result

    asked: list[ApprovalRequest] = []

    async def reviewer(request: ApprovalRequest) -> ApprovalDecision:
        asked.append(request)
        if len(asked) == 1:
            return ApprovalDecision(decision="revise", feedback="Open on the still instead.")
        return ApprovalDecision(decision="approve")

    monkeypatch.setattr(agents, "remember_draft", spy)
    result = asyncio.run(
        run_reel(settings, shoot, video_model=video, model=llm, name="Hana Don", approve=reviewer)
    )

    # Every scripted step was used, in agent order.
    assert {agent: llm.position.get(agent, 0) for agent in scripts} == {
        agent: len(steps) for agent, steps in scripts.items()
    }
    assert video.calls == ["ClipAnalysis", "ClipAnalysis", "PreviewReview"]

    # The human saw a fresh preview twice, and their notes reached the critic.
    assert len(asked) == 2
    assert Path(asked[0].preview_path).is_file()
    assert asked[0].review_rounds == 2 and asked[0].issues_fixed == [["sped up clip 2"]]
    critic_prompts = [i for i in llm.instructions if "harsh but fair" in i]
    assert "Open on the still instead." in critic_prompts[-1]
    assert "Open on the still instead." not in critic_prompts[0]

    assert result.draft_id == draft_ids[0]
    assert result.saved_path and result.saved_path.startswith(str(settings.capcut_drafts_dir))
    assert result.post_caption == "Hana Don is the real deal. #soho"
    report = result.report
    assert report.review_rounds == 1  # Reset by the human's notes, then one more round.
    assert set(report.agents) >= {"footage", "director", "critic", "stylist", "captioner"}
    assert report.agents["director"].tool_calls == 7
    assert report.total_cost_usd == 0.0  # "fake-model" has no price.

    workspace = Path(result.workspace)
    inventories = json.loads((workspace / "inventories.json").read_text())
    assert sorted(i["media_type"] for i in inventories) == ["audio", "image", "video", "video"]
    clamped = [i for i in inventories if i["analysis"]][0]["analysis"]["segments"][0]
    assert clamped["end_s"] <= 3.0
    assert (workspace / "post_caption.txt").read_text().startswith("Hana Don")
    assert (workspace / "report.json").is_file()
    assert (workspace / "events.jsonl").stat().st_size > 0

    spec = json.loads(
        (settings.data_root_dir / "drafts" / result.draft_id / "draft.json").read_text()
    )
    assert spec["clips"][1]["speed"] == 1.5  # The critic's fix.
    assert spec["clips"][0]["transition_out"] == "dissolve"  # The stylist's.
    assert spec["clips"][0]["caption"]["style"]["font"] == "anton"
    assert len(spec["audio"]) == 1


def test_prompts_fill_every_token() -> None:
    for name, tokens in {
        "director": ["SKILL", "BRIEF", "FOOTAGE", "DRAFT_NAME", "DRAFT_ID"],
        "critic": [
            "SKILL",
            "BRIEF",
            "FOOTAGE",
            "DRAFT_ID",
            "ROUND",
            "MAX_ROUNDS",
            "PREVIOUS_ISSUES",
            "HUMAN_FEEDBACK",
        ],
        "stylist": ["SKILL", "BRIEF", "DRAFT_ID", "MUSIC", "FOOTAGE"],
        "captioner": ["SKILL", "BRIEF", "EDIT", "FOOTAGE", "DRAFT_ID"],
        "watch": ["BRIEF"],
        "analyse": ["SOURCE", "DURATION", "SCENE_CUTS"],
    }.items():
        text = agents.prompt(name, **dict.fromkeys(tokens, "x"))
        assert "{{" not in text, name


def test_tool_filters_name_real_tools(settings: Settings) -> None:
    from lasagnastack_agent.capcut_mcp.server import build_server

    server = build_server(settings)
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    for tools in (agents.DIRECTOR_TOOLS, agents.CRITIC_TOOLS, agents.STYLIST_TOOLS):
        assert set(tools) <= names

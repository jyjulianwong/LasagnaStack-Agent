"""A whole conversation with the editor, offline: scripted LLM, canned video model, real
MCP server subprocesses, real ADK runner, AgentTool specialists and plugin."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from lasagnastack_agent.agent import contracts, delegation, toolkit
from lasagnastack_agent.agent import state as keys
from lasagnastack_agent.agent.chat import ChatEngine, TurnItem
from lasagnastack_agent.common.settings import Settings
from tests.agent.fakes import FakeVideoModel, ScriptedLlm, Step

MARKERS = {
    "editor": "You are LasagnaStack, a short-form video editor",
    "director": "creative video director",
    "critic": "harsh but fair",
    "stylist": "motion designer",
    "captioner": "You are writing the Instagram post caption",
}


def _scripts(shoot: Path, ids: list[str]) -> dict[str, list[Step]]:
    """`ids` fills with the draft id once the director creates it."""

    def clip(n: int) -> Any:
        return lambda r: {"draft_id": r["draft_id"], "clip_id": r["clips"][n]["clip_id"]}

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
        "editor": [
            # Turn 1: "make me a reel".
            (
                "set_brief",
                lambda r: {"brief": "Hana Don, Soho. Cosy, upbeat.", "project_name": "Hana Don"},
            ),
            ("list_uploads", lambda r: {}),
            ("analyse_footage", lambda r: {}),
            ("director", lambda r: {"task": "First cut, cosy and upbeat."}),
            ("critic", lambda r: {"task": "Review the first cut."}),
            (
                "offer_choices",
                lambda r: {"question": "Which title?", "options": ["HANA DON", "Soho's best don"]},
            ),
            "Here's a first cut. Which title do you like?",
            # Turn 2: the creator picks a title; the editor adds it itself.
            (
                "add_overlay",
                lambda r: {"draft_id": ids[0], "text": "Soho's best don", "start_s": 0, "end_s": 2},
            ),
            "Added the title over the opening.",
            # Turn 3: "finish it".
            ("stylist", lambda r: {"task": "Warm and punchy."}),
            ("captioner", lambda r: {"task": "Write the caption."}),
            "Saved to CapCut. Here's your caption: Hana Don is the real deal.",
        ],
        "director": [
            ("create_draft", lambda r: {"name": "Hana Don"}),
            add("landscape.mp4", 0, 2, crop_mode="right_third"),
            add("portrait.mp4", 0, 1.5),
            add("still.png", 0, 1, zoom_end=1.1),
            ("set_caption", lambda r: {**clip(0)(r), "text": "Best don in Soho"}),
            ("validate_draft", lambda r: {"draft_id": r["draft_id"]}),
            "Hook on the pattern, build, close on the still.",
        ],
        "critic": [
            ("render_preview", lambda r: {"draft_id": ids[0], "width": 180}),
            ("watch_video", lambda r: {"path": r["path"], "question": "How does it play?"}),
            ("get_draft", lambda r: {"draft_id": ids[0]}),
            ("update_clip", lambda r: {**clip(1)(r), "speed": 1.5}),
            "Sped up clip 2.",
        ],
        "stylist": [
            ("get_draft", lambda r: {"draft_id": ids[0]}),
            (
                "set_caption",
                lambda r: {
                    **clip(0)(r),
                    "text": "Best don in Soho",
                    "font": "anton",
                    "border_color": "#000000",
                },
            ),
            ("update_clip", lambda r: {**clip(0)(r), "transition_out": "dissolve"}),
            (
                "add_audio",
                lambda r: {
                    "draft_id": r["draft_id"],
                    "source_path": str(shoot / "music.mp3"),
                    "fade_out_s": 1,
                },
            ),
            ("save_draft", lambda r: {"draft_id": r["draft_id"]}),
            "Anton captions, a dissolve, and the music.",
        ],
        "captioner": [json.dumps({"caption": "Hana Don is the real deal. #soho"})],
    }


async def _say(engine: ChatEngine, session_id: str, text: str) -> list[TurnItem]:
    return [item async for item in engine.send(session_id, text)]


def test_conversation_offline(
    settings: Settings, shoot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids: list[str] = []
    original = contracts.apply_result

    def spy(editor_state: Any, result: Any) -> None:
        original(editor_state, result)
        if keys.DRAFT_ID in editor_state and not ids:
            ids.append(editor_state.get(keys.DRAFT_ID))

    monkeypatch.setattr(contracts, "apply_result", spy)

    wire: list[tuple[str, str, str]] = []  # (specialist, request message, reply message)
    original_call = delegation.AdkTransport.call

    async def record(self: Any, name: str, request: str, tool_context: Any) -> str:
        reply = await original_call(self, name, request, tool_context)
        wire.append((name, request, reply))
        return reply

    monkeypatch.setattr(delegation.AdkTransport, "call", record)
    scripts = _scripts(shoot, ids)
    llm = ScriptedLlm(
        model="fake-model", scripts=scripts, markers=MARKERS, position={}, requests=[]
    )
    video = FakeVideoModel()

    async def conversation() -> tuple[list[list[TurnItem]], dict[str, Any], ChatEngine, str]:
        engine = ChatEngine(settings, video_model=video, model=llm)
        try:
            session_id = await engine.new_session(uploads_dir=shoot, skill="Always say 'don'.")
            turns = [
                await _say(
                    engine, session_id, "Here's my Hana Don shoot. Make me a reel, cosy and upbeat."
                ),
                await _say(engine, session_id, "Soho's best don"),
                await _say(engine, session_id, "Love it. Finish it off."),
            ]
            return turns, await engine.state(session_id), engine, session_id
        finally:
            await engine.close()

    turns, state, engine, session_id = asyncio.run(conversation())

    # Every scripted step was used.
    assert {a: llm.position.get(a, 0) for a in scripts} == {a: len(s) for a, s in scripts.items()}
    assert video.calls == ["ClipAnalysis", "ClipAnalysis", "PreviewReview"]

    first, second, third = turns
    assert [i.text for i in first if i.kind == "message"] == [
        "Here's a first cut. Which title do you like?"
    ]
    (choices,) = [i for i in first if i.kind == "choices"]
    assert choices.options == ["HANA DON", "Soho's best don"]
    activity = [i.text for i in first if i.kind == "activity"]
    assert "Director is cutting the reel" in activity
    assert "Director: add clip" in activity  # Nested specialist calls are visible too.
    assert "Critic: update clip" in activity
    assert not any(i.kind == "error" for turn in turns for i in turn)
    assert [i.text for i in second if i.kind == "message"] == ["Added the title over the opening."]

    # The draft carried through the conversation: critic, editor and stylist all edited it.
    spec = json.loads((settings.data_root_dir / "drafts" / ids[0] / "draft.json").read_text())
    assert spec["clips"][1]["speed"] == 1.5
    assert spec["overlays"][0]["text"] == "Soho's best don"
    assert spec["clips"][0]["caption"]["style"]["font"] == "anton"
    assert len(spec["audio"]) == 1
    assert state[keys.SAVED_PATH].startswith(str(settings.capcut_drafts_dir))
    assert state[keys.POST_CAPTION] == {"caption": "Hana Don is the real deal. #soho"}
    assert state[keys.BRIEF].startswith("Hana Don")
    assert any("Saved to CapCut" in i.text for i in third if i.kind == "message")

    # The editor's instruction reflects where things stand.
    editor_prompts = [i for i in llm.instructions if MARKERS["editor"] in i]
    assert "Footage analysed: no" in editor_prompts[0]
    assert "Footage analysed: yes" in editor_prompts[-1]
    assert "landscape.mp4" in editor_prompts[0] and "notes.txt" not in editor_prompts[0]

    # The wire: exactly four delegations, each a request and a result that match the contract.
    assert [name for name, _, _ in wire] == ["director", "critic", "stylist", "captioner"]
    requests = {name: contracts.decode_request(name, req) for name, req, _ in wire}
    results = {name: contracts.decode_result(name, reply) for name, _, reply in wire}

    director_req = requests["director"]
    assert isinstance(director_req, contracts.DirectorRequest)
    assert director_req.task == "First cut, cosy and upbeat."
    assert director_req.context.brief.startswith("Hana Don")
    assert director_req.context.project_name == "Hana Don"
    assert director_req.context.skill == "Always say 'don'."
    assert director_req.context.draft_id is None  # No draft until the director makes one.
    assert {Path(f.source_path).name for f in director_req.footage} >= {
        "landscape.mp4",
        "still.png",
    }

    critic_req = requests["critic"]
    assert isinstance(critic_req, contracts.CriticRequest)
    assert critic_req.context.draft_id == ids[0]
    assert critic_req.max_rounds == settings.review_max_rounds

    stylist_req = requests["stylist"]
    assert isinstance(stylist_req, contracts.StylistRequest)
    assert [Path(m).name for m in stylist_req.music] == ["music.mp3"]

    captioner_req = requests["captioner"]
    assert isinstance(captioner_req, contracts.CaptionerRequest)
    assert captioner_req.timeline["draft_id"] == ids[0]
    assert captioner_req.timeline["clips"]

    director_res = results["director"]
    assert isinstance(director_res, contracts.EditResult)
    assert director_res.summary == "Hook on the pattern, build, close on the still."
    assert director_res.draft and director_res.draft.draft_id == ids[0]
    assert len(director_res.draft.timeline["clips"]) == 3
    assert director_res.draft.saved_path is None  # The director doesn't save.
    stylist_res = results["stylist"]
    assert isinstance(stylist_res, contracts.EditResult)
    assert stylist_res.draft and stylist_res.draft.saved_path
    assert stylist_res.draft.saved_path.startswith(str(settings.capcut_drafts_dir))
    assert results["captioner"] == contracts.CaptionerResult(
        caption="Hana Don is the real deal. #soho"
    )

    # Each specialist's prompt was built from its request (the skill, set only on the
    # editor's state, reached all four through it), and its model's user message is just
    # the task, not the request document.
    for name in ("director", "critic", "stylist", "captioner"):
        specialist_prompts = [i for i in llm.instructions if MARKERS[name] in i]
        assert specialist_prompts and all("Always say 'don'." in p for p in specialist_prompts)
        assert not any(m.startswith("{") for m in llm.first_messages[name]), name
    assert set(llm.first_messages["director"]) == {"First cut, cosy and upbeat."}
    assert set(llm.first_messages["captioner"]) == {"Write the caption."}

    report = engine.reports[session_id]
    assert report.turns == 3
    assert set(report.agents) >= {"editor", "director", "critic", "stylist", "captioner"}
    assert report.agents["director"].tool_calls == 6
    report_file = json.loads((engine.session_dir(session_id) / "report.json").read_text())
    assert report_file["turns"] == 3


def test_prompts_fill_every_token() -> None:
    for name, tokens in {
        "editor": [
            "UPLOADS", "ANALYSED", "BRIEF", "DRAFT_NAME", "SKILL", "DRAFT_ID", "SAVED", "TIMELINE",
            "FOOTAGE", "MAX_ROUNDS",
        ],
        "director": ["SKILL", "BRIEF", "FOOTAGE", "DRAFT_NAME", "DRAFT_ID"],
        "critic": ["SKILL", "BRIEF", "FOOTAGE", "DRAFT_ID", "MAX_ROUNDS"],
        "stylist": ["SKILL", "BRIEF", "DRAFT_ID", "MUSIC", "FOOTAGE"],
        "captioner": ["SKILL", "BRIEF", "EDIT", "FOOTAGE", "DRAFT_ID"],
        "watch": ["BRIEF", "QUESTION"],
        "analyse": ["SOURCE", "DURATION", "SCENE_CUTS"],
    }.items():  # fmt: skip
        text = toolkit.prompt(name, **dict.fromkeys(tokens, "x"))
        assert "{{" not in text, name


def test_tool_filters_name_real_tools(settings: Settings) -> None:
    from lasagnastack_agent.capcut_mcp.server import build_server

    server = build_server(settings)
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    for tools in (
        toolkit.DIRECTOR_TOOLS,
        toolkit.CRITIC_TOOLS,
        toolkit.STYLIST_TOOLS,
        toolkit.EDITOR_TOOLS,
    ):
        assert set(tools) <= names

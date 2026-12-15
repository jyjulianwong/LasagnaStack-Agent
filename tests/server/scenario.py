"""A scripted conversation for the web app, played by the real ChatEngine with a fake LLM.

Used by the HTTP tests and, via `python -m tests.server.scenario PORT`, as the backend of
the frontend's Playwright test: the real web app, ADK runner, specialists and CapCut
MCP server, with only Gemini replaced.

    1. "Make me a reel" (+ uploads)  -> brief, analysis, director's cut, a title choice
    2. a title button                -> the editor adds it as an overlay
    3. "Slow the second clip down"   -> the editor edits the clip itself
"""

from typing import Any

from lasagnastack_agent.agent.chat import ChatEngine
from lasagnastack_agent.common.settings import Settings
from tests.agent.fakes import FakeVideoModel, ScriptedLlm, Step

MARKERS = {
    "editor": "You are LasagnaStack, a short-form video editor",
    "director": "creative video director",
}
TITLES = ["HANA DON", "Soho's best don"]


def scripts() -> dict[str, list[Step]]:
    seen: dict[str, Any] = {"videos": [], "draft_id": None}

    def remember_videos(r: dict[str, Any]) -> dict[str, Any]:
        seen["videos"] = [f["path"] for f in r["files"] if f["type"] == "video"]
        return {"request": "A first cut, cosy and upbeat."}

    def add(n: int) -> Step:
        def args(r: dict[str, Any]) -> dict[str, Any]:
            seen["draft_id"] = r["draft_id"]
            return {
                "draft_id": r["draft_id"],
                "source_path": seen["videos"][n],
                "source_start_s": 0,
                "source_end_s": 1.5,
            }

        return ("add_clip", args)

    def first_clip(r: dict[str, Any]) -> dict[str, Any]:
        return {
            "draft_id": r["draft_id"],
            "clip_id": r["clips"][0]["clip_id"],
            "text": "Best don in Soho",
        }

    return {
        "editor": [
            (
                "set_brief",
                lambda r: {"brief": "Hana Don, Soho. Cosy, upbeat.", "project_name": "Hana Don"},
            ),
            ("analyse_footage", lambda r: {}),
            ("director", remember_videos),
            ("offer_choices", lambda r: {"question": "Which title?", "options": TITLES}),
            "Here's a **first cut**: two clips, hook first. Which title do you like?",
            (
                "add_overlay",
                lambda r: {
                    "draft_id": seen["draft_id"],
                    "text": TITLES[1],
                    "start_s": 0,
                    "end_s": 2,
                },
            ),
            "Added *Soho's best don* over the opening.",
            ("get_draft", lambda r: {"draft_id": seen["draft_id"]}),
            (
                "update_clip",
                lambda r: {
                    "draft_id": r["draft_id"],
                    "clip_id": r["clips"][1]["clip_id"],
                    "speed": 0.5,
                },
            ),
            "Done: the second clip now plays at half speed.",
        ],
        "director": [
            ("create_draft", lambda r: {"name": "Hana Don"}),
            add(0),
            add(1),
            ("set_caption", first_clip),
            "Hook first, then the bite.",
        ],
    }


def engine(settings: Settings) -> ChatEngine:
    llm = ScriptedLlm(
        model="fake-model", scripts=scripts(), markers=MARKERS, position={}, requests=[]
    )
    return ChatEngine(settings, video_model=FakeVideoModel(), model=llm)


if __name__ == "__main__":
    import sys
    import tempfile
    from pathlib import Path

    import uvicorn

    from lasagnastack_agent.server.app import create_app

    root = Path(tempfile.mkdtemp())
    (root / "capcut").mkdir()
    test_settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_root_dir=root / "data",
        capcut_drafts_dir=root / "capcut",
    )
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8299
    uvicorn.run(create_app(test_settings, engine(test_settings)), host="127.0.0.1", port=port)

"""`lasagnastack-agent`: talk to the editor from a terminal, or score its output.

    lasagnastack-agent chat [./my_clips/] [--skill skill.md]
    lasagnastack-agent make ./my_clips/ [--skill skill.md] [--name "Hana Don"]
    lasagnastack-agent eval CANDIDATE REFERENCE
    lasagnastack-agent serve-specialist {director,critic,stylist,captioner} [--port N]

`chat` is the same conversation as the web app, in a terminal; the clips folder, if
given, is what the editor sees as uploaded. `make` is one message to the same editor
("make, style and save the reel, don't ask me anything"), for LasagnaStack v1's input
folder: the clips plus one brief .txt. `eval` compares two CapCut draft folders, or a
draft spec JSON and a CapCut folder. `serve-specialist` runs one specialist as an A2A
server (see a2a_server.py); point the editor at it with LSA_REMOTE_SPECIALISTS.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from lasagnastack_agent.agent import footage, providers
from lasagnastack_agent.agent import state as keys
from lasagnastack_agent.agent.a2a_server import DEFAULT_PORTS
from lasagnastack_agent.agent.chat import ChatEngine
from lasagnastack_agent.agent.evals import score
from lasagnastack_agent.agent.launcher import managed_specialists
from lasagnastack_agent.capcut_mcp.importer import import_draft
from lasagnastack_agent.capcut_mcp.models import DraftSpec
from lasagnastack_agent.common.logging import configure_logging
from lasagnastack_agent.common.settings import Settings, get_settings

MAKE_REQUEST = (
    "Make the reel from my uploaded footage, following the brief. Get the critic to review "
    "it, then style it, save it to CapCut and write the post caption. Don't ask me anything: "
    "use your judgement, and finish with the caption."
)


def _load(path: Path) -> DraftSpec:
    """A draft spec (draft.json, or a drafts/<id> folder) or a CapCut draft folder."""
    if path.is_file():
        return DraftSpec.model_validate_json(path.read_text(encoding="utf-8"))
    if (path / "draft.json").is_file():
        return DraftSpec.model_validate_json((path / "draft.json").read_text(encoding="utf-8"))
    return import_draft(path)


async def _turn(engine: ChatEngine, session_id: str, text: str) -> None:
    """Sends one message and prints the reply as it streams, activity on stderr."""
    streamed = False
    async for item in engine.send(session_id, text):
        if item.kind == "activity":
            print(f"  · {item.text}", file=sys.stderr)
        elif item.kind == "choices":
            for n, option in enumerate(item.options, start=1):
                print(f"  {n}. {option}")
        elif item.kind == "delta":
            print(item.text, end="", flush=True)
            streamed = True
        elif item.kind == "message":
            print(("\n" if streamed else item.text + "\n"), end="")
            streamed = False
        elif item.kind == "error":
            print(f"\n[error] {item.text}", file=sys.stderr)


async def _chat(settings: Settings, clips_dir: Path | None, skill: str) -> None:
    engine = ChatEngine(settings)
    try:
        session_id = await engine.new_session(uploads_dir=clips_dir, skill=skill)
        print(f"Session {session_id}. Type your message; an empty line or Ctrl-D quits.")
        if clips_dir is None:
            print(f"Put your clips in {engine.uploads_dir(session_id)} and say so.")
        while True:
            try:
                text = await asyncio.to_thread(input, "\nyou> ")
            except EOFError:
                break
            if not text.strip():
                break
            print("editor> ", end="", flush=True)
            await _turn(engine, session_id, text)
    finally:
        await engine.close()


async def _make(settings: Settings, clips_dir: Path, name: str, skill: str) -> int:
    engine = ChatEngine(settings)
    try:
        session_id = await engine.new_session(
            uploads_dir=clips_dir,
            brief=footage.find_brief(clips_dir),
            name=name or clips_dir.name,
            skill=skill,
        )
        await _turn(engine, session_id, MAKE_REQUEST)
        state = await engine.state(session_id)
    finally:
        await engine.close()
    report = engine.reports[session_id]
    print(
        json.dumps(
            {
                "session": str(engine.session_dir(session_id)),
                "draft_id": state.get(keys.DRAFT_ID),
                "saved_path": state.get(keys.SAVED_PATH),
                "seconds": report.seconds,
                "total_cost_usd": report.total_cost_usd,
            },
            indent=2,
        ),
        file=sys.stderr,
    )
    return 0 if state.get(keys.SAVED_PATH) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lasagnastack-agent")
    commands = parser.add_subparsers(dest="command", required=True)
    chat = commands.add_parser("chat", help="Talk to the editor.")
    chat.add_argument("clips_dir", type=Path, nargs="?", help="Folder of clips to start with.")
    chat.add_argument("--skill", type=Path, help="Account skill Markdown file.")
    make = commands.add_parser("make", help="One-shot: clips + brief.txt to a saved draft.")
    make.add_argument("clips_dir", type=Path)
    make.add_argument("--skill", type=Path, help="Account skill Markdown file.")
    make.add_argument("--name", default="", help="Project name (default: the folder's name).")
    evaluate = commands.add_parser("eval", help="Score a draft against a hand-edited reference.")
    evaluate.add_argument("candidate", type=Path)
    evaluate.add_argument("reference", type=Path)
    serve = commands.add_parser("serve-specialist", help="Run one specialist as an A2A server.")
    serve.add_argument("name", choices=sorted(DEFAULT_PORTS))
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, help="Default: 8301-8304 by specialist.")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)

    if args.command == "eval":
        print(score(_load(args.candidate), _load(args.reference)).model_dump_json(indent=2))
        return 0
    try:
        providers.check_video_model(settings)
        missing = providers.missing_keys(settings)
    except ValueError as exc:
        parser.error(str(exc))
    if missing:
        parser.error(f"set {' and '.join(missing)} (in .env) for the configured models first")
    if args.command == "serve-specialist":
        from lasagnastack_agent.agent.a2a_server import serve as serve_specialist

        serve_specialist(args.name, settings, args.host, args.port or DEFAULT_PORTS[args.name])
        return 0
    skill = args.skill.read_text(encoding="utf-8") if args.skill else ""
    clips = args.clips_dir.expanduser().resolve() if args.clips_dir else None
    with managed_specialists(settings) as effective:
        if args.command == "chat":
            asyncio.run(_chat(effective, clips, skill))
            return 0
        assert clips is not None
        return asyncio.run(_make(effective, clips, args.name, skill))


if __name__ == "__main__":
    sys.exit(main())

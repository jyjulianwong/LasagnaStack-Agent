"""`lasagnastack-agent`: run the agents from a terminal, and score their output.

    lasagnastack-agent make ./my_clips/ [--skill skill.md] [--name "Hana Don"] [--review]
    lasagnastack-agent eval CANDIDATE REFERENCE

`make` takes the same input folder as LasagnaStack v1: the clips plus one brief .txt
(and, new, optional stills and a music file). `eval` compares two CapCut draft folders,
or a draft spec JSON and a CapCut folder.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from google.adk.events import Event

from lasagnastack_agent.agent.approval import ApprovalDecision, ApprovalRequest
from lasagnastack_agent.agent.evals import score
from lasagnastack_agent.agent.run import run_reel, step_name
from lasagnastack_agent.capcut_mcp.importer import import_draft
from lasagnastack_agent.capcut_mcp.models import DraftSpec
from lasagnastack_agent.common.logging import configure_logging
from lasagnastack_agent.common.settings import get_settings


def _load(path: Path) -> DraftSpec:
    """A draft spec (draft.json, or a drafts/<id> folder) or a CapCut draft folder."""
    if path.is_file():
        return DraftSpec.model_validate_json(path.read_text(encoding="utf-8"))
    if (path / "draft.json").is_file():
        return DraftSpec.model_validate_json((path / "draft.json").read_text(encoding="utf-8"))
    return import_draft(path)


def _progress(event: Event) -> None:
    """One line per agent step on stderr: who did what."""
    step = step_name(event)
    for call in event.get_function_calls():
        print(f"  [{step}] {call.name}", file=sys.stderr)
    if isinstance(event.output, str):
        print(f"[{step}] {event.output[:300]}", file=sys.stderr)
    elif event.content and event.content.parts and not event.get_function_calls():
        text = "".join(part.text or "" for part in event.content.parts).strip()
        if text and not event.partial and not event.get_function_responses():
            print(f"[{step}] {text[:300]}", file=sys.stderr)


async def _ask_in_terminal(request: ApprovalRequest) -> ApprovalDecision:
    """--review: show the cut, then approve it or send notes back to the critic."""
    print(
        f"\nCut ready for review: {request.clip_count} clips, {request.duration_s:.1f}s, "
        f"after {request.review_rounds} review round(s).\nPreview: {request.preview_path}",
        file=sys.stderr,
    )
    for round_number, issues in enumerate(request.issues_fixed, start=1):
        print(f"  round {round_number} fixed: {'; '.join(issues)}", file=sys.stderr)
    answer = await asyncio.to_thread(input, "Approve? [Y]es, or type notes for changes: ")
    if answer.strip().lower() in ("", "y", "yes"):
        return ApprovalDecision(decision="approve")
    return ApprovalDecision(decision="revise", feedback=answer.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lasagnastack-agent")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("make", help="Edit a folder of clips into a CapCut draft.")
    make.add_argument("clips_dir", type=Path)
    make.add_argument("--skill", type=Path, help="Account skill Markdown file.")
    make.add_argument("--name", help="Project name (default: the folder's name).")
    make.add_argument(
        "--review", action="store_true", help="Approve the cut (or send notes) before styling."
    )
    evaluate = commands.add_parser("eval", help="Score a draft against a hand-edited reference.")
    evaluate.add_argument("candidate", type=Path)
    evaluate.add_argument("reference", type=Path)
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)

    if args.command == "eval":
        print(score(_load(args.candidate), _load(args.reference)).model_dump_json(indent=2))
        return 0

    if not settings.gemini_api_key:
        parser.error("set LSA_GEMINI_API_KEY (in .env) first")
    result = asyncio.run(
        run_reel(
            settings,
            args.clips_dir,
            skill_path=args.skill,
            name=args.name,
            on_event=_progress,
            approve=_ask_in_terminal if args.review else None,
        )
    )
    print(
        json.dumps(
            {
                "draft_id": result.draft_id,
                "saved_path": result.saved_path,
                "workspace": result.workspace,
                "seconds": result.report.seconds,
                "review_rounds": result.report.review_rounds,
                "total_cost_usd": result.report.total_cost_usd,
            },
            indent=2,
        )
    )
    if result.post_caption:
        print("\n" + result.post_caption)
    return 0 if result.saved_path else 1


if __name__ == "__main__":
    sys.exit(main())

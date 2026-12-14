"""A2UI v1.0 messages for the three surfaces the frontend renders.

    progress  what the agents are doing, live
    review    the human approval card: preview video, what the critic fixed, notes
              field, Approve / Request changes (approval.py)
    result    where the draft was saved, the final preview, the post caption

Each surface's root is a Column: the frontend draws the panel around it.

The UI is generated here from templates, not by an LLM: these surfaces are the same
every run, and a model writing them would add cost and a way to fail without adding
anything. A2UI is still the contract, so the frontend renders whatever arrives with
the stock `@a2ui/react` renderer and basic catalog, and button presses come back as
standard A2UI actions.
"""

from pathlib import Path
from typing import Any

VERSION = "1.0"
CATALOG_ID = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"

PROGRESS, REVIEW, RESULT = "progress", "review", "result"
APPROVE_ACTION, REVISE_ACTION = "approve_cut", "revise_cut"

Message = dict[str, Any]


def _create(surface_id: str, send_data_model: bool = False) -> Message:
    body: dict[str, Any] = {"surfaceId": surface_id, "catalogId": CATALOG_ID}
    if send_data_model:
        body["sendDataModel"] = True
    return {"version": VERSION, "createSurface": body}


def _components(surface_id: str, components: list[dict[str, Any]]) -> Message:
    return {
        "version": VERSION,
        "updateComponents": {"surfaceId": surface_id, "components": components},
    }


def _data(surface_id: str, value: dict[str, Any]) -> Message:
    return {
        "version": VERSION,
        "updateDataModel": {"surfaceId": surface_id, "path": "/", "value": value},
    }


def delete(surface_id: str) -> Message:
    return {"version": VERSION, "deleteSurface": {"surfaceId": surface_id}}


def _text(id_: str, text: Any, variant: str = "body") -> dict[str, Any]:
    return {"id": id_, "component": "Text", "text": text, "variant": variant}


def _heading(id_: str, text: str, level: int = 3) -> dict[str, Any]:
    """v1.0 Text has only body/caption variants; headings are Markdown."""
    return _text(id_, f"{'#' * level} {text}")


def _bind(path: str) -> dict[str, str]:
    return {"@path": path}


def progress(title: str, status: str, steps: list[str], first: bool = False) -> list[Message]:
    """The live log. Components are sent once; later calls only update the data."""
    data = _data(
        PROGRESS,
        {
            "title": f"### {title}",
            "status": status,
            "log": "\n".join(f"- {s}" for s in steps) or "-",
        },
    )
    if not first:
        return [data]
    return [
        _create(PROGRESS),
        _components(
            PROGRESS,
            [
                {"id": "root", "component": "Column", "children": ["title", "status", "log"]},
                _text("title", _bind("/title")),
                _text("status", _bind("/status"), "caption"),
                _text("log", _bind("/log")),
            ],
        ),
        data,
    ]


def review(
    preview_url: str, duration_s: float, clip_count: int, rounds: int, issues: list[list[str]]
) -> list[Message]:
    fixed = "\n".join(
        f"- Round {n}: {'; '.join(round_)}" for n, round_ in enumerate(issues, start=1)
    )
    summary = (
        f"{clip_count} clips, {duration_s:.1f}s, after {rounds} review round(s) by the critic."
        + (f"\n\n**What the critic fixed**\n{fixed}" if fixed else "")
    )
    return [
        _create(REVIEW, send_data_model=True),
        _components(
            REVIEW,
            [
                {
                    "id": "root",
                    "component": "Column",
                    "children": ["heading", "summary", "video", "notes", "buttons"],
                },
                _heading("heading", "Review the cut"),
                _text("summary", _bind("/summary")),
                {"id": "video", "component": "Video", "url": _bind("/previewUrl")},
                {
                    "id": "notes",
                    "component": "TextField",
                    "label": "Notes for the editor (only needed to request changes)",
                    "value": _bind("/feedback"),
                    "variant": "longText",
                },
                {"id": "buttons", "component": "Row", "children": ["approve", "revise"]},
                {
                    "id": "approve",
                    "component": "Button",
                    "variant": "primary",
                    "child": "approve_label",
                    "action": {"event": {"name": APPROVE_ACTION}},
                },
                _text("approve_label", "Approve and style it"),
                {
                    "id": "revise",
                    "component": "Button",
                    "child": "revise_label",
                    "action": {
                        "event": {
                            "name": REVISE_ACTION,
                            "context": {"feedback": _bind("/feedback")},
                        }
                    },
                },
                _text("revise_label", "Request changes"),
            ],
        ),
        _data(REVIEW, {"summary": summary, "previewUrl": preview_url, "feedback": ""}),
    ]


def result(saved_path: str | None, preview_url: str | None, caption: str | None) -> list[Message]:
    children = ["heading", "saved"]
    components: list[dict[str, Any]] = [
        _heading("heading", "Done" if saved_path else "Finished without saving"),
        _text(
            "saved",
            f"Saved to CapCut as **{Path(saved_path).name}**. Open CapCut Desktop to find it "
            "on the home screen."
            if saved_path
            else "The stylist didn't save the draft. Check the run's events.jsonl.",
        ),
    ]
    if preview_url:
        children.append("video")
        components.append({"id": "video", "component": "Video", "url": preview_url})
    if caption:
        children += ["caption_heading", "caption"]
        components += [_heading("caption_heading", "Post caption", 4), _text("caption", caption)]
    return [
        _create(RESULT),
        _components(
            RESULT,
            [
                {"id": "root", "component": "Column", "children": children},
                *components,
            ],
        ),
    ]


def failure(message: str) -> list[Message]:
    return [
        _create(RESULT),
        _components(
            RESULT,
            [
                {"id": "root", "component": "Column", "children": ["heading", "error"]},
                _heading("heading", "The run failed"),
                _text("error", message),
            ],
        ),
    ]

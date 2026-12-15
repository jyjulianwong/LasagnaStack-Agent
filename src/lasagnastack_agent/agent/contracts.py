"""The contract between the editor and its specialists. Everything that crosses that line.

The editor owns the conversation's global state (`state.py`). A specialist owns nothing
of it: it is handed a typed **request**, does its job with its own tools, and hands back
a typed **result**. This module is the only place that says

- what a request and a result contain (the models),
- what a specialist is for and what must be true before calling it (`CONTRACTS`),
- how they travel (`encode` / `decode_*`: one JSON document as the message text),
- how the editor's state becomes a request (`build_request`) and how a result changes
  the editor's state (`apply_result`).

It imports no ADK, so it holds for any transport: an in-process call today, an A2A
message to a specialist running elsewhere tomorrow. The specialist side
(`specialists.py`) and the editor side (`delegation.py`) both depend on this module and
never on each other's internals.

Rules the contract keeps:

- A request carries everything the specialist needs and nothing the editor's state could
  be read for instead. The timeline is the exception that proves the rule: the MCP
  server's draft is the source of truth, so a request names the `draft_id` and the
  specialist calls `get_draft`; only the captioner, which has no tools, gets a copy.
- A result says what the specialist did, and the editor decides what that changes.
  Specialists never write the editor's state.
- Adding a field is the way the contract grows; every field a transport must carry is a
  field on one of these models.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field, ValidationError

from lasagnastack_agent.agent import state
from lasagnastack_agent.agent.models import ClipInventory

SpecialistName = Literal["director", "critic", "stylist", "captioner"]


class ContractError(Exception):
    """A request can't be built, or a message doesn't match its contract."""


# --- Requests: editor -> specialist ---


class Context(BaseModel):
    """What every specialist is told about the conversation."""

    project_name: str = Field(description="Name shown in CapCut, e.g. 'Hana Don'.")
    brief: str = Field(description="Everything the creator has said about the shoot and edit.")
    skill: str = Field(description="The account's house style, Markdown. Empty if none.")
    draft_id: str | None = Field(description="The current draft, if there is one.")


class SpecialistRequest(BaseModel):
    task: str = Field(description="The editor's ask in words: wishes, notes, what to focus on.")
    context: Context


class DirectorRequest(SpecialistRequest):
    footage: list[ClipInventory]


class CriticRequest(SpecialistRequest):
    footage: list[ClipInventory]
    max_rounds: int = Field(ge=1, description="Most render-watch-fix rounds to spend.")


class StylistRequest(SpecialistRequest):
    music: list[str] = Field(description="Paths of uploaded audio the stylist may use.")


class CaptionerRequest(SpecialistRequest):
    footage: list[ClipInventory]
    timeline: dict[str, Any] = Field(description="The finished cut, as `get_draft` returns it.")


# --- Results: specialist -> editor ---


class DraftSnapshot(BaseModel):
    """The draft as the specialist left it, read off its own tool results."""

    draft_id: str
    timeline: dict[str, Any]
    saved_path: str | None = Field(
        default=None, description="Where CapCut has it, if the specialist saved it."
    )


class Usage(BaseModel):
    """What a specialist's own model and tool calls cost, so the editor can account for work
    done in another process (where its `TurnPlugin` can't see)."""

    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    tool_calls: int = 0


class EditResult(BaseModel):
    """Result of a specialist that edits the draft (director, critic, stylist)."""

    summary: str = Field(description="What it did and why, briefly; anything left undone.")
    draft: DraftSnapshot | None = Field(
        default=None, description="Absent if the specialist never touched a draft."
    )
    usage: Usage = Field(default_factory=Usage)


class CaptionerResult(BaseModel):
    """Also the captioner's structured model output: its reply is the result."""

    caption: str = Field(description="The full Instagram caption, ready to paste.")


SpecialistResult = EditResult | CaptionerResult


# --- The registry: what each specialist is, and when it may be called ---


@dataclass(frozen=True)
class Contract:
    name: SpecialistName
    description: str  # What the editor's model reads when choosing this tool.
    request: type[SpecialistRequest]
    result: type[EditResult] | type[CaptionerResult]
    needs_footage: bool = False  # Footage must have been analysed.
    needs_draft: bool = False  # A draft must exist.


CONTRACTS: dict[str, Contract] = {
    c.name: c
    for c in (
        Contract(
            name="director",
            description=(
                "Builds a complete cut of the reel from the analysed footage and the brief, in "
                "a new draft (or reworks the current one if asked). Put any specific wishes in "
                "the task."
            ),
            request=DirectorRequest,
            result=EditResult,
            needs_footage=True,
        ),
        Contract(
            name="critic",
            description=(
                "Reviews the current draft by rendering and watching it, and fixes what it "
                "finds. Put the creator's notes, if any, in the task: they come first."
            ),
            request=CriticRequest,
            result=EditResult,
            needs_footage=True,
            needs_draft=True,
        ),
        Contract(
            name="stylist",
            description=(
                "Styles the cut (fonts, colours, text animations, transitions, music) and saves "
                "it into CapCut. Put style wishes in the task."
            ),
            request=StylistRequest,
            result=EditResult,
            needs_draft=True,
        ),
        Contract(
            name="captioner",
            description="Writes the Instagram post caption for the finished reel.",
            request=CaptionerRequest,
            result=CaptionerResult,
            needs_footage=True,
            needs_draft=True,
        ),
    )
}


# --- On the wire: one JSON document as the message text ---


def encode(message: BaseModel) -> str:
    return message.model_dump_json()


def decode_request(name: str, text: str) -> SpecialistRequest:
    return _decode(CONTRACTS[name].request, name, "request", text)


def decode_result(name: str, text: str) -> EditResult | CaptionerResult:
    return _decode(CONTRACTS[name].result, name, "result", text)


def _decode[T: BaseModel](model: type[T], name: str, what: str, text: str) -> T:
    try:
        return model.model_validate_json(text)
    except ValidationError as exc:
        raise ContractError(f"{name} {what} doesn't match its contract: {exc}") from exc


# --- Editor state -> request, result -> editor state ---


class StateReader(Protocol):
    def get(self, key: str, default: Any = None, /) -> Any: ...


class StateWriter(StateReader, Protocol):
    def __setitem__(self, key: str, value: Any, /) -> None: ...


def build_request(
    name: str,
    editor_state: StateReader,
    task: str,
    *,
    max_rounds: int,
    music: Sequence[str],
) -> SpecialistRequest:
    """The request for `name`, from the editor's state. Raises ContractError, in words the
    editor can act on, if the contract's preconditions don't hold."""
    contract = CONTRACTS[name]
    footage = [
        ClipInventory.model_validate(f) for f in json.loads(editor_state.get(state.FOOTAGE) or "[]")
    ]
    draft_id: str | None = editor_state.get(state.DRAFT_ID)
    if contract.needs_footage and not footage:
        raise ContractError("no footage has been analysed yet: call analyse_footage first")
    if contract.needs_draft and not draft_id:
        raise ContractError("there is no draft yet: have the director build a cut first")
    context = Context(
        project_name=editor_state.get(state.DRAFT_NAME) or "Reel",
        brief=editor_state.get(state.BRIEF) or "",
        skill=editor_state.get(state.SKILL) or "",
        draft_id=draft_id,
    )
    match name:
        case "director":
            return DirectorRequest(task=task, context=context, footage=footage)
        case "critic":
            return CriticRequest(task=task, context=context, footage=footage, max_rounds=max_rounds)
        case "stylist":
            return StylistRequest(task=task, context=context, music=list(music))
        case "captioner":
            return CaptionerRequest(
                task=task,
                context=context,
                footage=footage,
                timeline=json.loads(editor_state.get(state.DRAFT_SUMMARY) or "{}"),
            )
    raise ContractError(f"unknown specialist {name!r}")


def apply_result(editor_state: StateWriter, result: EditResult | CaptionerResult) -> None:
    """What a result changes in the editor's state. The only place specialists' work lands."""
    if isinstance(result, CaptionerResult):
        editor_state[state.POST_CAPTION] = result.model_dump()
        return
    if result.draft is None:
        return
    editor_state[state.DRAFT_ID] = result.draft.draft_id
    editor_state[state.DRAFT_SUMMARY] = json.dumps(result.draft.timeline)
    if result.draft.saved_path:
        editor_state[state.SAVED_PATH] = result.draft.saved_path


def for_editor(result: EditResult | CaptionerResult) -> dict[str, Any]:
    """What the editor's model reads back: the words, not the timeline (its prompt already
    shows the current one)."""
    if isinstance(result, CaptionerResult):
        return {"caption": result.caption}
    out: dict[str, Any] = {"summary": result.summary}
    if result.draft is not None:
        out["draft_id"] = result.draft.draft_id
        out["saved_to"] = result.draft.saved_path
    return out

"""The editor/specialist contract on its own: no model, no MCP, no ADK runner."""

import json
from typing import Any

import pytest

from lasagnastack_agent.agent import contracts, delegation, specialists
from lasagnastack_agent.agent import state as keys
from lasagnastack_agent.agent.contracts import ContractError
from lasagnastack_agent.agent.models import ClipInventory

INVENTORY = ClipInventory(source_path="/x/a.mp4", media_type="video", width=1080, height=1920)
STILL = ClipInventory(source_path="/x/b.png", media_type="image", width=10, height=10)
TIMELINE = {"draft_id": "d1", "clips": [{"clip_id": "c1"}]}


class FakeState(dict[str, Any]):
    """What the contract needs of a state: get, and item assignment."""


def editor_state(**overrides: Any) -> FakeState:
    base: dict[str, Any] = {
        keys.BRIEF: "A brief.",
        keys.SKILL: "A skill.",
        keys.DRAFT_NAME: "Hana",
        keys.FOOTAGE: json.dumps(
            [
                i.model_dump(exclude_none=True, exclude={"scene_cut_times_s"})
                for i in (INVENTORY, STILL)
            ]
        ),
        keys.DRAFT_ID: "d1",
        keys.DRAFT_SUMMARY: json.dumps(TIMELINE),
    }
    return FakeState({**base, **overrides})


def build(name: str, st: FakeState) -> contracts.SpecialistRequest:
    return contracts.build_request(name, st, "do it", max_rounds=2, music=["/x/m.mp3"])


@pytest.mark.parametrize("name", list(contracts.CONTRACTS))
def test_every_request_round_trips_over_the_wire(name: str) -> None:
    request = build(name, editor_state())
    assert isinstance(request, contracts.CONTRACTS[name].request)
    again = contracts.decode_request(name, contracts.encode(request))
    assert again == request
    assert again.context.brief == "A brief." and again.context.draft_id == "d1"


def test_requests_carry_exactly_what_each_specialist_needs() -> None:
    st = editor_state()
    director = build("director", st)
    critic = build("critic", st)
    stylist = build("stylist", st)
    captioner = build("captioner", st)
    assert isinstance(director, contracts.DirectorRequest)
    assert [f.media_type for f in director.footage] == ["video", "image"]  # None fields survive.
    assert isinstance(critic, contracts.CriticRequest) and critic.max_rounds == 2
    assert isinstance(stylist, contracts.StylistRequest) and stylist.music == ["/x/m.mp3"]
    assert isinstance(captioner, contracts.CaptionerRequest) and captioner.timeline == TIMELINE


def test_preconditions_are_the_contracts_and_say_what_to_do() -> None:
    no_footage = editor_state(**{keys.FOOTAGE: ""})
    no_draft = editor_state(**{keys.DRAFT_ID: None})
    with pytest.raises(ContractError, match="analyse_footage"):
        build("director", no_footage)
    with pytest.raises(ContractError, match="director build"):
        build("critic", no_draft)
    with pytest.raises(ContractError, match="director build"):
        build("stylist", no_draft)
    build("director", no_draft)  # The director is how a draft starts.
    build("stylist", no_footage)  # Styling doesn't need the footage inventory.


def test_a_message_that_breaks_the_contract_is_rejected() -> None:
    with pytest.raises(ContractError, match="critic request"):
        contracts.decode_request("critic", '{"task": "x"}')  # No context, footage or rounds.
    with pytest.raises(ContractError, match="director result"):
        contracts.decode_result("director", "Sure, I made a reel!")  # Prose isn't a result.


def test_results_change_the_editors_state_only_through_apply_result() -> None:
    st = editor_state(**{keys.DRAFT_ID: None, keys.DRAFT_SUMMARY: None})
    draft = contracts.DraftSnapshot(draft_id="d2", timeline={"draft_id": "d2", "clips": []})
    contracts.apply_result(st, contracts.EditResult(summary="built", draft=draft))
    assert st[keys.DRAFT_ID] == "d2" and json.loads(st[keys.DRAFT_SUMMARY])["draft_id"] == "d2"
    assert keys.SAVED_PATH not in st  # Not saved: nothing to record.

    saved = draft.model_copy(update={"saved_path": "/capcut/d2"})
    contracts.apply_result(st, contracts.EditResult(summary="styled", draft=saved))
    assert st[keys.SAVED_PATH] == "/capcut/d2"

    contracts.apply_result(st, contracts.EditResult(summary="looked, changed nothing"))
    assert st[keys.DRAFT_ID] == "d2" and st[keys.SAVED_PATH] == "/capcut/d2"  # Untouched.

    contracts.apply_result(st, contracts.CaptionerResult(caption="Hi #soho"))
    assert st[keys.POST_CAPTION] == {"caption": "Hi #soho"}


def test_the_editors_model_reads_words_not_the_timeline() -> None:
    draft = contracts.DraftSnapshot(draft_id="d2", timeline={"clips": [1, 2, 3]}, saved_path="/p")
    out = contracts.for_editor(contracts.EditResult(summary="done", draft=draft))
    assert out == {"summary": "done", "draft_id": "d2", "saved_to": "/p"}
    assert contracts.for_editor(contracts.CaptionerResult(caption="c")) == {"caption": "c"}


def test_every_specialist_has_a_contract_and_a_prompt_builder() -> None:
    assert set(contracts.CONTRACTS) == {"director", "critic", "stylist", "captioner"}
    for name in contracts.CONTRACTS:
        request = build(name, editor_state())
        tokens = getattr(specialists, f"{name}_tokens")(request)
        assert tokens["BRIEF"] == "A brief." and tokens["SKILL"] == "A skill."


def test_delegation_tools_are_named_for_the_contract_and_take_only_a_task() -> None:
    from lasagnastack_agent.common.settings import Settings

    tools = delegation.delegation_tools(Settings(), transport=None)  # type: ignore[arg-type]
    assert [t.__name__ for t in tools] == list(contracts.CONTRACTS)
    assert all(list(t.__annotations__) == ["task", "tool_context", "return"] for t in tools)


def test_the_boundary_stays_clean() -> None:
    """The guard rails: the contract imports no ADK; specialists never import the editor's
    state keys; the editor side never reaches into the specialists' prompts."""
    import inspect

    assert "google.adk" not in inspect.getsource(contracts)
    spec_src = inspect.getsource(specialists)
    assert "agent import state" not in spec_src and "import state" not in spec_src
    # The editor side builds specialists but never touches what they're told.
    assert "_tokens" not in inspect.getsource(delegation)

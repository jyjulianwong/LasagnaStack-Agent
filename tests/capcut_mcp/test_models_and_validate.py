from pathlib import Path

import pytest
from pydantic import ValidationError

from lasagnastack_agent.capcut_mcp import validate
from lasagnastack_agent.capcut_mcp.models import Caption, Clip, DraftSpec, Overlay
from lasagnastack_agent.capcut_mcp.store import DraftStore


def _clip(path: Path, start: float = 0.0, end: float = 2.0, speed: float = 1.0) -> Clip:
    return Clip(
        source_path=str(path),
        source_duration_s=3.0,
        source_start_s=start,
        source_end_s=end,
        speed=speed,
    )


def test_timeline_positions_are_derived_and_speed_aware(landscape: Path) -> None:
    spec = DraftSpec(name="x", clips=[_clip(landscape, 0, 2), _clip(landscape, 1, 3, speed=2.0)])
    rows = spec.timeline()
    assert (rows[0]["timeline_start_s"], rows[0]["timeline_end_s"]) == (0.0, 2.0)
    assert (rows[1]["timeline_start_s"], rows[1]["timeline_end_s"]) == (2.0, 3.0)
    assert spec.duration_s == 3.0


def test_clip_rejects_reversed_range(landscape: Path) -> None:
    with pytest.raises(ValidationError, match="must be after"):
        _clip(landscape, start=2.0, end=1.0)


def test_valid_draft_has_no_issues(landscape: Path) -> None:
    clip = _clip(landscape)
    clip.caption = Caption(text="hi", start_s=0, end_s=2)
    spec = DraftSpec(name="x", clips=[clip], overlays=[Overlay(text="t", start_s=0, end_s=2)])
    assert validate.check(spec) == []


def test_validate_flags_structural_errors(landscape: Path, tmp_path: Path) -> None:
    long_caption = _clip(landscape)
    long_caption.caption = Caption(text="too long", start_s=0, end_s=5)
    past_end = _clip(landscape, end=2.9)
    past_end.source_end_s = 9.0  # Bypass the model's own checks, as a stale spec might.
    missing = _clip(tmp_path / "gone.mp4")
    spec = DraftSpec(
        name="x",
        clips=[long_caption, past_end, missing],
        overlays=[Overlay(text="late", start_s=100, end_s=101)],
    )
    messages = [issue.message for issue in validate.errors(validate.check(spec))]
    assert any("caption ends" in m for m in messages)
    assert any("past the end of the source" in m for m in messages)
    assert any("missing" in m for m in messages)
    assert any("after the reel ends" in m for m in messages)


def test_empty_draft_is_an_error() -> None:
    assert validate.errors(validate.check(DraftSpec(name="x")))


def test_store_round_trip_and_listing(tmp_path: Path, landscape: Path) -> None:
    store = DraftStore(tmp_path)
    first = store.create(DraftSpec(name="first"))
    second = store.create(DraftSpec(name="second"))
    second.clips.append(_clip(landscape))
    store.save(second)
    assert store.load(second.id).clips[0].source_path == str(landscape)
    assert [spec.id for spec in store.list()] == [second.id, first.id]


def test_store_rejects_path_traversal(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="malformed"):
        DraftStore(tmp_path).load("../../etc")

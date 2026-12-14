import subprocess
from pathlib import Path

import pytest

from lasagnastack_agent.agent import footage
from lasagnastack_agent.agent.evals import score
from lasagnastack_agent.capcut_mcp.models import Clip, DraftSpec


def test_scene_cuts_finds_a_hard_cut(tmp_path: Path) -> None:
    clip = tmp_path / "cut.mp4"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "color=c=blue:size=320x240:rate=30:d=2",
         "-f", "lavfi", "-i", "color=c=red:size=320x240:rate=30:d=2",
         "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)],
        check=True,
    )  # fmt: skip
    cuts = footage.scene_cuts(clip)
    assert len(cuts) == 1 and cuts[0] == pytest.approx(2.0, abs=0.1)


def test_find_brief_requires_exactly_one(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="exactly one brief"):
        footage.find_brief(tmp_path)
    (tmp_path / "a.txt").write_text("brief")
    assert footage.find_brief(tmp_path) == "brief"


def _spec(*clips: tuple[str, float, float], transition: str = "cut") -> DraftSpec:
    return DraftSpec(
        name="x",
        clips=[
            Clip(
                source_path=f"/somewhere/{name}",
                source_duration_s=60,
                source_start_s=start,
                source_end_s=end,
                transition_out=transition,  # type: ignore[arg-type]
            )
            for name, start, end in clips
        ],
    )


def test_identical_edits_score_perfectly() -> None:
    edit = _spec(("a.mp4", 0, 2), ("b.mp4", 5, 7))
    scores = score(edit, edit)
    assert scores.footage_overlap == 1.0
    assert scores.duration_match == 1.0
    assert scores.same_hook


def test_overlap_matches_by_file_name_and_merges_trims() -> None:
    candidate = _spec(("a.mp4", 0, 2), ("a.mp4", 1, 3))  # Overlapping trims: 0-3 once.
    reference = DraftSpec.model_validate(
        {
            **_spec(("a.mp4", 2, 4)).model_dump(),
            "clips": [
                {
                    **_spec(("a.mp4", 2, 4)).clips[0].model_dump(),
                    "source_path": "/capcut/copy/a.mp4",
                }
            ],
        }
    )
    scores = score(candidate, reference)
    assert scores.footage_overlap == pytest.approx(1 / 4)  # 2-3 shared, 0-4 in total.
    assert not scores.same_hook  # Opens on 0-2; the human opened on 2-4.
    assert scores.duration_match == 0.0  # 4 s against 2 s.


def test_transition_share_ignores_the_last_clip() -> None:
    scores = score(
        _spec(("a.mp4", 0, 1), ("b.mp4", 0, 1), transition="dissolve"), _spec(("a.mp4", 0, 1))
    )
    assert scores.transition_share == 1.0

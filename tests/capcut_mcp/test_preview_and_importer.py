import json
import subprocess
from pathlib import Path

import pytest

from lasagnastack_agent.capcut_mcp import media, preview
from lasagnastack_agent.capcut_mcp.importer import import_draft
from lasagnastack_agent.capcut_mcp.models import (
    AudioItem,
    Caption,
    Clip,
    Crop,
    DraftSpec,
    Overlay,
    TextStyle,
)
from lasagnastack_agent.capcut_mcp.writer import CapCutWriter


def _rich_spec(landscape: Path, portrait: Path, still: Path, music: Path) -> DraftSpec:
    return DraftSpec(
        name="Rich",
        clips=[
            Clip(
                source_path=str(landscape),
                source_duration_s=3.0,
                source_start_s=0.5,
                source_end_s=2.5,
                crop=Crop(mode="right_third"),
                zoom_start=1.0,
                zoom_end=1.2,
                transition_out="dissolve",
                caption=Caption(
                    text="A caption long enough to wrap onto a second line",
                    start_s=0.2,
                    end_s=1.8,
                    style=TextStyle(
                        font="anton",
                        border_color="#000000",
                        border_width=40,
                        shadow=True,
                        animation_in="pop",
                        animation_out="fade_out",
                    ),
                ),
            ),
            Clip(
                source_path=str(portrait),
                source_duration_s=2.0,
                source_start_s=0,
                source_end_s=2.0,
                speed=2.0,
                volume=0.3,
            ),
            Clip(
                source_path=str(still),
                media_type="image",
                source_duration_s=60,
                source_start_s=0,
                source_end_s=1.5,
                zoom_start=1.1,
                zoom_end=1.0,
            ),
        ],
        overlays=[
            Overlay(
                text="TITLE",
                start_s=0,
                end_s=3.5,
                style=TextStyle(background_color="#FF0000", background_alpha=0.6, size=12),
            )
        ],
        audio=[
            AudioItem(
                source_path=str(music),
                source_duration_s=8.0,
                source_start_s=1.0,
                source_end_s=5.0,
                timeline_start_s=0.5,
                volume=0.5,
                fade_in_s=0.5,
                fade_out_s=1.0,
            )
        ],
    )


def test_render_preview(
    tmp_path: Path, landscape: Path, portrait: Path, still: Path, music: Path
) -> None:
    spec = _rich_spec(landscape, portrait, still, music)
    result = preview.render(spec, tmp_path / "preview")

    out = Path(result.path)
    assert out.is_file()
    assert (result.width, result.height) == (360, 640)
    info = media.probe(out)
    assert (info.width, info.height) == (360, 640)
    assert info.has_audio
    assert info.duration_s == pytest.approx(spec.duration_s, abs=0.15)  # 2 + 1 + 1.5
    assert any("dissolve" in note for note in result.notes)
    assert any("animations" in note for note in result.notes)


def test_preview_pans_to_the_requested_third(tmp_path: Path, landscape: Path) -> None:
    """testsrc2 is a different picture across its width, so pans must differ."""

    def frame(mode: str) -> bytes:
        spec = DraftSpec(
            name="pan",
            clips=[
                Clip(
                    source_path=str(landscape),
                    source_duration_s=3.0,
                    source_start_s=0,
                    source_end_s=1,
                    crop=Crop(mode=mode),  # type: ignore[arg-type]
                )
            ],
        )
        out = Path(preview.render(spec, tmp_path / mode, width=180).path)
        return subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-i", str(out), "-frames:v", "1",
             "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True, check=True,
        ).stdout  # fmt: skip

    left, center, right = frame("left_third"), frame("center"), frame("right_third")
    assert len({left, center, right}) == 3


def test_import_round_trips_a_written_draft(
    tmp_path: Path, landscape: Path, portrait: Path, still: Path, music: Path
) -> None:
    original = _rich_spec(landscape, portrait, still, music)
    folder = Path(CapCutWriter(tmp_path, tmp_path / "no-capcut", "8.5.0").save(original).local_path)
    imported = import_draft(folder, name="Back")

    assert imported.name == "Back"
    assert [c.media_type for c in imported.clips] == ["video", "video", "image"]
    first, second, third = imported.clips
    assert (first.source_start_s, first.source_end_s) == (0.5, 2.5)
    assert first.crop.mode == "right_third"
    assert (first.zoom_start, first.zoom_end) == (1.0, 1.2)
    assert first.transition_out == "dissolve"
    assert second.speed == 2.0 and second.volume == pytest.approx(0.3)
    assert third.duration_s == pytest.approx(1.5)

    caption = first.caption
    assert caption is not None
    assert caption.text.startswith("A caption")
    assert (caption.start_s, caption.end_s) == pytest.approx((0.2, 1.8))
    assert caption.style.font == "anton"
    assert caption.style.border_color == "#000000"
    assert caption.style.border_width == pytest.approx(40)
    assert caption.style.shadow
    assert (caption.style.animation_in, caption.style.animation_out) == ("pop", "fade_out")

    (overlay,) = imported.overlays
    assert overlay.text == "TITLE" and overlay.position == "top"
    assert overlay.style.background_color == "#FF0000"
    assert overlay.style.size == 12

    (audio,) = imported.audio
    assert (audio.source_start_s, audio.timeline_start_s) == (1.0, 0.5)
    assert audio.volume == pytest.approx(0.5)


def test_import_rejects_a_non_draft(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="draft_info.json"):
        import_draft(tmp_path)


def test_writer_writes_audio_and_keyframes(
    tmp_path: Path, landscape: Path, portrait: Path, still: Path, music: Path
) -> None:
    folder = Path(
        CapCutWriter(tmp_path, tmp_path / "no-capcut", "8.5.0")
        .save(_rich_spec(landscape, portrait, still, music))
        .local_path
    )
    content = json.loads((folder / "draft_info.json").read_text())
    (audio_track,) = [t for t in content["tracks"] if t["type"] == "audio"]
    (segment,) = audio_track["segments"]
    # 4 s of music from 0.5 s, clamped to the 4.5 s reel.
    assert segment["target_timerange"] == {"start": 500_000, "duration": 4_000_000}
    video = [t for t in content["tracks"] if t["type"] == "video"][0]["segments"]
    assert video[0]["common_keyframes"], "zoom keyframes should be written"
    assert any(m["type"] == "photo" for m in content["materials"]["videos"])

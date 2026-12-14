import json
from pathlib import Path
from typing import Any

import pytest

from lasagnastack_agent.capcut_mcp.models import Caption, Clip, Crop, DraftSpec, Overlay, TextStyle
from lasagnastack_agent.capcut_mcp.writer import CapCutWriter, DraftLockedError, _crop_settings


def _spec(landscape: Path, portrait: Path) -> DraftSpec:
    return DraftSpec(
        name="Hana Don & Co",
        clips=[
            Clip(
                source_path=str(landscape),
                source_duration_s=3.0,
                source_start_s=0.5,
                source_end_s=2.5,
                crop=Crop(mode="left_third"),
                transition_out="dissolve",
                caption=Caption(
                    text="hello",
                    start_s=0,
                    end_s=1.5,
                    style=TextStyle(font="anton", border_color="#000000", animation_in="pop"),
                ),
            ),
            Clip(
                source_path=str(portrait),
                source_duration_s=2.0,
                source_start_s=0,
                source_end_s=2.0,
                speed=2.0,
            ),
        ],
        overlays=[Overlay(text="TITLE", start_s=0, end_s=2.5)],
    )


def _content(folder: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((folder / "draft_info.json").read_text())
    return data


def _tracks(content: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [track for track in content["tracks"] if track["type"] == kind]


def test_build_writes_capcut_8_draft(tmp_path: Path, landscape: Path, portrait: Path) -> None:
    writer = CapCutWriter(tmp_path, tmp_path / "no-capcut", "8.5.0")
    spec = _spec(landscape, portrait)
    result = writer.save(spec)

    assert result.capcut_path is None  # No CapCut install: built locally only.
    assert spec.capcut_folder_name is not None
    assert "&" not in spec.capcut_folder_name
    content = _content(Path(result.local_path))
    assert content["platform"]["os"] == "mac"
    assert content["platform"]["app_version"] == "8.5.0"

    (video,) = _tracks(content, "video")
    first, second = video["segments"]
    assert first["source_timerange"] == {"start": 500_000, "duration": 2_000_000}
    assert first["target_timerange"] == {"start": 0, "duration": 2_000_000}
    assert first["clip"]["transform"]["x"] > 0  # Panned to the left third.
    assert second["target_timerange"] == {"start": 2_000_000, "duration": 1_000_000}
    assert second["clip"]["transform"]["x"] == 0  # Portrait source: nothing to pan.
    assert content["materials"]["transitions"], "dissolve should be written"
    assert len(_tracks(content, "text")) == 2  # captions + one overlay track


def test_crop_settings_bounds() -> None:
    assert _crop_settings(Crop(mode="center"), 1920, 1080, 1080, 1920).transform_x == 0
    left = _crop_settings(Crop(mode="left_third"), 1920, 1080, 1080, 1920).transform_x
    right = _crop_settings(Crop(mode="right_third"), 1920, 1080, 1080, 1920).transform_x
    assert left == pytest.approx(-right)
    nudged = _crop_settings(Crop(mode="left_third", offset_x=1), 1920, 1080, 1080, 1920)
    assert nudged.transform_x == pytest.approx(left)  # Clamped at the edge.


def test_export_copies_media_and_registers(
    tmp_path: Path, capcut_dir: Path, landscape: Path, portrait: Path
) -> None:
    writer = CapCutWriter(tmp_path, capcut_dir, "8.5.0")
    spec = _spec(landscape, portrait)
    result = writer.save(spec)

    assert result.capcut_path is not None
    dest = Path(result.capcut_path)
    assert (dest / "landscape.mp4").is_file() and (dest / "portrait.mp4").is_file()
    paths = {video["path"] for video in _content(dest)["materials"]["videos"]}
    assert paths == {str(dest / "landscape.mp4"), str(dest / "portrait.mp4")}

    root = json.loads((capcut_dir / "root_meta_info.json").read_text())
    assert root["all_draft_store"][0]["draft_fold_path"] == str(dest)
    assert len(root["all_draft_store"]) == 2  # The pre-existing entry is kept.

    # Re-saving replaces the same project rather than adding another.
    writer.save(spec)
    root = json.loads((capcut_dir / "root_meta_info.json").read_text())
    assert len(root["all_draft_store"]) == 2
    assert len(list(capcut_dir.iterdir())) == 2  # root_meta_info.json + one draft


def test_export_refuses_a_project_open_in_capcut(
    tmp_path: Path, capcut_dir: Path, landscape: Path, portrait: Path
) -> None:
    writer = CapCutWriter(tmp_path, capcut_dir, "8.5.0")
    spec = _spec(landscape, portrait)
    dest = Path(str(writer.save(spec).capcut_path))
    (dest / ".locked").touch()
    with pytest.raises(DraftLockedError):
        writer.save(spec)

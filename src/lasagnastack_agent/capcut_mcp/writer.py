"""Turns a draft spec into a CapCut Desktop draft folder, via pyCapCut.

Ported from LasagnaStack's `video_editors/pycapcut.py`, the only draft writer known
to open in CapCut Desktop 8.5 on macOS. The parts that matter, and that most
community CapCut MCP servers get wrong:

- CapCut 8.x reads `draft_info.json`, not pyCapCut's default `draft_content.json`.
- pyCapCut's template says Windows; the `platform` block is rewritten for macOS.
- A draft only appears on CapCut's home screen once it is registered in
  `root_meta_info.json`, with its media listed in `draft_meta_info.json`.
- Media is copied into the draft folder and the paths rewritten, so the draft is
  self-contained (and, later, relocatable to another machine).
"""

import json
import platform
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from pycapcut import (
    SEC,
    AudioMaterial,
    AudioSegment,
    ClipSettings,
    DraftFolder,
    KeyframeProperty,
    TextBackground,
    TextSegment,
    TextShadow,
    TrackType,
    VideoMaterial,
    VideoSegment,
)
from pycapcut import TextStyle as CapCutTextStyle
from pycapcut import Timerange as CapCutTimerange
from pycapcut.text_segment import TextBorder
from pydantic import BaseModel

from lasagnastack_agent.capcut_mcp import catalog
from lasagnastack_agent.capcut_mcp.media import VIDEO_EXTENSIONS, probe
from lasagnastack_agent.capcut_mcp.models import Crop, DraftSpec, TextStyle

_CONTENT_FILE = "draft_info.json"
_CAPCUT_APP_ID = 359289


class SaveResult(BaseModel):
    local_path: str
    capcut_path: str | None
    message: str


class DraftLockedError(RuntimeError):
    """CapCut has the project open; overwriting it now would be lost or corrupt it."""


class CapCutWriter:
    def __init__(self, data_root_dir: Path, capcut_drafts_dir: Path, app_version: str) -> None:
        self.data_root_dir = data_root_dir
        self.capcut_drafts_dir = capcut_drafts_dir
        self.app_version = app_version

    def save(self, spec: DraftSpec, export: bool = True) -> SaveResult:
        """Build the draft locally, then (if CapCut is installed) export it into CapCut.

        Sets `spec.capcut_folder_name` on first save; the caller persists the spec.
        """
        if spec.capcut_folder_name is None:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            spec.capcut_folder_name = f"LasagnaStack Agent - {_sanitise(spec.name)} {stamp}"
        local = self.build(spec)
        if not export:
            return SaveResult(local_path=str(local), capcut_path=None, message="built locally")
        if not self.capcut_drafts_dir.is_dir():
            return SaveResult(
                local_path=str(local),
                capcut_path=None,
                message=f"CapCut drafts folder not found ({self.capcut_drafts_dir}); built locally only",
            )
        dest = self.export(spec, local)
        return SaveResult(
            local_path=str(local),
            capcut_path=str(dest),
            message="saved; open it from CapCut Desktop's home screen (restart CapCut if it was open)",
        )

    def build(self, spec: DraftSpec) -> Path:
        assert spec.capcut_folder_name is not None
        parent = self.data_root_dir / "drafts" / spec.id / "capcut"
        parent.mkdir(parents=True, exist_ok=True)
        script = DraftFolder(str(parent)).create_draft(
            spec.capcut_folder_name, spec.width, spec.height, spec.fps, allow_replace=True
        )
        folder = parent / spec.capcut_folder_name
        script.save_path = str(folder / _CONTENT_FILE)
        script.content["name"] = spec.capcut_folder_name
        script.add_track(TrackType.video)
        if any(clip.caption for clip in spec.clips):
            script.add_track(TrackType.text, "captions")
        # Text tracks can't hold overlapping segments, and overlays may overlap each
        # other: one track per overlay.
        for overlay in spec.overlays:
            script.add_track(TrackType.text, overlay.id)
        # Audio items may overlap each other too: one track each.
        for item in spec.audio:
            script.add_track(TrackType.audio, item.id)

        position_us = 0
        for clip in spec.clips:
            # pyCapCut treats .jpg/.png as a "photo" material of unlimited length.
            material = VideoMaterial(clip.source_path)
            info = probe(Path(clip.source_path))
            material.width, material.height = info.width, info.height

            start_us = round(clip.source_start_s * SEC)
            end_us = min(round(clip.source_end_s * SEC), material.duration)
            source_us = end_us - start_us
            target_us = round(source_us / clip.speed)
            segment = VideoSegment(
                material,
                CapCutTimerange(position_us, target_us),
                source_timerange=CapCutTimerange(start_us, source_us),
                speed=clip.speed,
                volume=clip.volume,
                clip_settings=_crop_settings(
                    clip.crop, info.width, info.height, spec.width, spec.height
                ),
            )
            if clip.has_zoom:
                # Keyframe offsets are relative to the segment's start on the timeline.
                segment.add_keyframe(KeyframeProperty.uniform_scale, 0, clip.zoom_start)
                segment.add_keyframe(
                    KeyframeProperty.uniform_scale, max(target_us - 1, 0), clip.zoom_end
                )
            if clip.transition_out != "cut":
                segment.add_transition(catalog.TRANSITIONS[clip.transition_out])
            script.add_segment(segment)

            if clip.caption is not None:
                caption_start = position_us + round(clip.caption.start_s * SEC)
                caption_end = min(
                    position_us + round(clip.caption.end_s * SEC), position_us + target_us
                )
                script.add_segment(
                    _text_segment(
                        clip.caption.text,
                        caption_start,
                        caption_end,
                        clip.caption.position,
                        clip.caption.style,
                    ),
                    "captions",
                )
            position_us += target_us

        for overlay in spec.overlays:
            start = round(overlay.start_s * SEC)
            end = min(round(overlay.end_s * SEC), position_us)
            script.add_segment(
                _text_segment(overlay.text, start, end, overlay.position, overlay.style),
                overlay.id,
            )

        for item in spec.audio:
            # Clamped to the reel's end, so music never extends the project.
            audio_us = min(
                round(item.duration_s * SEC), position_us - round(item.timeline_start_s * SEC)
            )
            audio_segment = AudioSegment(
                AudioMaterial(item.source_path),
                CapCutTimerange(round(item.timeline_start_s * SEC), audio_us),
                source_timerange=CapCutTimerange(round(item.source_start_s * SEC), audio_us),
                volume=item.volume,
            )
            if item.fade_in_s or item.fade_out_s:
                audio_segment.add_fade(round(item.fade_in_s * SEC), round(item.fade_out_s * SEC))
            script.add_segment(audio_segment, item.id)

        script.save()
        _patch_platform(folder / _CONTENT_FILE, self.app_version)
        return folder

    def export(self, spec: DraftSpec, local: Path) -> Path:
        """Copy a built draft into CapCut's drafts folder, with its media, and register it."""
        dest = self.capcut_drafts_dir / local.name
        if (dest / ".locked").exists():
            raise DraftLockedError(
                f"{local.name!r} is open in CapCut; close the project there, then save again"
            )
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(local, dest)

        path_map: dict[str, str] = {}
        used_names: set[str] = set()
        for source_path in [clip.source_path for clip in spec.clips] + [
            item.source_path for item in spec.audio
        ]:
            if source_path in path_map:
                continue
            source = Path(source_path)
            name = source.name
            if name in used_names:  # Same file name from two different folders.
                name = f"{len(used_names)}_{name}"
            used_names.add(name)
            shutil.copy2(source, dest / name)
            path_map[source_path] = str(dest / name)

        content_path = dest / _CONTENT_FILE
        content = _read_json(content_path)
        materials = content.get("materials", {})
        for material in materials.get("videos", []) + materials.get("audios", []):
            if material.get("path") in path_map:
                material["path"] = path_map[material["path"]]
        _write_json(content_path, content)

        _update_draft_meta_info(dest, self.capcut_drafts_dir, content)
        _register_in_root_meta_info(dest, self.capcut_drafts_dir)
        return dest

    def unregister(self, dest: Path) -> None:
        """Drop a project from CapCut's home-screen index (the caller deletes the folder)."""
        root_path = self.capcut_drafts_dir / "root_meta_info.json"
        if not root_path.exists():
            return
        root = _read_json(root_path)
        store: list[dict[str, Any]] = root.get("all_draft_store", [])
        store[:] = [item for item in store if item.get("draft_fold_path") != str(dest)]
        _write_json(root_path, root)


def _sanitise(name: str) -> str:
    """Letters, digits, spaces and hyphens only, so the name is a safe folder name."""
    cleaned = re.sub(r"[^\w\s-]", "", name, flags=re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip() or "Untitled"


def _crop_settings(
    crop: Crop, src_w: int, src_h: int, canvas_w: int, canvas_h: int
) -> ClipSettings:
    """Pan a landscape source so the chosen third fills the portrait canvas.

    At scale 1.0 CapCut fits the source to the canvas height, so a landscape source
    overflows the canvas width; transform_x pans within that overflow (in units of
    half the canvas width). Sources at or narrower than the canvas don't pan.
    """
    if src_h == 0 or src_w / src_h <= canvas_w / canvas_h:
        return ClipSettings()
    overflow_px = src_w * (canvas_h / src_h) - canvas_w
    max_shift = (overflow_px / 2) / (canvas_w / 2)
    base = {"left_third": max_shift, "right_third": -max_shift}.get(crop.mode, 0.0)
    shift = max(-max_shift, min(max_shift, base + crop.offset_x * max_shift))
    return ClipSettings(transform_x=shift)


def _hex_to_rgb(color: str) -> tuple[float, float, float]:
    value = color.lstrip("#")
    return (
        int(value[0:2], 16) / 255.0,
        int(value[2:4], 16) / 255.0,
        int(value[4:6], 16) / 255.0,
    )


def _text_segment(text: str, start_us: int, end_us: int, position: str, style: TextStyle) -> Any:
    border = None
    if style.border_color is not None:
        width = style.border_width if style.border_width is not None else 40.0
        border = TextBorder(color=_hex_to_rgb(style.border_color), width=width)
    segment = TextSegment(
        text,
        CapCutTimerange(start_us, end_us - start_us),
        font=catalog.FONTS[style.font] if style.font else None,
        style=CapCutTextStyle(
            size=style.size,
            bold=style.bold,
            italic=style.italic,
            color=_hex_to_rgb(style.color),
            align=1,
            auto_wrapping=True,
        ),
        border=border,
        shadow=TextShadow(alpha=0.8) if style.shadow else None,
        background=(
            TextBackground(color=style.background_color, alpha=style.background_alpha)
            if style.background_color
            else None
        ),
        clip_settings=ClipSettings(transform_y=catalog.POSITION_Y[position]),
    )
    if style.animation_in:
        segment.add_animation(catalog.ANIMATIONS_IN[style.animation_in])
    if style.animation_out:
        segment.add_animation(catalog.ANIMATIONS_OUT[style.animation_out])
    return segment


def _read_json(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _patch_platform(content_path: Path, app_version: str) -> None:
    content = _read_json(content_path)
    info = {
        "os": "mac",
        "os_version": platform.mac_ver()[0] or "15.0.0",
        "app_id": _CAPCUT_APP_ID,
        "app_version": app_version,
        "app_source": "cc",
        "device_id": "",
        "hard_disk_id": "",
        "mac_address": "",
    }
    content["platform"] = info
    content["last_modified_platform"] = info
    _write_json(content_path, content)


def _update_draft_meta_info(dest: Path, drafts_dir: Path, content: dict[str, Any]) -> None:
    """Point the draft's meta file at its new home and list its media in the import panel."""
    meta_path = dest / "draft_meta_info.json"
    if not meta_path.exists():
        return
    meta = _read_json(meta_path)
    meta["draft_fold_path"] = str(dest)
    meta["draft_root_path"] = str(drafts_dir)
    meta["draft_name"] = dest.name

    now_s = int(time.time())
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for video in content.get("materials", {}).get("videos", []):
        path = video.get("path", "")
        if path in seen or Path(path).suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        seen.add(path)
        duration = video.get("duration", 0)
        entries.append(
            {
                "ai_group_type": "",
                "create_time": now_s,
                "duration": duration,
                "enter_from": 0,
                "extra_info": Path(path).name,
                "file_Path": path,
                "height": video.get("height", 0),
                "id": video.get("id", ""),
                "import_time": now_s,
                "import_time_ms": now_s * 1_000_000,
                "item_source": 1,
                "md5": "",
                "metetype": "video",
                "roughcut_time_range": {"duration": duration, "start": 0},
                "sub_time_range": {"duration": -1, "start": -1},
                "type": 0,
                "width": video.get("width", 0),
            }
        )
    for group in meta.get("draft_materials", []):
        if group.get("type") == 0:
            group["value"] = entries
            break
    _write_json(meta_path, meta)


def _register_in_root_meta_info(dest: Path, drafts_dir: Path) -> None:
    """Add (or replace) this draft's entry so CapCut lists it on its home screen."""
    root_path = drafts_dir / "root_meta_info.json"
    if not root_path.exists():
        return
    draft_id = ""
    meta_path = dest / "draft_meta_info.json"
    if meta_path.exists():
        draft_id = _read_json(meta_path).get("draft_id", "")
    now_us = int(time.time() * 1_000_000)
    entry = {
        "cloud_draft_cover": False,
        "cloud_draft_sync": False,
        "draft_cloud_last_action_download": False,
        "draft_cloud_purchase_info": "",
        "draft_cloud_template_id": "",
        "draft_cloud_tutorial_info": "",
        "draft_cloud_videocut_purchase_info": "",
        "draft_cover": "",
        "draft_fold_path": str(dest),
        "draft_id": draft_id,
        "draft_is_ai_shorts": False,
        "draft_is_cloud_temp_draft": False,
        "draft_is_invisible": False,
        "draft_is_web_article_video": False,
        "draft_json_file": str(dest / _CONTENT_FILE),
        "draft_name": dest.name,
        "draft_new_version": "",
        "draft_root_path": str(drafts_dir),
        "draft_timeline_materials_size": 0,
        "draft_type": "",
        "draft_web_article_video_enter_from": "",
        "streaming_edit_draft_ready": True,
        "tm_draft_cloud_completed": "",
        "tm_draft_cloud_entry_id": -1,
        "tm_draft_cloud_modified": 0,
        "tm_draft_cloud_parent_entry_id": -1,
        "tm_draft_cloud_space_id": -1,
        "tm_draft_cloud_user_id": -1,
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_draft_removed": 0,
        # LasagnaStack's verified entry leaves this 0; CapCut fills it in on open.
        "tm_duration": 0,
    }
    root = _read_json(root_path)
    store: list[dict[str, Any]] = root.setdefault("all_draft_store", [])
    store[:] = [item for item in store if item.get("draft_fold_path") != str(dest)]
    store.insert(0, entry)
    _write_json(root_path, root)

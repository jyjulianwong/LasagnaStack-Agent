"""Reads a CapCut draft folder back into a draft spec: the inverse of `writer.py`.

Ported from LasagnaStack's `video_editor_processors/pycapcut_inverter.py`. Used to
pull a human-edited draft back in (to keep editing it with the tools, or as a
reference reel for evals and skill optimisation).

Recovered: the main video track (order, trims, speed, volume, crop, Ken Burns zoom,
transitions), text (captions when a text segment sits inside one clip, overlays
otherwise) with colour, size, bold/italic, border, shadow, background, font and
animations, and background audio. Anything outside our vocabulary (a font, animation
or transition we don't write) is dropped rather than guessed.
"""

import json
from pathlib import Path
from typing import Any

from lasagnastack_agent.capcut_mcp import catalog
from lasagnastack_agent.capcut_mcp.media import kind_of
from lasagnastack_agent.capcut_mcp.models import (
    IMAGE_MAX_DURATION_S,
    AudioItem,
    Caption,
    Clip,
    Crop,
    DraftSpec,
    Overlay,
    TextStyle,
)

_US = 1_000_000
_FONT_ID_TO_KEY = {font.value.effect_id: key for key, font in catalog.FONTS.items()}
_INTRO_ID_TO_KEY = {anim.value.effect_id: key for key, anim in catalog.ANIMATIONS_IN.items()}
_OUTRO_ID_TO_KEY = {anim.value.effect_id: key for key, anim in catalog.ANIMATIONS_OUT.items()}
_TRANSITION_ID_TO_KEY = {t.value.effect_id: key for key, t in catalog.TRANSITIONS.items()}
_TRANSITION_NAME_TO_KEY = {t.value.name: key for key, t in catalog.TRANSITIONS.items()}


def import_draft(draft_dir: Path, name: str | None = None) -> DraftSpec:
    content_path = draft_dir / "draft_info.json"
    if not content_path.is_file():
        raise ValueError(f"{str(draft_dir)!r} has no draft_info.json (not a CapCut 8.x draft?)")
    draft: dict[str, Any] = json.loads(content_path.read_text(encoding="utf-8"))
    canvas = draft.get("canvas_config", {})
    canvas_w = int(canvas.get("width", 1080))
    canvas_h = int(canvas.get("height", 1920))
    materials = draft.get("materials", {})
    videos = {m["id"]: m for m in materials.get("videos", [])}
    audios = {m["id"]: m for m in materials.get("audios", [])}
    texts = {m["id"]: m for m in materials.get("texts", [])}
    animations = {m["id"]: m for m in materials.get("material_animations", [])}
    transitions = {m["id"]: m for m in materials.get("transitions", [])}

    tracks = draft.get("tracks", [])
    video_tracks = [t for t in tracks if t.get("type") == "video"]
    if not video_tracks:
        raise ValueError(f"{str(draft_dir)!r} has no video track")
    segments = sorted(video_tracks[0].get("segments", []), key=_start)

    clips: list[Clip] = []
    ranges: list[tuple[int, int]] = []
    for seg in segments:
        material = videos.get(seg.get("material_id", ""), {})
        path = material.get("path", "")
        is_image = material.get("type") == "photo" or _is_image(path)
        source = seg["source_timerange"]
        target = seg["target_timerange"]
        speed = float(seg.get("speed") or 1.0)
        clip_tf = seg.get("clip") or {}
        zoom_start, zoom_end = _zoom(seg)
        source_start_s = source["start"] / _US
        source_end_s = (source["start"] + source["duration"]) / _US
        clips.append(
            Clip(
                source_path=path,
                media_type="image" if is_image else "video",
                source_duration_s=(
                    IMAGE_MAX_DURATION_S
                    if is_image
                    else max(material.get("duration", 0) / _US, source_end_s)
                ),
                source_start_s=0.0 if is_image else source_start_s,
                source_end_s=(target["duration"] / _US) if is_image else source_end_s,
                speed=1.0 if is_image else speed,
                volume=min(2.0, max(0.0, float(seg.get("volume", 1.0)))),
                crop=_crop(clip_tf, material, canvas_w, canvas_h),
                zoom_start=zoom_start,
                zoom_end=zoom_end,
                transition_out=_transition(seg, transitions),  # type: ignore[arg-type]
            )
        )
        ranges.append((target["start"], target["start"] + target["duration"]))

    overlays: list[Overlay] = []
    for track in (t for t in tracks if t.get("type") == "text"):
        for seg in track.get("segments", []):
            material = texts.get(seg.get("material_id", ""), {})
            text = _text(material)
            if not text:
                continue
            start, end = seg["target_timerange"]["start"], _end(seg)
            position = _position(((seg.get("clip") or {}).get("transform") or {}).get("y", -0.8))
            style = _style(material, seg, animations)
            index = next(
                (i for i, (c0, c1) in enumerate(ranges) if start >= c0 and end <= c1), None
            )
            if index is not None and clips[index].caption is None:
                clips[index].caption = Caption(
                    text=text,
                    start_s=(start - ranges[index][0]) / _US,
                    end_s=(end - ranges[index][0]) / _US,
                    position=position,  # type: ignore[arg-type]
                    style=style,
                )
            else:
                overlays.append(
                    Overlay(
                        text=text,
                        start_s=start / _US,
                        end_s=end / _US,
                        position=position,  # type: ignore[arg-type]
                        style=style,
                    )
                )

    audio: list[AudioItem] = []
    for track in (t for t in tracks if t.get("type") == "audio"):
        for seg in track.get("segments", []):
            material = audios.get(seg.get("material_id", ""), {})
            source = seg.get("source_timerange") or seg["target_timerange"]
            source_end = (source["start"] + source["duration"]) / _US
            audio.append(
                AudioItem(
                    source_path=material.get("path", ""),
                    source_duration_s=max(material.get("duration", 0) / _US, source_end),
                    source_start_s=source["start"] / _US,
                    source_end_s=source_end,
                    timeline_start_s=seg["target_timerange"]["start"] / _US,
                    volume=min(2.0, max(0.0, float(seg.get("volume", 1.0)))),
                )
            )

    return DraftSpec(
        name=name or draft.get("name") or draft_dir.name,
        width=canvas_w,
        height=canvas_h,
        fps=int(draft.get("fps", 30)),
        clips=clips,
        overlays=overlays,
        audio=audio,
    )


def _start(seg: dict[str, Any]) -> int:
    return int(seg["target_timerange"]["start"])


def _end(seg: dict[str, Any]) -> int:
    return int(seg["target_timerange"]["start"] + seg["target_timerange"]["duration"])


def _is_image(path: str) -> bool:
    try:
        return kind_of(Path(path)) == "image"
    except ValueError:
        return False


def _crop(clip: dict[str, Any], material: dict[str, Any], canvas_w: int, canvas_h: int) -> Crop:
    """Inverse of writer._crop_settings: transform.x back to a crop mode and offset."""
    src_w, src_h = int(material.get("width") or 0), int(material.get("height") or 0)
    if not src_w or not src_h or src_w / src_h <= canvas_w / canvas_h:
        return Crop()
    scale = float((clip.get("scale") or {}).get("x", 1.0))
    overflow = src_w * (canvas_h / src_h) * scale - canvas_w
    if overflow <= 0:
        return Crop()
    max_shift = overflow / canvas_w
    shift = float((clip.get("transform") or {}).get("x", 0.0))
    ratio = max(-1.0, min(1.0, shift / max_shift))
    if ratio > 0.999:
        return Crop(mode="left_third")
    if ratio < -0.999:
        return Crop(mode="right_third")
    return Crop(mode="center", offset_x=round(ratio, 3))


def _zoom(seg: dict[str, Any]) -> tuple[float, float]:
    for keyframes in seg.get("common_keyframes", []):
        # pyCapCut writes a uniform scale as matching X and Y scale keyframes.
        if keyframes.get("property_type") in ("UNIFORM_SCALE", "KFTypeScaleX"):
            points = sorted(keyframes.get("keyframe_list", []), key=lambda k: k["time_offset"])
            if len(points) >= 2:
                first, last = points[0]["values"][0], points[-1]["values"][0]
                return _clamp_zoom(first), _clamp_zoom(last)
    return 1.0, 1.0


def _clamp_zoom(value: float) -> float:
    return round(min(3.0, max(1.0, float(value))), 3)


def _transition(seg: dict[str, Any], transitions: dict[str, dict[str, Any]]) -> str:
    for ref in seg.get("extra_material_refs", []):
        entry = transitions.get(ref)
        if entry is None:
            continue
        key = _TRANSITION_ID_TO_KEY.get(entry.get("effect_id", "")) or _TRANSITION_NAME_TO_KEY.get(
            entry.get("name", "")
        )
        if key:
            return key
    return "cut"


def _text(material: dict[str, Any]) -> str:
    raw = material.get("content", "")
    try:
        return str(json.loads(raw).get("text", "")).strip()
    except (json.JSONDecodeError, TypeError, AttributeError):
        return str(raw).strip()


def _position(transform_y: float) -> str:
    if transform_y > 0.4:
        return "top"
    if transform_y < -0.4:
        return "bottom"
    return "center"


def _rgb_to_hex(rgb: list[float]) -> str:
    r, g, b = (min(255, max(0, round(float(c) * 255))) for c in rgb[:3])
    return f"#{r:02X}{g:02X}{b:02X}"


def _style(
    material: dict[str, Any], seg: dict[str, Any], animations: dict[str, dict[str, Any]]
) -> TextStyle:
    try:
        styles = json.loads(material.get("content", "{}")).get("styles", [])
    except (json.JSONDecodeError, TypeError, AttributeError):
        styles = []
    first: dict[str, Any] = styles[0] if styles else {}
    rgb = (((first.get("fill") or {}).get("content") or {}).get("solid") or {}).get("color")
    font = first.get("font") or {}
    border_color, border_width = _border(first, material)
    background_color = material.get("background_color") or None
    anim_in = anim_out = None
    for ref in seg.get("extra_material_refs", []):
        for anim in (animations.get(ref) or {}).get("animations", []):
            # pyCapCut writes `resource_id`/`id`; CapCut's own edits may use `effect_id`.
            for key in ("effect_id", "resource_id", "id"):
                effect_id = anim.get(key, "")
                anim_in = anim_in or _INTRO_ID_TO_KEY.get(effect_id)
                anim_out = anim_out or _OUTRO_ID_TO_KEY.get(effect_id)
    return TextStyle(
        font=_FONT_ID_TO_KEY.get(font.get("id", "")) if isinstance(font, dict) else None,  # type: ignore[arg-type]
        size=round(min(20.0, max(4.0, float(first.get("size", 8.0)))), 2),
        color=_rgb_to_hex(rgb) if isinstance(rgb, list) and len(rgb) >= 3 else "#FFFFFF",
        bold=bool(first.get("bold", True)),
        italic=float(material.get("italic_degree", 0) or 0) != 0,
        border_color=border_color,
        border_width=border_width,
        shadow=bool(first.get("shadows")),
        background_color=(
            background_color.upper()
            if background_color and background_color.startswith("#") and len(background_color) == 7
            else None
        ),
        background_alpha=float(material.get("background_alpha", 1.0) or 1.0),
        animation_in=anim_in,  # type: ignore[arg-type]
        animation_out=anim_out,  # type: ignore[arg-type]
    )


def _border(first: dict[str, Any], material: dict[str, Any]) -> tuple[str | None, float | None]:
    """Text outline colour and width (our 0-100 scale).

    pyCapCut (and so our writer) stores it in the content's `strokes`, at 0.002 per unit;
    LasagnaStack's inverter also saw CapCut-edited drafts carry flat `border_*` fields
    on the material, at 0.0016 per unit.
    """
    strokes = first.get("strokes") or []
    if strokes:
        stroke = strokes[0]
        rgb = ((stroke.get("content") or {}).get("solid") or {}).get("color")
        if isinstance(rgb, list) and len(rgb) >= 3:
            stroke_width = round(min(100.0, max(0.0, float(stroke.get("width", 0.08)) * 500.0)), 1)
            return _rgb_to_hex(rgb), stroke_width
    color = material.get("border_color")
    if isinstance(color, str) and color.startswith("#") and len(color) == 7:
        raw = material.get("border_width")
        width = round(min(100.0, max(0.0, float(raw) * 625.0)), 1) if raw is not None else None
        return color.upper(), width
    return None, None

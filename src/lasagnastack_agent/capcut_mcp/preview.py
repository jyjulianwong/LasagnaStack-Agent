"""Renders a draft spec to a small MP4 with ffmpeg, so an agent can *watch* the cut.

It's a preview, not an export: CapCut renders the real thing. Faithful: clip order,
trims, speed, the 9:16 crop and pan, Ken Burns zoom, clip volume, background audio
with fades, and text timing and position. Approximated (and reported in `notes`):
every transition is a short fade through black; text animations are not drawn; fonts
are the nearest system font.

Text is drawn as transparent PNGs with Pillow and overlaid, because ffmpeg builds
without libfreetype (Homebrew's among them) have no `drawtext` filter.
"""

import shutil
import subprocess
import textwrap
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel

from lasagnastack_agent.capcut_mcp.media import probe
from lasagnastack_agent.capcut_mcp.models import DraftSpec, TextStyle

PREVIEW_WIDTH = 360
_FPS = 30
_FADE_S = 0.25
_AUDIO = "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo"

# Nearest macOS system font per family of CapCut font; anything missing falls back
# to Pillow's built-in font (e.g. on Linux).
_SYSTEM_FONTS = {
    "condensed": "/System/Library/Fonts/Supplemental/Impact.ttf",
    "serif": "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
    "script": "/System/Library/Fonts/Supplemental/Brush Script.ttf",
    "sans": "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
}
_FONT_FAMILY = {
    "bebas_neue": "condensed",
    "anton": "condensed",
    "oswald": "condensed",
    "cinzel": "serif",
    "playfair": "serif",
    "kaushan": "script",
    "brush": "script",
    "amatic": "script",
    "permanent_marker": "script",
}


class PreviewResult(BaseModel):
    path: str
    duration_s: float
    width: int
    height: int
    notes: list[str]


@dataclass
class _Text:
    text: str
    start_s: float
    end_s: float
    position: str
    style: TextStyle


def render(spec: DraftSpec, out_dir: Path, width: int = PREVIEW_WIDTH) -> PreviewResult:
    if not spec.clips:
        raise ValueError("the draft has no clips to preview")
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg is not on PATH (brew install ffmpeg)")

    out_dir.mkdir(parents=True, exist_ok=True)
    w = width - width % 2
    h = round(w * spec.height / spec.width)
    h -= h % 2
    total = spec.duration_s
    notes: list[str] = []

    args: list[str] = ["ffmpeg", "-loglevel", "error", "-y"]
    filters: list[str] = []
    n_inputs = 0

    def add_input(*input_args: str) -> int:
        nonlocal n_inputs
        args.extend(input_args)
        n_inputs += 1
        return n_inputs - 1

    segments: list[str] = []
    for i, clip in enumerate(spec.clips):
        info = probe(Path(clip.source_path))
        dur = clip.duration_s
        source_dur = clip.source_end_s - clip.source_start_s
        if clip.media_type == "image":
            v_in = add_input("-loop", "1", "-t", f"{dur:.3f}", "-i", clip.source_path)
            video = f"[{v_in}:v]fps={_FPS},setpts=PTS-STARTPTS"
        else:
            v_in = add_input(
                "-ss", f"{clip.source_start_s:.3f}", "-t", f"{source_dur:.3f}",
                "-i", clip.source_path,
            )  # fmt: skip
            video = f"[{v_in}:v]setpts=(PTS-STARTPTS)/{clip.speed},fps={_FPS}"

        # Fit to the canvas height (CapCut's scale 1.0), then pan or pillarbox.
        video += f",scale=-2:{h}"
        if info.width / max(info.height, 1) > spec.width / spec.height:
            shift = _pan(clip.crop.mode, clip.crop.offset_x, info.width, info.height, spec)
            video += f",crop={w}:{h}:'max(0,min(iw-{w},(iw-{w})/2-{shift:.4f}*{w}/2))':0"
        else:
            video += f",pad={w}:{h}:(ow-iw)/2:0:black"
        if clip.has_zoom:
            frames = max(round(dur * _FPS), 2)
            z0, z1 = clip.zoom_start, clip.zoom_end
            video += (
                f",zoompan=z='{z0}+({z1}-{z0})*on/{frames - 1}'"
                f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={w}x{h}:fps={_FPS}"
            )
        if i > 0 and spec.clips[i - 1].transition_out != "cut":
            video += f",fade=t=in:st=0:d={_FADE_S}"
        if clip.transition_out != "cut" and i < len(spec.clips) - 1:
            video += f",fade=t=out:st={max(dur - _FADE_S, 0):.3f}:d={_FADE_S}"
        video += f",trim=duration={dur:.3f},setsar=1,format=yuv420p[v{i}]"
        filters.append(video)

        if clip.media_type == "video" and info.has_audio:
            audio = f"[{v_in}:a]asetpts=PTS-STARTPTS{_atempo(clip.speed)},volume={clip.volume}"
        else:
            a_in = add_input("-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=44100:cl=stereo")
            audio = f"[{a_in}:a]anull"
        filters.append(f"{audio},{_AUDIO},apad,atrim=duration={dur:.3f}[a{i}]")
        segments.append(f"[v{i}][a{i}]")

    filters.append(f"{''.join(segments)}concat=n={len(spec.clips)}:v=1:a=1[vcat][acat]")

    if any(clip.transition_out not in ("cut", "dissolve") for clip in spec.clips[:-1]):
        notes.append("transitions other than dissolve are shown as a fade through black")
    elif any(clip.transition_out == "dissolve" for clip in spec.clips[:-1]):
        notes.append("dissolves are shown as a short fade through black")

    # Text, drawn as PNGs and overlaid in timeline order.
    texts: list[_Text] = []
    for clip, start in zip(spec.clips, spec.clip_starts(), strict=True):
        if clip.caption:
            c = clip.caption
            end = min(start + c.end_s, start + clip.duration_s)
            texts.append(_Text(c.text, start + c.start_s, end, c.position, c.style))
    texts += [
        _Text(o.text, o.start_s, min(o.end_s, total), o.position, o.style) for o in spec.overlays
    ]
    last = "vcat"
    for j, text in enumerate(texts):
        png = out_dir / f"text_{j}.png"
        _draw_text(text, w, png)
        t_in = add_input("-loop", "1", "-t", f"{total:.3f}", "-i", str(png))
        y = {"top": 0.8, "center": 0.0, "bottom": -0.8}[text.position]
        y_expr = f"({h}/2-{y}*{h}/2-h/2)"
        filters.append(
            f"[{last}][{t_in}:v]overlay=x=(W-w)/2:y='max(0,min(H-h,{y_expr}))'"
            f":enable='between(t,{text.start_s:.3f},{text.end_s:.3f})'[vt{j}]"
        )
        last = f"vt{j}"
    if any(t.style.animation_in or t.style.animation_out for t in texts):
        notes.append("text animations are not drawn")
    if any(t.style.font for t in texts):
        notes.append("fonts are approximated with the nearest system font")

    # Background audio, mixed under the clips' own sound.
    mixes = ["[acat]"]
    for k, item in enumerate(spec.audio):
        if item.timeline_start_s >= total:
            continue
        length = min(item.duration_s, total - item.timeline_start_s)
        m_in = add_input(
            "-ss", f"{item.source_start_s:.3f}", "-t", f"{length:.3f}", "-i", item.source_path
        )
        chain = f"[{m_in}:a]asetpts=PTS-STARTPTS,{_AUDIO},volume={item.volume}"
        if item.fade_in_s:
            chain += f",afade=t=in:st=0:d={item.fade_in_s}"
        if item.fade_out_s:
            chain += f",afade=t=out:st={max(length - item.fade_out_s, 0):.3f}:d={item.fade_out_s}"
        delay_ms = round(item.timeline_start_s * 1000)
        filters.append(f"{chain},adelay={delay_ms}|{delay_ms}[m{k}]")
        mixes.append(f"[m{k}]")
    if len(mixes) > 1:
        filters.append(
            f"{''.join(mixes)}amix=inputs={len(mixes)}:normalize=0:duration=first[afinal]"
        )
    else:
        filters.append("[acat]anull[afinal]")

    out = out_dir / "preview.mp4"
    args += [
        "-filter_complex", ";".join(filters),
        "-map", f"[{last}]", "-map", "[afinal]",
        "-t", f"{total:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
        "-c:a", "aac", "-b:a", "96k",
        "-movflags", "+faststart",
        str(out),
    ]  # fmt: skip
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {result.stderr.strip()[-2000:]}")
    return PreviewResult(path=str(out), duration_s=round(total, 3), width=w, height=h, notes=notes)


def _pan(mode: str, offset_x: float, src_w: int, src_h: int, spec: DraftSpec) -> float:
    """CapCut's transform_x for this crop (same maths as writer._crop_settings)."""
    overflow = src_w * (spec.height / src_h) - spec.width
    max_shift = (overflow / 2) / (spec.width / 2)
    base = {"left_third": max_shift, "right_third": -max_shift}.get(mode, 0.0)
    return max(-max_shift, min(max_shift, base + offset_x * max_shift))


def _atempo(speed: float) -> str:
    """atempo only takes 0.5-2.0 per stage, so chain stages for other speeds."""
    stages = []
    remaining = speed
    while remaining > 2.0:
        stages.append(2.0)
        remaining /= 2.0
    while remaining < 0.5:
        stages.append(0.5)
        remaining /= 0.5
    stages.append(remaining)
    return "".join(f",atempo={stage:.4f}" for stage in stages if abs(stage - 1.0) > 1e-6)


def _font(style: TextStyle, size_px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    family = _FONT_FAMILY.get(style.font or "", "sans")
    path = Path(_SYSTEM_FONTS[family])
    if not path.exists():
        path = Path(_SYSTEM_FONTS["sans"])
    if path.exists():
        return ImageFont.truetype(str(path), size_px)
    return ImageFont.load_default(size_px)


def _hex(color: str, alpha: float = 1.0) -> tuple[int, int, int, int]:
    value = color.lstrip("#")
    return (
        int(value[0:2], 16),
        int(value[2:4], 16),
        int(value[4:6], 16),
        round(alpha * 255),
    )


def _draw_text(text: _Text, canvas_w: int, out: Path) -> None:
    style = text.style
    # CapCut size 8 is roughly 1/20 of the canvas width per line height.
    size_px = max(8, round(style.size * canvas_w / 1080 * 6.5))
    font = _font(style, size_px)
    chars_per_line = max(8, int(canvas_w * 0.82 / (size_px * 0.55)))
    wrapped = "\n".join(textwrap.wrap(text.text, chars_per_line)) or text.text
    stroke = round((style.border_width or 40.0) / 100 * size_px * 0.25) if style.border_color else 0

    probe_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    left, top, right, bottom = (
        round(v)
        for v in probe_draw.multiline_textbbox(
            (0, 0), wrapped, font=font, align="center", stroke_width=stroke
        )
    )
    pad = max(4, size_px // 4)
    image = Image.new("RGBA", (right - left + 2 * pad, bottom - top + 2 * pad), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    if style.background_color:
        draw.rounded_rectangle(
            (0, 0, image.width - 1, image.height - 1),
            radius=pad,
            fill=_hex(style.background_color, style.background_alpha),
        )
    origin = (pad - left, pad - top)
    if style.shadow:
        offset = max(1, size_px // 15)
        draw.multiline_text(
            (origin[0] + offset, origin[1] + offset),
            wrapped,
            font=font,
            fill=(0, 0, 0, 200),
            align="center",
        )
    draw.multiline_text(
        origin,
        wrapped,
        font=font,
        fill=_hex(style.color),
        align="center",
        stroke_width=stroke,
        stroke_fill=_hex(style.border_color) if style.border_color else None,
    )
    image.save(out)

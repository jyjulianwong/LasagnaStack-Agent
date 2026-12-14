"""CapCut MCP server: tools for an agent to build a CapCut Desktop draft step by step.

The agent edits a persisted draft spec (`models.DraftSpec`) with small, granular
tools, checks it with `validate_draft`, watches it with `render_preview`, and only
`save_draft` writes a CapCut folder. Every editing tool returns the draft's full
timeline, so the agent always sees the result of its last edit without a second call.

Parameters are flat primitives (no nested objects): Gemini function declarations
and ADK's MCP-to-Gemini schema conversion handle those most reliably.

Run over stdio (an ADK agent spawns it) or streamable HTTP (one long-running server).
Logs go to stderr only: on stdio, stdout *is* the protocol.
"""

import logging
import shutil
from pathlib import Path
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field, ValidationError

from lasagnastack_agent.capcut_mcp import catalog, media, preview, validate
from lasagnastack_agent.capcut_mcp.catalog import (
    AnimationInKey,
    AnimationOutKey,
    CropMode,
    FontKey,
    TextPosition,
    TransitionKey,
)
from lasagnastack_agent.capcut_mcp.importer import import_draft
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
from lasagnastack_agent.capcut_mcp.store import DraftStore
from lasagnastack_agent.capcut_mcp.writer import CapCutWriter
from lasagnastack_agent.common.logging import configure_logging
from lasagnastack_agent.common.settings import Settings, get_settings

logger = logging.getLogger(__name__)

INSTRUCTIONS = """\
Builds a CapCut Desktop draft for a 9:16 short-form reel. Workflow: create_draft,
then add_clip for each cut in playback order (clips play back to back on one main
track; timeline positions are derived), then set_caption / add_overlay for text and
add_audio for music, validate_draft, render_preview to watch the result, and
save_draft. All times are seconds. Captions are relative to their clip's start and
can't outlive it; overlays and audio use absolute timeline times. Use probe_media to
learn a source's length and orientation, and list_catalog for every allowed font,
animation and transition key. Nothing reaches CapCut until save_draft."""

# Shared parameter declarations.
Font = Annotated[FontKey | None, Field(description="Font key from list_catalog; omit for default.")]
FontSize = Annotated[float, Field(ge=4.0, le=20.0, description="CapCut font size (4-20).")]
Color = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$", description="Text colour, #RRGGBB.")]
OptionalColor = Annotated[
    str | None, Field(pattern=r"^#[0-9A-Fa-f]{6}$", description="#RRGGBB; omit for none.")
]
BorderWidth = Annotated[
    float | None, Field(ge=0.0, le=100.0, description="Outline width (0-100, typically 30-50).")
]
Alpha = Annotated[float, Field(ge=0.0, le=1.0, description="Background box opacity (0-1).")]
AnimationIn = Annotated[AnimationInKey | None, Field(description="Entrance animation key.")]
AnimationOut = Annotated[AnimationOutKey | None, Field(description="Exit animation key.")]
Volume = Annotated[float, Field(ge=0.0, le=2.0, description="0 mutes, 1 is original, 2 is max.")]
Zoom = Annotated[
    float, Field(ge=1.0, le=3.0, description="Ken Burns scale (1 = none), e.g. 1.0 -> 1.15.")
]


def _invalid(exc: ValidationError) -> ValueError:
    """A compact, agent-readable message instead of pydantic's full report."""
    parts = [
        f"{'.'.join(str(p) for p in err['loc']) or 'value'}: {err['msg']}" for err in exc.errors()
    ]
    return ValueError("; ".join(parts))


def _style(**fields: Any) -> TextStyle:
    try:
        return TextStyle.model_validate(fields)
    except ValidationError as exc:
        raise _invalid(exc) from exc


def _rebuild[T: (Clip, Overlay, AudioItem)](model: T, changes: dict[str, Any]) -> T:
    """Apply edits through validation (model_copy would skip the validators)."""
    try:
        return type(model).model_validate({**model.model_dump(), **changes})
    except ValidationError as exc:
        raise _invalid(exc) from exc


def _given(**fields: Any) -> dict[str, Any]:
    return {key: value for key, value in fields.items() if value is not None}


def build_server(settings: Settings) -> FastMCP:
    store = DraftStore(settings.data_root_dir)
    writer = CapCutWriter(
        settings.data_root_dir, settings.capcut_drafts_dir, settings.capcut_app_version
    )
    roots = settings.media_roots
    mcp = FastMCP(
        "lasagnastack-capcut",
        instructions=INSTRUCTIONS,
        host=settings.capcut_mcp_host,
        port=settings.capcut_mcp_port,
    )

    @mcp.tool()
    def list_catalog() -> dict[str, object]:
        """List every allowed font, text animation, transition, text position and crop mode."""
        return catalog.describe()

    @mcp.tool()
    def probe_media(
        path: Annotated[
            str, Field(description="Absolute path to a local video, image or audio file.")
        ],
    ) -> dict[str, Any]:
        """Return a file's type, duration (s), display width/height (rotation applied), fps and
        whether it has audio."""
        resolved, _ = media.resolve(path, {"video", "image", "audio"}, roots)
        return media.probe(resolved).model_dump()

    @mcp.tool()
    def create_draft(
        name: Annotated[str, Field(min_length=1, description="Project name shown in CapCut.")],
        width: int = 1080,
        height: int = 1920,
        fps: int = 30,
    ) -> dict[str, object]:
        """Create an empty draft (default 1080x1920, 30 fps) and return it with its draft_id."""
        spec = store.create(DraftSpec(name=name, width=width, height=height, fps=fps))
        logger.info("draft created", extra={"data": {"draft_id": spec.id}})
        return spec.summary()

    @mcp.tool()
    def list_drafts() -> list[dict[str, object]]:
        """List existing drafts, most recently edited first."""
        return [
            {
                "draft_id": spec.id,
                "name": spec.name,
                "clip_count": len(spec.clips),
                "duration_s": round(spec.duration_s, 3),
                "updated_at": spec.updated_at.isoformat(),
                "last_saved_path": spec.last_saved_path,
            }
            for spec in store.list()
        ]

    @mcp.tool()
    def get_draft(draft_id: str) -> dict[str, object]:
        """Return a draft's full timeline: clips with derived positions, captions, overlays, audio."""
        return store.load(draft_id).summary()

    @mcp.tool()
    def delete_draft(
        draft_id: str,
        remove_from_capcut: Annotated[
            bool,
            Field(description="Also delete the saved project from CapCut's drafts folder."),
        ] = False,
    ) -> dict[str, object]:
        """Delete a draft's spec, local build and preview. Its CapCut project is kept unless
        remove_from_capcut is true."""
        spec = store.load(draft_id)
        removed_capcut = None
        if remove_from_capcut and spec.capcut_folder_name:
            target = settings.capcut_drafts_dir / spec.capcut_folder_name
            if target.is_dir():
                writer.unregister(target)
                shutil.rmtree(target)
                removed_capcut = str(target)
        store.delete(draft_id)
        return {"deleted": draft_id, "removed_capcut_project": removed_capcut}

    @mcp.tool()
    def add_clip(
        draft_id: str,
        source_path: Annotated[
            str, Field(description="Absolute path to a local .mp4/.mov, or a .jpg/.png still.")
        ],
        source_start_s: Annotated[
            float, Field(ge=0.0, description="In-point in the source (s); 0 for a still.")
        ],
        source_end_s: Annotated[
            float,
            Field(
                gt=0.0, description="Out-point in the source (s); for a still, how long it shows."
            ),
        ],
        speed: Annotated[float, Field(ge=0.1, le=10.0)] = 1.0,
        volume: Volume = 1.0,
        crop_mode: Annotated[
            CropMode, Field(description="Which third of a landscape source fills the frame.")
        ] = "center",
        crop_offset_x: Annotated[
            float, Field(ge=-1.0, le=1.0, description="Fine pan within the crop (-1 to 1).")
        ] = 0.0,
        zoom_start: Zoom = 1.0,
        zoom_end: Zoom = 1.0,
        transition_out: Annotated[
            TransitionKey, Field(description="Transition into the next clip.")
        ] = "cut",
        index: Annotated[
            int | None, Field(ge=0, description="Insert position; omit to append at the end.")
        ] = None,
    ) -> dict[str, object]:
        """Add a cut of a video (or a still image) to the main track, appended or inserted at index."""
        spec = store.load(draft_id)
        source, kind = media.resolve(source_path, {"video", "image"}, roots)
        info = media.probe(source)
        try:
            clip = Clip(
                source_path=str(source),
                media_type=kind,  # type: ignore[arg-type]
                source_duration_s=info.duration_s or IMAGE_MAX_DURATION_S,
                source_start_s=source_start_s,
                source_end_s=source_end_s,
                speed=speed,
                volume=volume,
                crop=Crop(mode=crop_mode, offset_x=crop_offset_x),
                zoom_start=zoom_start,
                zoom_end=zoom_end,
                transition_out=transition_out,
            )
        except ValidationError as exc:
            raise _invalid(exc) from exc
        if index is None:
            spec.clips.append(clip)
        else:
            spec.clips.insert(min(index, len(spec.clips)), clip)
        return store.save(spec).summary()

    @mcp.tool()
    def update_clip(
        draft_id: str,
        clip_id: str,
        source_start_s: Annotated[float | None, Field(ge=0.0)] = None,
        source_end_s: Annotated[float | None, Field(gt=0.0)] = None,
        speed: Annotated[float | None, Field(ge=0.1, le=10.0)] = None,
        volume: Annotated[float | None, Field(ge=0.0, le=2.0)] = None,
        crop_mode: CropMode | None = None,
        crop_offset_x: Annotated[float | None, Field(ge=-1.0, le=1.0)] = None,
        zoom_start: Annotated[float | None, Field(ge=1.0, le=3.0)] = None,
        zoom_end: Annotated[float | None, Field(ge=1.0, le=3.0)] = None,
        transition_out: TransitionKey | None = None,
    ) -> dict[str, object]:
        """Change a clip's trim, speed, volume, crop, zoom or transition; omitted fields stay."""
        spec = store.load(draft_id)
        index = spec.clip_index(clip_id)
        clip = spec.clips[index]
        changes = _given(
            source_start_s=source_start_s,
            source_end_s=source_end_s,
            speed=speed,
            volume=volume,
            zoom_start=zoom_start,
            zoom_end=zoom_end,
            transition_out=transition_out,
        )
        if crop_mode is not None or crop_offset_x is not None:
            changes["crop"] = {
                "mode": crop_mode if crop_mode is not None else clip.crop.mode,
                "offset_x": crop_offset_x if crop_offset_x is not None else clip.crop.offset_x,
            }
        spec.clips[index] = _rebuild(clip, changes)
        return store.save(spec).summary()

    @mcp.tool()
    def move_clip(
        draft_id: str,
        clip_id: str,
        index: Annotated[int, Field(ge=0, description="New position in playback order.")],
    ) -> dict[str, object]:
        """Move a clip to a new position in playback order."""
        spec = store.load(draft_id)
        clip = spec.clips.pop(spec.clip_index(clip_id))
        spec.clips.insert(min(index, len(spec.clips)), clip)
        return store.save(spec).summary()

    @mcp.tool()
    def remove_clip(draft_id: str, clip_id: str) -> dict[str, object]:
        """Remove a clip (and its caption) from the timeline."""
        spec = store.load(draft_id)
        spec.clips.pop(spec.clip_index(clip_id))
        return store.save(spec).summary()

    @mcp.tool()
    def set_caption(
        draft_id: str,
        clip_id: str,
        text: Annotated[str, Field(min_length=1)],
        start_s: Annotated[
            float, Field(ge=0.0, description="Seconds after the clip starts.")
        ] = 0.0,
        end_s: Annotated[
            float | None,
            Field(gt=0.0, description="Seconds after the clip starts; omit for the clip's end."),
        ] = None,
        position: TextPosition = "bottom",
        font: Font = None,
        font_size: FontSize = 8.0,
        color: Color = "#FFFFFF",
        bold: bool = True,
        italic: bool = False,
        border_color: OptionalColor = None,
        border_width: BorderWidth = None,
        shadow: bool = False,
        background_color: OptionalColor = None,
        background_alpha: Alpha = 1.0,
        animation_in: AnimationIn = None,
        animation_out: AnimationOut = None,
    ) -> dict[str, object]:
        """Set (or replace) a clip's caption. Times are relative to the clip's own start."""
        spec = store.load(draft_id)
        index = spec.clip_index(clip_id)
        clip = spec.clips[index]
        style = _style(
            font=font,
            size=font_size,
            color=color,
            bold=bold,
            italic=italic,
            border_color=border_color,
            border_width=border_width,
            shadow=shadow,
            background_color=background_color,
            background_alpha=background_alpha,
            animation_in=animation_in,
            animation_out=animation_out,
        )
        try:
            caption = Caption(
                text=text,
                start_s=start_s,
                end_s=end_s if end_s is not None else round(clip.duration_s, 3),
                position=position,
                style=style,
            )
        except ValidationError as exc:
            raise _invalid(exc) from exc
        spec.clips[index] = clip.model_copy(update={"caption": caption})
        return store.save(spec).summary()

    @mcp.tool()
    def remove_caption(draft_id: str, clip_id: str) -> dict[str, object]:
        """Remove a clip's caption."""
        spec = store.load(draft_id)
        index = spec.clip_index(clip_id)
        spec.clips[index] = spec.clips[index].model_copy(update={"caption": None})
        return store.save(spec).summary()

    @mcp.tool()
    def add_overlay(
        draft_id: str,
        text: Annotated[str, Field(min_length=1)],
        start_s: Annotated[float, Field(ge=0.0, description="Seconds from the reel's start.")],
        end_s: Annotated[float, Field(gt=0.0, description="Seconds from the reel's start.")],
        position: TextPosition = "top",
        font: Font = None,
        font_size: FontSize = 8.0,
        color: Color = "#FFFFFF",
        bold: bool = True,
        italic: bool = False,
        border_color: OptionalColor = None,
        border_width: BorderWidth = None,
        shadow: bool = False,
        background_color: OptionalColor = None,
        background_alpha: Alpha = 1.0,
        animation_in: AnimationIn = None,
        animation_out: AnimationOut = None,
    ) -> dict[str, object]:
        """Add timeline text at absolute times; it may span several clips (e.g. a title)."""
        spec = store.load(draft_id)
        style = _style(
            font=font,
            size=font_size,
            color=color,
            bold=bold,
            italic=italic,
            border_color=border_color,
            border_width=border_width,
            shadow=shadow,
            background_color=background_color,
            background_alpha=background_alpha,
            animation_in=animation_in,
            animation_out=animation_out,
        )
        try:
            overlay = Overlay(
                text=text, start_s=start_s, end_s=end_s, position=position, style=style
            )
        except ValidationError as exc:
            raise _invalid(exc) from exc
        spec.overlays.append(overlay)
        return store.save(spec).summary()

    @mcp.tool()
    def update_overlay(
        draft_id: str,
        overlay_id: str,
        text: Annotated[str | None, Field(min_length=1)] = None,
        start_s: Annotated[float | None, Field(ge=0.0)] = None,
        end_s: Annotated[float | None, Field(gt=0.0)] = None,
        position: TextPosition | None = None,
        font: Font = None,
        font_size: Annotated[float | None, Field(ge=4.0, le=20.0)] = None,
        color: OptionalColor = None,
        bold: bool | None = None,
        italic: bool | None = None,
        border_color: OptionalColor = None,
        border_width: BorderWidth = None,
        shadow: bool | None = None,
        background_color: OptionalColor = None,
        background_alpha: Annotated[float | None, Field(ge=0.0, le=1.0)] = None,
        animation_in: AnimationIn = None,
        animation_out: AnimationOut = None,
    ) -> dict[str, object]:
        """Change an overlay's text, timing, position or style; omitted fields stay as they are."""
        spec = store.load(draft_id)
        overlay = spec.overlay(overlay_id)
        style_changes = _given(
            font=font,
            size=font_size,
            color=color,
            bold=bold,
            italic=italic,
            border_color=border_color,
            border_width=border_width,
            shadow=shadow,
            background_color=background_color,
            background_alpha=background_alpha,
            animation_in=animation_in,
            animation_out=animation_out,
        )
        changes = _given(text=text, start_s=start_s, end_s=end_s, position=position)
        if style_changes:
            changes["style"] = {**overlay.style.model_dump(), **style_changes}
        spec.overlays[spec.overlays.index(overlay)] = _rebuild(overlay, changes)
        return store.save(spec).summary()

    @mcp.tool()
    def remove_overlay(draft_id: str, overlay_id: str) -> dict[str, object]:
        """Remove an overlay."""
        spec = store.load(draft_id)
        spec.overlays.remove(spec.overlay(overlay_id))
        return store.save(spec).summary()

    @mcp.tool()
    def add_audio(
        draft_id: str,
        source_path: Annotated[str, Field(description="Absolute path to a .mp3/.m4a/.wav/.aac.")],
        source_start_s: Annotated[
            float, Field(ge=0.0, description="In-point in the audio (s).")
        ] = 0.0,
        source_end_s: Annotated[
            float | None,
            Field(gt=0.0, description="Out-point in the audio (s); omit to fit the reel."),
        ] = None,
        timeline_start_s: Annotated[
            float, Field(ge=0.0, description="Where it starts on the reel (s).")
        ] = 0.0,
        volume: Volume = 1.0,
        fade_in_s: Annotated[float, Field(ge=0.0, le=10.0)] = 0.0,
        fade_out_s: Annotated[float, Field(ge=0.0, le=10.0)] = 0.0,
    ) -> dict[str, object]:
        """Add background music or voiceover on its own track. Lower clip volume with
        update_clip if it should sit under the footage's own sound."""
        spec = store.load(draft_id)
        source, _ = media.resolve(source_path, {"audio"}, roots)
        info = media.probe(source)
        duration = info.duration_s or 0.0
        if source_end_s is None:
            remaining = spec.duration_s - timeline_start_s
            source_end_s = min(duration, source_start_s + remaining) if remaining > 0 else duration
        try:
            item = AudioItem(
                source_path=str(source),
                source_duration_s=duration,
                source_start_s=source_start_s,
                source_end_s=source_end_s,
                timeline_start_s=timeline_start_s,
                volume=volume,
                fade_in_s=fade_in_s,
                fade_out_s=fade_out_s,
            )
        except ValidationError as exc:
            raise _invalid(exc) from exc
        spec.audio.append(item)
        return store.save(spec).summary()

    @mcp.tool()
    def update_audio(
        draft_id: str,
        audio_id: str,
        source_start_s: Annotated[float | None, Field(ge=0.0)] = None,
        source_end_s: Annotated[float | None, Field(gt=0.0)] = None,
        timeline_start_s: Annotated[float | None, Field(ge=0.0)] = None,
        volume: Annotated[float | None, Field(ge=0.0, le=2.0)] = None,
        fade_in_s: Annotated[float | None, Field(ge=0.0, le=10.0)] = None,
        fade_out_s: Annotated[float | None, Field(ge=0.0, le=10.0)] = None,
    ) -> dict[str, object]:
        """Change an audio item's trim, position, volume or fades; omitted fields stay."""
        spec = store.load(draft_id)
        item = spec.audio_item(audio_id)
        changes = _given(
            source_start_s=source_start_s,
            source_end_s=source_end_s,
            timeline_start_s=timeline_start_s,
            volume=volume,
            fade_in_s=fade_in_s,
            fade_out_s=fade_out_s,
        )
        spec.audio[spec.audio.index(item)] = _rebuild(item, changes)
        return store.save(spec).summary()

    @mcp.tool()
    def remove_audio(draft_id: str, audio_id: str) -> dict[str, object]:
        """Remove an audio item."""
        spec = store.load(draft_id)
        spec.audio.remove(spec.audio_item(audio_id))
        return store.save(spec).summary()

    @mcp.tool()
    def validate_draft(draft_id: str) -> dict[str, object]:
        """Check a draft for problems that would break the CapCut project. Errors block saving."""
        spec = store.load(draft_id)
        issues = validate.check(spec)
        return {
            "ok": not validate.errors(issues),
            "duration_s": round(spec.duration_s, 3),
            "issues": [issue.model_dump() for issue in issues],
        }

    @mcp.tool()
    def render_preview(
        draft_id: str,
        width: Annotated[
            int, Field(ge=180, le=1080, description="Preview width in pixels (height follows).")
        ] = preview.PREVIEW_WIDTH,
    ) -> dict[str, object]:
        """Render a small MP4 of the draft (trims, speed, crop, zoom, text, audio) to watch the cut.
        Approximations are listed in `notes`. Returns the file path."""
        spec = store.load(draft_id)
        blocking = validate.errors(validate.check(spec))
        if blocking:
            raise ValueError(
                "draft has errors; fix them first: "
                + "; ".join(f"{issue.where}: {issue.message}" for issue in blocking)
            )
        result = preview.render(spec, store.draft_dir(spec.id) / "preview", width)
        spec.last_preview_path = result.path
        store.save(spec)
        return result.model_dump()

    @mcp.tool()
    def save_draft(
        draft_id: str,
        export_to_capcut: Annotated[
            bool, Field(description="Copy into CapCut Desktop's drafts folder and register it.")
        ] = True,
    ) -> dict[str, object]:
        """Write the draft as a CapCut project. Re-saving replaces the same CapCut project."""
        spec = store.load(draft_id)
        blocking = validate.errors(validate.check(spec))
        if blocking:
            raise ValueError(
                "draft has errors; fix them first: "
                + "; ".join(f"{issue.where}: {issue.message}" for issue in blocking)
            )
        result = writer.save(spec, export=export_to_capcut)
        spec.last_saved_path = result.capcut_path or result.local_path
        store.save(spec)
        logger.info("draft saved", extra={"data": {"draft_id": spec.id, **result.model_dump()}})
        return result.model_dump()

    @mcp.tool()
    def import_capcut_draft(
        path: Annotated[
            str,
            Field(description="A CapCut draft folder (holding draft_info.json), e.g. a hand edit."),
        ],
        name: Annotated[str | None, Field(description="Name for the new draft.")] = None,
    ) -> dict[str, object]:
        """Read a CapCut draft folder into a new draft, to keep editing it or to use as a reference.
        Effects outside list_catalog's vocabulary are dropped."""
        folder = Path(path).expanduser().resolve()
        spec = import_draft(folder, name)
        return store.create(spec).summary()

    return mcp


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    build_server(settings).run(transport=settings.capcut_mcp_transport)


if __name__ == "__main__":
    main()

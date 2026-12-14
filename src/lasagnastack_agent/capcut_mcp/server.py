"""CapCut MCP server: tools for an agent to build a CapCut Desktop draft step by step.

The agent edits a persisted draft spec (`models.DraftSpec`) with small, granular
tools, checks it with `validate_draft`, and only `save_draft` writes a CapCut
folder. Every tool returns the draft's full timeline, so the agent always sees the
result of its last edit without a second call.

Parameters are flat primitives (no nested objects): Gemini function declarations
and ADK's MCP-to-Gemini schema conversion handle those most reliably.

Run over stdio (an ADK agent spawns it) or streamable HTTP (one long-running server).
Logs go to stderr only: on stdio, stdout *is* the protocol.
"""

import logging
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field, ValidationError

from lasagnastack_agent.capcut_mcp import catalog, media, validate
from lasagnastack_agent.capcut_mcp.catalog import (
    AnimationInKey,
    AnimationOutKey,
    CropMode,
    FontKey,
    TextPosition,
    TransitionKey,
)
from lasagnastack_agent.capcut_mcp.models import Caption, Clip, Crop, DraftSpec, Overlay, TextStyle
from lasagnastack_agent.capcut_mcp.store import DraftStore
from lasagnastack_agent.capcut_mcp.writer import CapCutWriter
from lasagnastack_agent.common.logging import configure_logging
from lasagnastack_agent.common.settings import Settings, get_settings

logger = logging.getLogger(__name__)

INSTRUCTIONS = """\
Builds a CapCut Desktop draft for a 9:16 short-form reel. Workflow: create_draft,
then add_clip for each cut in playback order (clips play back to back on one main
track; timeline positions are derived), then set_caption / add_overlay for text,
validate_draft, and save_draft. All times are seconds. Captions are relative to their
clip's start and can't outlive it; overlays are absolute and may span cuts. Use
probe_media to learn a source's length and orientation, and list_catalog for every
allowed font, animation and transition key. Nothing reaches CapCut until save_draft."""

# Shared parameter declarations for the two text tools.
Font = Annotated[FontKey | None, Field(description="Font key from list_catalog; omit for default.")]
FontSize = Annotated[float, Field(ge=4.0, le=20.0, description="CapCut font size (4-20).")]
Color = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$", description="Text colour, #RRGGBB.")]
BorderColor = Annotated[
    str | None,
    Field(pattern=r"^#[0-9A-Fa-f]{6}$", description="Outline colour #RRGGBB; omit for none."),
]
BorderWidth = Annotated[
    float | None, Field(ge=0.0, le=100.0, description="Outline width (0-100, typically 30-50).")
]
AnimationIn = Annotated[AnimationInKey | None, Field(description="Entrance animation key.")]
AnimationOut = Annotated[AnimationOutKey | None, Field(description="Exit animation key.")]


def _style(
    font: str | None,
    font_size: float,
    color: str,
    bold: bool,
    italic: bool,
    border_color: str | None,
    border_width: float | None,
    animation_in: str | None,
    animation_out: str | None,
) -> TextStyle:
    return TextStyle.model_validate(
        {
            "font": font,
            "size": font_size,
            "color": color,
            "bold": bold,
            "italic": italic,
            "border_color": border_color,
            "border_width": border_width,
            "animation_in": animation_in,
            "animation_out": animation_out,
        }
    )


def _rebuild_clip(clip: Clip, changes: dict[str, Any]) -> Clip:
    """Apply edits through validation (model_copy would skip the validators)."""
    try:
        return Clip.model_validate({**clip.model_dump(), **changes})
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc


def build_server(settings: Settings) -> FastMCP:
    store = DraftStore(settings.data_root_dir)
    writer = CapCutWriter(
        settings.data_root_dir, settings.capcut_drafts_dir, settings.capcut_app_version
    )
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
        path: Annotated[str, Field(description="Absolute path to a local .mp4 or .mov file.")],
    ) -> dict[str, Any]:
        """Return a source clip's duration (s), display width/height (rotation applied) and fps."""
        return media.probe(media.resolve_video(path)).model_dump()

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
        """Return a draft's full timeline: clips with derived positions, captions, overlays."""
        return store.load(draft_id).summary()

    @mcp.tool()
    def add_clip(
        draft_id: str,
        source_path: Annotated[str, Field(description="Absolute path to a local .mp4/.mov.")],
        source_start_s: Annotated[float, Field(ge=0.0, description="In-point in the source (s).")],
        source_end_s: Annotated[float, Field(gt=0.0, description="Out-point in the source (s).")],
        speed: Annotated[float, Field(ge=0.1, le=10.0)] = 1.0,
        crop_mode: Annotated[
            CropMode, Field(description="Which third of a landscape source fills the frame.")
        ] = "center",
        crop_offset_x: Annotated[
            float, Field(ge=-1.0, le=1.0, description="Fine pan within the crop (-1 to 1).")
        ] = 0.0,
        transition_out: Annotated[
            TransitionKey, Field(description="Transition into the next clip.")
        ] = "cut",
        index: Annotated[
            int | None, Field(ge=0, description="Insert position; omit to append at the end.")
        ] = None,
    ) -> dict[str, object]:
        """Add a cut of a source clip to the main track (appended, or inserted at index)."""
        spec = store.load(draft_id)
        source = media.resolve_video(source_path)
        info = media.probe(source)
        try:
            clip = Clip(
                source_path=str(source),
                source_duration_s=info.duration_s,
                source_start_s=source_start_s,
                source_end_s=source_end_s,
                speed=speed,
                crop=Crop(mode=crop_mode, offset_x=crop_offset_x),
                transition_out=transition_out,
            )
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc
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
        crop_mode: CropMode | None = None,
        crop_offset_x: Annotated[float | None, Field(ge=-1.0, le=1.0)] = None,
        transition_out: TransitionKey | None = None,
    ) -> dict[str, object]:
        """Change a clip's trim, speed, crop or transition; omitted fields stay as they are."""
        spec = store.load(draft_id)
        index = spec.clip_index(clip_id)
        clip = spec.clips[index]
        changes: dict[str, Any] = {
            key: value
            for key, value in {
                "source_start_s": source_start_s,
                "source_end_s": source_end_s,
                "speed": speed,
                "transition_out": transition_out,
            }.items()
            if value is not None
        }
        if crop_mode is not None or crop_offset_x is not None:
            changes["crop"] = {
                "mode": crop_mode if crop_mode is not None else clip.crop.mode,
                "offset_x": crop_offset_x if crop_offset_x is not None else clip.crop.offset_x,
            }
        spec.clips[index] = _rebuild_clip(clip, changes)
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
        border_color: BorderColor = None,
        border_width: BorderWidth = None,
        animation_in: AnimationIn = None,
        animation_out: AnimationOut = None,
    ) -> dict[str, object]:
        """Set (or replace) a clip's caption. Times are relative to the clip's own start."""
        spec = store.load(draft_id)
        index = spec.clip_index(clip_id)
        clip = spec.clips[index]
        try:
            caption = Caption(
                text=text,
                start_s=start_s,
                end_s=end_s if end_s is not None else round(clip.duration_s, 3),
                position=position,
                style=_style(
                    font,
                    font_size,
                    color,
                    bold,
                    italic,
                    border_color,
                    border_width,
                    animation_in,
                    animation_out,
                ),
            )
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc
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
        border_color: BorderColor = None,
        border_width: BorderWidth = None,
        animation_in: AnimationIn = None,
        animation_out: AnimationOut = None,
    ) -> dict[str, object]:
        """Add timeline text at absolute times; it may span several clips (e.g. a title)."""
        spec = store.load(draft_id)
        try:
            overlay = Overlay(
                text=text,
                start_s=start_s,
                end_s=end_s,
                position=position,
                style=_style(
                    font,
                    font_size,
                    color,
                    bold,
                    italic,
                    border_color,
                    border_width,
                    animation_in,
                    animation_out,
                ),
            )
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc
        spec.overlays.append(overlay)
        return store.save(spec).summary()

    @mcp.tool()
    def remove_overlay(draft_id: str, overlay_id: str) -> dict[str, object]:
        """Remove an overlay."""
        spec = store.load(draft_id)
        spec.overlays.remove(spec.overlay(overlay_id))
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

    return mcp


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    build_server(settings).run(transport=settings.capcut_mcp_transport)


if __name__ == "__main__":
    main()

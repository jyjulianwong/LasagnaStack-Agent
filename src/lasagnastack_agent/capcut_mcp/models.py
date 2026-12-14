"""The draft spec: an editor-agnostic timeline the MCP tools edit.

Tools never touch a CapCut draft directly. They edit this small, persisted spec, and
only `save_draft` turns it into a CapCut folder (`writer.py`), and `render_preview`
into an MP4 (`preview.py`). So the agent can inspect and undo freely, a server
restart loses nothing, and CapCut-format churn is confined to one module.

All times are seconds (floats). The main track is sequential: clips play back to
back in list order, so a clip's timeline position is derived, never stored, and
gaps or overlaps on the main track are impossible by construction. Background audio
sits on its own tracks at absolute timeline positions.
"""

from datetime import UTC, datetime
from typing import Literal, Self
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from lasagnastack_agent.capcut_mcp.catalog import (
    AnimationInKey,
    AnimationOutKey,
    CropMode,
    FontKey,
    TextPosition,
    TransitionKey,
)

HexColor = str
_HEX = r"^#[0-9A-Fa-f]{6}$"
# A still image has no length of its own; this is how long one may be shown.
IMAGE_MAX_DURATION_S = 60.0


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:8]}"


def now_utc() -> datetime:
    return datetime.now(UTC)


class TextStyle(BaseModel):
    font: FontKey | None = None
    size: float = Field(default=8.0, ge=4.0, le=20.0)
    color: HexColor = Field(default="#FFFFFF", pattern=_HEX)
    bold: bool = True
    italic: bool = False
    border_color: HexColor | None = Field(default=None, pattern=_HEX)
    border_width: float | None = Field(default=None, ge=0.0, le=100.0)
    shadow: bool = False
    # A filled box behind the text (CapCut "background"), with its opacity.
    background_color: HexColor | None = Field(default=None, pattern=_HEX)
    background_alpha: float = Field(default=1.0, ge=0.0, le=1.0)
    animation_in: AnimationInKey | None = None
    animation_out: AnimationOutKey | None = None


class Caption(BaseModel):
    """Text scoped to one clip: times are relative to that clip's own start."""

    text: str = Field(min_length=1)
    start_s: float = Field(ge=0.0)
    end_s: float = Field(gt=0.0)
    position: TextPosition = "bottom"
    style: TextStyle = Field(default_factory=TextStyle)


class Overlay(BaseModel):
    """Text scoped to the whole timeline: times are absolute, and may span cuts."""

    id: str = Field(default_factory=lambda: new_id("ov"))
    text: str = Field(min_length=1)
    start_s: float = Field(ge=0.0)
    end_s: float = Field(gt=0.0)
    position: TextPosition = "top"
    style: TextStyle = Field(default_factory=TextStyle)


class Crop(BaseModel):
    """Which part of a landscape source fills the portrait canvas."""

    mode: CropMode = "center"
    # Fine nudge within the overflow, as a fraction of the maximum pan (-1 to 1).
    offset_x: float = Field(default=0.0, ge=-1.0, le=1.0)


class Clip(BaseModel):
    id: str = Field(default_factory=lambda: new_id("clip"))
    source_path: str
    media_type: Literal["video", "image"] = "video"
    # Probed once when the clip is added, so validation never re-reads the file.
    # For an image, the longest it may be shown.
    source_duration_s: float = Field(gt=0.0)
    # For an image, start is always 0 and end is how long it's shown.
    source_start_s: float = Field(ge=0.0)
    source_end_s: float = Field(gt=0.0)
    speed: float = Field(default=1.0, ge=0.1, le=10.0)
    # The clip's own audio (0 mutes it under music; up to 2x boost).
    volume: float = Field(default=1.0, ge=0.0, le=2.0)
    crop: Crop = Field(default_factory=Crop)
    # Ken Burns: scale at the clip's first and last frame (1.0 = no zoom).
    zoom_start: float = Field(default=1.0, ge=1.0, le=3.0)
    zoom_end: float = Field(default=1.0, ge=1.0, le=3.0)
    transition_out: TransitionKey = "cut"
    caption: Caption | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.source_end_s <= self.source_start_s:
            raise ValueError(
                f"source_end_s ({self.source_end_s}) must be after source_start_s "
                f"({self.source_start_s})"
            )
        if self.media_type == "image" and (self.source_start_s != 0 or self.speed != 1.0):
            raise ValueError("an image clip starts at 0 and plays at speed 1")
        return self

    @property
    def duration_s(self) -> float:
        """Length on the timeline, after speed."""
        return (self.source_end_s - self.source_start_s) / self.speed

    @property
    def has_zoom(self) -> bool:
        return self.zoom_start != 1.0 or self.zoom_end != 1.0


class AudioItem(BaseModel):
    """Background audio (music, voiceover) at an absolute timeline position."""

    id: str = Field(default_factory=lambda: new_id("aud"))
    source_path: str
    source_duration_s: float = Field(gt=0.0)
    source_start_s: float = Field(ge=0.0)
    source_end_s: float = Field(gt=0.0)
    timeline_start_s: float = Field(default=0.0, ge=0.0)
    volume: float = Field(default=1.0, ge=0.0, le=2.0)
    fade_in_s: float = Field(default=0.0, ge=0.0, le=10.0)
    fade_out_s: float = Field(default=0.0, ge=0.0, le=10.0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.source_end_s <= self.source_start_s:
            raise ValueError("source_end_s must be after source_start_s")
        return self

    @property
    def duration_s(self) -> float:
        return self.source_end_s - self.source_start_s

    @property
    def timeline_end_s(self) -> float:
        return self.timeline_start_s + self.duration_s


class DraftSpec(BaseModel):
    id: str = Field(default_factory=lambda: new_id("draft"))
    name: str = Field(min_length=1)
    width: int = 1080
    height: int = 1920
    fps: int = 30
    clips: list[Clip] = Field(default_factory=list)
    overlays: list[Overlay] = Field(default_factory=list)
    audio: list[AudioItem] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=now_utc)
    updated_at: datetime = Field(default_factory=now_utc)
    # Fixed on first save, so re-saving replaces the same CapCut project instead of
    # piling up copies on CapCut's home screen.
    capcut_folder_name: str | None = None
    last_saved_path: str | None = None
    last_preview_path: str | None = None

    @property
    def duration_s(self) -> float:
        return sum(clip.duration_s for clip in self.clips)

    def clip_starts(self) -> list[float]:
        starts, position = [], 0.0
        for clip in self.clips:
            starts.append(position)
            position += clip.duration_s
        return starts

    def clip(self, clip_id: str) -> Clip:
        for clip in self.clips:
            if clip.id == clip_id:
                return clip
        raise ValueError(f"no clip {clip_id!r} in draft {self.id!r}")

    def clip_index(self, clip_id: str) -> int:
        return self.clips.index(self.clip(clip_id))

    def overlay(self, overlay_id: str) -> Overlay:
        for overlay in self.overlays:
            if overlay.id == overlay_id:
                return overlay
        raise ValueError(f"no overlay {overlay_id!r} in draft {self.id!r}")

    def audio_item(self, audio_id: str) -> AudioItem:
        for item in self.audio:
            if item.id == audio_id:
                return item
        raise ValueError(f"no audio {audio_id!r} in draft {self.id!r}")

    def timeline(self) -> list[dict[str, object]]:
        """Each clip with its derived timeline position: what an agent reasons over."""
        rows: list[dict[str, object]] = []
        for index, (clip, start) in enumerate(zip(self.clips, self.clip_starts(), strict=True)):
            rows.append(
                {
                    "index": index,
                    "clip_id": clip.id,
                    "source": clip.source_path,
                    "media_type": clip.media_type,
                    "source_start_s": clip.source_start_s,
                    "source_end_s": clip.source_end_s,
                    "speed": clip.speed,
                    "volume": clip.volume,
                    "timeline_start_s": round(start, 3),
                    "timeline_end_s": round(start + clip.duration_s, 3),
                    "crop": clip.crop.model_dump(),
                    "zoom": [clip.zoom_start, clip.zoom_end],
                    "transition_out": clip.transition_out,
                    "caption": clip.caption.model_dump() if clip.caption else None,
                }
            )
        return rows

    def summary(self) -> dict[str, object]:
        """The full view returned by most editing tools."""
        return {
            "draft_id": self.id,
            "name": self.name,
            "canvas": {"width": self.width, "height": self.height, "fps": self.fps},
            "duration_s": round(self.duration_s, 3),
            "clips": self.timeline(),
            "overlays": [overlay.model_dump() for overlay in self.overlays],
            "audio": [item.model_dump() for item in self.audio],
            "last_saved_path": self.last_saved_path,
            "last_preview_path": self.last_preview_path,
        }

"""The draft spec: an editor-agnostic timeline the MCP tools edit.

Tools never touch a CapCut draft directly. They edit this small, persisted spec, and
only `save_draft` turns it into a CapCut folder (`writer.py`). So the agent can
inspect and undo freely, a server restart loses nothing, and CapCut-format churn is
confined to one module.

All times are seconds (floats). The main track is sequential: clips play back to
back in list order, so a clip's timeline position is derived, never stored, and
gaps or overlaps on the main track are impossible by construction.
"""

from datetime import UTC, datetime
from typing import Self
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


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:8]}"


def now_utc() -> datetime:
    return datetime.now(UTC)


class TextStyle(BaseModel):
    font: FontKey | None = None
    size: float = Field(default=8.0, ge=4.0, le=20.0)
    color: str = Field(default="#FFFFFF", pattern=r"^#[0-9A-Fa-f]{6}$")
    bold: bool = True
    italic: bool = False
    border_color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    border_width: float | None = Field(default=None, ge=0.0, le=100.0)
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
    # Probed once when the clip is added, so validation never re-reads the file.
    source_duration_s: float = Field(gt=0.0)
    source_start_s: float = Field(ge=0.0)
    source_end_s: float = Field(gt=0.0)
    speed: float = Field(default=1.0, ge=0.1, le=10.0)
    crop: Crop = Field(default_factory=Crop)
    transition_out: TransitionKey = "cut"
    caption: Caption | None = None

    @model_validator(mode="after")
    def _source_range_is_ordered(self) -> Self:
        if self.source_end_s <= self.source_start_s:
            raise ValueError(
                f"source_end_s ({self.source_end_s}) must be after source_start_s "
                f"({self.source_start_s})"
            )
        return self

    @property
    def duration_s(self) -> float:
        """Length on the timeline, after speed."""
        return (self.source_end_s - self.source_start_s) / self.speed


class DraftSpec(BaseModel):
    id: str = Field(default_factory=lambda: new_id("draft"))
    name: str = Field(min_length=1)
    width: int = 1080
    height: int = 1920
    fps: int = 30
    clips: list[Clip] = Field(default_factory=list)
    overlays: list[Overlay] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=now_utc)
    updated_at: datetime = Field(default_factory=now_utc)
    # Fixed on first save, so re-saving replaces the same CapCut project instead of
    # piling up copies on CapCut's home screen.
    capcut_folder_name: str | None = None
    last_saved_path: str | None = None

    @property
    def duration_s(self) -> float:
        return sum(clip.duration_s for clip in self.clips)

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

    def timeline(self) -> list[dict[str, object]]:
        """Each clip with its derived timeline position: what an agent reasons over."""
        rows: list[dict[str, object]] = []
        position = 0.0
        for index, clip in enumerate(self.clips):
            rows.append(
                {
                    "index": index,
                    "clip_id": clip.id,
                    "source": clip.source_path,
                    "source_start_s": clip.source_start_s,
                    "source_end_s": clip.source_end_s,
                    "speed": clip.speed,
                    "timeline_start_s": round(position, 3),
                    "timeline_end_s": round(position + clip.duration_s, 3),
                    "crop": clip.crop.model_dump(),
                    "transition_out": clip.transition_out,
                    "caption": clip.caption.model_dump() if clip.caption else None,
                }
            )
            position += clip.duration_s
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
            "last_saved_path": self.last_saved_path,
        }

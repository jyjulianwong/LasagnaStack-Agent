"""Structured outputs of the video model and the agents.

Ported from LasagnaStack's `models/reel_pipeline/`, with times in seconds (as the
CapCut MCP tools take them) instead of "MM:SS.D" strings. No `dict` fields: Gemini's
structured output rejects the `additionalProperties` pydantic emits for them.
"""

from typing import Literal

from pydantic import BaseModel, Field

ShotType = Literal[
    "establishing",
    "action",
    "reaction",
    "detail_closeup",
    "cutaway",
    "talking_head",
    "b_roll",
    "other",
]
BestUse = Literal[
    "hook",
    "establish_location",
    "payoff_reaction",
    "detail",
    "transition",
    "callout",
    "outro",
]


class Segment(BaseModel):
    id: str = Field(description="Unique within the clip, e.g. 'seg_1'.")
    start_s: float = Field(ge=0.0, description="Segment start, seconds into the clip.")
    end_s: float = Field(gt=0.0, description="Segment end, seconds into the clip.")
    shot_type: ShotType
    description: str = Field(description="One sentence: what is visibly happening.")
    subject_position: Literal["left_third", "center", "right_third"]
    vertical_crop_safe: bool = Field(description="False if a 9:16 crop would cut the subject off.")
    audio: Literal["ambient", "dialogue", "sound_effects", "music", "silence"]
    aesthetic_score: int = Field(ge=1, le=10)
    hook_potential: int = Field(ge=1, le=10)
    best_use: BestUse


class OverallAssessment(BaseModel):
    usability: Literal["high", "medium", "low"]
    primary_subject: str
    lighting: str
    issues: list[str]


class ClipAnalysis(BaseModel):
    """What the video model returns for one clip."""

    overall_assessment: OverallAssessment
    segments: list[Segment]


class ClipInventory(BaseModel):
    """One source file, as the director agent sees it."""

    source_path: str
    media_type: Literal["video", "image", "audio"]
    duration_s: float | None
    width: int
    height: int
    scene_cut_times_s: list[float] = Field(default_factory=list)
    # None for stills and audio, which aren't sent to the video model.
    analysis: ClipAnalysis | None = None


class PreviewReview(BaseModel):
    """What the video model says after watching a rendered preview."""

    summary: str = Field(description="Two or three sentences on how the cut plays.")
    strengths: list[str]
    problems: list[str] = Field(
        description="Concrete, fixable problems, each naming the timestamp (s) it occurs at."
    )


class PostCaption(BaseModel):
    caption: str = Field(description="The full Instagram caption, ready to paste.")

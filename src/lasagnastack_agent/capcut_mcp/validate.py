"""Structural checks on a draft spec, run by `validate_draft` and before every save.

Only things that would make the CapCut draft wrong or unbuildable are errors. Taste
(reel length, pacing, caption tone) is the agents' job, not this module's.
"""

from pathlib import Path

from pydantic import BaseModel

from lasagnastack_agent.capcut_mcp.models import DraftSpec

# Probed durations and container durations disagree by a frame or so.
_TOLERANCE_S = 0.05


class Issue(BaseModel):
    severity: str  # "error" blocks saving; "warning" does not
    where: str
    message: str


def check(spec: DraftSpec) -> list[Issue]:
    issues: list[Issue] = []
    if not spec.clips:
        issues.append(Issue(severity="error", where="draft", message="the draft has no clips"))

    for index, clip in enumerate(spec.clips):
        where = f"clip {index} ({clip.id})"
        if not Path(clip.source_path).is_file():
            issues.append(
                Issue(
                    severity="error",
                    where=where,
                    message=f"source file is missing: {clip.source_path}",
                )
            )
        if clip.source_end_s > clip.source_duration_s + _TOLERANCE_S:
            issues.append(
                Issue(
                    severity="error",
                    where=where,
                    message=(
                        f"source_end_s {clip.source_end_s} is past the end of the source "
                        f"({clip.source_duration_s:.3f}s)"
                    ),
                )
            )
        if clip.caption is not None:
            caption = clip.caption
            if caption.end_s <= caption.start_s:
                issues.append(
                    Issue(severity="error", where=where, message="caption ends before it starts")
                )
            if caption.end_s > clip.duration_s + _TOLERANCE_S:
                issues.append(
                    Issue(
                        severity="error",
                        where=where,
                        message=(
                            f"caption ends at {caption.end_s}s but the clip is only "
                            f"{clip.duration_s:.3f}s long on the timeline (caption times are "
                            "relative to the clip; use an overlay to span cuts)"
                        ),
                    )
                )
        if index == len(spec.clips) - 1 and clip.transition_out != "cut":
            issues.append(
                Issue(
                    severity="warning",
                    where=where,
                    message="the last clip has a transition_out but nothing follows it",
                )
            )

    total = spec.duration_s
    for overlay in spec.overlays:
        where = f"overlay {overlay.id}"
        if overlay.end_s <= overlay.start_s:
            issues.append(
                Issue(severity="error", where=where, message="overlay ends before it starts")
            )
        if overlay.start_s >= total:
            issues.append(
                Issue(
                    severity="error",
                    where=where,
                    message=f"overlay starts at {overlay.start_s}s, after the reel ends ({total:.3f}s)",
                )
            )
        elif overlay.end_s > total + _TOLERANCE_S:
            issues.append(
                Issue(
                    severity="warning",
                    where=where,
                    message=f"overlay runs past the reel's end ({total:.3f}s) and will be cut short",
                )
            )
    for item in spec.audio:
        where = f"audio {item.id}"
        if not Path(item.source_path).is_file():
            issues.append(
                Issue(
                    severity="error",
                    where=where,
                    message=f"source file is missing: {item.source_path}",
                )
            )
        if item.source_end_s > item.source_duration_s + _TOLERANCE_S:
            issues.append(
                Issue(
                    severity="error",
                    where=where,
                    message=(
                        f"source_end_s {item.source_end_s} is past the end of the source "
                        f"({item.source_duration_s:.3f}s)"
                    ),
                )
            )
        if spec.clips and item.timeline_start_s >= total:
            issues.append(
                Issue(
                    severity="error",
                    where=where,
                    message=f"audio starts at {item.timeline_start_s}s, after the reel ends ({total:.3f}s)",
                )
            )
        elif spec.clips and item.timeline_end_s > total + _TOLERANCE_S:
            issues.append(
                Issue(
                    severity="warning",
                    where=where,
                    message=f"audio runs past the reel's end ({total:.3f}s) and will be cut short",
                )
            )
    return issues


def errors(issues: list[Issue]) -> list[Issue]:
    return [issue for issue in issues if issue.severity == "error"]

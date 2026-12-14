"""Scores an agent's draft against a human-edited reference draft of the same footage.

The reference set is LasagnaStack's optimize-skill trainset: CapCut drafts the creator
edited by hand, read back with `capcut_mcp.importer`. Sources are matched by file name,
because the agent's draft points at the original clips while CapCut drafts hold copies.

The scores are structural, not taste: did the agent use the same moments, at a similar
length and pace, with a similar amount of text. A good agent edit can differ from the
human one and still be good, so read them as "how close to what this creator does",
and compare v1 and the agent on the same references rather than chase 1.0.
"""

from collections import defaultdict
from pathlib import Path

from pydantic import BaseModel

from lasagnastack_agent.capcut_mcp.models import DraftSpec


class EvalScores(BaseModel):
    duration_s: float
    reference_duration_s: float
    # 1.0 when the lengths match, falling linearly to 0 at twice/half the length.
    duration_match: float
    clip_count: int
    reference_clip_count: int
    mean_clip_s: float
    reference_mean_clip_s: float
    # Of all source time used by either edit, the share both used (by file name).
    footage_overlap: float
    # Does the agent open on (part of) the same shot the human opened on?
    same_hook: bool
    caption_count: int
    reference_caption_count: int
    overlay_count: int
    reference_overlay_count: int
    transition_share: float
    reference_transition_share: float


def score(candidate: DraftSpec, reference: DraftSpec) -> EvalScores:
    def mean_clip(spec: DraftSpec) -> float:
        return round(spec.duration_s / len(spec.clips), 3) if spec.clips else 0.0

    def transitions(spec: DraftSpec) -> float:
        inner = spec.clips[:-1]
        return (
            round(sum(c.transition_out != "cut" for c in inner) / len(inner), 3) if inner else 0.0
        )

    used, ref_used = _intervals(candidate), _intervals(reference)
    both = sum(_length(_intersect(used[f], ref_used[f])) for f in used.keys() & ref_used.keys())
    either = (
        sum(_length(v) for v in used.values()) + sum(_length(v) for v in ref_used.values()) - both
    )

    same_hook = False
    if candidate.clips and reference.clips:
        a, b = candidate.clips[0], reference.clips[0]
        same_hook = Path(a.source_path).name == Path(b.source_path).name and (
            a.source_start_s < b.source_end_s and b.source_start_s < a.source_end_s
        )

    ratio = candidate.duration_s / reference.duration_s if reference.duration_s else 0.0
    duration_match = max(0.0, 1.0 - abs(ratio - 1.0)) if ratio <= 1 else max(0.0, 2.0 - ratio)
    return EvalScores(
        duration_s=round(candidate.duration_s, 3),
        reference_duration_s=round(reference.duration_s, 3),
        duration_match=round(duration_match, 3),
        clip_count=len(candidate.clips),
        reference_clip_count=len(reference.clips),
        mean_clip_s=mean_clip(candidate),
        reference_mean_clip_s=mean_clip(reference),
        footage_overlap=round(both / either, 3) if either else 0.0,
        same_hook=same_hook,
        caption_count=sum(c.caption is not None for c in candidate.clips),
        reference_caption_count=sum(c.caption is not None for c in reference.clips),
        overlay_count=len(candidate.overlays),
        reference_overlay_count=len(reference.overlays),
        transition_share=transitions(candidate),
        reference_transition_share=transitions(reference),
    )


Interval = tuple[float, float]


def _intervals(spec: DraftSpec) -> dict[str, list[Interval]]:
    """Source time used per file name, merged so overlapping trims count once."""
    by_file: dict[str, list[Interval]] = defaultdict(list)
    for clip in spec.clips:
        if clip.media_type == "video":
            by_file[Path(clip.source_path).name].append((clip.source_start_s, clip.source_end_s))
    return {name: _merge(spans) for name, spans in by_file.items()}


def _merge(spans: list[Interval]) -> list[Interval]:
    merged: list[Interval] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _intersect(a: list[Interval], b: list[Interval]) -> list[Interval]:
    out = []
    for s1, e1 in a:
        for s2, e2 in b:
            start, end = max(s1, s2), min(e1, e2)
            if end > start:
                out.append((start, end))
    return out


def _length(spans: list[Interval]) -> float:
    return sum(end - start for start, end in spans)

"""Probing source clips: duration and rotation-aware display size."""

from pathlib import Path

from pydantic import BaseModel
from pymediainfo import MediaInfo

VIDEO_EXTENSIONS = {".mp4", ".mov"}


class MediaInfoResult(BaseModel):
    path: str
    duration_s: float
    # Display size: already swapped for clips stored landscape with a 90°/270°
    # rotation flag (how iPhones record portrait video).
    width: int
    height: int
    rotation: float
    fps: float | None


def resolve_video(path: str) -> Path:
    """An existing .mp4/.mov file as an absolute path, or a ValueError."""
    resolved = Path(path).expanduser().resolve()
    if resolved.suffix.lower() not in VIDEO_EXTENSIONS:
        raise ValueError(f"{path!r} is not an .mp4 or .mov file")
    if not resolved.is_file():
        raise ValueError(f"{path!r} does not exist")
    return resolved


def probe(path: Path) -> MediaInfoResult:
    info = MediaInfo.parse(str(path), mediainfo_options={"File_TestContinuousFileNames": "0"})
    if not info.video_tracks:
        raise ValueError(f"{str(path)!r} has no video track")
    track = info.video_tracks[0]
    width, height = int(track.width), int(track.height)
    try:
        rotation = float(track.rotation or 0) % 360
    except (TypeError, ValueError):
        rotation = 0.0
    if rotation in (90.0, 270.0):
        width, height = height, width
    # MediaInfo reports milliseconds; the container's duration is the safer bound
    # when the video track's own is missing.
    duration_ms = track.duration or info.general_tracks[0].duration or 0
    try:
        fps: float | None = float(track.frame_rate)
    except (TypeError, ValueError):
        fps = None
    return MediaInfoResult(
        path=str(path),
        duration_s=float(duration_ms) / 1000.0,
        width=width,
        height=height,
        rotation=rotation,
        fps=fps,
    )

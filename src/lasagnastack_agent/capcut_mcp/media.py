"""Resolving and probing source media: video, still images and audio."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel
from pymediainfo import MediaInfo

VIDEO_EXTENSIONS = {".mp4", ".mov"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".aac"}

MediaKind = Literal["video", "image", "audio"]
_EXTENSIONS: dict[str, set[str]] = {
    "video": VIDEO_EXTENSIONS,
    "image": IMAGE_EXTENSIONS,
    "audio": AUDIO_EXTENSIONS,
}


class MediaInfoResult(BaseModel):
    path: str
    media_type: MediaKind
    # None for a still image, which has no length of its own.
    duration_s: float | None
    # Display size: already swapped for clips stored landscape with a 90°/270°
    # rotation flag (how iPhones record portrait video). 0 for audio.
    width: int
    height: int
    rotation: float
    fps: float | None
    has_audio: bool


def kind_of(path: Path) -> MediaKind:
    suffix = path.suffix.lower()
    for kind, extensions in _EXTENSIONS.items():
        if suffix in extensions:
            return kind  # type: ignore[return-value]
    allowed = sorted(set().union(*_EXTENSIONS.values()))
    raise ValueError(f"{str(path)!r} is not a supported media file ({', '.join(allowed)})")


def resolve(path: str, allowed: set[MediaKind], roots: list[Path]) -> tuple[Path, MediaKind]:
    """An existing media file of an allowed kind, as an absolute path, or a ValueError.

    `roots`, when non-empty, is an allowlist: the file must sit under one of them.
    """
    resolved = Path(path).expanduser().resolve()
    kind = kind_of(resolved)
    if kind not in allowed:
        raise ValueError(f"{path!r} is {kind}; expected {' or '.join(sorted(allowed))}")
    if not resolved.is_file():
        raise ValueError(f"{path!r} does not exist")
    if roots and not any(resolved.is_relative_to(root) for root in roots):
        raise ValueError(f"{path!r} is outside the allowed media folders")
    return resolved, kind


def probe(path: Path) -> MediaInfoResult:
    kind = kind_of(path)
    info = MediaInfo.parse(str(path), mediainfo_options={"File_TestContinuousFileNames": "0"})
    general = info.general_tracks[0] if info.general_tracks else None
    has_audio = bool(info.audio_tracks)

    if kind == "image":
        if not info.image_tracks:
            raise ValueError(f"{str(path)!r} is not a readable image")
        track = info.image_tracks[0]
        return MediaInfoResult(
            path=str(path),
            media_type="image",
            duration_s=None,
            width=int(track.width),
            height=int(track.height),
            rotation=0.0,
            fps=None,
            has_audio=False,
        )

    if kind == "audio":
        if not has_audio:
            raise ValueError(f"{str(path)!r} has no audio track")
        duration_ms = info.audio_tracks[0].duration or (general.duration if general else 0)
        return MediaInfoResult(
            path=str(path),
            media_type="audio",
            duration_s=float(duration_ms or 0) / 1000.0,
            width=0,
            height=0,
            rotation=0.0,
            fps=None,
            has_audio=True,
        )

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
    # MediaInfo reports milliseconds; the container's duration is the fallback.
    duration_ms = track.duration or (general.duration if general else 0) or 0
    try:
        fps: float | None = float(track.frame_rate)
    except (TypeError, ValueError):
        fps = None
    return MediaInfoResult(
        path=str(path),
        media_type="video",
        duration_s=float(duration_ms) / 1000.0,
        width=width,
        height=height,
        rotation=rotation,
        fps=fps,
        has_audio=has_audio,
    )

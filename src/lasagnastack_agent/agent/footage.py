"""Footage preparation: the deterministic part of the job, run before any agent.

Ported from LasagnaStack's ingest and analyse stages. These stay plain code, not
agents: there's no judgement in normalising video or asking the video model the same
question about every clip, and making a model drive ffmpeg would only add cost and
variance.

- ingest: each video is normalised to 480x854 at 5 fps (small and cheap to upload),
  probed, and scene-cut; stills and audio are just probed.
- analyse: each normalised video goes to the video model once; answers are cached by
  file content + model, so re-runs never re-bill.

Both run inside the editor agent's `analyse_footage` tool.
"""

import hashlib
import json
import logging
import subprocess
from concurrent.futures import ThreadPoolExecutor
from importlib import resources
from pathlib import Path

from lasagnastack_agent.agent.models import ClipAnalysis, ClipInventory
from lasagnastack_agent.agent.video_model import VideoModel
from lasagnastack_agent.capcut_mcp.media import kind_of, probe

logger = logging.getLogger(__name__)

_NORM_W, _NORM_H, _NORM_FPS = 480, 854, 5


def find_brief(clips_dir: Path) -> str:
    """The creator brief: the single .txt file in the clips folder (v1's input layout)."""
    briefs = sorted(clips_dir.glob("*.txt"))
    if len(briefs) != 1:
        raise ValueError(f"expected exactly one brief .txt in {clips_dir}, found {len(briefs)}")
    return briefs[0].read_text(encoding="utf-8")


def list_media(folder: Path) -> list[Path]:
    """Every supported media file in a folder, video or not; [] if none or no folder."""
    if not folder.is_dir():
        return []
    media = []
    for path in sorted(folder.iterdir()):
        try:
            kind_of(path)
        except ValueError:
            continue
        media.append(path.resolve())
    return media


def find_media(clips_dir: Path) -> list[Path]:
    media = []
    for path in sorted(clips_dir.iterdir()):
        try:
            kind_of(path)
        except ValueError:
            continue
        media.append(path.resolve())
    if not any(kind_of(p) == "video" for p in media):
        raise ValueError(f"no .mp4/.mov clips in {clips_dir}")
    return media


def ingest(clips_dir: Path, workspace: Path) -> list[ClipInventory]:
    return ingest_paths(find_media(clips_dir), workspace)


def ingest_paths(media: list[Path], workspace: Path) -> list[ClipInventory]:
    norm_dir = workspace / "normalised"
    norm_dir.mkdir(parents=True, exist_ok=True)
    inventories = []
    for path in media:
        info = probe(path)
        inventory = ClipInventory(
            source_path=str(path),
            media_type=info.media_type,
            duration_s=info.duration_s,
            width=info.width,
            height=info.height,
        )
        if info.media_type == "video":
            normalise(path, norm_dir / f"{path.stem}_norm.mp4")
            inventory.scene_cut_times_s = scene_cuts(path)
        inventories.append(inventory)
    return inventories


def normalised_path(workspace: Path, source: str) -> Path:
    return workspace / "normalised" / f"{Path(source).stem}_norm.mp4"


def normalise(src: Path, dest: Path) -> None:
    """Letterbox to 480x854 (never crop: the model must see the whole frame)."""
    if dest.exists():
        return
    subprocess.run(
        [
            "ffmpeg", "-loglevel", "error", "-y", "-i", str(src),
            "-vf",
            f"scale={_NORM_W}:{_NORM_H}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad={_NORM_W}:{_NORM_H}:(ow-iw)/2:(oh-ih)/2",
            "-r", str(_NORM_FPS), "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-c:a", "aac", str(dest),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip


def scene_cuts(path: Path) -> list[float]:
    """Hard-cut timestamps (s), a hint for the model; empty if detection fails.

    The PyAV backend, because macOS OpenCV (AVFoundation) returns NaN timestamps.
    """
    try:
        from scenedetect import ContentDetector, SceneManager, open_video

        video = open_video(str(path), backend="pyav")
        manager = SceneManager()
        manager.add_detector(ContentDetector())
        manager.detect_scenes(video, show_progress=False)
        scenes = manager.get_scene_list(start_in_scene=True)
    except Exception:
        logger.warning("scene detection failed", extra={"data": {"path": str(path)}}, exc_info=True)
        return []
    return [round(float(scene[0].seconds), 2) for scene in scenes[1:]]


def analyse(
    inventories: list[ClipInventory],
    workspace: Path,
    model: VideoModel,
    model_name: str,
    max_workers: int = 4,
    cache_dir: Path | None = None,
) -> list[ClipInventory]:
    """`cache_dir` defaults to the workspace's; share one across sessions to reuse answers."""
    cache_dir = cache_dir or workspace / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    prompt_template = (
        resources.files("lasagnastack_agent.agent.prompts").joinpath("analyse.md").read_text()
    )

    def one(inventory: ClipInventory) -> ClipInventory:
        if inventory.media_type != "video":
            return inventory
        video = normalised_path(workspace, inventory.source_path)
        key = f"{_sha256(video)}_{model_name.replace('/', '_')}"
        cached = cache_dir / f"{key}.json"
        if cached.exists():
            analysis = ClipAnalysis.model_validate_json(cached.read_text())
        else:
            prompt = (
                prompt_template.replace("{{SOURCE}}", Path(inventory.source_path).name)
                .replace("{{DURATION}}", f"{inventory.duration_s or 0:.1f}")
                .replace("{{SCENE_CUTS}}", json.dumps(inventory.scene_cut_times_s))
            )
            analysis = model.generate(video, prompt, ClipAnalysis)
            cached.write_text(analysis.model_dump_json(indent=2))
        duration = inventory.duration_s or 0.0
        for segment in analysis.segments:  # Guard against the model overshooting.
            segment.end_s = min(segment.end_s, duration)
            segment.start_s = min(segment.start_s, max(segment.end_s - 0.1, 0.0))
        return inventory.model_copy(update={"analysis": analysis})

    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        return list(pool.map(one, inventories))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()

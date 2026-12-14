import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from lasagnastack_agent.common.settings import Settings


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def _make_clip(path: Path, size: str, seconds: float, with_audio: bool = False) -> Path:
    audio = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100"] if with_audio else []
    _ffmpeg(
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30", *audio,
        "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
        *(["-c:a", "aac", "-shortest"] if with_audio else []),
        str(path),
    )  # fmt: skip
    return path


@pytest.fixture(scope="session")
def clips_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("clips")
    _make_clip(directory / "landscape.mp4", "1920x1080", 3.0)
    _make_clip(directory / "portrait.mp4", "1080x1920", 2.0, with_audio=True)
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=220:sample_rate=44100", "-t", "8",
            str(directory / "music.mp3"))  # fmt: skip
    Image.new("RGB", (1200, 800), (200, 80, 40)).save(directory / "still.png")
    return directory


@pytest.fixture
def landscape(clips_dir: Path) -> Path:
    return clips_dir / "landscape.mp4"


@pytest.fixture
def portrait(clips_dir: Path) -> Path:
    return clips_dir / "portrait.mp4"


@pytest.fixture
def music(clips_dir: Path) -> Path:
    return clips_dir / "music.mp3"


@pytest.fixture
def still(clips_dir: Path) -> Path:
    return clips_dir / "still.png"


@pytest.fixture
def capcut_dir(tmp_path: Path) -> Path:
    """A fake CapCut drafts folder, so tests never touch the real CapCut install."""
    directory = tmp_path / "capcut" / "com.lveditor.draft"
    directory.mkdir(parents=True)
    (directory / "root_meta_info.json").write_text(
        json.dumps({"all_draft_store": [{"draft_fold_path": "/elsewhere", "draft_name": "x"}]})
    )
    return directory


@pytest.fixture
def settings(tmp_path: Path, capcut_dir: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        data_root_dir=tmp_path / "data",
        capcut_drafts_dir=capcut_dir,
    )

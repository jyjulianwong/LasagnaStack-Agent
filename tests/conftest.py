import json
import subprocess
from pathlib import Path

import pytest

from lasagnastack_agent.common.settings import Settings


def _make_clip(path: Path, size: str, seconds: float) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=blue:size={size}:rate=30",
            "-t",
            str(seconds),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture(scope="session")
def clips_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("clips")
    _make_clip(directory / "landscape.mp4", "1920x1080", 3.0)
    _make_clip(directory / "portrait.mp4", "1080x1920", 2.0)
    return directory


@pytest.fixture
def landscape(clips_dir: Path) -> Path:
    return clips_dir / "landscape.mp4"


@pytest.fixture
def portrait(clips_dir: Path) -> Path:
    return clips_dir / "portrait.mp4"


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

import shutil
from pathlib import Path

import pytest


@pytest.fixture
def shoot(tmp_path: Path, landscape: Path, portrait: Path, still: Path, music: Path) -> Path:
    folder = tmp_path / "uploads"
    folder.mkdir()
    for source in (landscape, portrait, still, music):
        shutil.copy(source, folder / source.name)
    (folder / "notes.txt").write_text("not media: ignored")
    return folder

"""Persists draft specs as `<data_root>/drafts/<draft_id>/draft.json`.

VectCutAPI keeps drafts in an in-process LRU cache, so a restart loses every draft
an agent was halfway through. Here every edit is written to disk before the tool
returns, atomically (write a temp file, then rename), so a crash mid-write can
never leave a half-written spec behind.
"""

import os
import re
import shutil
import tempfile
from pathlib import Path

from lasagnastack_agent.capcut_mcp.models import DraftSpec, now_utc

_DRAFT_ID = re.compile(r"^draft_[0-9a-f]{8}$")


class DraftStore:
    def __init__(self, data_root_dir: Path) -> None:
        self.root = data_root_dir / "drafts"

    def draft_dir(self, draft_id: str) -> Path:
        # Draft ids come from the model; never let one walk out of the store.
        if not _DRAFT_ID.match(draft_id):
            raise ValueError(f"malformed draft_id {draft_id!r}")
        return self.root / draft_id

    def create(self, spec: DraftSpec) -> DraftSpec:
        self.draft_dir(spec.id).mkdir(parents=True, exist_ok=False)
        self._write(spec)
        return spec

    def load(self, draft_id: str) -> DraftSpec:
        path = self.draft_dir(draft_id) / "draft.json"
        if not path.is_file():
            raise ValueError(f"no draft {draft_id!r}")
        return DraftSpec.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, spec: DraftSpec) -> DraftSpec:
        spec.updated_at = now_utc()
        self._write(spec)
        return spec

    def delete(self, draft_id: str) -> None:
        """Removes the spec, its local CapCut build and its preview."""
        directory = self.draft_dir(draft_id)
        if not (directory / "draft.json").is_file():
            raise ValueError(f"no draft {draft_id!r}")
        shutil.rmtree(directory)

    def list(self) -> list[DraftSpec]:
        if not self.root.is_dir():
            return []
        specs = [
            DraftSpec.model_validate_json(path.read_text(encoding="utf-8"))
            for path in self.root.glob("draft_*/draft.json")
        ]
        return sorted(specs, key=lambda spec: spec.updated_at, reverse=True)

    def _write(self, spec: DraftSpec) -> None:
        directory = self.draft_dir(spec.id)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".draft-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(spec.model_dump_json(indent=2))
            os.replace(tmp, directory / "draft.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

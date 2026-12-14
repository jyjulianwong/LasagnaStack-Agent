# CHANGELOG

The repo isn't versioned; entries are dated.

## 2026-12-14: repo scaffold and CapCut MCP server

New project, following the conventions shared across the owner's recent repos
(Market-Regime-Detector, Alaska): uv + hatchling, `src/` layout, one extra per
deployable, ruff (100 cols) + `mypy --strict` + pytest-cov, pydantic-settings with an
`LSA_` prefix, JSON logging, gitleaks-only CI, dated changelog.

First component: a CapCut MCP server, written in-house rather than adopting a community
one (see `docs/DESIGN-NOTES.md`). Its CapCut writer is ported from LasagnaStack's
`video_editors/pycapcut.py`, the only writer verified to open in CapCut Desktop 8.5 on
macOS. Ideas taken from VectCutAPI: incremental, id-addressed draft editing; separate
source in/out points from timeline placement; version-pinned draft format; replace the
same CapCut project on re-save; refuse to overwrite a project CapCut has open.

Deliberately not taken from VectCutAPI: in-memory-only draft state (drafts here are
persisted to disk after every edit), media by URL, hand-written JSON-RPC, and a closed
cloud renderer.

No Dockerfile or Terraform yet: the server must write into CapCut's folder on the
user's Mac, and the project is local-only for now.

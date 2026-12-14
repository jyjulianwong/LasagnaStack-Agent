# CHANGELOG

The repo isn't versioned; entries are dated.

## 2026-12-14 (later): agents, preview, human review, web app

**CapCut MCP server** (22 tools, was 15): `render_preview` renders the draft to a small
MP4 with ffmpeg (text drawn with Pillow, since Homebrew's ffmpeg has no `drawtext`) so an
agent can watch its cut. Background audio with fades, still images, clip volume, Ken
Burns zoom, text shadow and background, `update_overlay`, `delete_draft`,
`import_capcut_draft` (ported from v1's inverter), and an `LSA_MEDIA_ROOT_DIRS` allowlist.

**Agents**: an ADK `Workflow` (ADK 2.16 deprecates `SequentialAgent`/`LoopAgent`):
deterministic footage prep (normalise, scene cuts, cached Gemini analysis), then a
director, a critic loop that renders and watches previews, a human approval step, a
stylist that saves into CapCut, and a captioner. v1's prompts are ported and rewritten
for tool use. `lasagnastack-agent make` (with `--review`) and `eval`; each run writes a
cost/latency `report.json`. MLflow is dropped for now (see `docs/DESIGN-NOTES.md`).

**Web app**: `lasagnastack-web` (FastAPI) runs the workflow and streams A2UI v1.0
surfaces over SSE: live progress, a review card (preview video, notes, approve or
request changes), and the result. `frontend/` is Vite + React + TypeScript + Tailwind
with `@a2ui/react`, tested end to end with Playwright against a fake runner.

Found while porting the inverter: v1's reads animations and borders from fields pyCapCut
doesn't write, so v1 likely never recovered them from its own drafts.

Not yet run against the live Gemini API or opened in CapCut Desktop; see `TODO.md`.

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

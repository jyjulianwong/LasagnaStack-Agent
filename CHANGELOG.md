# CHANGELOG

The repo isn't versioned; entries are dated.

## 2026-12-15: OpenRouter models, and a provider registry

The agents can run on any OpenRouter model, through ADK's `LiteLlm` (new dependency:
`litellm`). Model settings are now `<provider>/<model id>`: `LSA_AGENT_MODEL=
openrouter/anthropic/claude-sonnet-4.5` with `LSA_OPENROUTER_API_KEY`; bare Gemini names
still work, and the defaults are now written `gemini/gemini-2.5-flash`. Watching video
(`LSA_VIDEO_MODEL`) stays Gemini-only; a non-video provider there is a startup error.

`agent/providers.py` is the single place that knows about providers: model strings,
which key each needs (checked at CLI and server startup, replacing the Gemini-only
checks), how to build the ADK model, and prices (Gemini's table, then LiteLLM's).
Adding another LiteLLM provider is one registry entry plus a key setting. Tested
offline with the editor on `openrouter/...` through `LiteLlm` and a fake LiteLLM
client, streaming and not.

## 2026-12-15: design notes renamed

`docs/DESIGN-NOTES.md` → `docs/ARCH-DESIGN-RECORD-0001.md` (its title now matches). Links
elsewhere in this changelog point at the new name.

## 2026-12-15: renames

`src/lasagnastack_agent/web/` → `server/` (its `ui.py` → `a2ui_messages.py`), `frontend/` →
`client/`, `tests/web/` → `tests/server/`, and the `web` extra → `server`. The
`lasagnastack-web` command and the `LSA_WEB_*` settings keep their names. Entries below use
the old paths.

## 2026-12-15: a chat interface; the editor is one conversational agent

Deviates from the previous entry's design, at the owner's request: the UI must be a
full chat where you can say anything, as with any AI assistant, with the preview beside
it. A fixed workflow with one approval card couldn't do that.

- **Agents**: the ADK `Workflow` (footage → director → critic loop → approval →
  stylist → captioner) is replaced by one conversational **editor** `LlmAgent` with its
  own tools (brief, uploads, footage analysis, `watch_video`, `offer_choices`, the
  CapCut MCP tools) and the director, critic, stylist and captioner as `AgentTool`s it
  calls when it judges a job needs one. `agent/chat.py` (`ChatEngine`) runs turns with
  streaming; an ADK plugin reports every tool call live, including inside specialists,
  and counts tokens per agent. Removed: `agent/run.py`, `agent/approval.py`, the
  `review_gate`/approval nodes, `--review`.
- **CLI**: new `lasagnastack-agent chat`; `make` is now one message to the same editor.
- **Web**: conversations with transcript replay (`server/conversations.py`); uploads,
  messages, A2UI actions and the preview over HTTP + SSE. The only A2UI surface is now
  the editor's choice card. Removed: `web/runs.py`, the progress/review/result surfaces.
- **Frontend**: chat on the left (streamed Markdown replies, attachments with live clip
  tiles, folded activity per turn, inline A2UI cards), the current cut on the right
  (9:16 phone-frame preview re-rendered after each turn that changes the draft, a
  proportional timeline, clip list, CapCut status); account skill dialog; new chat;
  narrow screens toggle between chat and preview. Playwright covers attach → ask →
  choose → edit → reload → new chat.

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
cost/latency `report.json`. MLflow is dropped for now (see `docs/ARCH-DESIGN-RECORD-0001.md`).

**Web app**: `lasagnastack-web` (FastAPI) runs the workflow and streams A2UI v1.0
surfaces over SSE: live progress, a review card (preview video, notes, approve or
request changes), and the result. `client/` is Vite + React + TypeScript + Tailwind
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
one (see `docs/ARCH-DESIGN-RECORD-0001.md`). Its CapCut writer is ported from LasagnaStack's
`video_editors/pycapcut.py`, the only writer verified to open in CapCut Desktop 8.5 on
macOS. Ideas taken from VectCutAPI: incremental, id-addressed draft editing; separate
source in/out points from timeline placement; version-pinned draft format; replace the
same CapCut project on re-save; refuse to overwrite a project CapCut has open.

Deliberately not taken from VectCutAPI: in-memory-only draft state (drafts here are
persisted to disk after every edit), media by URL, hand-written JSON-RPC, and a closed
cloud renderer.

No Dockerfile or Terraform yet: the server must write into CapCut's folder on the
user's Mac, and the project is local-only for now.

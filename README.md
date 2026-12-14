# LasagnaStack Agent

An agentic rebuild of [LasagnaStack](https://github.com/jyjulianwong/LasagnaStack): raw video
clips and a brief in, a styled, editable CapCut Desktop project out. Instead of a fixed
pipeline of LLM calls, [Google ADK](https://google.github.io/adk-docs/) agents edit a real
CapCut draft through tools, watch a rendered preview of their own cut and fix it, and stop
for your review before styling and saving. The UI is a local web app that renders the
agents' surfaces with [A2UI](https://a2ui.org).

Runs locally on the Mac that has CapCut Desktop; cloud deployment comes later.

> Code-level detail is in [`ARCHITECTURE.md`](ARCHITECTURE.md); why it's shaped this way,
> and what's still open, in [`docs/DESIGN-NOTES.md`](docs/DESIGN-NOTES.md).

---

## How it fits together

```
 ┌──────────────────────────┐  A2UI v1.0 over SSE   ┌──────────────────────────────────────┐
 │ Frontend (React + Vite)  │ ◄──────────────────── │ Web backend (FastAPI, lasagnastack-web)│
 │ upload · live progress · │ ─────────────────────►│ runs the agent workflow in-process     │
 │ review card · result     │   A2UI actions        └──────────────────┬───────────────────┘
 └──────────────────────────┘                                          │
                                    ┌──────────────────────────────────▼───────────────────┐
                                    │ ADK Workflow                                          │
                                    │ footage → director → critic ⟲ → your review →        │
                                    │ stylist → captioner                                   │
                                    └──────────────────────────────────┬───────────────────┘
                                                                       │ MCP (stdio)
                                    ┌──────────────────────────────────▼───────────────────┐
                                    │ CapCut MCP server: draft spec → preview / CapCut draft│
                                    └──────────────────────────────────┬───────────────────┘
                                                                       │ files
                                    ┌──────────────────────────────────▼───────────────────┐
                                    │ CapCut Desktop drafts folder                          │
                                    └───────────────────────────────────────────────────────┘
```

```mermaid
flowchart LR
    START([clips + brief]) --> F[footage<br/>normalise, scene cuts,<br/>Gemini clip analysis]
    F --> D[director<br/>builds the first cut]
    D --> C[critic<br/>renders, watches, fixes]
    C --> G{review_gate}
    G -- again --> C
    G -- done --> A{your review}
    A -- request changes --> C
    A -- approve --> S[stylist<br/>fonts, transitions, music,<br/>saves to CapCut]
    S --> P[captioner<br/>Instagram caption]
```

## Setup

```bash
brew install ffmpeg node
uv sync --all-extras --all-groups
uv run pre-commit install
cp .env.example .env              # then set LSA_GEMINI_API_KEY
(cd frontend && npm install && npm run build)
```

Get a Gemini key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey).

## Use it

**Web app** (recommended):

```bash
uv run lasagnastack-web           # then open http://127.0.0.1:8200
```

Drop in the clips from one shoot (plus any stills and a music track), write the brief, and
press **Edit the reel**. When the critic is happy, a review card shows the cut: approve it,
or write notes and request changes, which go back to the critic. The result card shows the
CapCut project's name, the final preview and the post caption.

**Terminal**, with the same input folder as LasagnaStack v1 (clips plus one brief `.txt`):

```bash
uv run lasagnastack-agent make ./my_clips/ --name "Hana Don" [--skill skill.md] [--review]
uv run lasagnastack-agent eval <agent draft> <hand-edited CapCut draft>
```

`--review` asks for your approval in the terminal; without it the critic's verdict stands.
Each run writes `~/LasagnaStack-Agent/Data/runs/<run_id>/` with `report.json` (time, tokens
and estimated cost per agent), `events.jsonl` and `post_caption.txt`.

**CapCut MCP server on its own**, e.g. from Claude Code:

```bash
claude mcp add lasagnastack-capcut -- uv --directory "$PWD" run lasagnastack-capcut-mcp
```

## CapCut MCP server

22 granular tools. An agent builds the reel one edit at a time, sees the whole timeline
after every call, and can watch it before saving.

| Tool | Does |
|---|---|
| `list_catalog` / `probe_media` | Allowed fonts, animations, transitions; a file's type, length, size |
| `create_draft` / `list_drafts` / `get_draft` / `delete_draft` | Draft lifecycle |
| `add_clip` / `update_clip` / `move_clip` / `remove_clip` | Main track: video or stills; trim, speed, volume, 9:16 crop, Ken Burns zoom, transition |
| `set_caption` / `remove_caption` | Text scoped to one clip |
| `add_overlay` / `update_overlay` / `remove_overlay` | Text at absolute times, may span cuts |
| `add_audio` / `update_audio` / `remove_audio` | Music or voiceover, with fades |
| `validate_draft` | Structural errors (blocking) and warnings |
| `render_preview` | A small MP4 of the draft (ffmpeg) |
| `save_draft` | Write the CapCut project and register it on CapCut's home screen |
| `import_capcut_draft` | Read a CapCut draft (e.g. a hand edit) back into a draft |

Tested against **CapCut Desktop 8.5.0 on macOS**. CapCut's draft format is private and
undocumented; after a CapCut update, save a test draft and open it before relying on it.

## Configuration

All `LSA_`-prefixed; source of truth is `src/lasagnastack_agent/common/settings.py`,
mirrored in `.env.example`.

| Variable | Default |
|---|---|
| `LSA_GEMINI_API_KEY` | (required for agent runs) |
| `LSA_AGENT_MODEL` / `LSA_VIDEO_MODEL` | `gemini-2.5-flash` |
| `LSA_REVIEW_MAX_ROUNDS` | `3` critic rounds before the cut goes to review as-is |
| `LSA_DATA_ROOT_DIR` | `~/LasagnaStack-Agent/Data` (drafts, runs, uploads) |
| `LSA_CAPCUT_DRAFTS_DIR` | `~/Movies/CapCut/User Data/Projects/com.lveditor.draft` |
| `LSA_CAPCUT_APP_VERSION` | `8.5.0` |
| `LSA_MEDIA_ROOT_DIRS` | empty (any local file); comma-separated allowlist |
| `LSA_WEB_HOST` / `LSA_WEB_PORT` | `127.0.0.1` / `8200` |

## Development

| Task | Command |
|---|---|
| Python tests (with coverage) | `uv run pytest` |
| Lint, format, types | `uv run pre-commit run --all-files` |
| Frontend dev server (proxies `/api` to :8200) | `cd frontend && npm run dev` |
| Browser end-to-end test (fake agents, no key) | `cd frontend && npm run build && npm run e2e` |

The Python tests run the whole agent workflow offline: a scripted LLM drives the real MCP
server, and a canned video model stands in for Gemini. Lint, format and `mypy --strict` run
as pre-commit hooks; CI only scans for secrets. The repo isn't versioned;
[`CHANGELOG.md`](CHANGELOG.md) entries are dated.

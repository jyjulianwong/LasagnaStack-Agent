# LasagnaStack Agent

An agentic rebuild of [LasagnaStack](https://github.com/jyjulianwong/LasagnaStack): talk to an
AI video editor about your footage, and it cuts, refines and styles a real, editable CapCut
Desktop project while you watch. Instead of v1's fixed pipeline of LLM calls, a
[Google ADK](https://google.github.io/adk-docs/) editor agent works through tools, calls
specialist agents (director, critic, stylist, captioner) when a job needs them, and watches
rendered previews of its own cut. You chat with it in a local web app: conversation on the
left, the current cut on the right, and [A2UI](https://a2ui.org) cards when it offers you
choices.

Runs locally on the Mac that has CapCut Desktop; cloud deployment comes later.

> Code-level detail is in [`ARCHITECTURE.md`](ARCHITECTURE.md); why it's shaped this way,
> and what's still open, in [`docs/DESIGN-NOTES.md`](docs/DESIGN-NOTES.md).

---

## How it fits together

```
 ┌───────────────────────────────┬────────────────┐
 │ chat with the editor          │  current cut   │   Frontend (React + Vite)
 │ attachments · streamed replies│  9:16 preview  │
 │ activity · A2UI choice cards  │  timeline      │
 └───────────────┬───────────────┴───────▲────────┘
                 │ messages, files,      │ SSE: replies, activity,
                 │ A2UI actions          │ A2UI, preview
 ┌───────────────▼───────────────────────┴────────┐
 │ Web backend (FastAPI, lasagnastack-web)        │
 │ editor agent (ADK) ──AgentTool──▶ director,    │
 │                                   critic,      │
 │                                   stylist,     │
 │                                   captioner    │
 └───────────────┬────────────────────────────────┘
                 │ MCP (stdio)
 ┌───────────────▼────────────────────────────────┐
 │ CapCut MCP server: draft spec → preview/CapCut │──▶ CapCut Desktop drafts folder
 └────────────────────────────────────────────────┘
```

```mermaid
flowchart LR
    YOU([you]) <-->|chat| ED[editor]
    ED -->|small edits, previews, saving| MCP[(CapCut MCP)]
    ED -->|"first cut / rework"| D[director]
    ED -->|"make it better"| C[critic: render, watch, fix]
    ED -->|"finish it"| S[stylist: style, music, save]
    ED --> P[captioner]
    D & C & S --> MCP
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

Attach the clips from a shoot (and any stills or a music track), say what you want ("make
a 30-second reel, cosy and upbeat"), and keep talking: "open on the noodle pull", "slow
the second clip down", "add a title", "make it punchier", "finish it and write the
caption". The right-hand panel always shows the current cut. **Account skill** sets your
house style for the conversation.

**Terminal**:

```bash
uv run lasagnastack-agent chat [./my_clips/]                     # the same conversation
uv run lasagnastack-agent make ./my_clips/ --name "Hana Don"      # one shot, v1's input folder
uv run lasagnastack-agent eval <agent draft> <hand-edited CapCut draft>
```

`make` takes LasagnaStack v1's input folder (clips plus one brief `.txt`) and asks the
editor to cut, review, style, save and caption without questions. Every conversation
writes `~/LasagnaStack-Agent/Data/sessions/<id>/` with `report.json` (tokens and estimated
cost per agent) and `events.jsonl`.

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
| `LSA_REVIEW_MAX_ROUNDS` | `3` render-watch-fix rounds per critic call |
| `LSA_DATA_ROOT_DIR` | `~/LasagnaStack-Agent/Data` (drafts, conversations, uploads, cache) |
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
| Browser end-to-end test (scripted LLM, no key) | `cd frontend && npm run build && npm run e2e` |

The tests run whole conversations offline: a scripted LLM plays the editor and its
specialists through the real ADK runner and MCP server, and a canned video model stands
in for Gemini. Lint, format and `mypy --strict` run
as pre-commit hooks; CI only scans for secrets. The repo isn't versioned;
[`CHANGELOG.md`](CHANGELOG.md) entries are dated.

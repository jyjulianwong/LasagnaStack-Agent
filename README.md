# LasagnaStack Agent

An agentic rebuild of [LasagnaStack](https://github.com/jyjulianwong/LasagnaStack): raw video
clips in, an editable CapCut Desktop project out, but driven by
[Google ADK](https://google.github.io/adk-docs/) agents calling tools instead of a fixed,
pre-scripted pipeline, with a custom web frontend over
[A2UI](https://a2ui.org).

Runs locally on the Mac that has CapCut Desktop; cloud deployment comes later.

> Status: **CapCut MCP server built**. The ADK agents and the A2UI frontend are next
> (see [`docs/DESIGN-NOTES.md`](docs/DESIGN-NOTES.md) for the plan and why it's shaped
> this way, and [`ARCHITECTURE.md`](ARCHITECTURE.md) for code-level detail).

---

## How it fits together

```
 ┌───────────────────────────┐   A2UI (A2A)    ┌────────────────────────────────┐
 │ Frontend (React, planned) │ ◄─────────────► │ ADK agents (planned)           │
 │ upload clips, approve     │                 │ analyst · director · critic ·  │
 │ cuts, preview             │                 │ stylist · renderer · captioner │
 └───────────────────────────┘                 └───────────────┬────────────────┘
                                                               │ MCP (stdio)
                                               ┌───────────────▼────────────────┐
                                               │ CapCut MCP server  (this repo) │
                                               │ draft spec ─► pyCapCut writer  │
                                               └───────────────┬────────────────┘
                                                               │ files
                                               ┌───────────────▼────────────────┐
                                               │ CapCut Desktop drafts folder   │
                                               └────────────────────────────────┘
```

```mermaid
sequenceDiagram
    participant A as Agent
    participant M as CapCut MCP server
    participant S as Draft spec (disk)
    participant C as CapCut Desktop
    A->>M: create_draft("Hana Don")
    M->>S: drafts/draft_1a2b3c4d/draft.json
    loop each cut
        A->>M: add_clip / update_clip / move_clip
        M->>S: save spec, return full timeline
    end
    A->>M: set_caption / add_overlay
    A->>M: validate_draft
    A->>M: save_draft
    M->>C: draft_info.json + media + root_meta_info.json entry
```

## CapCut MCP server

Fifteen granular tools: an agent builds the reel one edit at a time and sees the full
timeline after every call.

| Tool | Does |
|---|---|
| `list_catalog` | Allowed fonts, text animations, transitions, text positions, crop modes |
| `probe_media` | A source's duration, rotation-aware display size, fps |
| `create_draft` / `list_drafts` / `get_draft` | Draft lifecycle |
| `add_clip` / `update_clip` / `move_clip` / `remove_clip` | The main track: trim, speed, 9:16 crop, transition |
| `set_caption` / `remove_caption` | Text scoped to one clip |
| `add_overlay` / `remove_overlay` | Text at absolute times, may span cuts |
| `validate_draft` | Structural errors (blocking) and warnings |
| `save_draft` | Write the CapCut project and register it on CapCut's home screen |

Tested against **CapCut Desktop 8.5.0 on macOS**. CapCut's draft format is private and
undocumented; after a CapCut update, save a test draft and open it before relying on it.

### Setup

```bash
uv sync --all-extras --all-groups
uv run pre-commit install
cp .env.example .env    # defaults work on a Mac with CapCut installed
```

Needs `ffmpeg` on `PATH` for the tests (`brew install ffmpeg`).

### Run

```bash
uv run lasagnastack-capcut-mcp                                      # stdio
LSA_CAPCUT_MCP_TRANSPORT=streamable-http uv run lasagnastack-capcut-mcp   # http://127.0.0.1:8100/mcp
```

Try it from Claude Code:

```bash
claude mcp add lasagnastack-capcut -- uv --directory "$PWD" run lasagnastack-capcut-mcp
```

### Configuration

All `LSA_`-prefixed; source of truth is `src/lasagnastack_agent/common/settings.py`,
mirrored in `.env.example`.

| Variable | Default |
|---|---|
| `LSA_DATA_ROOT_DIR` | `~/LasagnaStack-Agent/Data` (draft specs and local builds) |
| `LSA_CAPCUT_DRAFTS_DIR` | `~/Movies/CapCut/User Data/Projects/com.lveditor.draft` |
| `LSA_CAPCUT_APP_VERSION` | `8.5.0` |
| `LSA_CAPCUT_MCP_TRANSPORT` | `stdio` (`streamable-http` for a long-running server) |
| `LSA_CAPCUT_MCP_HOST` / `_PORT` | `127.0.0.1` / `8100` |
| `LSA_LOG_LEVEL` | `INFO` |

## Development

| Task | Command |
|---|---|
| Tests (with coverage) | `uv run pytest` |
| Lint, format, types | `uv run pre-commit run --all-files` |

Lint, format and `mypy --strict` run as pre-commit hooks; CI only scans for secrets.
The repo isn't versioned; [`CHANGELOG.md`](CHANGELOG.md) entries are dated.

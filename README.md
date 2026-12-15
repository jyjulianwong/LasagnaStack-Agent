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
> and what's still open, in [`docs/ARCH-DESIGN-RECORD-0001.md`](docs/ARCH-DESIGN-RECORD-0001.md).

---

## How it fits together

```
 ┌───────────────────────────────┬────────────────┐
 │ chat with the editor          │  current cut   │   Client (React + Vite, client/)
 │ attachments · streamed replies│  9:16 preview  │
 │ activity · A2UI choice cards  │  timeline      │
 └───────────────┬───────────────┴───────▲────────┘
                 │ messages, files,      │ SSE: replies, activity,
                 │ A2UI actions          │ A2UI, preview
 ┌───────────────▼───────────────────────┴────────┐
 │ Server (FastAPI, lasagnastack-web)             │
 │ editor agent (ADK) ──contract──▶ director,     │
 │                                   stylist,     │
 │                                   captioner    │
 │                    ──contract──▶ critic ───────┼──▶ A2A server (own process,
 └───────────────┬────────────────────────────────┘     started for you)
                 │ MCP (stdio)
 ┌───────────────▼────────────────────────────────┐
 │ CapCut MCP server: draft spec → preview/CapCut │──▶ CapCut Desktop drafts folder
 └────────────────────────────────────────────────┘
```

### Who calls what

The **editor** is the orchestrator: the only agent you talk to. It has its own tools, the
four specialists as delegation tools (a typed contract each, in-process or over A2A), and a
subset of the CapCut MCP tools. Each
specialist has its own, narrower subset. Full matrix in
[ARCHITECTURE §2](ARCHITECTURE.md#2-the-editor-and-its-tools).

```mermaid
flowchart LR
    YOU([you]) <-->|chat| ED["editor<br/>(orchestrator)"]
    ED --> OWN["own tools<br/>set_brief · list_uploads · analyse_footage<br/>watch_video · offer_choices"]
    ED -->|"first cut / rework"| D[director]
    ED -->|"review and fix<br/>(over A2A)"| C[critic]
    ED -->|"style, music, save"| S[stylist]
    ED -->|"post caption"| P[captioner]
    ED -->|"small edits, previews,<br/>saving, importing"| MCP[(CapCut MCP<br/>22 tools)]
    D -->|"build the cut"| MCP
    C -->|"render, edit"| MCP
    C --> W[watch_video]
    S -->|"style, audio, save"| MCP
    OWN -.-> G[(Gemini video model)]
    W -.-> G
```

## Setup

```bash
brew install ffmpeg node
uv sync --all-extras --all-groups
uv run pre-commit install
cp .env.example .env              # then set LSA_GEMINI_API_KEY (and see "Models")
(cd client && npm install && npm run build)
```

Get a Gemini key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey).

## Models

Models are `<provider>/<model id>`:

| Provider | Model string | Key | Notes |
|---|---|---|---|
| Gemini | `gemini/gemini-2.5-flash` (or bare `gemini-2.5-flash`) | `LSA_GEMINI_API_KEY` | Native in ADK. The only provider that can watch video |
| OpenRouter | `openrouter/<vendor>/<model>`, e.g. `openrouter/anthropic/claude-sonnet-4.5` | `LSA_OPENROUTER_API_KEY` | Through LiteLLM (ADK's `LiteLlm`) |

- `LSA_AGENT_MODEL` runs the editor and every specialist. Any provider.
- `LSA_VIDEO_MODEL` watches video (footage analysis, `watch_video`). Must be `gemini/...`.

So running the agents on Claude via OpenRouter still needs a Gemini key for the video:

```bash
LSA_AGENT_MODEL=openrouter/anthropic/claude-sonnet-4.5
LSA_OPENROUTER_API_KEY=sk-or-...
LSA_VIDEO_MODEL=gemini/gemini-2.5-flash
LSA_GEMINI_API_KEY=...
```

The CLI and server check at startup that each configured model's key is set. Cost
estimates in `report.json` use Gemini's prices, and LiteLLM's price table for other
providers (0 when a model isn't in it). Adding another provider that LiteLLM supports is
one entry in `agent/providers.py` and a key setting ([ARCHITECTURE §2](ARCHITECTURE.md#model-providers)).

## Use it

**Web app** (recommended):

```bash
uv run lasagnastack-web           # then open http://127.0.0.1:8200
```

Attach the clips from a shoot (and any stills or a music track), say what you want ("make
a 30-second reel, cosy and upbeat"), and keep talking: "open on the noodle pull", "slow
the second clip down", "add a title", "make it punchier", "finish it and write the
caption". The right-hand panel always shows the current cut. **Account skill** sets your
house style for the conversation (see [Skills](#skills)).

**Terminal**:

```bash
uv run lasagnastack-agent chat [./my_clips/]                     # the same conversation
uv run lasagnastack-agent make ./my_clips/ --name "Hana Don"      # one shot, v1's input folder
uv run lasagnastack-agent eval <agent draft> <hand-edited CapCut draft>
uv run lasagnastack-agent serve-specialist critic                 # one specialist as an A2A server
```

`serve-specialist` is covered under [Specialists and A2A](#specialists-and-a2a).

`make` takes LasagnaStack v1's input folder (clips plus one brief `.txt`) and asks the
editor to cut, review, style, save and caption without questions. Every conversation
writes `~/LasagnaStack-Agent/Data/sessions/<id>/` with `report.json` (tokens and estimated
cost per agent) and `events.jsonl`.

**CapCut MCP server on its own**, e.g. from Claude Code:

```bash
claude mcp add lasagnastack-capcut -- uv --directory "$PWD" run lasagnastack-capcut-mcp
```

## Specialists and A2A

The editor never shares its state with the specialists. Each call is a typed request built
from the editor's state and a typed result the editor applies back, defined in one module
([`agent/contracts.py`](src/lasagnastack_agent/agent/contracts.py); see
[ARCHITECTURE §2](ARCHITECTURE.md#the-editor-specialist-contract)). Because that is all
that crosses, a specialist can run in the editor's process or behind an
[A2A](https://a2a-protocol.org) server, with the same code either way.

**By default the critic runs over A2A**, as its own process. `lasagnastack-web`,
`lasagnastack-agent chat` and `make` start it for you on a free local port, wait until it
answers, and stop it when they exit; there's nothing to run yourself. The director,
stylist and captioner run in-process.

| I want to | Set |
|---|---|
| The default (critic over A2A, started for me) | nothing (`LSA_MANAGED_SPECIALISTS=critic`) |
| Everything in one process | `LSA_MANAGED_SPECIALISTS=` (empty) |
| More specialists managed the same way | `LSA_MANAGED_SPECIALISTS=critic,stylist` |
| Run a specialist myself (another terminal, or later another machine) | `uv run lasagnastack-agent serve-specialist critic --port 8302`, then `LSA_REMOTE_SPECIALISTS=critic=http://127.0.0.1:8302` |

A specialist that is named in `LSA_REMOTE_SPECIALISTS` is yours: it isn't started or
stopped for you. A managed specialist that fails to start is an error (with the child's log
above it), never a silent fall back to in-process.

What differs when a specialist is remote:

- Its **cost and tokens are still counted**: they come back in its result and land in
  `report.json`.
- Its **live steps aren't shown**: the chat's step list says "Critic is reviewing the cut"
  but not each render, watch and edit the critic did, since those happen in the other
  process. (Use `LSA_MANAGED_SPECIALISTS=` while debugging a specialist.)
- Drafts and media are **files on a disk both sides share**, so both processes run on the
  same machine today.
- Each call starts a fresh session on the specialist's side; it has no memory of earlier
  calls beyond what the request and the draft say.

## CapCut MCP server

22 granular tools. An agent builds the reel one edit at a time, sees the whole timeline
after every call, and can watch it before saving. All times are seconds; `?` marks an
optional parameter. Which agent may call which tool is in
[ARCHITECTURE §2](ARCHITECTURE.md#2-the-editor-and-its-tools).

| Tool | Parameters | Does |
|---|---|---|
| `list_catalog` | | Every allowed font, text animation, transition, text position and crop mode |
| `probe_media` | `path` | A file's type, duration, display size (rotation applied), fps, whether it has audio |
| `create_draft` | `name`, `width?`, `height?`, `fps?` | A new empty draft (1080x1920, 30 fps by default) |
| `list_drafts` | | Existing drafts, most recently edited first |
| `get_draft` | `draft_id` | The full timeline: clips with derived positions, captions, overlays, audio |
| `delete_draft` | `draft_id`, `remove_from_capcut?` | Deletes the spec, local build and previews; the CapCut project only if asked |
| `add_clip` | `draft_id`, `source_path`, `source_start_s`, `source_end_s`, `speed?`, `volume?`, `crop_mode?`, `crop_offset_x?`, `zoom_start?`, `zoom_end?`, `transition_out?`, `index?` | A cut of a video, or a still, appended or inserted |
| `update_clip` | `draft_id`, `clip_id`, then any of `add_clip`'s settings | Changes trim, speed, volume, crop, zoom or transition |
| `move_clip` | `draft_id`, `clip_id`, `index` | Moves a clip in playback order |
| `remove_clip` | `draft_id`, `clip_id` | Removes a clip and its caption |
| `set_caption` | `draft_id`, `clip_id`, `text`, `start_s?`, `end_s?`, `position?`, text style* | Sets or replaces a clip's caption (times relative to the clip) |
| `remove_caption` | `draft_id`, `clip_id` | Removes a clip's caption |
| `add_overlay` | `draft_id`, `text`, `start_s`, `end_s`, `position?`, text style* | Text at absolute times, may span cuts (titles, CTAs) |
| `update_overlay` | `draft_id`, `overlay_id`, any of `add_overlay`'s settings | Changes an overlay's text, timing, position or style |
| `remove_overlay` | `draft_id`, `overlay_id` | Removes an overlay |
| `add_audio` | `draft_id`, `source_path`, `source_start_s?`, `source_end_s?`, `timeline_start_s?`, `volume?`, `fade_in_s?`, `fade_out_s?` | Music or voiceover on its own track (fits the reel by default) |
| `update_audio` | `draft_id`, `audio_id`, any of `add_audio`'s settings | Changes trim, position, volume or fades |
| `remove_audio` | `draft_id`, `audio_id` | Removes an audio item |
| `validate_draft` | `draft_id` | Structural errors (which block saving) and warnings |
| `render_preview` | `draft_id`, `width?` | A small MP4 of the draft (ffmpeg), with its approximations listed |
| `save_draft` | `draft_id`, `export_to_capcut?` | Writes the CapCut project and registers it on CapCut's home screen; re-saving replaces it |
| `import_capcut_draft` | `path`, `name?` | Reads a CapCut draft folder (e.g. a hand edit) into a new draft |

\* Text style: `font?`, `font_size?`, `color?`, `bold?`, `italic?`, `border_color?`,
`border_width?`, `shadow?`, `background_color?`, `background_alpha?`, `animation_in?`,
`animation_out?`. Fonts, animations, transitions, positions and crop modes are closed
vocabularies (`list_catalog`).

Tested against **CapCut Desktop 8.5.0 on macOS**. CapCut's draft format is private and
undocumented; after a CapCut update, save a test draft and open it before relying on it.

## Skills

A skill is a Markdown file describing an account's house style (tone, title cards,
colours, CTA wording), the same format as LasagnaStack v1's `--skill` files.

- **Setting one**: paste it into **Account skill** in the web app (applies to that
  conversation; a new chat starts without one), or pass `--skill skill.md` to
  `lasagnastack-agent chat` / `make`.
- **Where it goes**: it's stored in the conversation's state and written into the
  prompts of the editor and all four specialists on every model call. The director,
  critic and captioner are told it overrides their defaults; the stylist uses it for
  colours and transitions. Footage analysis and video watching don't see it.
- **Learning one from your edits (v1's `optimize-skill`)**: **not ported yet.** v1 read a
  folder of hand-edited CapCut drafts and had an LLM write and critique a skill from them.
  The pieces that exist here are `import_capcut_draft`, which reads those drafts, and
  `lasagnastack-agent eval`, which compares an agent's draft with a hand edit. Until it's
  ported, generate skills with v1 (`lasagnastack optimize-skill`) and paste the result in.
  The planned design is in [ARCHITECTURE §5](ARCHITECTURE.md#5-skills).

## Configuration

All `LSA_`-prefixed; source of truth is `src/lasagnastack_agent/common/settings.py`,
mirrored in `.env.example`.

| Variable | Default |
|---|---|
| `LSA_AGENT_MODEL` / `LSA_VIDEO_MODEL` | `gemini/gemini-2.5-flash` (see [Models](#models)) |
| `LSA_GEMINI_API_KEY` / `LSA_OPENROUTER_API_KEY` | (each needed when a configured model uses that provider) |
| `LSA_REVIEW_MAX_ROUNDS` | `3` render-watch-fix rounds per critic call |
| `LSA_ANALYSE_MAX_WORKERS` | `4` clips analysed at once |
| `LSA_MANAGED_SPECIALISTS` | `critic`: specialists the app starts itself as A2A servers and stops on exit; empty = all in-process ([Specialists and A2A](#specialists-and-a2a)) |
| `LSA_REMOTE_SPECIALISTS` | empty; `critic=http://127.0.0.1:8302,...` for specialists you run yourself and the editor calls over A2A |
| `LSA_DATA_ROOT_DIR` | `~/LasagnaStack-Agent/Data` (drafts, conversations, uploads, cache) |
| `LSA_CAPCUT_DRAFTS_DIR` | `~/Movies/CapCut/User Data/Projects/com.lveditor.draft` |
| `LSA_CAPCUT_APP_VERSION` | `8.5.0` |
| `LSA_MEDIA_ROOT_DIRS` | empty (any local file); comma-separated allowlist |
| `LSA_WEB_HOST` / `LSA_WEB_PORT` | `127.0.0.1` / `8200` |
| `LSA_WEB_CORS_ORIGINS` | `http://localhost:5173` (the client's dev server) |
| `LSA_CAPCUT_MCP_TRANSPORT` / `_HOST` / `_PORT` | `stdio` / `127.0.0.1` / `8100` (standalone server only) |
| `LSA_LOG_LEVEL` | `INFO` |

## Development

| Task | Command |
|---|---|
| Python tests (with coverage) | `uv run pytest` |
| Lint, format, types | `uv run pre-commit run --all-files` |
| Client dev server (proxies `/api` to :8200) | `cd client && npm run dev` |
| Browser end-to-end test (scripted LLM, no key) | `cd client && npm run build && npm run e2e` |

The tests run whole conversations offline: a scripted LLM plays the editor and its
specialists through the real ADK runner and MCP server, and a canned video model stands
in for Gemini. The A2A path is tested over real HTTP (a critic behind a uvicorn A2A server),
and the launcher by starting and stopping real child processes. Lint, format and `mypy --strict` run
as pre-commit hooks; CI only scans for secrets. The repo isn't versioned;
[`CHANGELOG.md`](CHANGELOG.md) entries are dated.

# Architecture

How LasagnaStack Agent is put together and where the code lives. Diagrams are
[Mermaid](https://mermaid.js.org/).

- [1. Deployables](#1-deployables)
- [2. The agent workflow](#2-the-agent-workflow)
- [3. CapCut MCP server](#3-capcut-mcp-server)
- [4. Saving a draft](#4-saving-a-draft)
- [5. Web app and A2UI](#5-web-app-and-a2ui)
- [6. Where to find things](#6-where-to-find-things)

---

## 1. Deployables

One package, one `pyproject.toml` extra per deployable, so each installs only what it
needs. Today they all run on one Mac.

| Deployable | Extra | Entry point | Runs |
|---|---|---|---|
| CapCut MCP server | `capcut-mcp` | `lasagnastack-capcut-mcp` | Spawned over stdio by the agents, or standalone |
| Agents (CLI) | `agent` (+ `capcut-mcp`) | `lasagnastack-agent` | Terminal |
| Web backend | `web` (+ `agent`, `capcut-mcp`) | `lasagnastack-web` | 127.0.0.1:8200, serves `frontend/dist` |
| Frontend | `frontend/` (npm) | `npm run dev` / `npm run build` | Browser |

`common/` (settings, JSON logging) is shared and depends on nothing beyond pydantic. The
agents reach the MCP server only through MCP, except the approval node and the web
backend's final preview, which render previews in-process with `capcut_mcp.preview`
(see [DESIGN-NOTES](docs/DESIGN-NOTES.md#cloud) for what changes in the cloud).

## 2. The agent workflow

An ADK `Workflow` (ADK 2.x's graph engine; `SequentialAgent`/`LoopAgent` are deprecated).
Run state lives in the ADK session; the draft itself lives in the MCP server's store.

```mermaid
flowchart TD
    START([START: clips_dir, brief, skill in session state]) --> FOOT
    FOOT["footage (function node)<br/>ingest: normalise 480x854@5fps, probe, scene cuts<br/>analyse: Gemini per clip, cached by content hash"]
    FOOT --> DIR["director (LlmAgent + MCP)<br/>create_draft, add_clip..., captions, overlays, validate"]
    DIR --> CRIT["critic (LlmAgent + MCP + watch_preview + record_review)<br/>render_preview → watch_preview → fix with tools → record_review"]
    CRIT --> GATE{"review_gate (function node)<br/>approved, or LSA_REVIEW_MAX_ROUNDS reached?"}
    GATE -- again --> CRIT
    GATE -- done --> APP{"approval (function node)<br/>fresh preview → ApprovalHook"}
    APP -- "revise (notes → human_feedback,<br/>rounds reset)" --> CRIT
    APP -- approved --> STY["stylist (LlmAgent + MCP)<br/>restyle text, transitions, music, save_draft"]
    STY --> CAP["captioner (LlmAgent, output_schema)<br/>PostCaption → state"]
```

| Piece | File |
|---|---|
| Graph, instructions, tool filters, `remember_draft` callback | `agent/agents.py` |
| Footage prep (deterministic) | `agent/footage.py` |
| Video model (analysis, watching previews) | `agent/video_model.py` |
| Approval request/decision, hook type | `agent/approval.py` |
| Runner, per-run workspace, cost/latency report | `agent/run.py` |
| Prompts (ported from v1, rewritten for tool use) | `agent/prompts/*.md` |
| Structural evals against hand-edited drafts | `agent/evals.py` |

Conventions:

- **Instructions are callables**, so ADK's `{state}` templating never touches the JSON in
  the prompts. Prompt files use `{{TOKEN}}` placeholders filled in Python.
- **`remember_draft`** (an `after_tool_callback`) keeps `draft_id`, the latest timeline and
  the saved path in state from whatever CapCut tool just ran.
- **One MCP subprocess per agent**, each with a `tool_filter`: the critic can't create
  drafts; only the stylist can save.
- **Report**: events are attributed to workflow nodes by `event.node_info.path` (function
  nodes author events as the workflow itself).

## 3. CapCut MCP server

Tools never touch a CapCut draft directly. They edit a small, editor-agnostic **draft
spec**, persisted after every call; `render_preview` turns it into an MP4, `save_draft`
into CapCut's format, and `import_capcut_draft` reads CapCut's format back.

```mermaid
flowchart LR
    AGENT["Agent (MCP client)"] -->|tool call| SERVER["server.py<br/>FastMCP tools"]
    SERVER -->|load / save| STORE["store.py<br/>drafts/&lt;id&gt;/draft.json"]
    SERVER -->|probe| MEDIA["media.py<br/>pymediainfo, allowlist"]
    SERVER -->|check| VALIDATE["validate.py"]
    SERVER -->|render_preview| PREVIEW["preview.py<br/>ffmpeg + Pillow text"]
    SERVER -->|save_draft| WRITER["writer.py<br/>pyCapCut"]
    SERVER -->|import_capcut_draft| IMPORTER["importer.py"]
    WRITER --> CAPCUT["CapCut drafts folder"]
    IMPORTER --> CAPCUT
    MODELS["models.py<br/>DraftSpec · Clip · Caption · Overlay · AudioItem"] -.-> SERVER
    CATALOG["catalog.py<br/>English keys → pyCapCut enums"] -.-> WRITER & IMPORTER
```

Rules the spec enforces by construction:

- **One sequential main track.** Clips play back to back; timeline positions are derived
  (`DraftSpec.timeline()`), so gaps and overlaps can't happen. Background audio sits on
  its own tracks at absolute times, clamped to the reel's end.
- **Seconds everywhere** in the tool API; microseconds only inside `writer.py`.
- **Captions are clip-scoped, overlays timeline-scoped**, as in v1.
- **Style keys are a closed English vocabulary** (`catalog.py`).
- **Flat tool parameters** (no nested objects or `$defs`): ADK passes the JSON schema to
  Gemini as-is.

The preview (`preview.py`) is faithful on order, trims, speed, crop/pan, zoom, volumes,
music and text timing/position; transitions are fades through black, text animations are
skipped and fonts are the nearest system font (reported in `notes`). Text is drawn with
Pillow and overlaid, because Homebrew's ffmpeg has no `drawtext`.

## 4. Saving a draft

```mermaid
flowchart TD
    START(["save_draft(draft_id)"]) --> CHECK{"validate.check():<br/>any errors?"}
    CHECK -->|yes| FAIL(["tool error listing them"])
    CHECK -->|no| NAME["capcut_folder_name set once:<br/>'LasagnaStack Agent - {name} {timestamp}'"]
    NAME --> BUILD["build(): pyCapCut ScriptFile<br/>video + captions + one track per overlay/audio item<br/>zoom keyframes, text shadow/background"]
    BUILD --> PATCH["save as draft_info.json (CapCut 8.x)<br/>platform block → macOS + LSA_CAPCUT_APP_VERSION"]
    PATCH --> INSTALLED{"CapCut drafts<br/>folder exists?"}
    INSTALLED -->|no| LOCALONLY(["local build only"])
    INSTALLED -->|yes| LOCKED{".locked in<br/>destination?"}
    LOCKED -->|yes| LOCKERR(["DraftLockedError:<br/>close it in CapCut first"])
    LOCKED -->|no| EXPORT["copy draft + every source (clips, stills, audio)<br/>rewrite material paths"]
    EXPORT --> META["draft_meta_info.json: paths + import-panel media<br/>root_meta_info.json: register (replace on re-save)"]
    META --> DONE(["CapCut lists it on its home screen"])
```

## 5. Web app and A2UI

```mermaid
sequenceDiagram
    participant B as Browser (React + @a2ui/react)
    participant W as Web backend (FastAPI)
    participant R as RunManager
    participant A as Agent workflow
    B->>W: POST /api/runs (files, brief, name, skill)
    W->>R: start(): shoot folder, asyncio task
    B->>W: GET /api/runs/{id}/events (SSE)
    R-->>B: A2UI createSurface/updateComponents/updateDataModel ("progress")
    A->>R: on_event (each step) → progress data update
    A->>R: approval hook (preview path)
    R-->>B: "review" surface: Video, notes TextField, two Buttons; status "waiting"
    B->>W: POST /api/runs/{id}/actions (A2UI action approve_cut / revise_cut)
    W->>R: resolve the decision future
    R->>A: ApprovalDecision
    A->>R: done (saved path, caption)
    R-->>B: "result" surface: final preview, caption; status "done"
```

- Surfaces are built from templates in `web/ui.py` (A2UI v1.0, basic catalog), not by an
  LLM: they're the same every run. Each surface's root is a `Column`; the frontend draws
  the panel. v1.0 `Text` has only `body`/`caption` variants, so headings are Markdown.
- A run's messages are kept, so a reload replays the whole run before following it live.
- `frontend/` renders every surface with the stock `A2uiSurface` and `basicCatalog`, and
  posts actions back as they come from the `MessageProcessor`.

## 6. Where to find things

```
src/lasagnastack_agent/
├── common/          settings.py (LSA_ prefix), logging.py (JSON to stderr)
├── capcut_mcp/      server, models, store, media, validate, catalog, writer, importer, preview
├── agent/           agents (Workflow), footage, video_model, approval, run, evals, cli, prompts/
└── web/             app (FastAPI), runs (RunManager), ui (A2UI messages)
frontend/
├── src/             App.tsx, components/ShootForm.tsx, components/AgentStage.tsx, lib/api.ts
└── e2e/             Playwright: upload → review → request changes → approve → result
tests/
├── capcut_mcp/      models/validate/store, writer, preview/importer, end-to-end over MCP
├── agent/           footage/evals; the whole workflow offline (fakes.py: scripted LLM)
└── web/             HTTP + SSE end to end; fake_runner.py (also the e2e test's backend)
```

# Architecture

How LasagnaStack Agent is put together and where the code lives. Diagrams are
[Mermaid](https://mermaid.js.org/).

- [1. Deployables](#1-deployables)
- [2. The editor agent](#2-the-editor-agent)
- [3. CapCut MCP server](#3-capcut-mcp-server)
- [4. Saving a draft](#4-saving-a-draft)
- [5. Web app: chat, preview, A2UI](#5-web-app-chat-preview-a2ui)
- [6. Where to find things](#6-where-to-find-things)

---

## 1. Deployables

One package, one `pyproject.toml` extra per deployable, so each installs only what it
needs. Today they all run on one Mac.

| Deployable | Extra | Entry point | Runs |
|---|---|---|---|
| CapCut MCP server | `capcut-mcp` | `lasagnastack-capcut-mcp` | Spawned over stdio by the agents, or standalone |
| Agents (CLI: `chat`, `make`, `eval`) | `agent` (+ `capcut-mcp`) | `lasagnastack-agent` | Terminal |
| Web server | `server` (+ `agent`, `capcut-mcp`) | `lasagnastack-web` | 127.0.0.1:8200, serves `client/dist` |
| Client | `client/` (npm) | `npm run dev` / `npm run build` | Browser |

`common/` (settings, JSON logging) is shared and depends on nothing beyond pydantic. The
agents reach the MCP server only through MCP; the web backend renders the preview panel's
video in-process with `capcut_mcp.preview` (see [DESIGN-NOTES](docs/DESIGN-NOTES.md#cloud)
for what changes in the cloud).

## 2. The editor agent

You chat with one `LlmAgent`, the **editor**. It decides what to do each turn: ask about
the brief, analyse footage, make an edit itself, or hand bigger jobs to a specialist. The
specialists are `AgentTool`s: the editor calls them like tools, they share its session
state (brief, footage, draft id) and write back to it.

```mermaid
flowchart LR
    YOU([you]) <-->|chat| ED["editor (LlmAgent)"]
    ED --> OWN["own tools<br/>set_brief · list_uploads · analyse_footage<br/>watch_video · offer_choices<br/>CapCut MCP (edits, preview, save)"]
    ED --> DIR["director (AgentTool)<br/>builds a cut"]
    ED --> CRIT["critic (AgentTool)<br/>render → watch → fix, up to N rounds"]
    ED --> STY["stylist (AgentTool)<br/>style, music, save_draft"]
    ED --> CAP["captioner (AgentTool)<br/>post caption"]
    DIR & CRIT & STY --> MCP[(CapCut MCP server)]
```

| Piece | File |
|---|---|
| Editor, specialists, own tools, tool filters, `remember_draft` | `agent/agents.py` |
| Conversations: turns, streaming, activity/usage plugin, reports | `agent/chat.py` |
| Footage prep (deterministic, inside `analyse_footage`) | `agent/footage.py` |
| Video model (footage analysis, `watch_video`) | `agent/video_model.py` |
| Prompts: `editor.md`, specialists, `analyse.md`, `watch.md` | `agent/prompts/` |
| Structural evals against hand-edited drafts | `agent/evals.py` |

Conventions:

- **Instructions are callables**, rebuilt every model call from session state, so the
  editor always sees the uploads, brief, current timeline and save status. ADK's
  `{state}` templating never touches the JSON in prompts; prompt files use `{{TOKEN}}`.
- **`remember_draft`** (an `after_tool_callback`) keeps `draft_id`, the latest timeline
  and the saved path in state from whatever CapCut tool just ran, at any depth.
- **One MCP subprocess per agent**, each with a `tool_filter`: only the editor and
  stylist can save; nobody in the chat can delete drafts.
- **`TurnPlugin`** (an ADK plugin, which also runs inside `AgentTool`s) reports every
  tool call live ("Director: add clip") and counts tokens per agent. It finds its turn
  through a context variable set on the turn's task.
- **`ChatEngine.send()`** streams a turn (ADK SSE mode) as `delta`, `message`,
  `activity`, `choices` and `error` items; the web app and `lasagnastack-agent chat`
  both consume it. Each conversation writes `events.jsonl` and `report.json` in
  `<data_root>/sessions/<id>/`.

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

## 5. Web app: chat, preview, A2UI

```mermaid
sequenceDiagram
    participant B as Browser (React)
    participant W as Web backend (FastAPI)
    participant C as Conversations
    participant E as ChatEngine (editor)
    B->>W: POST /api/sessions
    B->>W: GET /api/sessions/{id}/events (SSE, held open)
    B->>W: POST /files (attachments)
    B->>W: POST /messages {text}
    W->>C: send(): "user" item, busy
    C->>E: send(text + "I've just uploaded: ...")
    E-->>C: activity / delta / message / choices
    C-->>B: activity, delta, assistant, then A2UI choice card
    C->>C: draft changed? render preview
    C-->>B: preview {url, timeline}; status idle
    B->>W: POST /actions (A2UI "choose") → becomes the next message
```

- **Left: the chat.** Any message, attachments (drag and drop or +), streamed Markdown
  replies, a folded "N steps" line per turn with everything the agents did, and A2UI
  cards between messages when the editor offers choices.
- **Right: the cut.** The current draft as a 9:16 video in a phone frame, a timeline of
  proportional blocks, the clip list with captions, text overlays, music, and whether it's
  in CapCut. Re-rendered after any turn that changed the draft.
- **A2UI**: the editor's `offer_choices` tool call becomes an A2UI v1.0 surface (a
  question and a Button per option) built in `server/a2ui_messages.py`; the stock `A2uiSurface` renders
  it, and the click returns as a standard A2UI action. v1.0 `Text` has only `body` and
  `caption` variants.
- **Transcript replay**: every item except reply deltas is kept, so a reload (the
  browser remembers the conversation id) replays the conversation. Conversations live
  in the server's memory: a server restart starts a new one.

## 6. Where to find things

```
src/lasagnastack_agent/
├── common/          settings.py (LSA_ prefix), logging.py (JSON to stderr)
├── capcut_mcp/      server, models, store, media, validate, catalog, writer, importer, preview
├── agent/           agents (editor + specialists), chat (ChatEngine), footage, video_model,
│                    evals, cli, prompts/
└── web/             app (FastAPI), conversations, ui (A2UI choice cards)
client/
├── src/             App.tsx, components/{Chat,PreviewPanel,Markdown}.tsx,
│                    lib/{api,useConversation}.ts
└── e2e/             Playwright: attach → ask → choose → edit → reload → new chat
tests/
├── capcut_mcp/      models/validate/store, writer, preview/importer, end-to-end over MCP
├── agent/           footage/evals; a whole conversation offline (fakes.py: scripted LLM)
└── web/             HTTP + SSE end to end; scenario.py (also the e2e test's backend)
```

# Architecture

How LasagnaStack Agent is put together and where the code lives. Diagrams are
[Mermaid](https://mermaid.js.org/).

- [1. Deployables](#1-deployables)
- [2. The editor and its tools](#2-the-editor-and-its-tools)
- [3. CapCut MCP server](#3-capcut-mcp-server)
- [4. Saving a draft](#4-saving-a-draft)
- [5. Skills](#5-skills)
- [6. Web app: chat, preview, A2UI](#6-web-app-chat-preview-a2ui)
- [7. Where to find things](#7-where-to-find-things)

---

## 1. Deployables

One package, one `pyproject.toml` extra per deployable, so each installs only what it
needs (the A2A support is part of `agent`). Today they all run on one Mac.

| Deployable | Extra | Entry point | Runs |
|---|---|---|---|
| CapCut MCP server | `capcut-mcp` | `lasagnastack-capcut-mcp` | Spawned over stdio by the agents, or standalone |
| Agents (CLI: `chat`, `make`, `eval`) | `agent` (+ `capcut-mcp`) | `lasagnastack-agent` | Terminal |
| Web server | `server` (+ `agent`, `capcut-mcp`) | `lasagnastack-web` | 127.0.0.1:8200, serves `client/dist` |
| Specialist A2A server | `agent` (+ `capcut-mcp`) | `lasagnastack-agent serve-specialist <name>` | Started and stopped by the web server and the CLI for the managed specialists (the critic by default), each on a free 127.0.0.1 port; or by hand |
| Client | `client/` (npm) | `npm run dev` / `npm run build` | Browser |

`common/` (settings, JSON logging) is shared and depends on nothing beyond pydantic. The
agents reach the MCP server only through MCP; the server renders the preview panel's
video in-process with `capcut_mcp.preview` (see [ARCH-DESIGN-RECORD-0001](docs/ARCH-DESIGN-RECORD-0001.md#cloud)
for what changes in the cloud).

## 2. The editor and its tools

You chat with one `LlmAgent`, the **editor**: the orchestrator. Each turn it decides what
to do: ask about the brief, analyse footage, make an edit itself, or hand a bigger job to
a specialist. The four specialists are tools the editor calls with a free-text `task`;
behind each, code hands the specialist a typed request, it runs its own model loop with
its own tools, and it returns a typed result the editor applies to its own state (see
[the contract](#the-editor-specialist-contract)). A specialist never sees the editor's
session state.

```mermaid
flowchart TB
    YOU([you]) <-->|chat| ED

    subgraph EDITOR["editor (LlmAgent, orchestrator)"]
        ED["model + editor.md"]
    end

    subgraph FN["function tools (in-process)"]
        SB[set_brief]
        LU[list_uploads]
        AF[analyse_footage]
        WV[watch_video]
        OC[offer_choices]
    end

    subgraph SPEC["specialists (through contracts.py)"]
        DIR["director<br/>director.md"]
        CRIT["critic (A2A by default)<br/>critic.md"]
        STY["stylist<br/>stylist.md"]
        CAP["captioner<br/>captioner.md<br/>(structured output)"]
    end

    subgraph MCP["CapCut MCP server (one stdio subprocess per agent, filtered)"]
        M_ED["editor's 21 tools"]
        M_DIR["director's 14"]
        M_CRIT["critic's 14"]
        M_STY["stylist's 9"]
    end

    ED --> SB & LU & AF & WV & OC
    ED --> DIR & CRIT & STY & CAP
    ED --> M_ED
    DIR --> M_DIR
    CRIT --> M_CRIT
    CRIT --> WV
    STY --> M_STY
    AF & WV -.-> GEM[(Gemini video model)]
    OC -.->|A2UI card| YOU
```

### Function tools

| Tool | Parameters | Used by | Does |
|---|---|---|---|
| `set_brief` | `brief`, `project_name` | editor | Records the brief and project name in state, for every agent |
| `list_uploads` | | editor | The conversation's media: path, type, duration, size |
| `analyse_footage` | | editor | Normalises and analyses every upload (cached per file), puts the inventories in state |
| `watch_video` | `path`, `question` | editor, critic | The video model watches a preview or an upload and reports strengths and problems with timestamps |
| `offer_choices` | `question`, `options` | editor | Shows clickable options in the chat (A2UI card); the pick comes back as your next message |
| `director` / `critic` / `stylist` / `captioner` | `task` | editor | Delegates to that specialist through its contract |

### CapCut MCP tools, by agent

Each agent gets its own MCP connection with a `tool_filter` (`DIRECTOR_TOOLS`,
`CRITIC_TOOLS`, `STYLIST_TOOLS`, `EDITOR_TOOLS` in `agent/agents.py`). The captioner has
no tools: it only writes.

| MCP tool | editor | director | critic | stylist |
|---|:-:|:-:|:-:|:-:|
| `list_catalog` | ✓ | ✓ | ✓ | ✓ |
| `probe_media` | ✓ | ✓ | ✓ | |
| `create_draft` | ✓ | ✓ | | |
| `list_drafts` | ✓ | | | |
| `get_draft` | ✓ | ✓ | ✓ | ✓ |
| `delete_draft` | | | | |
| `add_clip` | ✓ | ✓ | ✓ | |
| `update_clip` | ✓ | ✓ | ✓ | ✓ |
| `move_clip` | ✓ | ✓ | ✓ | |
| `remove_clip` | ✓ | ✓ | ✓ | |
| `set_caption` | ✓ | ✓ | ✓ | ✓ |
| `remove_caption` | ✓ | ✓ | ✓ | |
| `add_overlay` | ✓ | ✓ | ✓ | |
| `update_overlay` | ✓ | ✓ | ✓ | ✓ |
| `remove_overlay` | ✓ | ✓ | ✓ | |
| `add_audio` | ✓ | | | ✓ |
| `update_audio` | ✓ | | | ✓ |
| `remove_audio` | ✓ | | | |
| `validate_draft` | ✓ | ✓ | ✓ | ✓ |
| `render_preview` | ✓ | | ✓ | |
| `save_draft` | ✓ | | | ✓ |
| `import_capcut_draft` | ✓ | | | |

Why these splits: the director builds structure (clips and plain text) but doesn't save;
the critic can change anything structural and render previews, but can't start a new
draft or save; the stylist only changes how things look and sounds, then saves; the
editor can do all of it for direct requests. `delete_draft` isn't given to any agent, so
nothing in a chat can delete work; it's there for standalone MCP clients (e.g. Claude Code).

### A typical turn

"Make me a reel from these, cosy and upbeat" usually becomes:

```mermaid
sequenceDiagram
    participant U as you
    participant E as editor
    participant D as director
    participant C as critic (A2A)
    participant M as CapCut MCP
    U->>E: message (+ uploads)
    E->>E: set_brief, list_uploads, analyse_footage
    E->>D: director(task)
    D->>M: create_draft, add_clip ×N, set_caption, add_overlay, validate_draft
    D-->>E: summary of the cut
    E->>C: critic(task)
    loop up to LSA_REVIEW_MAX_ROUNDS
        C->>M: render_preview
        C->>C: watch_video(preview)
        C->>M: update_clip / move_clip / ... , validate_draft
    end
    C-->>E: what it changed
    E-->>U: reply (+ offer_choices card)
```

A follow-up like "slow the second clip down" is usually one `update_clip` by the editor
itself; "finish it" is `stylist` then `captioner`. The order isn't fixed: it's the
editor's judgement each turn, guided by `editor.md`.

### Model providers

`agent/providers.py` maps `LSA_AGENT_MODEL` / `LSA_VIDEO_MODEL` (`<provider>/<model id>`)
to what ADK runs, so the agents don't know or care which provider they're on.

```mermaid
flowchart LR
    SET["LSA_AGENT_MODEL<br/>e.g. openrouter/anthropic/claude-sonnet-4.5"] --> PARSE["providers.parse()"]
    PARSE -->|gemini/...| GEM["model name string<br/>(ADK's native Gemini; key via GOOGLE_API_KEY)"]
    PARSE -->|openrouter/...| LITE["LiteLlm('openrouter/...', api_key=LSA_OPENROUTER_API_KEY)"]
    GEM & LITE --> AGENTS["editor + director, critic, stylist, captioner"]
    VSET["LSA_VIDEO_MODEL"] --> CHECK{"provider.video?"}
    CHECK -->|yes: gemini| VM["GeminiVideoModel<br/>(footage analysis, watch_video)"]
    CHECK -->|no| ERR(["startup error"])
```

Each `Provider` entry declares: its prefix, the `Settings` field with its key, how to
build the ADK model (a Gemini name, or a `LiteLlm`), whether it can watch video, and
optional prices. To add a provider LiteLLM supports:

1. Add `"<name>": Provider("<name>", api_key_setting="<name>_api_key", build=_litellm("<name>"))`
   to `PROVIDERS`.
2. Add `<name>_api_key: str = ""` to `Settings` and `LSA_<NAME>_API_KEY=` to `.env.example`.

Key checks (`missing_keys`), environment setup and cost estimates then work for it
unchanged. Video stays Gemini-only until another provider's video input is wired into
`video_model.py` (a new `VideoModel` implementation and `video=True`).

The tests run the editor on `openrouter/...` through `LiteLlm` with a fake LiteLLM
client, streaming and not: tool schemas, tool calls through MCP, and the key reaching
the provider are all covered.

### The editor-specialist contract

One module, `agent/contracts.py`, is the whole boundary; nothing else says what crosses.

```mermaid
flowchart LR
    subgraph EDITOR["editor side: delegation.py"]
        S[("editor state<br/>state.py")] -->|"build_request"| REQ
        RES -->|"apply_result"| S
    end
    REQ["typed request<br/>Context + task + footage / music / timeline"] -->|"encode: one JSON message"| T{{"Transport<br/>AdkTransport"}}
    T -->|"in-process (AgentTool)<br/>or A2A (RemoteA2aAgent)"| SP
    subgraph SPECIALIST["specialist side: specialists.py"]
        SP["prompt from the request only<br/>own MCP tools"] -->|"report_edit"| RESM
    end
    RESM["typed result<br/>summary + draft snapshot"] --> RES["decode_result"]
    T -.->|"reply message"| RES
```

| Piece | Where | Says |
|---|---|---|
| Request / result models, `CONTRACTS` registry (description, preconditions) | `contracts.py` | What each specialist is told, returns, and needs to be true first |
| `encode`, `decode_request`, `decode_result` | `contracts.py` | The wire: one JSON document as the message text |
| `build_request`, `apply_result`, `for_editor` | `contracts.py` | The only code mapping editor state to a request and a result back to state |
| Delegation tools, `Transport`, `build_transport` | `delegation.py` | Editor side; `build_transport` alone decides local vs A2A |
| Prompt tokens per request, `report_edit` | `specialists.py` | Specialist side: reads the request, writes the result message |
| Serving a specialist over A2A | `a2a_server.py` | `lasagnastack-agent serve-specialist` |

Rules: the editor owns global state, specialists keep none of it; the MCP draft is the
source of truth for the timeline (a request carries `draft_id`, the specialist calls
`get_draft`; only the tool-less captioner is sent a copy); a result says what happened and
the editor decides what that changes; to give a specialist more context, add a field to its
request. A specialist's model sees the request's `task` as its user message and everything
else in its system prompt, so nothing is sent twice.

**Where a specialist runs.** Two transports behind one seam (`delegation.build_transport`),
the same `LlmAgent` either way:

- **In-process**: `AgentTool`'s nested runner. `TurnPlugin` sees its tool calls and tokens,
  so the chat shows each step ("Director: add clip").
- **A2A**: ADK's `RemoteA2aAgent` talks to a specialist served by `a2a_server.py`
  (`to_a2a`), which runs the same agent in its own process.

**By default the critic is remote**, and the app manages it (`launcher.py`,
`LSA_MANAGED_SPECIALISTS=critic`): the web server and the `chat`/`make` commands wrap their
run in `managed_specialists()`.

```mermaid
sequenceDiagram
    participant App as lasagnastack-web / chat / make
    participant L as launcher.managed_specialists
    participant S as critic A2A server (child process)
    participant E as editor (ChatEngine)
    App->>L: settings
    L->>S: python -m ...a2a_server critic --port <free>
    S-->>L: agent card answers (or it exits: startup error)
    L-->>App: settings + remote_specialists=critic=http://127.0.0.1:<port>
    App->>E: build editor (build_transport: critic -> RemoteA2aAgent)
    Note over E,S: each critic call: request message out, result message back
    App->>L: run ends (or Ctrl-C)
    L->>S: terminate
```

Settings: `LSA_MANAGED_SPECIALISTS` (default `critic`; empty = all in-process) are the ones
the app starts and stops; `LSA_REMOTE_SPECIALISTS=name=url` are ones you run yourself
(`lasagnastack-agent serve-specialist`), and win over a managed entry of the same name.
Code that builds a `ChatEngine` directly (the tests, a script) gets in-process specialists
unless it passes settings from `managed_specialists()`.

What crossing a process costs, and how it's handled:

| | In-process | Over A2A |
|---|---|---|
| Live steps in the chat | each tool call | one line per call ("Critic is reviewing the cut") |
| Tokens and cost in `report.json` | counted by `TurnPlugin` | counted from the result's `usage` (`contracts.Usage`, measured by the specialist from its own events), added by `ChatEngine._record_remote_usage` |
| Session on the specialist's side | fresh per call | fresh per call (in the server's memory) |
| Draft and media | the shared MCP draft store and disk | the same: both processes must see one disk |

Tested over a real HTTP hop (`tests/agent/test_a2a.py`) and with real child processes
(`tests/agent/test_launcher.py`).

### Code

| Piece | File |
|---|---|
| Editor, its own function tools, `remember_draft` | `agent/agents.py` |
| The editor/specialist boundary: requests, results, wire, state mapping | `agent/contracts.py` |
| Editor side of the boundary: delegation tools, transport | `agent/delegation.py` |
| Specialist side: agents, prompt tokens from the request, result message | `agent/specialists.py` |
| Specialist as an A2A server (`python -m` / `serve-specialist`) | `agent/a2a_server.py` |
| Starts and stops the managed A2A specialists | `agent/launcher.py` |
| Editor's session-state keys | `agent/state.py` |
| Shared plumbing: prompts, CapCut tool lists and toolset, `watch_video` | `agent/toolkit.py` |
| Conversations: turns, streaming, activity/usage plugin, reports | `agent/chat.py` |
| Footage prep (deterministic, inside `analyse_footage`) | `agent/footage.py` |
| Model providers: `<provider>/<model>` strings, keys, ADK model objects, pricing | `agent/providers.py` |
| Video model (footage analysis, `watch_video`) | `agent/video_model.py` |
| Prompts: `editor.md`, specialists, `analyse.md`, `watch.md` | `agent/prompts/` |
| Structural evals against hand-edited drafts | `agent/evals.py` |

Conventions:

- **Instructions are callables**, rebuilt every model call from session state, so the
  editor always sees the uploads, brief, current timeline and save status. ADK's
  `{state}` templating never touches the JSON in prompts; prompt files use `{{TOKEN}}`.
- **`remember_draft`** (an `after_tool_callback` on the editor) keeps `draft_id`, the latest
  timeline and the saved path in state from the editor's own CapCut tool calls. Specialists'
  work arrives through their results (`apply_result`) instead.
- **One MCP subprocess per agent**, each with a `tool_filter`: only the editor and
  stylist can save; nobody in the chat can delete drafts.
- **`TurnPlugin`** (an ADK plugin, which also runs inside in-process specialists; remote ones
  report usage in their results instead) reports every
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

## 5. Skills

A skill is an account's house style in Markdown (tone, title cards, colours, CTA
wording); v1's skill files work as they are.

```mermaid
flowchart LR
    DIALOG["web app: Account skill dialog"] -->|"PUT /api/sessions/{id}/settings"| STATE
    FLAG["CLI: --skill skill.md"] -->|"new_session(skill=...)"| STATE
    STATE[("session state<br/>skill_text")] --> P1["editor.md"]
    STATE --> P2["director.md"]
    STATE --> P3["critic.md"]
    STATE --> P4["stylist.md"]
    STATE --> P5["captioner.md"]
```

- It lives in the conversation's session state (`skill_text`) and is written into the
  editor's and every specialist's prompt on each model call (they're callables, so a
  skill changed mid-conversation applies from the next call).
- How strongly each prompt defers to it: the director, critic and captioner prompts say
  the skill wins where it conflicts with their defaults; the stylist's prompt points it
  to the skill for colours and transitions only; the editor sees it as context.
- `analyse.md` and `watch.md` don't get it: analysing footage and watching a cut should
  be neutral about style.
- Scope is one conversation; "New chat" starts without one. The dialog doesn't show a
  skill saved earlier in the conversation after a page reload (the server still has it).

### Learning a skill from hand edits (`optimize-skill`): not ported

v1's `optimize-skill` read a folder of hand-edited CapCut drafts, recovered each one's
cut list and styling, and had an LLM write a skill from them, then critique and revise
it. None of that is in this project yet. What exists:

- `import_capcut_draft` / `capcut_mcp/importer.py` reads a hand-edited draft into a
  draft spec (clips, trims, crop, zoom, transitions, captions, overlays with fonts,
  borders, shadows, backgrounds and animations, audio). It also reads text animations
  and borders in the form pyCapCut writes them, which v1's inverter missed
  ([ARCH-DESIGN-RECORD-0001](docs/ARCH-DESIGN-RECORD-0001.md#found-while-porting-the-inverter)).
- `lasagnastack-agent eval` scores an agent's draft against a hand edit.

The planned design: a skill-writer specialist (a new entry in `contracts.py`, so you could say "learn my
style from these drafts" in the chat) that imports each draft, writes a skill from what
they have in common, critiques and revises it as v1 did, and saves it as the
conversation's skill; plus a `lasagnastack-agent optimize-skill` command. Until then,
generate skills with v1 and paste them in.

## 6. Web app: chat, preview, A2UI

```mermaid
sequenceDiagram
    participant B as Browser (React)
    participant W as Server (FastAPI)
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
    C-->>B: preview {url, timeline}, then status idle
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

## 7. Where to find things

```
src/lasagnastack_agent/
├── common/          settings.py (LSA_ prefix), logging.py (JSON to stderr)
├── capcut_mcp/      server, models, store, media, validate, catalog, writer, importer, preview
├── agent/           agents (editor + specialists), chat (ChatEngine), footage, video_model,
│                    evals, cli, prompts/
└── server/          app (FastAPI), conversations, a2ui_messages (A2UI choice cards)
client/
├── src/             App.tsx, components/{Chat,PreviewPanel,Markdown}.tsx,
│                    lib/{api,useConversation}.ts
└── e2e/             Playwright: attach → ask → choose → edit → reload → new chat
tests/
├── capcut_mcp/      models/validate/store, writer, preview/importer, end-to-end over MCP
├── agent/           footage/evals; a whole conversation offline (fakes.py: scripted LLM)
└── server/          HTTP + SSE end to end; scenario.py (also the e2e test's backend)
```

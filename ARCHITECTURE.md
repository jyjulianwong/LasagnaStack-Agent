# Architecture

How LasagnaStack Agent is put together and where the code lives. Diagrams are
[Mermaid](https://mermaid.js.org/).

- [1. Deployables](#1-deployables)
- [2. CapCut MCP server](#2-capcut-mcp-server)
- [3. Saving a draft](#3-saving-a-draft)
- [4. Where to find things](#4-where-to-find-things)

---

## 1. Deployables

One package, one `pyproject.toml` extra per deployable, so each installs only what it
needs. Today there is one; the agents (`agent`) and the frontend (`frontend/`, its own
npm project) are planned.

| Deployable | Extra | Entry point | Runs |
|---|---|---|---|
| CapCut MCP server | `capcut-mcp` | `lasagnastack-capcut-mcp` | On the Mac with CapCut Desktop |

`common/` (settings, JSON logging) is shared and depends on nothing beyond pydantic.

## 2. CapCut MCP server

Tools never touch a CapCut draft directly. They edit a small, editor-agnostic **draft
spec**, persisted after every call; only `save_draft` turns it into CapCut's format.

```mermaid
flowchart LR
    AGENT["Agent (MCP client)"] -->|tool call| SERVER["server.py<br/>FastMCP tools"]
    SERVER -->|load / save| STORE["store.py<br/>drafts/&lt;id&gt;/draft.json"]
    SERVER -->|probe| MEDIA["media.py<br/>pymediainfo"]
    SERVER -->|check| VALIDATE["validate.py"]
    SERVER -->|save_draft| WRITER["writer.py<br/>pyCapCut"]
    WRITER --> LOCAL["drafts/&lt;id&gt;/capcut/&lt;folder&gt;/"]
    WRITER --> CAPCUT["CapCut drafts folder"]
    MODELS["models.py<br/>DraftSpec · Clip · Caption · Overlay"] -.-> SERVER & STORE & VALIDATE & WRITER
    CATALOG["catalog.py<br/>English keys → pyCapCut enums"] -.-> MODELS & WRITER
```

Rules the spec enforces by construction:

- **One sequential main track.** Clips play back to back in list order; timeline
  positions are derived (`DraftSpec.timeline()`), so gaps and overlaps can't happen.
- **Seconds everywhere** in the tool API; microseconds only inside `writer.py`.
- **Captions are clip-scoped** (times relative to the clip, can't outlive it);
  **overlays are timeline-scoped** (absolute, may span cuts). Same split as LasagnaStack.
- **Style keys are a closed English vocabulary** (`catalog.py`), so an agent can't name
  an effect the writer doesn't know.
- **Flat tool parameters** (no nested objects or `$defs`) for reliable Gemini function
  calling through ADK.

## 3. Saving a draft

```mermaid
flowchart TD
    START(["save_draft(draft_id)"]) --> CHECK{"validate.check():<br/>any errors?"}
    CHECK -->|yes| FAIL(["tool error listing them"])
    CHECK -->|no| NAME["capcut_folder_name set once:<br/>'LasagnaStack Agent - {name} {timestamp}'"]
    NAME --> BUILD["build(): pyCapCut ScriptFile<br/>video track + captions track + one track per overlay"]
    BUILD --> PATCH["save as draft_info.json (CapCut 8.x)<br/>platform block → macOS + LSA_CAPCUT_APP_VERSION"]
    PATCH --> INSTALLED{"CapCut drafts<br/>folder exists?"}
    INSTALLED -->|no| LOCALONLY(["local build only"])
    INSTALLED -->|yes| LOCKED{".locked in<br/>destination?"}
    LOCKED -->|yes| LOCKERR(["DraftLockedError:<br/>close it in CapCut first"])
    LOCKED -->|no| EXPORT["copy draft + each source clip in<br/>rewrite material paths"]
    EXPORT --> META["draft_meta_info.json: paths + import-panel media<br/>root_meta_info.json: register (replace on re-save)"]
    META --> DONE(["CapCut lists it on its home screen"])
```

Re-saving reuses the same folder name, so CapCut shows one project per draft.

## 4. Where to find things

```
src/lasagnastack_agent/
├── common/
│   ├── settings.py      # Settings (LSA_ prefix); mirrored by .env.example
│   └── logging.py       # JSON lines to stderr (stdout is the MCP stdio transport)
└── capcut_mcp/
    ├── server.py        # build_server(settings) → FastMCP; main()
    ├── models.py        # DraftSpec, Clip, Caption, Overlay, TextStyle, Crop
    ├── store.py         # DraftStore: atomic JSON persistence, id validation
    ├── media.py         # resolve_video(), probe() (rotation-aware)
    ├── validate.py      # check() → [Issue]; errors() blocks saving
    ├── catalog.py       # fonts, animations, transitions, positions
    └── writer.py        # CapCutWriter: build(), export(), save()
tests/
├── conftest.py          # ffmpeg-generated clips, fake CapCut folder, Settings
└── capcut_mcp/          # models/validate/store, writer, end-to-end over MCP
```

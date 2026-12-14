# Design notes

Why the project is shaped the way it is, from the viability research done before it
started (December 2026). Not a spec: `ARCHITECTURE.md` describes what exists.

## Stack

| Layer | Choice | Confidence |
|---|---|---|
| Orchestration | Google ADK (Python, 2.x) | High: mature; MCP toolsets; loop/sequential agents |
| Editor tools | In-house CapCut MCP server (this repo) | Medium: CapCut's format is private |
| UI | React + `@a2ui/react`, A2UI over A2A | Medium: spec churn (v0.8 → v1.0) |

## Why our own CapCut MCP server

The community CapCut MCP servers surveyed (VectCutAPI, and several smaller ones) all
write CapCut's undocumented draft files. None offered LasagnaStack's core 9:16
crop-from-landscape; most lack transitions or styled, animated captions; and several are
reported to produce drafts that don't open (the timeline-id/manifest-id bug).
LasagnaStack's pyCapCut writer already works on CapCut 8.5 / macOS, so the server wraps
that.

### Taken from VectCutAPI

- Granular, id-addressed tools that edit a draft incrementally, with a final save step.
- Source range (`source_start_s`/`source_end_s`) kept separate from timeline placement.
- Draft-format profiles pinned to a CapCut version (`LSA_CAPCUT_APP_VERSION`).
- Re-saving replaces the same CapCut project; a `.locked` project isn't overwritten.
- Text styling beyond plain captions. Still to port: shadows, text backgrounds,
  per-range styles, keyframes, background audio.
- A live 9:16 preview of the draft in a browser (its `web_preview.py`), as a model for
  the frontend.

### Not taken

- In-memory draft cache (an LRU of pyJianYingDraft objects): a restart loses work.
  Drafts here are a persisted, editor-agnostic spec.
- Media by URL plus download-on-save: local paths only for now.
- Hand-rolled JSON-RPC with stdout capture: FastMCP, with logs on stderr.
- Chinese-only enum names in the tool surface: English keys (`catalog.py`).
- A Windows-only desktop companion and a closed-source cloud renderer.

## Next steps

1. **Verify in CapCut**: save a draft from a real shoot and open it in CapCut 8.5.
   The tests check the files, not that CapCut accepts them.
2. **`render_preview` tool**: ffmpeg-rendered low-res MP4 of the spec, so a critic agent
   can *watch* the cut (with Gemini video) instead of only reading JSON. This is the
   main capability the scripted pipeline never had.
3. **ADK agents** (`agent` extra): port LasagnaStack's ingest + analyse as deterministic
   function tools (cached Gemini clip inventories); director, critic (`LoopAgent`),
   stylist and captioner as LLM agents using this server through `McpToolset` (stdio).
   LasagnaStack's `optimize-skill` trainset doubles as an eval set.
4. **Frontend**: Vite + React + TS + Tailwind (as in Investment-AI-Suite) with
   `@a2ui/react`. A2UI's basic catalog has `Video` but no file upload, so uploads need a
   custom component or a plain endpoint. Pin the A2UI version: ADK's `adk web` renderer
   only speaks v0.8, while v1.0 is current.

## Risks

- **CapCut format drift.** Jianying 6+ encrypts its drafts; newer CapCut builds are
  reported to move content between files. Mitigation: pinned version, one writer module,
  a manual open-in-CapCut check after every CapCut update.
- **ADK schema conversion.** Tool parameters are kept flat; optional ones are
  `anyOf [type, null]`. Confirm ADK's MCP → Gemini conversion accepts them in the first
  agent spike.
- **Cloud.** A CapCut draft is a local folder. A cloud deployment needs uploads to object
  storage, a relocatable draft (media already copied in, paths rewritten on export), and
  a small importer on the user's Mac doing what `writer.export()` does today.

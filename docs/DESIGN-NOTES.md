# Design notes

Why the project is shaped the way it is. Not a spec: `ARCHITECTURE.md` describes what
exists. Started from the viability research in December 2026.

## Stack

| Layer | Choice | Notes |
|---|---|---|
| Orchestration | Google ADK 2.16, `Workflow` | `SequentialAgent`/`LoopAgent` are deprecated in 2.x |
| Editor tools | In-house CapCut MCP server | CapCut's draft format is private |
| UI | React + `@a2ui/react` 0.17 (A2UI v1.0) over SSE | Surfaces templated server-side |
| Models | Gemini (`LSA_AGENT_MODEL`, `LSA_VIDEO_MODEL`) | Video understanding needs Gemini |

## What "agentic" means here

The order of work is fixed (analyse, cut, review, style, caption), because that's the
order an editor works in and a free-roaming coordinator adds failure modes without adding
quality. What changed from v1 is *inside* each step:

- v1: each stage returned one JSON blob (cut list, critique, style sheet) for code to apply.
- Now: each agent edits a real draft through tools, sees the timeline after every edit,
  validates, and decides when it's done.
- The critic **watches** a rendered preview (Gemini video) instead of only reading JSON.
  That's the main new capability.
- A human reviews the actual cut (a preview video) once, and can send notes back to the
  critic, instead of v1's "continue? [y/n]" between every stage.

Footage prep stays deterministic code (a function node): there's no judgement in
normalising video or asking the same question of every clip.

## CapCut MCP server

The community CapCut MCP servers surveyed (VectCutAPI and several smaller ones) all write
CapCut's undocumented draft files, and none matched LasagnaStack's 9:16 crop, transitions
and styled captions. LasagnaStack's pyCapCut writer already worked on CapCut 8.5/macOS, so
the server wraps that.

Taken from VectCutAPI: incremental, id-addressed tools with a final save; source range
separate from timeline placement; a version-pinned draft format; re-save replaces the same
project; don't overwrite a project CapCut has open (`.locked`, unverified on macOS); text
shadow and background; background audio; keyframes (Ken Burns); stills; a 9:16 preview.

Not taken: an in-memory draft cache (drafts here are persisted after every edit), media by
URL, hand-rolled JSON-RPC with stdout capture, Chinese enum names in the tool surface, a
Windows-only desktop companion, a closed cloud renderer.

### Found while porting the inverter

LasagnaStack's `pycapcut_inverter.py` looked for text animations under `effect_id` and for
text borders in flat `border_*` material fields. pyCapCut writes animations with
`resource_id`/`id`, and borders as `strokes` in the text content, so v1 most likely never
recovered either from its own drafts (which would have thinned out what `optimize-skill`
learned from). The importer here reads both forms. Worth confirming on a real hand-edited
draft, and fixing in v1 if so.

## UI: A2UI, templated

A2UI's pitch is agent-generated UI. Here the surfaces (progress, review card, result) are
the same every run, so the backend builds them from templates (`web/ui.py`) and the LLMs
spend nothing on UI. A2UI is still the wire contract: the stock renderer draws whatever
arrives, and actions come back as standard A2UI action payloads. If a step ever needs UI
that varies (e.g. the director proposing three hooks to choose from), an agent can emit
A2UI for that surface without changing the frontend.

Transport is plain SSE + POST rather than A2A or AG-UI: one local client, one server.
A2A/AG-UI earn their keep when other agents or hosted frontends connect.

Practical notes from `@a2ui/react` 0.17 / `@a2ui/web_core` 0.18:
- v1.0 `Text` has only `body`/`caption` variants; headings are Markdown (`### ...`),
  rendered via `MarkdownContext` + `@a2ui/markdown-it`.
- The basic catalog's components are themed through `--a2ui-*` CSS variables.
- `a2ui-core` (Python)'s message models don't validate component contents, so the
  frontend's Playwright test is the real check that messages render.

## Observability and cost

Decision: drop MLflow (v1's choice) for now. Each run writes `events.jsonl` (every ADK
event) and `report.json`: wall time, model calls, tokens and estimated cost per workflow
node, plus the video model's calls. ADK also emits OpenTelemetry spans; exporting them
(to Cloud Trace, or to MLflow, which accepts OTel) is a small addition once there's
somewhere to send them.

The cost/latency budget per reel versus v1 is still to be measured on real footage. The
agentic version will cost more per reel (multi-turn tool use, plus watching previews);
the question is whether the edits are better enough.

## Evals

`lasagnastack-agent eval CANDIDATE REFERENCE` scores a draft against a hand-edited CapCut
draft of the same footage: duration match, clip count and pace, footage overlap (by file
name), same hook, caption/overlay counts, transition share. Structural, not taste. The
reference set is LasagnaStack's optimize-skill trainset; since v1's export copies every
source clip into the draft folder, each reference draft already contains its footage.
Missing: the briefs for those references.

## Cloud

A CapCut draft is a local folder. A cloud deployment needs:
- uploads to object storage instead of `data_root/shoots`;
- the MCP server and web backend in containers (the MCP server already works over
  streamable HTTP);
- the approval node and final preview to call `render_preview` over MCP instead of
  in-process;
- a small importer on the user's Mac doing what `writer.export()` does today (copy into
  CapCut's folder, register it). Drafts are already self-contained (media copied in).
- persistent ADK sessions (ADK's database session service) instead of in-memory runs.

## Risks

- **CapCut format drift.** Jianying 6+ encrypts drafts; newer CapCut builds are reported
  to move timeline content into other files. Pinned version, one writer module, a manual
  open-in-CapCut check after every CapCut update.
- **Agent reliability.** Tested offline with a scripted LLM; real Gemini behaviour (tool
  choice, staying inside segment windows, knowing when to stop) is unmeasured until the
  first live runs.
- **ADK churn.** `Workflow` is new; the `LlmAgent`-in-`Workflow` path and the approval
  pattern (a function node awaiting a hook) may have better-supported alternatives in
  later releases (ADK's own human-in-the-loop `require_confirmation`).

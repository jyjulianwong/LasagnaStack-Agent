# Architecture Design Record 0001: Design Notes

Why the project is shaped the way it is. Not a spec: `ARCHITECTURE.md` describes what
exists. Started from the viability research in December 2026.

## Stack

| Layer | Choice | Notes |
|---|---|---|
| Orchestration | Google ADK 2.16: one conversational `LlmAgent` + `AgentTool` specialists | |
| Editor tools | In-house CapCut MCP server | CapCut's draft format is private |
| UI | Chat + live preview, React; A2UI v1.0 cards via `@a2ui/react` 0.17, over SSE | |
| Models | Any provider for the agents (Gemini native; OpenRouter and others via LiteLLM); Gemini for video | `agent/providers.py` |

## What "agentic" means here

The point is that you can talk to it. One **editor** agent holds the conversation and
decides every turn what to do with its tools: ask what you want, analyse new footage,
make a requested change itself, hand a full cut to the director, get the critic to watch
and tighten the cut, or style, save and caption when you're happy. Nothing about the
order is fixed; "add a title", "which clip is weakest?" and "start over with a slower
mood" are all just messages.

Compared with v1:
- v1: seven fixed stages, each returning one JSON blob for code to apply, with "continue?
  [y/n]" between them.
- Now: the editor and specialists edit a real draft through tools, see the timeline after
  every edit, and decide when they're done. The critic **watches** rendered previews.
  Your approvals and notes are ordinary chat messages, at any point.

Specialists are `AgentTool`s rather than sub-agents the editor transfers to, so the
editor stays in charge of the conversation and every reply comes from one voice.
Footage prep stays deterministic code inside the `analyse_footage` tool: there's no
judgement in normalising video or asking the same question of every clip.

### History

The first version of this rebuild (2026-12-14) was a fixed ADK `Workflow` (footage,
director, critic loop, human approval card, stylist, captioner) with a progress/review
UI. It was replaced the next day by the conversational editor: the brief was a chat
interface where you can say anything, which a fixed graph can't offer.

## The specialist boundary

Specialists began as plain `AgentTool`s sharing the editor's session state: convenient, but
the boundary was implicit. What a specialist could read was whatever was in state, what it
changed leaked back through ADK's state-delta forwarding, and none of that would survive
leaving the process. (ADK's own `RemoteA2aAgent` docs say it plainly: session state is
local to each side of an A2A boundary; only message content crosses.)

Decision: the editor owns the conversation's global state; a specialist is handed a typed
request and returns a typed result, both defined in one module (`agent/contracts.py`) that
imports no ADK. The editor's model never copies state into tool arguments: it writes a
`task` sentence and code builds the request. Results are assembled by the specialist from
its own MCP tool results, so nothing depends on shared state. Where a specialist runs is
then only a transport choice (`delegation.build_transport`): in-process, or A2A with the
same `LlmAgent` served by `lasagnastack-agent serve-specialist`.

The critic runs over A2A by default; the director, stylist and captioner stay in-process.
The critic was chosen because it is the most self-contained (render, watch, fix) and the
one most likely to want its own model or machine later. The app starts it as a child
process (`launcher.managed_specialists`, `LSA_MANAGED_SPECIALISTS`) so there is nothing
extra to run, and a specialist that fails to start is an error rather than a quiet fall
back to in-process, since the two differ in what you see. Why not all four: independent
scaling and outside agents aren't needed yet, and each remote specialist loses its live
step list (`TurnPlugin` is per process). Its cost isn't lost: results carry `Usage` and the
editor adds it to the turn, which was needed the moment the critic became remote by default.

Still open: draft writes aren't serialised across agents (the editor dispatches one
specialist at a time, which keeps it safe today); specialists have no memory between calls
(a fresh session per call, so a critic can't recall what it already fixed except from the
timeline); and remote specialists need the draft and media on a shared disk.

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

## UI: a chat with a live preview

Chat on the left, the current cut on the right. The preview is the agent's work product
made visible: it re-renders after every turn that changes the draft, so "slow the second
clip down" shows its result without asking.

A2UI is used where the agent needs structured input from you: the editor's
`offer_choices` tool becomes an A2UI card of buttons between messages, and a click comes
back as an A2UI action that becomes your next message. The cards are built from the tool
call's arguments (`server/a2ui_messages.py`), not written by the model: the model decides *that* it
wants a choice and what the options are; it doesn't spend tokens on UI markup. Richer
cards (e.g. a hook picker with clip thumbnails) are the same pattern with more
components or a custom catalog.

Transport between the browser and the server is plain SSE + POST rather than A2A or AG-UI:
one local client, one server. A2A/AG-UI earn their keep there when hosted frontends or other
agents connect. (Between the editor and its specialists A2A is used: see "The specialist
boundary".)

Practical notes from `@a2ui/react` 0.17 / `@a2ui/web_core` 0.18:
- v1.0 `Text` has only `body`/`caption` variants; headings are Markdown, rendered via
  `MarkdownContext` + `@a2ui/markdown-it` (also used for the chat's own Markdown).
- The basic catalog is themed through `--a2ui-*` CSS variables.
- `a2ui-core` (Python)'s message models don't validate component contents, so the
  frontend's Playwright test is the real check that messages render.

## Observability and cost

Decision: drop MLflow (v1's choice) for now. Each conversation writes `events.jsonl`
(every ADK event at the top level) and `report.json`: turns, wall time, and model calls,
tool calls, tokens and estimated cost per agent, counted by an ADK plugin that also sees
inside the specialists, plus the video model's calls. ADK also emits OpenTelemetry spans; exporting them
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

`optimize-skill` itself (learning a skill from those hand edits) isn't ported yet; how
skills work today, and the planned design, are in
[ARCHITECTURE §5](../ARCHITECTURE.md#5-skills).

## Cloud

A CapCut draft is a local folder. A cloud deployment needs:
- uploads to object storage instead of `data_root/shoots`;
- the MCP server and web backend in containers (the MCP server already works over
  streamable HTTP);
- the preview panel to call `render_preview` over MCP instead of in-process;
- a small importer on the user's Mac doing what `writer.export()` does today (copy into
  CapCut's folder, register it). Drafts are already self-contained (media copied in).
- persistent ADK sessions (ADK's database session service) instead of in-memory
  conversations.

## Risks

- **CapCut format drift.** Jianying 6+ encrypts drafts; newer CapCut builds are reported
  to move timeline content into other files. Pinned version, one writer module, a manual
  open-in-CapCut check after every CapCut update.
- **Agent reliability.** Tested offline with a scripted LLM; real Gemini behaviour (tool
  choice, staying inside segment windows, knowing when to stop) is unmeasured until the
  first live runs.
- **Agent judgement in conversation.** One model deciding when to delegate, when to edit
  directly and when to ask is the core bet; it needs live testing and prompt tuning.
- **ADK churn.** 2.x is moving fast (`Workflow`, `App`, deprecations); `AgentTool`'s
  nested runner still uses a deprecated `plugins` argument internally.

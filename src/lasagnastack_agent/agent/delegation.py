"""Delegation: the editor's side of the contract.

The editor's model sees four tools, `director(task)`, `critic(task)`, `stylist(task)` and
`captioner(task)`: a sentence in, a short report out. Behind each one, code does the same
five steps (`delegate`), so the model never copies state around and a specialist never
reads it:

    1. build_request   editor state  -> typed request       (contracts.py)
    2. encode          request       -> one JSON message    (contracts.py)
    3. transport.call  message       -> reply message       (here: how it travels)
    4. decode_result   reply message -> typed result        (contracts.py)
    5. apply_result    result        -> editor state        (contracts.py)

Only step 3 is about *where* the specialist runs. `Transport` is that seam. `AdkTransport`
runs each specialist as an ADK agent through `AgentTool`'s nested runner (so plugins,
activity and token counts see inside it); the agent it runs is the local `LlmAgent` from
`specialists.py`, or a `RemoteA2aAgent` talking to an A2A server (`a2a_server.py`) when
`LSA_REMOTE_SPECIALISTS` says so (`build_transport`).
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from google.adk.agents.base_agent import BaseAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.tools.agent_tool import AgentTool
from google.adk.tools.tool_context import ToolContext

from lasagnastack_agent.agent import contracts, specialists, toolkit
from lasagnastack_agent.agent.contracts import Contract, ContractError, Usage
from lasagnastack_agent.agent.video_model import VideoModel
from lasagnastack_agent.common.settings import Settings


class Transport(Protocol):
    """Carries one request message to a specialist and brings its reply message back."""

    async def call(self, name: str, request: str, tool_context: ToolContext) -> str: ...

    def is_remote(self, name: str) -> bool:
        """True if `name` runs where this process's plugins can't see its model calls."""
        ...


OnRemoteUsage = Callable[[str, Usage], None]


class AdkTransport:
    """Runs `agents[name]` with the request as its message, and returns its final message."""

    def __init__(self, agents: dict[str, BaseAgent], remote: frozenset[str] = frozenset()) -> None:
        self.agents = agents
        self.remote = remote

    def is_remote(self, name: str) -> bool:
        return name in self.remote

    async def call(self, name: str, request: str, tool_context: ToolContext) -> str:
        reply = await AgentTool(self.agents[name]).run_async(
            args={"request": request}, tool_context=tool_context
        )
        # An agent with a structured output schema (the captioner) comes back parsed.
        return reply if isinstance(reply, str) else json.dumps(reply)


def remote_agent(contract: Contract, url: str) -> BaseAgent:
    """The specialist as an A2A server's agent (`a2a_server.py`) at `url`."""
    from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
    from google.adk.a2a import agent as a2a_agent

    remote: Any = a2a_agent.RemoteA2aAgent  # Loaded lazily: needs the a2a extra.
    agent: BaseAgent = remote(
        name=contract.name,
        description=contract.description,
        agent_card=f"{url.rstrip('/')}{AGENT_CARD_WELL_KNOWN_PATH}",
    )
    return agent


def build_transport(
    settings: Settings, llm: BaseLlm | str, video_model: VideoModel
) -> AdkTransport:
    """Every specialist in-process, except those `LSA_REMOTE_SPECIALISTS` points at A2A
    servers. The one place that decides where each specialist runs."""
    remote = settings.remote_specialist_urls
    if unknown := set(remote) - set(contracts.CONTRACTS):
        raise ValueError(
            f"LSA_REMOTE_SPECIALISTS names {sorted(unknown)}; "
            f"specialists are {sorted(contracts.CONTRACTS)}"
        )
    agents: dict[str, BaseAgent] = {}
    for name, contract in contracts.CONTRACTS.items():
        agents[name] = (
            remote_agent(contract, remote[name])
            if name in remote
            else specialists.build_specialist(name, settings, llm, video_model)
        )
    return AdkTransport(agents, frozenset(remote))


def delegate_tool(
    contract: Contract,
    transport: Transport,
    settings: Settings,
    on_remote_usage: OnRemoteUsage | None = None,
) -> Callable[[str, ToolContext], Awaitable[dict[str, Any]]]:
    """The editor's tool for one specialist."""

    async def delegate(task: str, tool_context: ToolContext) -> dict[str, Any]:
        state = tool_context.state
        try:
            request = contracts.build_request(
                contract.name,
                state,
                task,
                max_rounds=settings.review_max_rounds,
                music=toolkit.music_paths(state),
            )
            reply = await transport.call(contract.name, contracts.encode(request), tool_context)
            result = contracts.decode_result(contract.name, reply)
        except ContractError as exc:
            return {"error": str(exc)}
        contracts.apply_result(state, result)
        if (
            on_remote_usage
            and transport.is_remote(contract.name)
            and isinstance(result, contracts.EditResult)
        ):
            on_remote_usage(contract.name, result.usage)
        return contracts.for_editor(result)

    delegate.__name__ = contract.name
    delegate.__doc__ = f"""{contract.description}

    Args:
        task: What you want from them, in a sentence or two. They already have the brief, the
            footage, the account skill and the current draft: add only what's new.
    """
    return delegate


def delegation_tools(
    settings: Settings, transport: Transport, on_remote_usage: OnRemoteUsage | None = None
) -> list[Callable[[str, ToolContext], Awaitable[dict[str, Any]]]]:
    return [
        delegate_tool(c, transport, settings, on_remote_usage) for c in contracts.CONTRACTS.values()
    ]

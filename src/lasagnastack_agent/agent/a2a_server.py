"""One specialist as an A2A server: the far side of `delegation.remote_agent`.

    lasagnastack-agent serve-specialist critic --port 8302

serves the same `LlmAgent` the editor would otherwise run in-process
(`specialists.build_specialist`), unchanged: the contract (`contracts.py`) is what's on
the wire, so the specialist neither knows nor cares that A2A carries it. The editor is
pointed at it with `LSA_REMOTE_SPECIALISTS=critic=http://127.0.0.1:8302`.

What changes when a specialist is remote:

- It runs in its own process with its own settings and model key, and its own CapCut MCP
  subprocess. CapCut drafts and media are files on a disk both sides must share (today:
  the same Mac).
- Its activity and token usage don't reach the editor's turn: `TurnPlugin` only sees
  this process. The editor still sees the call, and the result.
- Its session lives in this server's memory, one per A2A context.
"""

import argparse
import logging
import sys

from lasagnastack_agent.agent import contracts, providers, specialists
from lasagnastack_agent.agent.video_model import GeminiVideoModel
from lasagnastack_agent.common.logging import configure_logging
from lasagnastack_agent.common.settings import Settings, get_settings

logger = logging.getLogger(__name__)

DEFAULT_PORTS = {"director": 8301, "critic": 8302, "stylist": 8303, "captioner": 8304}


def create_app(name: str, settings: Settings, host: str, port: int) -> object:
    """The ASGI app serving specialist `name`, its agent card at `/.well-known/agent-card.json`."""
    from google.adk.a2a.utils.agent_to_a2a import to_a2a

    if name not in contracts.CONTRACTS:
        raise ValueError(f"unknown specialist {name!r}; choose from {sorted(contracts.CONTRACTS)}")
    providers.configure_environment(settings)
    providers.check_video_model(settings)
    ref = providers.parse(settings.video_model)
    video_model = GeminiVideoModel(ref.model_id, ref.provider.api_key(settings))
    llm = providers.build(settings.agent_model, settings)
    agent = specialists.build_specialist(name, settings, llm, video_model)
    return to_a2a(agent, host=host, port=port)


def serve(name: str, settings: Settings, host: str, port: int) -> None:
    import uvicorn

    app = create_app(name, settings, host, port)
    logger.info("serving specialist", extra={"data": {"name": name, "host": host, "port": port}})
    uvicorn.run(app, host=host, port=port, log_level=settings.log_level.lower())  # type: ignore[arg-type]


def main(argv: list[str] | None = None) -> int:
    """`python -m lasagnastack_agent.agent.a2a_server NAME [--host H] [--port P]`: what the
    launcher runs, and what `lasagnastack-agent serve-specialist` does too."""
    parser = argparse.ArgumentParser(prog="a2a_server")
    parser.add_argument("name", choices=sorted(DEFAULT_PORTS))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level)
    serve(args.name, settings, args.host, args.port or DEFAULT_PORTS[args.name])
    return 0


if __name__ == "__main__":
    sys.exit(main())

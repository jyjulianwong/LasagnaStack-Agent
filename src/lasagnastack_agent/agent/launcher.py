"""Managed specialists: the A2A servers the app starts for you.

By default the critic runs as its own A2A server (`LSA_MANAGED_SPECIALISTS=critic`). The
web server and the terminal commands wrap their run in `managed_specialists()`, which

1. starts each managed specialist as a child process
   (`python -m lasagnastack_agent.agent.a2a_server <name> --port <free port>`),
2. waits until its agent card answers,
3. yields the settings with `remote_specialists` pointing at them, so
   `delegation.build_transport` routes those specialists over A2A, and
4. stops the children when the run ends, however it ends.

A specialist that's already in `LSA_REMOTE_SPECIALISTS` (one you run yourself) is left
alone. An empty `LSA_MANAGED_SPECIALISTS` keeps everything in-process. A specialist that
won't start is an error, not a silent fallback: the cost and activity accounting differ
between the two, and you should know which you got.
"""

import logging
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager

from lasagnastack_agent.agent import contracts
from lasagnastack_agent.common.settings import Settings

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
CARD_PATH = "/.well-known/agent-card.json"  # a2a.utils.constants, without importing the SDK.
START_TIMEOUT_S = 90.0


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


def _wait_until_ready(name: str, url: str, process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if (code := process.poll()) is not None:
            raise RuntimeError(
                f"the {name} specialist exited with code {code} while starting (its log is "
                f"above). Fix that, or set LSA_MANAGED_SPECIALISTS= to run in-process."
            )
        try:
            with urllib.request.urlopen(url + CARD_PATH, timeout=1) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            time.sleep(0.2)
    raise RuntimeError(f"the {name} specialist didn't answer at {url} in {START_TIMEOUT_S:.0f}s")


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@contextmanager
def managed_specialists(settings: Settings) -> Iterator[Settings]:
    names = [n.strip() for n in settings.managed_specialists.split(",") if n.strip()]
    if unknown := set(names) - set(contracts.CONTRACTS):
        raise ValueError(
            f"LSA_MANAGED_SPECIALISTS names {sorted(unknown)}; "
            f"specialists are {sorted(contracts.CONTRACTS)}"
        )
    urls = settings.remote_specialist_urls
    todo = [n for n in names if n not in urls]  # Yours (LSA_REMOTE_SPECIALISTS) win.
    processes: dict[str, subprocess.Popen[bytes]] = {}
    try:
        for name in todo:
            port = free_port()
            urls[name] = f"http://{HOST}:{port}"
            processes[name] = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "lasagnastack_agent.agent.a2a_server",
                    name,
                    "--host",
                    HOST,
                    "--port",
                    str(port),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,  # stdout is nobody's; logs go to stderr.
            )
        for name, process in processes.items():  # Start together, then wait.
            _wait_until_ready(name, urls[name], process)
            logger.info("specialist ready", extra={"data": {"name": name, "url": urls[name]}})
        yield settings.model_copy(
            update={"remote_specialists": ",".join(f"{k}={v}" for k, v in urls.items())}
        )
    finally:
        for process in processes.values():
            _stop(process)

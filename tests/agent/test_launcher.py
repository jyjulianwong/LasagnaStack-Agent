"""Managed specialists: the app starts them as A2A servers and stops them. Real child
processes (the agents are built but no model is called, so no keys are spent)."""

import urllib.error
import urllib.request
from pathlib import Path

import pytest

from lasagnastack_agent.agent.launcher import CARD_PATH, managed_specialists
from lasagnastack_agent.common.settings import Settings


@pytest.fixture
def child_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What a child process needs to build its agent: a key and somewhere to write."""
    monkeypatch.setenv("LSA_GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("LSA_DATA_ROOT_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LSA_CAPCUT_DRAFTS_DIR", str(tmp_path / "capcut"))


def reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + CARD_PATH, timeout=1) as response:
            return bool(response.status == 200)
    except (urllib.error.URLError, OSError):
        return False


def test_critic_is_managed_by_default(settings: Settings) -> None:
    assert Settings().managed_specialists == "critic"


@pytest.mark.usefixtures("child_env")
def test_managed_specialist_starts_serves_and_stops(settings: Settings) -> None:
    with managed_specialists(settings.model_copy(update={"managed_specialists": "critic"})) as s:
        urls = s.remote_specialist_urls
        assert set(urls) == {"critic"}
        assert reachable(urls["critic"])
    assert not reachable(urls["critic"])  # Stopped with the run.


def test_nothing_managed_changes_nothing(settings: Settings) -> None:
    off = settings.model_copy(update={"managed_specialists": ""})
    with managed_specialists(off) as s:
        assert s.remote_specialists == off.remote_specialists == ""


def test_a_specialist_you_run_yourself_is_left_alone(settings: Settings) -> None:
    yours = settings.model_copy(
        update={"managed_specialists": "critic", "remote_specialists": "critic=http://x:1"}
    )
    with managed_specialists(yours) as s:  # No child started: nothing to wait for.
        assert s.remote_specialist_urls == {"critic": "http://x:1"}


def test_unknown_managed_specialist_is_refused(settings: Settings) -> None:
    with (
        pytest.raises(ValueError, match="painter"),
        managed_specialists(settings.model_copy(update={"managed_specialists": "painter"})),
    ):
        pass


def test_a_specialist_that_wont_start_is_an_error_not_a_fallback(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LSA_DATA_ROOT_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LSA_AGENT_MODEL", "nonesuch/model")  # The child can't build its model.
    with (
        pytest.raises(RuntimeError, match="critic specialist exited"),
        managed_specialists(settings.model_copy(update={"managed_specialists": "critic"})),
    ):
        pass

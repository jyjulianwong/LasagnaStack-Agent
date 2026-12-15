from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for every LasagnaStack Agent deployable.

    Values are read from `LSA_`-prefixed environment variables, falling back to a
    git-ignored `.env` file for local development. Nothing is required at
    construction time: each deployable validates only the fields it uses.
    """

    model_config = SettingsConfigDict(env_prefix="LSA_", env_file=".env", extra="ignore")

    log_level: str = "INFO"
    # Draft specs (`drafts/<id>/draft.json`) and locally built CapCut folders live
    # here. Outside the repo, and outside iCloud-synced folders.
    data_root_dir: Path = Path("~/LasagnaStack-Agent/Data")

    # CapCut MCP server only.
    # CapCut Desktop (macOS) reads drafts from here and lists the ones registered in
    # its `root_meta_info.json`. A missing folder means "CapCut not installed":
    # drafts are still built locally, just not exported.
    capcut_drafts_dir: Path = Path("~/Movies/CapCut/User Data/Projects/com.lveditor.draft")
    # The CapCut Desktop version this draft format was verified against. Stamped into
    # each draft's `platform` block (pyCapCut's template says Windows otherwise).
    capcut_app_version: str = "8.5.0"
    capcut_mcp_transport: Literal["stdio", "streamable-http"] = "stdio"
    capcut_mcp_host: str = "127.0.0.1"
    capcut_mcp_port: int = 8100
    # Comma-separated folders media must live under. Empty allows any local file,
    # which is fine while the only caller is a local agent; set it before exposing
    # the server to anything else.
    media_root_dirs: str = ""

    # Agents only (src/lasagnastack_agent/agent/).
    # Models are "<provider>/<model id>" (agent/providers.py lists the providers); a bare
    # name means Gemini. agent_model runs every LLM agent (editor and specialists);
    # video_model watches video (footage analysis, watch_video) and must be a provider
    # that takes video input (Gemini).
    agent_model: str = "gemini/gemini-2.5-flash"
    video_model: str = "gemini/gemini-2.5-flash"
    # One key per provider, named "<provider>_api_key"; only the ones the models above
    # use are required.
    # Gemini Developer API (aistudio.google.com/apikey). Exported as GOOGLE_API_KEY for
    # ADK when that isn't already set.
    gemini_api_key: str = ""
    # OpenRouter (openrouter.ai/settings/keys), used through LiteLLM.
    openrouter_api_key: str = ""
    # Review rounds (render, watch, fix) before the cut ships as-is.
    review_max_rounds: int = 3
    # Footage analysis calls in flight at once.
    analyse_max_workers: int = 4
    # Specialists the editor calls over A2A instead of in-process, as comma-separated
    # name=url pairs, e.g. "critic=http://127.0.0.1:8302". Each is run with
    # `lasagnastack-agent serve-specialist <name>` (needs the a2a extra). Empty = all local.
    remote_specialists: str = ""
    # Specialists the app runs itself as A2A servers (child processes it starts and stops;
    # agent/launcher.py), so they're called over A2A with nothing for you to start. Empty
    # runs every specialist in-process. Ones also named in remote_specialists are yours.
    managed_specialists: str = "critic"

    # Web backend only (src/lasagnastack_agent/server/).
    web_host: str = "127.0.0.1"
    web_port: int = 8200
    # The frontend's origin(s), comma-separated, for CORS during `npm run dev`.
    web_cors_origins: str = "http://localhost:5173"

    @property
    def media_roots(self) -> list[Path]:
        return [
            Path(part.strip()).expanduser().resolve()
            for part in self.media_root_dirs.split(",")
            if part.strip()
        ]

    @property
    def remote_specialist_urls(self) -> dict[str, str]:
        pairs = (part.partition("=") for part in self.remote_specialists.split(",") if part.strip())
        return {name.strip(): url.strip().rstrip("/") for name, _, url in pairs}

    @field_validator("data_root_dir", "capcut_drafts_dir")
    @classmethod
    def _expand_home(cls, value: Path) -> Path:
        return value.expanduser()


def get_settings() -> Settings:
    return Settings()

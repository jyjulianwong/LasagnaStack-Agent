"""LLM providers: which model strings mean what, which key each needs, how to build them.

Model settings (`LSA_AGENT_MODEL`, `LSA_VIDEO_MODEL`) are `<provider>/<model id>`:

    gemini/gemini-2.5-flash                   Gemini, native in ADK (also: a bare
                                              "gemini-2.5-flash")
    openrouter/anthropic/claude-sonnet-4.5    OpenRouter, through ADK's LiteLlm

Adding a provider that LiteLLM supports (and so ADK, via `LiteLlm`) is one entry in
`PROVIDERS` plus a `<name>_api_key` field in `Settings` (and `.env.example`):

    "groq": Provider("groq", api_key_setting="groq_api_key", build=_litellm("groq")),

Watching video (footage analysis, `watch_video`) needs a model that takes video input;
only providers with `video=True` qualify. Today that's Gemini alone.
"""

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass

from google.adk.models.base_llm import BaseLlm
from google.adk.models.lite_llm import LiteLlm

from lasagnastack_agent.common.settings import Settings

logger = logging.getLogger(__name__)

# What ADK accepts as an LlmAgent's model: a Gemini model name, or a model object.
AdkModel = str | BaseLlm


@dataclass(frozen=True)
class Provider:
    name: str
    # The Settings field holding this provider's key, e.g. "openrouter_api_key".
    api_key_setting: str
    # Builds the ADK model from the model id (the part after "<name>/") and the key.
    build: Callable[[str, str], AdkModel]
    # Can watch video (needed for LSA_VIDEO_MODEL).
    video: bool = False
    # USD per million tokens, (input, output, thinking), by model id; LiteLLM's price
    # table is the fallback for providers built on it.
    pricing: dict[str, tuple[float, float, float]] | None = None

    def api_key(self, settings: Settings) -> str:
        return str(getattr(settings, self.api_key_setting, "") or "")

    @property
    def env_var(self) -> str:
        return f"LSA_{self.api_key_setting.upper()}"


def _gemini(model_id: str, api_key: str) -> AdkModel:
    # ADK's native Gemini path takes the model name; the key comes from GOOGLE_API_KEY,
    # which configure_environment() sets.
    return model_id


def _litellm(prefix: str) -> Callable[[str, str], AdkModel]:
    def build(model_id: str, api_key: str) -> AdkModel:
        return LiteLlm(model=f"{prefix}/{model_id}", api_key=api_key or None)

    return build


PROVIDERS: dict[str, Provider] = {
    "gemini": Provider(
        name="gemini",
        api_key_setting="gemini_api_key",
        build=_gemini,
        video=True,
        pricing={
            "gemini-2.5-pro": (1.25, 10.00, 10.00),
            "gemini-2.5-flash-lite": (0.10, 0.40, 0.40),
            "gemini-2.5-flash": (0.30, 2.50, 2.50),
        },
    ),
    "openrouter": Provider(
        name="openrouter",
        api_key_setting="openrouter_api_key",
        build=_litellm("openrouter"),
    ),
}

DEFAULT_PROVIDER = "gemini"


@dataclass(frozen=True)
class ModelRef:
    provider: Provider
    model_id: str

    @property
    def full_name(self) -> str:
        return f"{self.provider.name}/{self.model_id}"


def parse(model: str) -> ModelRef:
    """`<provider>/<model id>`; a name without a known provider prefix is Gemini's."""
    head, _, rest = model.partition("/")
    if rest and head in PROVIDERS:
        return ModelRef(PROVIDERS[head], rest)
    if rest:
        known = ", ".join(f"{p}/..." for p in PROVIDERS)
        raise ValueError(f"unknown model provider in {model!r}; use one of: {known}")
    return ModelRef(PROVIDERS[DEFAULT_PROVIDER], model)


def build(model: str, settings: Settings) -> AdkModel:
    ref = parse(model)
    return ref.provider.build(ref.model_id, ref.provider.api_key(settings))


def missing_keys(settings: Settings) -> list[str]:
    """The env vars that must be set before the configured models can run."""
    needed = {
        ref.provider.name: ref.provider
        for ref in map(parse, (settings.agent_model, settings.video_model))
    }
    return sorted(p.env_var for p in needed.values() if not p.api_key(settings))


def check_video_model(settings: Settings) -> None:
    ref = parse(settings.video_model)
    if not ref.provider.video:
        capable = ", ".join(f"{p.name}/..." for p in PROVIDERS.values() if p.video)
        raise ValueError(
            f"LSA_VIDEO_MODEL={settings.video_model!r} can't watch video; use {capable}"
        )


def configure_environment(settings: Settings) -> None:
    """Exports keys the way the underlying SDKs read them (ADK's Gemini: GOOGLE_API_KEY)."""
    if settings.gemini_api_key and not os.environ.get("GOOGLE_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = settings.gemini_api_key


def cost(model: str, input_tokens: int, output_tokens: int, thinking_tokens: int) -> float:
    """Estimated USD for this many tokens; 0 when the price isn't known."""
    try:
        ref = parse(model)
    except ValueError:
        return 0.0
    table = ref.provider.pricing or {}
    price = next((p for name, p in table.items() if ref.model_id.endswith(name)), None)
    if price is not None:
        return (
            input_tokens * price[0] + output_tokens * price[1] + thinking_tokens * price[2]
        ) / 1_000_000
    return _litellm_cost(ref, input_tokens, output_tokens + thinking_tokens)


def _litellm_cost(ref: ModelRef, input_tokens: int, output_tokens: int) -> float:
    """LiteLLM's price table, by the full name, then by the underlying model's name
    (OpenRouter ids are "<vendor>/<model>", which LiteLLM often prices directly).
    Output and thinking tokens are both priced as output."""
    import litellm

    bare = ref.model_id.split("/", 1)[-1]
    # OpenRouter writes versions with dots ("claude-sonnet-4.5"), LiteLLM with dashes.
    for name in (ref.full_name, ref.model_id, bare, bare.replace(".", "-")):
        try:
            prompt, completion = litellm.cost_per_token(
                model=name, prompt_tokens=input_tokens, completion_tokens=output_tokens
            )
        except Exception:  # Unknown model: LiteLLM raises rather than returning 0.
            continue
        if prompt or completion:
            return float(prompt + completion)
    return 0.0

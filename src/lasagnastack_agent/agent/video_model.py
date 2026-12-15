"""Sends a video plus a prompt to Gemini and gets structured JSON back.

Used outside ADK's own model calls, for the two places an agent needs eyes: footage
analysis and watching a rendered preview. The client is injectable so tests never
reach the network; usage is accumulated for the run's cost report.
"""

import logging
import threading
import time
from pathlib import Path
from typing import Any, Protocol

from google import genai
from google.genai import types
from pydantic import BaseModel

logger = logging.getLogger(__name__)

_POLL_S = 2.0
_MAX_WAIT_S = 300.0


class VideoModel(Protocol):
    def generate[T: BaseModel](self, video: Path, prompt: str, schema: type[T]) -> T: ...


class Usage(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0


class GeminiVideoModel:
    def __init__(self, model: str, api_key: str, client: Any | None = None) -> None:
        self.model = model
        self.api_key = api_key
        self._client = client
        self.usage = Usage()
        self._lock = threading.Lock()

    @property
    def client(self) -> Any:
        """Created on first use, so a server can start (and say what's missing) without a key."""
        if self._client is None:
            self._client = genai.Client(api_key=self.api_key or None)
        return self._client

    def generate[T: BaseModel](self, video: Path, prompt: str, schema: type[T]) -> T:
        uploaded = self._upload(video)
        try:
            response = self.client.models.generate_content(
                model=self.model,
                contents=[uploaded, prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=schema,
                    temperature=0.4,
                ),
            )
        finally:
            try:
                self.client.files.delete(name=uploaded.name)
            except Exception:  # Best effort: the Files API expires uploads anyway.
                logger.warning(
                    "could not delete uploaded file", extra={"data": {"name": uploaded.name}}
                )
        self._record(getattr(response, "usage_metadata", None))
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, schema):
            return parsed
        return schema.model_validate_json(response.text or "{}")

    def _upload(self, video: Path) -> Any:
        uploaded = self.client.files.upload(file=str(video))
        waited = 0.0
        while getattr(uploaded.state, "name", str(uploaded.state)) == "PROCESSING":
            if waited > _MAX_WAIT_S:
                raise RuntimeError(f"Gemini is still processing {video.name} after {_MAX_WAIT_S}s")
            time.sleep(_POLL_S)
            waited += _POLL_S
            uploaded = self.client.files.get(name=str(uploaded.name))
        if getattr(uploaded.state, "name", str(uploaded.state)) != "ACTIVE":
            raise RuntimeError(f"Gemini could not process {video.name}: {uploaded.state}")
        return uploaded

    def _record(self, usage: Any) -> None:
        with self._lock:
            self.usage.calls += 1
            if usage is None:
                return
            self.usage.input_tokens += usage.prompt_token_count or 0
            self.usage.output_tokens += usage.candidates_token_count or 0
            self.usage.thinking_tokens += getattr(usage, "thoughts_token_count", 0) or 0

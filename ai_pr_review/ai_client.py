"""AI provider client with retry support (OpenAI-compatible API)."""

from __future__ import annotations

import json
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen as default_urlopen

from .errors import AIProviderError, NetworkError
from .models import AIConfig

MAX_RETRIES = 2
RETRY_BACKOFF = 2.0


def _read_error_body(error: HTTPError) -> str:
    try:
        return error.read().decode("utf-8", errors="replace")
    except Exception:
        return ""


class AIClient:
    """OpenAI-compatible chat completions client with retry."""

    def __init__(
        self,
        config: AIConfig,
        *,
        urlopen: Callable[..., Any] = default_urlopen,
        timeout: int = 120,
    ) -> None:
        self.config = config
        self._urlopen = urlopen
        self._timeout = timeout

    def _make_request(self, payload: dict[str, Any], *, attempt: int = 1) -> Any:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.api_key}",
            "User-Agent": "ai-pr-review-cli/2.0",
        }
        req = Request(self.config.chat_url, data=body, headers=headers, method="POST")
        last_error: Exception | None = None

        for trial in range(1, MAX_RETRIES + 1):
            try:
                with self._urlopen(req, timeout=self._timeout) as response:
                    return json.loads(response.read().decode("utf-8"))
            except HTTPError as exc:
                body_text = _read_error_body(exc)
                if exc.code in (429, 503, 502) and trial < MAX_RETRIES:
                    wait = RETRY_BACKOFF ** trial
                    time.sleep(wait)
                    last_error = exc
                    continue
                raise AIProviderError(
                    f"AI API failed with HTTP {exc.code}: {body_text or exc.reason}"
                ) from exc
            except URLError as exc:
                if trial < MAX_RETRIES:
                    wait = RETRY_BACKOFF ** trial
                    time.sleep(wait)
                    last_error = exc
                    continue
                raise NetworkError(f"Could not reach AI API: {exc.reason}") from exc
            except json.JSONDecodeError as exc:
                raise AIProviderError("AI API returned invalid JSON.") from exc
        raise NetworkError("AI API request failed after retries.") from last_error

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        max_tokens: int = 4096,
    ) -> str:
        """Send a chat completion request and return the message content."""
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        data = self._make_request(payload)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AIProviderError("AI API returned an unexpected response shape.") from exc
        if not isinstance(content, str) or not content.strip():
            raise AIProviderError("AI API returned an empty response.")
        return content.strip()

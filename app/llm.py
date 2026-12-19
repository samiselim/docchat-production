"""Provider-agnostic LLM layer over plain HTTPS (httpx).

Providers: gemini (default, free tier), anthropic, openai, mock.
If the selected provider has no API key configured, we fall back to `mock` so the app always runs.
Transient failures (429 / 5xx / network) are retried with exponential backoff + jitter, honouring
Retry-After. A 429 that survives all retries becomes LLMRateLimitError with a user-facing message.
"""

import contextlib
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

import httpx

from app.config import Settings, get_settings

log = logging.getLogger(__name__)

DEFAULT_MODELS = {
    "gemini": "gemini-2.5-flash",
    "anthropic": "claude-haiku-5-5",
    "openai": "gpt-5-mini",
    "mock": "mock-1",
}
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class LLMError(Exception):
    """Generic provider failure. `user_message` is safe to show to end users."""

    user_message = "The AI provider failed to answer. Please try again shortly."


class LLMRateLimitError(LLMError):
    user_message = (
        "The AI provider is rate-limiting us (free-tier quota reached). "
        "Please wait about a minute and try again."
    )


@dataclass(frozen=True)
class LLMResponse:
    text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_s: float


class LLMClient:
    provider = "base"

    def __init__(
        self,
        model: str,
        api_key: str = "",
        timeout_s: float = 60.0,
        max_retries: int = 3,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.max_retries = max_retries
        self._sleep = sleep
        self._http = httpx.Client(timeout=timeout_s, transport=transport)

    # -- provider-specific ------------------------------------------------------------------
    def _request(self, system: str, prompt: str, max_tokens: int) -> tuple[str, dict, dict]:
        """Return (url, headers, json_body)."""
        raise NotImplementedError

    def _parse(self, data: dict) -> tuple[str, int, int]:
        """Return (text, input_tokens, output_tokens)."""
        raise NotImplementedError

    # -- shared -------------------------------------------------------------------------------
    def generate(self, system: str, prompt: str, max_tokens: int = 1024) -> LLMResponse:
        url, headers, body = self._request(system, prompt, max_tokens)
        start = time.perf_counter()
        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            try:
                resp = self._http.post(url, headers=headers, json=body)
            except httpx.TransportError as exc:
                if last:
                    raise LLMError(f"{self.provider} network error: {exc}") from exc
                self._backoff(attempt, None)
                continue
            if resp.status_code in RETRYABLE_STATUS and not last:
                log.warning(
                    "llm retryable error",
                    extra={"provider": self.provider, "status": resp.status_code, "try": attempt},
                )
                self._backoff(attempt, resp.headers.get("retry-after"))
                continue
            if resp.status_code == 429:
                raise LLMRateLimitError(f"{self.provider} rate limited after retries")
            if resp.status_code >= 400:
                raise LLMError(f"{self.provider} HTTP {resp.status_code}: {resp.text[:300]}")
            try:
                text, tin, tout = self._parse(resp.json())
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise LLMError(f"{self.provider} returned an unexpected payload") from exc
            return LLMResponse(
                text=text,
                provider=self.provider,
                model=self.model,
                input_tokens=tin,
                output_tokens=tout,
                latency_s=time.perf_counter() - start,
            )
        raise LLMError("unreachable")  # pragma: no cover

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        delay = min(2**attempt, 16) + random.uniform(0, 0.5)  # noqa: S311 - jitter, not crypto
        if retry_after:
            with contextlib.suppress(ValueError):
                delay = max(delay, min(float(retry_after), 30.0))
        self._sleep(delay)


class GeminiClient(LLMClient):
    provider = "gemini"

    def _request(self, system, prompt, max_tokens):
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        )
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens},
        }
        return url, {"x-goog-api-key": self.api_key}, body

    def _parse(self, data):
        parts = data["candidates"][0]["content"]["parts"]
        usage = data.get("usageMetadata", {})
        text = "".join(p.get("text", "") for p in parts)
        return text, usage.get("promptTokenCount", 0), usage.get("candidatesTokenCount", 0)


class AnthropicClient(LLMClient):
    provider = "anthropic"

    def _request(self, system, prompt, max_tokens):
        headers = {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}
        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        }
        return "https://api.anthropic.com/v1/messages", headers, body

    def _parse(self, data):
        text = "".join(b["text"] for b in data["content"] if b.get("type") == "text")
        usage = data.get("usage", {})
        return text, usage.get("input_tokens", 0), usage.get("output_tokens", 0)


class OpenAIClient(LLMClient):
    provider = "openai"

    def _request(self, system, prompt, max_tokens):
        body = {
            "model": self.model,
            "max_completion_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        }
        headers = {"authorization": f"Bearer {self.api_key}"}
        return "https://api.openai.com/v1/chat/completions", headers, body

    def _parse(self, data):
        usage = data.get("usage", {})
        text = data["choices"][0]["message"]["content"] or ""
        return text, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)


class MockClient(LLMClient):
    """Deterministic offline provider: echoes the best-matching context with citations."""

    provider = "mock"

    def generate(self, system: str, prompt: str, max_tokens: int = 1024) -> LLMResponse:
        start = time.perf_counter()
        sources = [line for line in prompt.splitlines() if line.startswith("[S")]
        if sources:
            first = sources[0]
            tag = first.split("]")[0] + "]"
            snippet = first[len(tag) :].strip()
            if snippet.startswith("(") and ")" in snippet:  # drop "(file.pdf, page N)" prefix
                snippet = snippet.split(")", 1)[1].strip()
            snippet = snippet[:300]
            text = (
                f"(mock answer — set LLM_PROVIDER and an API key for real answers) "
                f"Based on the documents: {snippet} {tag}"
            )
        else:
            text = "(mock answer) I couldn't find anything relevant in the uploaded documents."
        return LLMResponse(
            text=text,
            provider=self.provider,
            model=self.model,
            input_tokens=len(prompt.split()),
            output_tokens=len(text.split()),
            latency_s=time.perf_counter() - start,
        )


_CLIENTS: dict[str, type[LLMClient]] = {
    "gemini": GeminiClient,
    "anthropic": AnthropicClient,
    "openai": OpenAIClient,
    "mock": MockClient,
}


def _api_key(settings: Settings, provider: str) -> str:
    secret = {
        "gemini": settings.gemini_api_key,
        "anthropic": settings.anthropic_api_key,
        "openai": settings.openai_api_key,
    }.get(provider)
    return secret.get_secret_value() if secret else ""


def build_client(settings: Settings) -> LLMClient:
    provider = settings.llm_provider.lower()
    if provider not in _CLIENTS:
        raise ValueError(f"Unknown LLM_PROVIDER '{provider}'. Choose one of {sorted(_CLIENTS)}.")
    key = _api_key(settings, provider)
    if provider != "mock" and not key:
        log.warning("no API key for provider; using mock LLM", extra={"provider": provider})
        provider, key = "mock", ""
    model = settings.llm_model or DEFAULT_MODELS[provider]
    return _CLIENTS[provider](
        model=model,
        api_key=key,
        timeout_s=settings.llm_timeout_s,
        max_retries=settings.llm_max_retries,
    )


@lru_cache
def get_llm() -> LLMClient:
    return build_client(get_settings())

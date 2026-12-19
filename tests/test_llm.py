import json

import httpx
import pytest

from app.config import Settings
from app.llm import (
    AnthropicClient,
    GeminiClient,
    LLMError,
    LLMRateLimitError,
    MockClient,
    OpenAIClient,
    build_client,
)

GEMINI_OK = {
    "candidates": [{"content": {"parts": [{"text": "Hello "}, {"text": "world"}]}}],
    "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 3},
}
ANTHROPIC_OK = {
    "content": [{"type": "text", "text": "Hi from Claude"}],
    "usage": {"input_tokens": 10, "output_tokens": 4},
}
OPENAI_OK = {
    "choices": [{"message": {"content": "Hi from GPT"}}],
    "usage": {"prompt_tokens": 9, "completion_tokens": 5},
}


def scripted(responses):
    """MockTransport returning the given (status, json, headers) tuples in order; records calls."""
    calls = []

    def handler(request: httpx.Request):
        calls.append(request)
        status, body, headers = responses[min(len(calls) - 1, len(responses) - 1)]
        return httpx.Response(status, json=body, headers=headers or {})

    return httpx.MockTransport(handler), calls


def make(cls, responses, **kw):
    transport, calls = scripted(responses)
    sleeps = []
    client = cls(model="m", api_key="k", transport=transport, sleep=sleeps.append, **kw)
    return client, calls, sleeps


@pytest.mark.parametrize(
    ("cls", "payload", "text", "tin", "tout", "host"),
    [
        (GeminiClient, GEMINI_OK, "Hello world", 12, 3, "generativelanguage.googleapis.com"),
        (AnthropicClient, ANTHROPIC_OK, "Hi from Claude", 10, 4, "api.anthropic.com"),
        (OpenAIClient, OPENAI_OK, "Hi from GPT", 9, 5, "api.openai.com"),
    ],
)
def test_providers_parse_response(cls, payload, text, tin, tout, host):
    client, calls, _ = make(cls, [(200, payload, None)])
    r = client.generate("sys", "question")
    assert (r.text, r.input_tokens, r.output_tokens) == (text, tin, tout)
    assert r.provider == cls.provider
    assert calls[0].url.host == host
    body = json.loads(calls[0].content)
    assert "question" in json.dumps(body) and "sys" in json.dumps(body)


def test_auth_headers():
    for cls, header, value in [
        (GeminiClient, "x-goog-api-key", "k"),
        (AnthropicClient, "x-api-key", "k"),
        (OpenAIClient, "authorization", "Bearer k"),
    ]:
        client, calls, _ = make(
            cls,
            [
                (
                    200,
                    {
                        GeminiClient: GEMINI_OK,
                        AnthropicClient: ANTHROPIC_OK,
                        OpenAIClient: OPENAI_OK,
                    }[cls],
                    None,
                )
            ],
        )
        client.generate("s", "p")
        assert calls[0].headers[header] == value


def test_retries_429_then_succeeds_honouring_retry_after():
    client, calls, sleeps = make(
        GeminiClient, [(429, {}, {"retry-after": "7"}), (503, {}, None), (200, GEMINI_OK, None)]
    )
    r = client.generate("s", "p")
    assert r.text == "Hello world"
    assert len(calls) == 3
    assert sleeps[0] >= 7  # honoured Retry-After
    assert len(sleeps) == 2


def test_persistent_429_raises_user_friendly_error():
    client, calls, sleeps = make(GeminiClient, [(429, {}, None)], max_retries=2)
    with pytest.raises(LLMRateLimitError) as exc:
        client.generate("s", "p")
    assert len(calls) == 3 and len(sleeps) == 2
    assert "rate-limiting" in exc.value.user_message


def test_client_error_is_not_retried():
    client, calls, _ = make(OpenAIClient, [(400, {"error": "bad"}, None)])
    with pytest.raises(LLMError) as exc:
        client.generate("s", "p")
    assert len(calls) == 1
    assert not isinstance(exc.value, LLMRateLimitError)


def test_malformed_payload_raises_llm_error():
    client, _, _ = make(AnthropicClient, [(200, {"unexpected": True}, None)])
    with pytest.raises(LLMError):
        client.generate("s", "p")


def test_network_errors_are_retried_then_raised():
    def boom(request):
        raise httpx.ConnectError("down")

    sleeps = []
    client = GeminiClient(
        model="m",
        api_key="k",
        transport=httpx.MockTransport(boom),
        sleep=sleeps.append,
        max_retries=1,
    )
    with pytest.raises(LLMError):
        client.generate("s", "p")
    assert len(sleeps) == 1


def test_build_client_falls_back_to_mock_without_key():
    c = build_client(Settings(llm_provider="gemini", gemini_api_key=""))
    assert isinstance(c, MockClient)


def test_build_client_selects_provider_and_default_model():
    c = build_client(Settings(llm_provider="anthropic", anthropic_api_key="x"))
    assert isinstance(c, AnthropicClient) and c.model == "claude-haiku-5-5"
    c = build_client(Settings(llm_provider="openai", openai_api_key="x", llm_model="custom"))
    assert isinstance(c, OpenAIClient) and c.model == "custom"


def test_build_client_rejects_unknown_provider():
    with pytest.raises(ValueError):
        build_client(Settings(llm_provider="nope"))


def test_mock_client_cites_first_source():
    r = MockClient(model="mock-1").generate(
        "s", "Context:\n[S1] (a.pdf p.1) pgvector stores vectors"
    )
    assert "[S1]" in r.text and "pgvector" in r.text

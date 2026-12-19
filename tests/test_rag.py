import pytest

from app import llm as llm_mod
from app.access import ADMIN
from app.llm import LLMRateLimitError, LLMResponse
from app.rag import NO_CONTEXT_ANSWER, SYSTEM_PROMPT, answer_question, build_prompt
from app.retrieval import RetrievedChunk


class FakeLLM:
    provider, model = "fake", "fake-1"

    def __init__(self, text="Terraform keeps state remotely [S1].", exc=None):
        self.text, self.exc, self.calls = text, exc, []

    def generate(self, system, prompt, max_tokens=1024):
        self.calls.append((system, prompt))
        if self.exc:
            raise self.exc
        return LLMResponse(self.text, self.provider, self.model, 100, 10, 0.01)


@pytest.fixture
def fake_llm(monkeypatch):
    def install(**kw):
        fake = FakeLLM(**kw)
        monkeypatch.setattr("app.rag.get_llm", lambda: fake)
        return fake

    return install


def _upload(client, pdf: bytes, name="d.pdf"):
    r = client.post("/api/documents", files={"file": (name, pdf, "application/pdf")})
    assert r.status_code == 201


def test_build_prompt_numbers_sources():
    hits = [RetrievedChunk(1, 1, "a.pdf", 3, "line one\nline two", 0.9)]
    p = build_prompt("why?", hits)
    assert "[S1] (a.pdf, page 3) line one line two" in p
    assert p.rstrip().endswith("Answer:")


def test_answer_marks_cited_sources(client, db_session, pdf_factory, fake_llm):
    fake = fake_llm()
    _upload(client, pdf_factory(["Terraform stores state remotely.", "Grafana draws dashboards."]))
    result = answer_question(db_session, "Where does terraform store state?", principal=ADMIN)
    assert result.answer.endswith("[S1].")
    assert result.citations[0].cited and result.citations[0].page == 1
    assert all(not c.cited for c in result.citations[1:])
    assert "Terraform stores state" in fake.calls[0][1]
    assert result.input_tokens == 100


def test_no_relevant_context_skips_llm(client, db_session, pdf_factory, fake_llm):
    fake = fake_llm()
    assert answer_question(db_session, "anything", principal=ADMIN).answer == NO_CONTEXT_ANSWER
    assert fake.calls == []


def test_chat_api(client, pdf_factory, fake_llm):
    fake_llm()
    _upload(client, pdf_factory(["Terraform stores state remotely."]))
    r = client.post("/api/chat", json={"question": "terraform state?"})
    assert r.status_code == 200
    body = r.json()
    assert body["citations"][0]["filename"] == "d.pdf"
    assert body["provider"] == "fake"


def test_chat_api_rate_limited_returns_429_with_message(client, pdf_factory, fake_llm):
    fake_llm(exc=LLMRateLimitError())
    _upload(client, pdf_factory(["Terraform stores state remotely."]))
    r = client.post("/api/chat", json={"question": "terraform state?"})
    assert r.status_code == 429
    assert "rate-limiting" in r.json()["detail"]
    assert r.headers["retry-after"] == "60"


def test_mock_provider_end_to_end(client, pdf_factory, monkeypatch):
    llm_mod.get_llm.cache_clear()
    _upload(client, pdf_factory(["pgvector stores embeddings in postgres."]))
    body = client.post("/api/chat", json={"question": "what stores embeddings?"}).json()
    assert body["provider"] == "mock"
    assert "[S1]" in body["answer"]


def test_language_rule_names_no_specific_language():
    # Naming an example language ("for example Arabic") made gemini-3.5-flash-lite answer
    # English questions in Arabic in production. Keep the rule language-neutral.
    rule = next(line for line in SYSTEM_PROMPT.splitlines() if "language" in line)
    assert "same language as the question" in rule
    assert not any(lang in SYSTEM_PROMPT for lang in ("Arabic", "English", "French", "Spanish"))

import json

import httpx
import pytest

from app.services import cloudflare_client
from app.services import file_analysis_service as analysis
from app.services import llm_service as module
from app.services.llm_service import CloudflareLLMService, DailyLimitReached, LLMNotConfiguredError

TOKEN = "secret-token-123"


# Fake credentials, and waits that are only written down, not slept.
@pytest.fixture(autouse=True)
def waits(monkeypatch):
    recorded = []
    monkeypatch.setattr(module, "CLOUDFLARE_ACCOUNT_ID", "account-1")
    monkeypatch.setattr(module, "CLOUDFLARE_API_TOKEN", TOKEN)
    monkeypatch.setattr(cloudflare_client.time, "sleep", recorded.append)
    return recorded


# A fake Cloudflare that remembers each request. Without `reply` it answers
# "answer 1", "answer 2", ...
class FakeCloudflare:
    def __init__(self, reply=None):
        self.reply = reply or (lambda request: answer(f"answer {len(self.requests)}"))
        self.requests = []
        self.llm = CloudflareLLMService(transport=httpx.MockTransport(self._handle))

    def _handle(self, request):
        self.requests.append(request)
        return self.reply(request)

    @property
    def prompts(self):
        return [json.loads(request.content)["messages"][0]["content"] for request in self.requests]


def answer(content):
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}]})


def error(status, code=0, message="nope"):
    return httpx.Response(status, json={"errors": [{"code": code, "message": message}]})


# --------------------------------------------------------------- one call

def test_request_has_the_model_the_prompt_and_thinking_off():
    fake = FakeCloudflare()
    assert fake.llm.generate("Explain this") == "answer 1"

    request = fake.requests[0]
    assert str(request.url) == "https://api.cloudflare.com/client/v4/accounts/account-1/ai/v1/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(request.content) == {
        "model": module.SUMMARY_MODEL,
        "messages": [{"role": "user", "content": "Explain this"}],
        "max_tokens": 1000,
        "chat_template_kwargs": {"enable_thinking": False},
    }


def test_answer_is_stripped():
    assert FakeCloudflare(lambda request: answer("\n  A summary. \n")).llm.generate("x") == "A summary."


@pytest.mark.parametrize("content", [None, "", "  \n "])
def test_empty_answer_is_an_error(content):
    with pytest.raises(RuntimeError, match="empty answer"):
        FakeCloudflare(lambda request: answer(content)).llm.generate("x")


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="<html>"),
    httpx.Response(200, json={"choices": []}),
    httpx.Response(200, json={"result": "?"}),
    httpx.Response(200, json=["?"]),
])
def test_unreadable_answer_is_an_error(response):
    with pytest.raises(RuntimeError, match="unexpected format"):
        FakeCloudflare(lambda request: response).llm.generate("x")


@pytest.mark.parametrize("missing", ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"])
def test_missing_credentials_fail_on_first_use_not_on_creation(monkeypatch, missing):
    monkeypatch.setattr(module, missing, None)
    fake = FakeCloudflare()  # creating the service must work
    with pytest.raises(LLMNotConfiguredError):
        fake.llm.generate("x")
    assert fake.requests == []


@pytest.mark.parametrize("response, error_type, message", [
    (error(429, 3036), DailyLimitReached, "Daily summary quota reached"),
    (error(429, 4006), DailyLimitReached, "Daily summary quota reached"),
    (error(401, 10000), LLMNotConfiguredError, "rejected the credentials"),
    (error(403, 10000), LLMNotConfiguredError, "rejected the credentials"),
    (error(410, 5028), LLMNotConfiguredError, "Set SUMMARY_MODEL"),
    (error(403, 5035), LLMNotConfiguredError, "Set SUMMARY_MODEL"),
    (error(400, 5007), LLMNotConfiguredError, "Set SUMMARY_MODEL"),
    (error(400, 5004), RuntimeError, "Summary request failed: HTTP 400"),
])
def test_permanent_errors_are_not_retried(response, error_type, message):
    fake = FakeCloudflare(lambda request: response)
    with pytest.raises(error_type, match=message) as caught:
        fake.llm.generate("x")
    assert len(fake.requests) == 1
    assert TOKEN not in str(caught.value)


def test_temporary_errors_are_retried(waits):
    fake = FakeCloudflare(lambda request: error(429, 3040))
    with pytest.raises(RuntimeError, match="Summary request failed after 4 attempts"):
        fake.llm.generate("x")
    assert len(fake.requests) == 4
    assert waits == [1, 2, 4]


# ------------------------------------------------- summarizing with it

# Puts a fake Cloudflare behind the analysis, and makes any use of Groq fail.
@pytest.fixture
def cloudflare(monkeypatch):
    def no_groq(*args, **kwargs):
        raise AssertionError("Summaries must not use Groq")

    fake = FakeCloudflare()
    monkeypatch.setattr(module.LLMService, "generate", no_groq)
    monkeypatch.setattr(module.LLMService, "_get_client", no_groq)
    monkeypatch.setattr(analysis, "summary_llm", fake.llm)
    return fake


def test_the_shared_object_is_the_cloudflare_one():
    assert analysis.summary_llm is module.summary_llm
    assert isinstance(module.summary_llm, CloudflareLLMService)


def test_small_file_is_one_call_with_the_same_prompt_as_before(cloudflare):
    assert analysis._summarize_file("a.py", b"x = 1") == "answer 1"
    assert cloudflare.prompts == [
        "Explain in plain English what this file does, in 2-3 sentences. File: a.py\n\nx = 1",
    ]


def test_large_file_is_summarized_in_parts_without_waiting(cloudflare, waits):
    source = "a" * 8000 + "b" * 8000 + "c"

    assert analysis._summarize_file("big.py", source.encode()) == "answer 4"

    assert waits == []
    assert cloudflare.prompts[1] == (
        "This is part 2 of 3 of a larger file (it continues beyond what's shown here). Briefly describe "
        "what this part does, in 1-2 sentences.\n\nFile: big.py\n\n" + "b" * 8000
    )
    assert cloudflare.prompts[3] == (
        "Here are summaries of different parts of the same file. Combine them into one coherent summary "
        "(2-3 sentences) of what this file does as a whole.\n\nFile: big.py\n\n"
        "- answer 1\n\n- answer 2\n\n- answer 3"
    )


def test_repo_summary_uses_cloudflare_too(cloudflare, monkeypatch):
    class Row:
        summary = "Handles login."

    monkeypatch.setattr(analysis, "get_knowledge_by_repository", lambda db, repo_id: [Row()])
    monkeypatch.setattr(analysis, "update_repository_summary", lambda db, repo, text: text)

    class Repo:
        id = 1

    assert analysis.generate_repository_summary(None, Repo()) == "answer 1"
    assert "- Handles login." in cloudflare.prompts[0]

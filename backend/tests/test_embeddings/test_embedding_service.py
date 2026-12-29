import json

import httpx
import pytest

from app.services import cloudflare_client
from app.services.embeddings import embedding_service as module
from app.services.embeddings.embedding_service import (
    EmbeddingDailyLimitReached,
    EmbeddingNotConfiguredError,
    EmbeddingService,
)

TOKEN = "secret-token-123"
SIZE = 4


# Every test gets fake credentials, tiny vectors, and waits that are only
# written down (returned here) instead of really slept.
@pytest.fixture(autouse=True)
def waits(monkeypatch):
    recorded = []
    monkeypatch.setattr(module, "CLOUDFLARE_ACCOUNT_ID", "account-1")
    monkeypatch.setattr(module, "CLOUDFLARE_API_TOKEN", TOKEN)
    monkeypatch.setattr(module, "EMBEDDING_DIMENSIONS", SIZE)
    monkeypatch.setattr(cloudflare_client.time, "sleep", recorded.append)
    return recorded


# A fake Cloudflare: remembers each request and answers with `reply(request)`.
class FakeCloudflare:
    def __init__(self, reply):
        self.reply = reply
        self.requests = []
        self.service = EmbeddingService(transport=httpx.MockTransport(self._handle))

    def _handle(self, request):
        self.requests.append(request)
        return self.reply(request)

    @property
    def inputs(self):
        return [json.loads(request.content)["input"] for request in self.requests]


# A correct answer. Text "7" gets the vector [7, 0, 0, 0], so order is
# checkable. Items are sent back in reverse to prove `index` is used.
def good_reply(request):
    texts = json.loads(request.content)["input"]
    data = [
        {"index": i, "embedding": [float(text) if text.isdigit() else 1.0, 0.0, 0.0, 0.0]}
        for i, text in enumerate(texts)
    ]
    return httpx.Response(200, json={"data": data[::-1]})


def error_reply(status, code=0, message="nope"):
    return lambda request: httpx.Response(status, json={"success": False, "errors": [{"code": code, "message": message}]})


# --------------------------------------------------------------- requests

def test_documents_are_sent_in_batches_and_keep_their_order():
    fake = FakeCloudflare(good_reply)
    texts = [str(i) for i in range(70)]

    vectors = fake.service.embed_documents(texts)

    assert [len(batch) for batch in fake.inputs] == [32, 32, 6]
    assert [vector[0] for vector in vectors] == list(range(70))


def test_request_has_the_right_url_model_and_token():
    fake = FakeCloudflare(good_reply)
    fake.service.embed_documents(["1"])

    request = fake.requests[0]
    assert str(request.url) == "https://api.cloudflare.com/client/v4/accounts/account-1/ai/v1/embeddings"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(request.content) == {"model": module.EMBEDDING_MODEL, "input": ["1"]}


def test_only_queries_get_the_instruction():
    fake = FakeCloudflare(good_reply)
    fake.service.embed_documents(["def login(): ..."])
    vector = fake.service.embed_query("How does login work?")

    assert vector == [1.0, 0.0, 0.0, 0.0]
    assert fake.inputs == [
        ["def login(): ..."],
        ["Instruct: Given a question about a codebase, retrieve the code that answers it\nQuery:How does login work?"],
    ]


def test_no_texts_means_no_request():
    fake = FakeCloudflare(good_reply)
    assert fake.service.embed_documents([]) == []
    assert fake.requests == []


# ----------------------------------------------------------------- errors

@pytest.mark.parametrize("missing", ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"])
def test_missing_credentials_fail_on_first_use_not_on_creation(monkeypatch, missing):
    monkeypatch.setattr(module, missing, None)
    fake = FakeCloudflare(good_reply)  # creating the service must work

    with pytest.raises(EmbeddingNotConfiguredError):
        fake.service.embed_documents(["1"])
    assert fake.requests == []


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_credentials_are_a_setup_error(status):
    fake = FakeCloudflare(error_reply(status, 10000, "Authentication error"))
    with pytest.raises(EmbeddingNotConfiguredError) as caught:
        fake.service.embed_documents(["1"])
    assert len(fake.requests) == 1
    assert TOKEN not in str(caught.value)


@pytest.mark.parametrize("reply", [
    error_reply(429, 4006, "limit"),
    error_reply(429, 3036, "limit"),
    error_reply(429, "3036", "limit"),
    error_reply(429, 0, "You have used up your Daily Free Allocation of 10,000 neurons."),
    error_reply(403, 4006, "limit"),
    lambda request: httpx.Response(429, json={"error": {"code": 3036, "message": "limit"}}),
    lambda request: httpx.Response(429, text="you have used up your daily free allocation"),
])
def test_daily_quota_is_not_retried(reply):
    fake = FakeCloudflare(reply)
    with pytest.raises(EmbeddingDailyLimitReached):
        fake.service.embed_documents(["1"])
    assert len(fake.requests) == 1


def timeout_reply(request):
    raise httpx.ReadTimeout("too slow", request=request)


def dropped_connection_reply(request):
    raise httpx.ConnectError("no connection", request=request)


@pytest.mark.parametrize("reply", [
    error_reply(429, 3040, "Capacity temporarily exceeded"),
    error_reply(408, 3007, "Request timeout"),
    error_reply(500),
    lambda request: httpx.Response(502, text="<html>Bad gateway</html>"),
    timeout_reply,
    dropped_connection_reply,
])
def test_temporary_errors_are_retried_three_times_then_fail(reply, waits):
    fake = FakeCloudflare(reply)
    with pytest.raises(RuntimeError, match="after 4 attempts") as caught:
        fake.service.embed_documents(["1"])
    assert len(fake.requests) == 4
    assert waits == [1, 2, 4]
    assert TOKEN not in str(caught.value)


def test_success_after_a_retry():
    replies = iter([error_reply(500), timeout_reply, good_reply])
    fake = FakeCloudflare(lambda request: next(replies)(request))
    assert fake.service.embed_documents(["5"]) == [[5.0, 0.0, 0.0, 0.0]]
    assert len(fake.requests) == 3


@pytest.mark.parametrize("status", [400, 404, 413])
def test_other_errors_fail_at_once_with_cloudflares_message(status):
    fake = FakeCloudflare(error_reply(status, 5004, "Invalid data"))
    with pytest.raises(RuntimeError, match="5004 Invalid data"):
        fake.service.embed_documents(["1"])
    assert len(fake.requests) == 1


# -------------------------------------------------------- checking answers

@pytest.mark.parametrize("body, message", [
    ({"data": [{"index": 0, "embedding": [1.0] * SIZE}]}, "Expected 2 vectors, got 1"),
    ({"data": [{"index": i, "embedding": [1.0] * (SIZE + 1)} for i in range(2)]}, "Expected vectors with 4"),
    ({"data": [{"index": i, "embedding": "AAAA"} for i in range(2)]}, "list of numbers"),
    ({"data": [{"index": i, "embedding": [1.0, None, 1.0, 1.0]} for i in range(2)]}, "list of numbers"),
    ({"result": []}, "unexpected format"),
    (["surprise"], "unexpected format"),
])
def test_wrong_answers_are_rejected(body, message):
    fake = FakeCloudflare(lambda request: httpx.Response(200, json=body))
    with pytest.raises(RuntimeError, match=message):
        fake.service.embed_documents(["1", "2"])


def test_answer_that_is_not_json_is_rejected():
    fake = FakeCloudflare(lambda request: httpx.Response(200, text="<html>"))
    with pytest.raises(RuntimeError, match="unexpected format"):
        fake.service.embed_documents(["1"])

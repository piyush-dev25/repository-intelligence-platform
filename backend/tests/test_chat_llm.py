import json

import httpx
import pytest

from app.services import cloudflare_client
from app.services import llm_service as module
from app.services.llm_service import ChatLLM, DailyLimitReached, LLMNotConfiguredError

GROQ_KEY = "groq-secret-key"
TOKEN = "cloudflare-secret-token"
PRIVATE = "my private question"
MESSAGES = [{"role": "system", "content": "Classify."}, {"role": "user", "content": PRIVATE}]
SCHEMA = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"], "additionalProperties": False}


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    def no_waiting(seconds):
        raise AssertionError("The chat must not wait and retry")

    monkeypatch.setattr(module, "GROQ_API_KEY", GROQ_KEY)
    monkeypatch.setattr(module, "CLOUDFLARE_ACCOUNT_ID", "account-1")
    monkeypatch.setattr(module, "CLOUDFLARE_API_TOKEN", TOKEN)
    monkeypatch.setattr(cloudflare_client.time, "sleep", no_waiting)


# A ChatLLM with both networks replaced. Remembers the requests to each.
class Fakes:
    def __init__(self, groq, cloudflare=None):
        self.groq_requests, self.cloudflare_requests = [], []
        self.llm = ChatLLM(
            groq_transport=self._transport(groq, self.groq_requests),
            cloudflare_transport=self._transport(cloudflare or answer('{"a": 2}'), self.cloudflare_requests),
        )

    def _transport(self, reply, requests):
        def handle(request):
            requests.append(request)
            return reply(request)
        return httpx.MockTransport(handle)

    def ask(self):
        return self.llm.generate_json(MESSAGES, SCHEMA)


def answer(content):
    message = {"role": "assistant", "content": content}
    return lambda request: httpx.Response(200, json={
        "id": "1", "object": "chat.completion", "created": 1, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
    })


# An error whose text repeats the keys and the user's message.
def groq_error(status, message=""):
    text = f"{message} {GROQ_KEY} {PRIVATE}"
    return lambda request: httpx.Response(status, json={"error": {"message": text, "type": "x"}})


def cloudflare_error(status, code=0):
    text = f"{TOKEN} {PRIVATE}"
    return lambda request: httpx.Response(status, json={"errors": [{"code": code, "message": text}]})


def timeout(request):
    raise httpx.ReadTimeout(PRIVATE, request=request)


def no_connection(request):
    raise httpx.ConnectError(PRIVATE, request=request)


PER_DAY = groq_error(429, "Rate limit reached on tokens per day (TPD): Limit 200000")
PER_MINUTE = groq_error(429, "Rate limit reached on requests per minute (RPM): Limit 10")


# ------------------------------------------------------------- Groq works

def test_groq_is_asked_first_with_a_strict_schema():
    fakes = Fakes(answer('{"a": 1}'))

    assert fakes.ask() == {"a": 1}
    assert fakes.cloudflare_requests == []

    [request] = fakes.groq_requests
    assert request.headers["Authorization"] == f"Bearer {GROQ_KEY}"
    assert request.extensions["timeout"]["read"] == 15
    assert json.loads(request.content) == {
        "model": module.CHAT_CLASSIFIER_MODEL,
        "messages": MESSAGES,
        "response_format": {"type": "json_schema", "json_schema": {"name": "reply", "strict": True, "schema": SCHEMA}},
        "reasoning_effort": "medium",
        "temperature": 0,
        "max_completion_tokens": 1000,
    }


# -------------------------------------------------- switching to Cloudflare

@pytest.mark.parametrize("reply, reason", [
    (PER_MINUTE, "rate limit per minute"),
    (PER_DAY, "rate limit per day"),
    (timeout, "timeout"),
    (no_connection, "no connection"),
    (groq_error(500), "HTTP 500"),
    (groq_error(503), "HTTP 503"),
    (groq_error(401), "HTTP 401, check GROQ_API_KEY"),
    (groq_error(403), "HTTP 403, check GROQ_API_KEY"),
    (groq_error(404), "HTTP 404, check CHAT_CLASSIFIER_MODEL"),
    (groq_error(400), "HTTP 400"),
    (answer("no json here"), "unreadable reply"),
    (answer(None), "unreadable reply"),
])
def test_every_groq_failure_switches_to_cloudflare_without_a_retry(reply, reason, capsys):
    fakes = Fakes(reply)

    assert fakes.ask() == {"a": 2}
    assert len(fakes.groq_requests) == 1
    assert len(fakes.cloudflare_requests) == 1
    assert capsys.readouterr().out == f"Chat: Groq failed ({reason}), using Cloudflare instead\n"


def test_starts_without_a_groq_key_and_then_uses_cloudflare(monkeypatch, capsys):
    monkeypatch.setattr(module, "GROQ_API_KEY", None)
    fakes = Fakes(answer('{"a": 1}'))  # creating it must work

    assert fakes.ask() == {"a": 2}
    assert fakes.groq_requests == []
    assert "GROQ_API_KEY is missing" in capsys.readouterr().out


def test_cloudflare_request_has_the_schema_in_the_prompt():
    fakes = Fakes(timeout)
    fakes.ask()

    [request] = fakes.cloudflare_requests
    assert request.extensions["timeout"]["read"] == 15
    body = json.loads(request.content)
    assert body["model"] == module.CHAT_FALLBACK_MODEL
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["messages"][0] == MESSAGES[0]
    assert body["messages"][1]["content"].startswith(PRIVATE)
    assert body["messages"][1]["content"].endswith(json.dumps(SCHEMA))
    assert MESSAGES[1]["content"] == PRIVATE  # the caller's list isn't changed


@pytest.mark.parametrize("content", [
    '{"a": 3}',
    '```json\n{"a": 3}\n```',
    '```\n{"a": 3}```',
    'Here you go:\n```json\n{"a": 3}\n```\nAnything else?',
])
def test_fenced_json_is_understood(content):
    assert Fakes(timeout, answer(content)).ask() == {"a": 3}


@pytest.mark.parametrize("content", ["", None, "sorry", "[1, 2]", '{"a": ', "{not json}", "} {"])
def test_invalid_json_from_both_is_an_error(content):
    with pytest.raises(RuntimeError, match="Cloudflare: unreadable reply"):
        Fakes(answer("nothing"), answer(content)).ask()


# -------------------------------------------------------------- both fail

def no_groq_key(monkeypatch):
    monkeypatch.setattr(module, "GROQ_API_KEY", None)


@pytest.mark.parametrize("groq, cloudflare, error_type", [
    (PER_DAY, cloudflare_error(429, 3036), DailyLimitReached),
    (groq_error(401), cloudflare_error(401), LLMNotConfiguredError),
    (groq_error(401), cloudflare_error(410, 5028), LLMNotConfiguredError),
    (PER_DAY, cloudflare_error(500), RuntimeError),
    (PER_DAY, cloudflare_error(401), RuntimeError),
    (PER_MINUTE, cloudflare_error(429, 3036), RuntimeError),
    (timeout, timeout, RuntimeError),
    (groq_error(500), cloudflare_error(400, 5004), RuntimeError),
])
def test_error_when_both_fail(groq, cloudflare, error_type, capsys):
    fakes = Fakes(groq, cloudflare)
    with pytest.raises(error_type) as caught:
        fakes.ask()

    assert len(fakes.cloudflare_requests) == 1  # no retry here either
    message = str(caught.value)
    assert "Groq:" in message and "Cloudflare:" in message

    # The providers' texts repeat all of these; none may come through.
    everything = capsys.readouterr().out + message
    for secret in (GROQ_KEY, TOKEN, PRIVATE):
        assert secret not in everything


def test_neither_configured(monkeypatch):
    no_groq_key(monkeypatch)
    monkeypatch.setattr(module, "CLOUDFLARE_API_TOKEN", None)
    with pytest.raises(LLMNotConfiguredError, match="GROQ_API_KEY.*CLOUDFLARE_API_TOKEN"):
        Fakes(timeout).ask()

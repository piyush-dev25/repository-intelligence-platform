import httpx
import pytest

from app.services import cloudflare_client
from app.services.cloudflare_client import CloudflareClient

TOKEN = "secret-token-123"
SENT_TEXT = "the user's private source code"


class SetupError(Exception):
    pass


class QuotaError(Exception):
    pass


# Waits are only written down (returned here) instead of really slept.
@pytest.fixture(autouse=True)
def waits(monkeypatch):
    recorded = []
    monkeypatch.setattr(cloudflare_client.time, "sleep", recorded.append)
    return recorded


# A client whose network is replaced by `reply(request)`.
def make_client(reply, name="summary", model_setting="SUMMARY_MODEL", **options):
    return CloudflareClient(
        name=name, model="@cf/some/model", model_setting=model_setting,
        account_id="account-1", api_token=TOKEN,
        not_configured_error=SetupError, daily_limit_error=QuotaError,
        timeout_seconds=5, transport=httpx.MockTransport(reply), **options,
    )


def error_reply(status, code=0, message="nope"):
    return lambda request: httpx.Response(status, json={"errors": [{"code": code, "message": message}]})


@pytest.mark.parametrize("name, model_setting", [("summary", "SUMMARY_MODEL"), ("embedding", "EMBEDDING_MODEL")])
@pytest.mark.parametrize("status, code", [
    (410, 0),      # retired, code missing
    (410, 5028),   # retired
    (403, 5035),   # needs a paid plan
    (400, 5007),   # no such model
    (404, 3042),   # invalid model name
    (403, 5018),   # this account may not use it
    (403, 3041),
    (403, 5016),   # terms not accepted
])
def test_unavailable_model_names_the_model_and_setting_not_the_token(name, model_setting, status, code):
    client = make_client(error_reply(status, code, "Sorry."), name, model_setting)

    with pytest.raises(SetupError) as caught:
        client.post("x", {})

    message = str(caught.value)
    assert "can't run the model '@cf/some/model'" in message
    assert f"Set {model_setting} in backend/.env" in message
    assert "TOKEN" not in message and "credentials" not in message


def test_quota_wins_over_every_other_meaning():
    with pytest.raises(QuotaError, match="Daily summary quota reached"):
        make_client(error_reply(403, 3036)).post("x", {})


def test_other_403_still_points_at_the_credentials():
    with pytest.raises(SetupError, match="rejected the credentials.*CLOUDFLARE_API_TOKEN"):
        make_client(error_reply(403, 10000, "Authentication error")).post("x", {})


def test_every_retry_prints_one_line(waits, capsys):
    replies = iter([
        error_reply(429, 3040, "Capacity temporarily exceeded"),
        lambda request: httpx.Response(502, text="<html>"),
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=request)),
        lambda request: httpx.Response(200, json={"ok": True}),
    ])
    response = make_client(lambda request: next(replies)(request)).post("x", {})

    assert response.json() == {"ok": True}
    assert waits == [1, 2, 4]
    assert capsys.readouterr().out.splitlines() == [
        "Cloudflare summary: HTTP 429 (3040), attempt 1 of 4 failed, trying again in 1 s",
        "Cloudflare summary: HTTP 502, attempt 2 of 4 failed, trying again in 2 s",
        "Cloudflare summary: ReadTimeout, attempt 3 of 4 failed, trying again in 4 s",
    ]


def test_success_prints_nothing(capsys):
    make_client(lambda request: httpx.Response(200, json={})).post("x", {})
    assert capsys.readouterr().out == ""


def test_retried_errors_never_show_the_token_or_the_sent_text(capsys):
    client = make_client(error_reply(500, f"{TOKEN}", f"failed for {TOKEN}: {SENT_TEXT}"))
    with pytest.raises(RuntimeError) as caught:
        client.post("x", {"input": [SENT_TEXT]})

    everything = capsys.readouterr().out + str(caught.value)
    assert "HTTP 500" in everything
    assert TOKEN not in everything
    assert SENT_TEXT not in everything


@pytest.mark.parametrize("status, code", [(400, 5004), (401, 0), (403, 5035), (429, 3036)])
def test_an_echoed_token_is_blanked_out_of_errors(status, code):
    client = make_client(error_reply(status, code, f"bad header: Bearer {TOKEN}"))
    with pytest.raises(Exception) as caught:
        client.post("x", {})
    assert TOKEN not in str(caught.value)
    assert "[hidden]" in str(caught.value)


def test_retries_can_be_turned_off(waits, capsys):
    requests = []

    def reply(request):
        requests.append(request)
        return httpx.Response(503)

    with pytest.raises(RuntimeError, match="failed after 1 attempt: HTTP 503"):
        make_client(reply, max_retries=0).post("x", {})
    assert len(requests) == 1
    assert waits == []
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("status, code", [(400, 5004), (403, 10000), (410, 5028), (429, 3036)])
def test_cloudflares_message_can_be_hidden(status, code):
    client = make_client(error_reply(status, code, f"could not process: {SENT_TEXT}"), hide_details=True)
    with pytest.raises(Exception) as caught:
        client.post("x", {})
    assert f"HTTP {status} ({code})" in str(caught.value)
    assert SENT_TEXT not in str(caught.value)

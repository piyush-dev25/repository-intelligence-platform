"""Sends requests to Cloudflare Workers AI. Shared by embeddings, summaries
and the chat's fallback.

This file knows how Cloudflare reports problems, and which of them are worth
retrying. What is sent, and how an answer is read, is up to each service.
"""
import time

import httpx

API_ROOT = "https://api.cloudflare.com/client/v4/accounts"

# How often a temporary failure is tried again, after the first attempt.
MAX_RETRIES = 3

# Cloudflare's codes for "today's free quota is used up". They arrive with
# status 429, just like a short-lived rate limit, so the code tells them apart.
DAILY_LIMIT_CODES = {"4006", "3036"}
DAILY_LIMIT_TEXT = "daily free allocation"

# Codes for "this model can't be used". Some arrive with status 403, just like
# a rejected token, so they must be checked before that.
MODEL_UNAVAILABLE_CODES = {
    "5028",          # retired
    "5035",          # needs a paid plan
    "5007", "3042",  # no such model
    "3041", "5018",  # this account may not use it
    "5016",          # its terms were not accepted
}


class CloudflareClient:
    # `name` is used in messages ("embedding", "summary"). `model_setting` is
    # the .env setting that holds the model. The two error classes let each
    # service keep raising its own errors. `hide_details` keeps Cloudflare's
    # own message out of errors, for when it might repeat something private.
    # `transport` lets tests replace the network with a fake.
    def __init__(
        self,
        *,
        name: str,
        model: str,
        model_setting: str,
        account_id: str | None,
        api_token: str | None,
        not_configured_error: type[Exception],
        daily_limit_error: type[Exception],
        timeout_seconds: float,
        max_retries: int = MAX_RETRIES,
        hide_details: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not account_id or not api_token:
            raise not_configured_error(
                "CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN must both be set in backend/.env."
            )
        self.name = name
        self.model = model
        self.model_setting = model_setting
        self.not_configured_error = not_configured_error
        self.daily_limit_error = daily_limit_error
        self.max_retries = max_retries
        self.hide_details = hide_details
        self._api_token = api_token
        self._base_url = f"{API_ROOT}/{account_id}/ai/v1"
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {api_token}"},
            timeout=timeout_seconds,
            transport=transport,
        )

    # Sends one request and returns the successful response. Temporary
    # failures (rate limit, server error, timeout, dropped connection) are
    # retried with growing waits; all others are raised right away, because
    # trying again wouldn't help.
    def post(self, path: str, body: dict) -> httpx.Response:
        attempts = self.max_retries + 1
        for attempt in range(1, attempts + 1):
            try:
                response = self._http.post(f"{self._base_url}/{path}", json={"model": self.model, **body})
            except httpx.TransportError as exc:  # includes every kind of timeout
                problem = type(exc).__name__
            else:
                if response.status_code == 200:
                    return response
                self._raise_if_permanent(response)
                problem = _describe_briefly(response)

            if attempt < attempts:
                wait = 2 ** (attempt - 1)
                print(
                    f"Cloudflare {self.name}: {problem}, attempt {attempt} of {attempts} failed, "
                    f"trying again in {wait} s"
                )
                time.sleep(wait)

        raise RuntimeError(f"{self.name.capitalize()} request failed after {attempts} attempt{'s' if attempts > 1 else ''}: {problem}")

    # Raises the right error for a failed response, or returns if the failure
    # is temporary. The order matters: quota and model problems can share
    # their status with a rate limit or a rejected token.
    def _raise_if_permanent(self, response: httpx.Response) -> None:
        # Cloudflare shouldn't send the token back, but if it ever does, it
        # must not end up in a log or on the repo's page.
        describe = _describe_briefly if self.hide_details else _describe_error
        problem = describe(response).replace(self._api_token, "[hidden]")
        status = response.status_code

        if _is_daily_limit(response):
            raise self.daily_limit_error(f"Daily {self.name} quota reached ({problem})")
        if status == 410 or any(code in MODEL_UNAVAILABLE_CODES for code, _ in _read_errors(response)):
            raise self.not_configured_error(
                f"Cloudflare can't run the model '{self.model}' ({problem}). "
                f"Set {self.model_setting} in backend/.env to an available model."
            )
        if status in (401, 403):
            raise self.not_configured_error(
                f"Cloudflare rejected the credentials ({problem}). Check CLOUDFLARE_ACCOUNT_ID "
                f"and CLOUDFLARE_API_TOKEN in backend/.env."
            )
        # 408 is Cloudflare's own "request timeout".
        if status not in (408, 429) and status < 500:
            raise RuntimeError(f"{self.name.capitalize()} request failed: {problem}")


# Pulls (code, message) pairs out of an error response. Handles Cloudflare's
# own shape {"errors": [...]} and OpenAI's {"error": {...}}. Returns an empty
# list if the body is something else, e.g. an HTML error page.
def _read_errors(response: httpx.Response) -> list[tuple[str, str]]:
    try:
        body = response.json()
    except ValueError:
        return []
    if not isinstance(body, dict):
        return []
    errors = body.get("errors") or body.get("error") or []
    if not isinstance(errors, list):
        errors = [errors]
    return [
        (str(error.get("code", "")), str(error.get("message", "")))
        if isinstance(error, dict) else ("", str(error))
        for error in errors
    ]


# Tells "today's quota is used up" apart from every other error.
def _is_daily_limit(response: httpx.Response) -> bool:
    return any(
        code in DAILY_LIMIT_CODES or DAILY_LIMIT_TEXT in message.lower()
        for code, message in _read_errors(response)
    ) or DAILY_LIMIT_TEXT in response.text.lower()


# One readable line about a failed response, with Cloudflare's own message.
def _describe_error(response: httpx.Response) -> str:
    details = "; ".join(f"{code} {message}".strip() for code, message in _read_errors(response))
    return f"HTTP {response.status_code}: {details}" if details else f"HTTP {response.status_code}"


# Status and error codes only, for the retry log and for `hide_details`.
# Leaves out Cloudflare's message, which might repeat part of the request.
def _describe_briefly(response: httpx.Response) -> str:
    codes = ", ".join(code for code, _ in _read_errors(response) if code.isdigit())
    return f"HTTP {response.status_code} ({codes})" if codes else f"HTTP {response.status_code}"

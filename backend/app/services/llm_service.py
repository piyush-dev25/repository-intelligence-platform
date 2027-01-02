import json

import httpx
from groq import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    Groq,
    GroqError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
)

from app.core.config import (
    CHAT_CLASSIFIER_MODEL,
    CHAT_FALLBACK_MODEL,
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    GROQ_API_KEY,
    SUMMARY_MODEL,
)
from app.services.cloudflare_client import CloudflareClient

# Longest answer a summary may have, in tokens (roughly 3/4 of a word each).
SUMMARY_MAX_TOKENS = 1000

# Writing takes the model longer than embedding does.
SUMMARY_TIMEOUT_SECONDS = 120

# Someone is waiting for the chat, so each provider gets one short try.
CHAT_TIMEOUT_SECONDS = 15
CHAT_JSON_MAX_TOKENS = 1000

# How much the Groq model may "think" first. With "low" it sometimes left out
# files a question names: 17 of 21 in the question eval, 19 with "medium".
CHAT_JSON_REASONING_EFFORT = "medium"


class DailyLimitReached(Exception):
    """Raised when the LLM provider's daily quota is exhausted - distinct
    from a per-minute rate limit, which is worth retrying/waiting for."""
    pass


class LLMNotConfiguredError(Exception):
    """Raised when the LLM can't be used at all - missing or rejected API
    key. A setup problem, not a per-file one: callers should stop, not
    retry file by file."""
    pass


# The chat's LLM. Asks Groq first; if that fails for any reason, asks
# Cloudflare once. Its logs and errors only say what kind of failure it was,
# never what a provider replied, because that could repeat the user's messages.
class ChatLLM:
    # Doesn't touch the credentials yet - so the app and tests can start
    # without them. The transports let tests replace the network with fakes.
    def __init__(
        self,
        groq_transport: httpx.BaseTransport | None = None,
        cloudflare_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.groq: Groq | None = None
        self.cloudflare: CloudflareClient | None = None
        self.groq_transport = groq_transport
        self.cloudflare_transport = cloudflare_transport

    # Sends the messages and returns the reply as a dict that should match the
    # JSON schema. Only Groq guarantees the match, so callers must still check
    # the fields. Raises DailyLimitReached or LLMNotConfiguredError only if
    # that is the problem at BOTH providers, otherwise RuntimeError.
    def generate_json(self, messages: list[dict], schema: dict) -> dict:
        try:
            return self._ask_groq(messages, schema)
        except (DailyLimitReached, LLMNotConfiguredError, RuntimeError) as exc:
            groq_error = exc
        print(f"Chat: Groq failed ({groq_error}), using Cloudflare instead")

        try:
            return self._ask_cloudflare(messages, schema)
        except (DailyLimitReached, LLMNotConfiguredError, RuntimeError) as exc:
            cloudflare_error = exc

        message = f"Both chat providers failed. Groq: {groq_error}. Cloudflare: {cloudflare_error}"
        for error_type in (DailyLimitReached, LLMNotConfiguredError):
            if isinstance(groq_error, error_type) and isinstance(cloudflare_error, error_type):
                raise error_type(message)
        raise RuntimeError(message)

    # One try at Groq, which forces the reply to match the schema ("strict").
    # `from None` keeps Groq's own error text out of printed tracebacks.
    def _ask_groq(self, messages: list[dict], schema: dict) -> dict:
        if self.groq is None:
            if not GROQ_API_KEY:
                raise LLMNotConfiguredError("GROQ_API_KEY is missing")
            self.groq = Groq(
                api_key=GROQ_API_KEY,
                timeout=CHAT_TIMEOUT_SECONDS,
                max_retries=0,
                http_client=httpx.Client(transport=self.groq_transport) if self.groq_transport else None,
            )
        try:
            response = self.groq.chat.completions.create(
                model=CHAT_CLASSIFIER_MODEL,
                messages=messages,
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": "reply", "strict": True, "schema": schema},
                },
                reasoning_effort=CHAT_JSON_REASONING_EFFORT,
                temperature=0,
                max_completion_tokens=CHAT_JSON_MAX_TOKENS,
            )
        except GroqError as exc:
            raise _explain_groq_error(exc) from None
        try:
            return _read_json(response.choices[0].message.content)
        except (AttributeError, IndexError, TypeError):
            raise RuntimeError("unreadable reply") from None

    # One try at Cloudflare. The fallback model has no strict JSON mode, so the
    # schema is added to the last message as an instruction.
    def _ask_cloudflare(self, messages: list[dict], schema: dict) -> dict:
        if self.cloudflare is None:
            self.cloudflare = CloudflareClient(
                name="chat",
                model=CHAT_FALLBACK_MODEL,
                model_setting="CHAT_FALLBACK_MODEL",
                account_id=CLOUDFLARE_ACCOUNT_ID,
                api_token=CLOUDFLARE_API_TOKEN,
                not_configured_error=LLMNotConfiguredError,
                daily_limit_error=DailyLimitReached,
                timeout_seconds=CHAT_TIMEOUT_SECONDS,
                max_retries=0,
                hide_details=True,
                transport=self.cloudflare_transport,
            )
        instruction = (
            "Reply with only one JSON object that matches this JSON schema, and nothing else:\n"
            + json.dumps(schema)
        )
        last = messages[-1]
        response = self.cloudflare.post("chat/completions", {
            "messages": [*messages[:-1], {**last, "content": f"{last['content']}\n\n{instruction}"}],
            "temperature": 0,
            "max_tokens": CHAT_JSON_MAX_TOKENS,
            "chat_template_kwargs": {"enable_thinking": False},
        })
        try:
            return _read_json(response.json()["choices"][0]["message"]["content"])
        except (ValueError, KeyError, IndexError, TypeError):
            raise RuntimeError("unreadable reply") from None


# Turns a Groq error into one of our own, with a short reason that is safe to
# print. The order matters: the later classes are parents of the earlier ones.
def _explain_groq_error(exc: GroqError) -> Exception:
    if isinstance(exc, RateLimitError):
        text = str(exc).lower()
        if any(marker in text for marker in ("per day", "rpd", "tpd")):
            return DailyLimitReached("rate limit per day")
        return RuntimeError("rate limit per minute")
    if isinstance(exc, (AuthenticationError, PermissionDeniedError)):
        return LLMNotConfiguredError(f"HTTP {exc.status_code}, check GROQ_API_KEY")
    if isinstance(exc, NotFoundError):
        return RuntimeError("HTTP 404, check CHAT_CLASSIFIER_MODEL")
    if isinstance(exc, APIStatusError):
        return RuntimeError(f"HTTP {exc.status_code}")
    if isinstance(exc, APITimeoutError):
        return RuntimeError("timeout")
    if isinstance(exc, APIConnectionError):
        return RuntimeError("no connection")
    return RuntimeError(type(exc).__name__)


# Reads the JSON object in a reply. Takes everything from the first "{" to the
# last "}", because some models wrap it in ``` fences or add a sentence.
def _read_json(text: str | None) -> dict:
    text = text or ""
    try:
        return json.loads(text[text.index("{"):text.rindex("}") + 1])
    except ValueError:  # no braces, or not valid JSON
        raise RuntimeError("unreadable reply") from None


# Writes the summaries, using Cloudflare.
class CloudflareLLMService:
    # Doesn't touch the credentials yet - so the app and tests can start
    # without them. `transport` lets tests replace the network with a fake.
    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self.client: CloudflareClient | None = None
        self.transport = transport

    # Creates the Cloudflare client on first use and reuses it after that.
    # Raises a clear setup error if the credentials are missing.
    def _get_client(self) -> CloudflareClient:
        if self.client is None:
            self.client = CloudflareClient(
                name="summary",
                model=SUMMARY_MODEL,
                model_setting="SUMMARY_MODEL",
                account_id=CLOUDFLARE_ACCOUNT_ID,
                api_token=CLOUDFLARE_API_TOKEN,
                not_configured_error=LLMNotConfiguredError,
                daily_limit_error=DailyLimitReached,
                timeout_seconds=SUMMARY_TIMEOUT_SECONDS,
                transport=self.transport,
            )
        return self.client

    # Sends one prompt and returns the answer. "Thinking" is turned off: it
    # costs quota and isn't needed for a short summary. An empty answer is an
    # error, so it can never be saved as if it were a summary.
    def generate(self, prompt: str) -> str:
        response = self._get_client().post("chat/completions", {
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": SUMMARY_MAX_TOKENS,
            "chat_template_kwargs": {"enable_thinking": False},
        })
        try:
            answer = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("Summary response had an unexpected format.") from exc
        if not isinstance(answer, str) or not answer.strip():
            raise RuntimeError("The summary model returned an empty answer.")
        return answer.strip()


# Groq, with Cloudflare as the fallback: everything the chat asks.
chat_llm = ChatLLM()

# Cloudflare: writes every file and repo summary.
summary_llm = CloudflareLLMService()

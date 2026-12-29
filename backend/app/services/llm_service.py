import time

import httpx
from groq import Groq
from groq import RateLimitError, APIError, AuthenticationError

from app.core.config import (
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    GROQ_API_KEY,
    GROQ_MODEL,
    SUMMARY_MODEL,
)
from app.services.cloudflare_client import CloudflareClient

# Longest answer a summary may have, in tokens (roughly 3/4 of a word each).
SUMMARY_MAX_TOKENS = 1000

# Writing takes the model longer than embedding does.
SUMMARY_TIMEOUT_SECONDS = 120


class DailyLimitReached(Exception):
    """Raised when the LLM provider's daily quota is exhausted - distinct
    from a per-minute rate limit, which is worth retrying/waiting for."""
    pass


class LLMNotConfiguredError(Exception):
    """Raised when the LLM can't be used at all - missing or rejected API
    key. A setup problem, not a per-file one: callers should stop, not
    retry file by file."""
    pass


class LLMService:
    # Doesn't touch the API key yet - so the app and tests can start
    # without one. The key is checked on the first generate() call.
    def __init__(self) -> None:
        self.client: Groq | None = None
        self.model = GROQ_MODEL

    # Creates the Groq client on first use and reuses it after that.
    # Raises a clear setup error if the key is missing.
    def _get_client(self) -> Groq:
        if self.client is None:
            if not GROQ_API_KEY:
                raise LLMNotConfiguredError("GROQ_API_KEY is not configured. Add it to backend/.env.")
            self.client = Groq(api_key=GROQ_API_KEY)
        return self.client

    def generate(self, prompt: str, max_retries: int = 3) -> str:
        client = self._get_client()
        for attempt in range(max_retries):
            try:
                response = client.chat.completions.create(
                    model=self.model,
                    messages=[{"role": "user", "content": prompt}],
                )
                return response.choices[0].message.content
            except RateLimitError as exc:
                if "per day" in str(exc).lower() or "rpd" in str(exc).lower():
                    raise DailyLimitReached(str(exc)) from exc
                if attempt == max_retries - 1:
                    raise RuntimeError(f"LLM request failed after {max_retries} attempts: {exc}") from exc
                time.sleep(2 ** attempt)
            # Must come before APIError - AuthenticationError is a subclass of it.
            except AuthenticationError as exc:
                raise LLMNotConfiguredError(
                    "Groq rejected the API key (authentication failed). Check GROQ_API_KEY in backend/.env."
                ) from exc
            except APIError as exc:
                raise RuntimeError(f"LLM request failed: {exc}") from exc


# Writes the summaries, using Cloudflare. Same generate() as LLMService, so
# callers don't need to know which provider is behind it.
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


# Groq: reserved for the chat.
llm_service = LLMService()

# Cloudflare: writes every file and repo summary.
summary_llm = CloudflareLLMService()

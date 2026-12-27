"""Turns text into vectors using Cloudflare Workers AI.

Everything specific to the provider (URL, request shape, error codes, the
question instruction) lives in this one file, so it can be swapped.
"""
import time

import httpx

from app.core.config import (
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL,
)

# How many texts go into one request.
BATCH_SIZE = 32

# How often a temporary failure is tried again, after the first attempt.
MAX_RETRIES = 3

REQUEST_TIMEOUT_SECONDS = 60

# Cloudflare's codes for "today's free quota is used up". They arrive with
# status 429, just like a short-lived rate limit, so the code tells them apart.
DAILY_LIMIT_CODES = {"4006", "3036"}
DAILY_LIMIT_TEXT = "daily free allocation"

# Qwen3 was trained to see an instruction in front of questions, but not in
# front of the documents being searched.
QUERY_INSTRUCTION = "Given a question about a codebase, retrieve the code that answers it"


class EmbeddingNotConfiguredError(Exception):
    """Raised when embeddings can't be used at all - missing or rejected
    credentials. A setup problem: callers should stop, not go on to the
    next file."""
    pass


class EmbeddingDailyLimitReached(Exception):
    """Raised when the provider's daily quota is used up - distinct from a
    short-lived rate limit, which is worth retrying."""
    pass


class EmbeddingService:
    # Doesn't touch the credentials yet - so the app and tests can start
    # without them. `transport` lets tests replace the network with a fake.
    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self.client: httpx.Client | None = None
        self.transport = transport

    # Creates the HTTP client on first use and reuses it after that.
    # Raises a clear setup error if the credentials are missing.
    def _get_client(self) -> httpx.Client:
        if self.client is None:
            if not CLOUDFLARE_ACCOUNT_ID or not CLOUDFLARE_API_TOKEN:
                raise EmbeddingNotConfiguredError(
                    "CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN must both be set in backend/.env."
                )
            self.client = httpx.Client(
                headers={"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}"},
                timeout=REQUEST_TIMEOUT_SECONDS,
                transport=self.transport,
            )
        return self.client

    # Embeds the texts that will be searched (code chunks, later summaries).
    # Returns one vector per text, in the same order.
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH_SIZE):
            vectors += self._embed_batch(texts[start:start + BATCH_SIZE])
        return vectors

    # Embeds a user's question, with the instruction Qwen3 expects.
    def embed_query(self, question: str) -> list[float]:
        return self._embed_batch([f"Instruct: {QUERY_INSTRUCTION}\nQuery:{question}"])[0]

    # Sends one batch. Temporary failures (rate limit, server error, timeout,
    # dropped connection) are retried with growing waits; all others are
    # raised right away, because trying again wouldn't help.
    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        client = self._get_client()
        url = f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1/embeddings"

        for attempt in range(MAX_RETRIES + 1):
            if attempt > 0:
                time.sleep(2 ** (attempt - 1))
            try:
                response = client.post(url, json={"model": EMBEDDING_MODEL, "input": texts})
            except httpx.TransportError as exc:  # includes every kind of timeout
                problem = type(exc).__name__
                continue

            if response.status_code == 200:
                return _read_vectors(response, expected_count=len(texts))

            problem = _describe_error(response)
            if _is_daily_limit(response):
                raise EmbeddingDailyLimitReached(f"Daily embedding quota reached ({problem})")
            if response.status_code in (401, 403):
                raise EmbeddingNotConfiguredError(
                    f"Cloudflare rejected the credentials ({problem}). Check CLOUDFLARE_ACCOUNT_ID "
                    f"and CLOUDFLARE_API_TOKEN in backend/.env."
                )
            # 408 is Cloudflare's own "request timeout".
            if response.status_code not in (408, 429) and response.status_code < 500:
                raise RuntimeError(f"Embedding request failed: {problem}")

        raise RuntimeError(f"Embedding request failed after {MAX_RETRIES + 1} attempts: {problem}")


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


# One readable line about a failed response. Built only from what Cloudflare
# sent back - never from the request, which holds the token.
def _describe_error(response: httpx.Response) -> str:
    details = "; ".join(f"{code} {message}".strip() for code, message in _read_errors(response))
    return f"HTTP {response.status_code}: {details}" if details else f"HTTP {response.status_code}"


# Reads the vectors from a successful response and checks them, so a wrong
# answer fails here and not later as bad search results.
def _read_vectors(response: httpx.Response, expected_count: int) -> list[list[float]]:
    try:
        items = response.json()["data"]
        # Each item says which input it belongs to; don't rely on the order.
        if all("index" in item for item in items):
            items = sorted(items, key=lambda item: item["index"])
        vectors = [item["embedding"] for item in items]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("Embedding response had an unexpected format.") from exc

    if len(vectors) != expected_count:
        raise RuntimeError(f"Expected {expected_count} vectors, got {len(vectors)}.")
    for vector in vectors:
        if not isinstance(vector, list) or not all(isinstance(number, (int, float)) for number in vector):
            raise RuntimeError("Embedding response had a vector that isn't a list of numbers.")
        if len(vector) != EMBEDDING_DIMENSIONS:
            raise RuntimeError(f"Expected vectors with {EMBEDDING_DIMENSIONS} numbers, got {len(vector)}.")
    return vectors


embedding_service = EmbeddingService()

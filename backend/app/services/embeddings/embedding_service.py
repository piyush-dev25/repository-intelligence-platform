"""Turns text into vectors using Cloudflare Workers AI.

The request shape, the question instruction and the vector checks live here.
Sending, retrying and error handling are shared: see cloudflare_client.py.
"""
import httpx

from app.core.config import (
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL,
)
from app.services.cloudflare_client import CloudflareClient

# How many texts go into one request.
BATCH_SIZE = 32

REQUEST_TIMEOUT_SECONDS = 60

# Qwen3 was trained to see an instruction in front of questions, but not in
# front of the documents being searched.
QUERY_INSTRUCTION = "Given a question about a codebase, retrieve the code that answers it"


class EmbeddingNotConfiguredError(Exception):
    """Raised when embeddings can't be used at all - missing or rejected
    credentials, or a model that isn't available. A setup problem: callers
    should stop, not go on to the next file."""
    pass


class EmbeddingDailyLimitReached(Exception):
    """Raised when the provider's daily quota is used up - distinct from a
    short-lived rate limit, which is worth retrying."""
    pass


class EmbeddingService:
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
                name="embedding",
                model=EMBEDDING_MODEL,
                model_setting="EMBEDDING_MODEL",
                account_id=CLOUDFLARE_ACCOUNT_ID,
                api_token=CLOUDFLARE_API_TOKEN,
                not_configured_error=EmbeddingNotConfiguredError,
                daily_limit_error=EmbeddingDailyLimitReached,
                timeout_seconds=REQUEST_TIMEOUT_SECONDS,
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

    # Sends one batch and returns its checked vectors.
    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        response = self._get_client().post("embeddings", {"input": texts})
        return _read_vectors(response, expected_count=len(texts))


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

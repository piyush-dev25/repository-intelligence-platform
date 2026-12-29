import uuid
from typing import TYPE_CHECKING

from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException

from app.core.config import EMBEDDING_DIMENSIONS, QDRANT_COLLECTION, QDRANT_URL

if TYPE_CHECKING:
    from app.services.embeddings.chunker import CodeChunk

# What a stored point describes. Summaries get their own type later, so
# replacing a file's chunks never touches its summary.
TYPE_CHUNK = "chunk"

_client: QdrantClient | None = None


# Creates the Qdrant client on first use and reuses it after that, so the app
# and tests can start while Qdrant is off.
def _get_client() -> QdrantClient:
    global _client
    if _client is None:
        _client = QdrantClient(url=QDRANT_URL)
    return _client


# Builds a Qdrant filter: every given payload field must have this value.
def _match_all(**fields: int | str) -> models.Filter:
    return models.Filter(must=[
        models.FieldCondition(key=key, match=models.MatchValue(value=value))
        for key, value in fields.items()
    ])


# Makes sure the shared collection exists and fits our vectors. Never deletes
# anything: if the vector size is wrong it raises, and a human decides.
# Always called first, so this is also where "Qdrant is off" gets noticed.
def ensure_collection() -> None:
    client = _get_client()
    try:
        exists = client.collection_exists(QDRANT_COLLECTION)
    except ResponseHandlingException as exc:
        raise RuntimeError(f"Can't reach Qdrant at {QDRANT_URL}. Is Docker running?") from exc

    if exists:
        vectors = client.get_collection(QDRANT_COLLECTION).config.params.vectors
        size = getattr(vectors, "size", None)
        if size != EMBEDDING_DIMENSIONS:
            raise RuntimeError(
                f"Qdrant collection '{QDRANT_COLLECTION}' has vector size {size}, but EMBEDDING_DIMENSIONS "
                f"is {EMBEDDING_DIMENSIONS}. Use another QDRANT_COLLECTION, or delete the old collection "
                f"and embed every repo again."
            )
    else:
        client.create_collection(
            QDRANT_COLLECTION,
            vectors_config=models.VectorParams(size=EMBEDDING_DIMENSIONS, distance=models.Distance.COSINE),
        )

    # Indexes keep filtering fast. Asking for one that already exists is
    # harmless, and repairs a setup that was interrupted halfway.
    for field_name in ("repo_id", "file_id"):
        client.create_payload_index(
            QDRANT_COLLECTION, field_name, field_schema=models.PayloadSchemaType.INTEGER,
        )


# Tells whether anything is stored for a repo's code at all.
def has_chunks(repo_id: int) -> bool:
    points, _ = _get_client().scroll(
        QDRANT_COLLECTION,
        scroll_filter=_match_all(repo_id=repo_id, type=TYPE_CHUNK),
        limit=1,
        with_payload=False,
    )
    return bool(points)


# Swaps a file's stored chunks for new ones. Everything is checked and built
# before the delete, so bad input can't leave the file with no chunks.
# An empty list just removes the old ones.
def replace_file_chunks(
    repo_id: int,
    file_id: int,
    chunks: list["CodeChunk"],
    vectors: list[list[float]],
) -> None:
    if len(chunks) != len(vectors):
        raise ValueError(f"Got {len(chunks)} chunks but {len(vectors)} vectors.")

    points = [
        models.PointStruct(
            # The same repo, file and position always give the same id.
            id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{repo_id}/{file_id}/{TYPE_CHUNK}/{position}")),
            vector=vector,
            payload={
                "repo_id": repo_id,
                "file_id": file_id,
                "type": TYPE_CHUNK,
                "path": chunk.path,
                "language": chunk.language,
                "name": chunk.name,
                "kind": chunk.kind,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "text": chunk.text,
            },
        )
        for position, (chunk, vector) in enumerate(zip(chunks, vectors))
    ]

    client = _get_client()
    client.delete(
        QDRANT_COLLECTION,
        points_selector=models.FilterSelector(
            filter=_match_all(repo_id=repo_id, file_id=file_id, type=TYPE_CHUNK),
        ),
        wait=True,
    )
    if points:
        # Sends the points in batches, so a huge file fits Qdrant's request limit.
        client.upload_points(QDRANT_COLLECTION, points, wait=True)


# Finds the stored points closest in meaning to the vector, best first.
# Always limited to one repo, because all repos share the collection.
# Each result is the point's payload plus its "score".
def search(repo_id: int, vector: list[float], limit: int = 5) -> list[dict]:
    response = _get_client().query_points(
        QDRANT_COLLECTION,
        query=vector,
        query_filter=_match_all(repo_id=repo_id),
        limit=limit,
        with_payload=True,
    )
    return [{**point.payload, "score": point.score} for point in response.points]

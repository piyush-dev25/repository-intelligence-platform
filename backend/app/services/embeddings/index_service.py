"""Makes a repo's code searchable: chunk -> embed -> store (no LLM).

index_file() handles one file. embed_repository() is the analysis pass: it
only handles files that aren't up to date, and can be stopped and resumed.
"""
import hashlib
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import EMBEDDING_MODEL
from app.data_access import vector_data_access
from app.data_access.file_knowledge_data_access import clear_embedded_keys, update_knowledge_embedded_key
from app.data_access.repository_data_access import update_repository_embedded_count
from app.data_access.repository_file_data_access import get_files_by_repository
from app.models.file_knowledge import FileKnowledge
from app.models.repository import Repository, RepositoryFile
from app.services.embeddings.chunker import CHUNKER_VERSION, build_embedding_text, chunk_file
from app.services.embeddings.embedding_service import (
    EmbeddingDailyLimitReached,
    EmbeddingNotConfiguredError,
    embedding_service,
)

# This many files failing one after another means the service is probably
# down, so trying the rest would only waste time.
MAX_FAILURES_IN_A_ROW = 3


# What the embedding pass reports back to the analysis.
@dataclass(frozen=True)
class EmbeddingPassResult:
    embedded_count: int  # files up to date, including those from earlier runs
    daily_limit_reached: bool


# Identifies what a file's stored chunks were made from. If the content, the
# model or the chunking changes, the key changes too, and the file is redone.
def current_embedded_key(source_content_hash: str) -> str:
    return hashlib.sha256(f"{source_content_hash}|{EMBEDDING_MODEL}|{CHUNKER_VERSION}".encode()).hexdigest()


# Chunks, embeds and stores one file, replacing its old chunks. Returns how
# many chunks it has now. Decodes from bytes with errors="replace": a strange
# character becomes a placeholder, and the line numbers stay correct.
def index_file(repository: Repository, repository_file: RepositoryFile, knowledge: FileKnowledge) -> int:
    source_code = (Path(repository.storage_path) / repository_file.path).read_bytes()
    source_text = source_code.decode("utf-8", errors="replace")
    chunks = chunk_file(repository_file.path, knowledge.language, source_text, knowledge.entities)
    vectors = embedding_service.embed_documents([build_embedding_text(chunk) for chunk in chunks])
    vector_data_access.replace_file_chunks(repository.id, repository_file.id, chunks, vectors)
    return len(chunks)


# The embedding pass: stores every given file whose chunks aren't up to date.
# Each file's key is saved right after it is stored, so an interrupted run
# picks up where it stopped. Running out of quota ends the pass normally,
# because summaries can still go on. Setup problems (missing key, Qdrant off)
# and database errors are raised: they aren't about one file.
def embed_repository(
    db: Session,
    repository: Repository,
    rows: list[tuple[RepositoryFile, FileKnowledge]],
) -> EmbeddingPassResult:
    vector_data_access.ensure_collection()

    # Forget files that are gone from the repo. Uses all files in Postgres,
    # not just `rows`: a file that failed to parse this time still exists.
    # Must come before has_chunks(), which would otherwise count old leftovers.
    existing_file_ids = [repository_file.id for repository_file in get_files_by_repository(db, repository.id)]
    vector_data_access.delete_points_of_missing_files(repository.id, existing_file_ids)

    if not vector_data_access.has_chunks(repository.id):
        # Nothing is stored, whatever the keys say (e.g. Qdrant was wiped).
        # They must really be cleared, not just ignored: if this run stops
        # halfway, the next one would trust the keys that are left.
        clear_embedded_keys(db, repository.id)

    pending = [
        (repository_file, knowledge) for repository_file, knowledge in rows
        if knowledge.embedded_key != current_embedded_key(knowledge.source_content_hash)
    ]
    embedded_count = len(rows) - len(pending)
    update_repository_embedded_count(db, repository, embedded_count)

    failures_in_a_row = 0
    for repository_file, knowledge in pending:
        # From here on the stored chunks may be half replaced, so the old key
        # must not vouch for them anymore.
        if knowledge.embedded_key is not None:
            update_knowledge_embedded_key(db, knowledge, None)

        try:
            index_file(repository, repository_file, knowledge)
        except EmbeddingDailyLimitReached as exc:
            print(f"Embedding pass stopped: {exc}")
            return EmbeddingPassResult(embedded_count, daily_limit_reached=True)
        except (EmbeddingNotConfiguredError, SQLAlchemyError):
            raise
        except Exception as exc:
            print(f"Failed to embed {repository_file.path}: {exc}")
            failures_in_a_row += 1
            if failures_in_a_row == MAX_FAILURES_IN_A_ROW:
                print(f"Embedding pass stopped: {MAX_FAILURES_IN_A_ROW} files in a row failed.")
                break
            continue

        failures_in_a_row = 0
        update_knowledge_embedded_key(db, knowledge, current_embedded_key(knowledge.source_content_hash))
        embedded_count += 1
        update_repository_embedded_count(db, repository, embedded_count)

    return EmbeddingPassResult(embedded_count, daily_limit_reached=False)

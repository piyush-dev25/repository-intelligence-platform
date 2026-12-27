"""Dev tool: index one analyzed repo and try searches on it by hand.

Run from backend/:
    python -m scripts.try_search index <repo_id>
    python -m scripts.try_search search <repo_id> "question"
"""
import argparse
import sys
import time
from pathlib import Path

from app.data_access import vector_data_access
from app.data_access.file_knowledge_data_access import get_knowledge_with_files_by_repository
from app.data_access.repository_data_access import get_repository_by_id
from app.db import base  # noqa: F401 - imported for side effect (registers all models)
from app.db.database import SessionLocal
from app.services.embeddings.chunker import build_embedding_text, chunk_file
from app.services.embeddings.embedding_service import (
    EmbeddingDailyLimitReached,
    EmbeddingNotConfiguredError,
    embedding_service,
)

PREVIEW_LINES = 3


# Chunks, embeds and stores every analyzed file of a repo. A problem with one
# file is printed and the rest continue; setup and quota errors aren't about
# one file, so they stop the run.
def index_repository(repo_id: int) -> None:
    started = time.perf_counter()
    with SessionLocal() as db:
        repository = get_repository_by_id(db, repo_id)
        if repository is None or not repository.storage_path:
            sys.exit(f"Repo {repo_id} doesn't exist or has no files on disk.")
        rows = get_knowledge_with_files_by_repository(db, repo_id)
        if not rows:
            sys.exit(f"Repo {repo_id} has no analyzed files. Run analysis on it first.")

        vector_data_access.ensure_collection()
        file_count = chunk_count = failed_count = 0
        for repository_file, knowledge in rows:
            try:
                # Decoded from bytes on purpose: read_text() rewrites line
                # endings, which can shift the line numbers.
                source_text = (Path(repository.storage_path) / repository_file.path).read_bytes().decode("utf-8")
                chunks = chunk_file(repository_file.path, knowledge.language, source_text, knowledge.entities)
                vectors = embedding_service.embed_documents([build_embedding_text(chunk) for chunk in chunks])
            except (OSError, UnicodeDecodeError, RuntimeError) as exc:
                print(f"Skipped {repository_file.path}: {exc}")
                failed_count += 1
                continue
            vector_data_access.replace_file_chunks(repo_id, repository_file.id, chunks, vectors)
            file_count += 1
            chunk_count += len(chunks)

    seconds = time.perf_counter() - started
    print(f"Indexed {file_count} files, {chunk_count} chunks in {seconds:.1f} s. Skipped {failed_count} files.")


# Prints the stored chunks that best match a question.
def search_repository(repo_id: int, question: str) -> None:
    vector_data_access.ensure_collection()
    results = vector_data_access.search(repo_id, embedding_service.embed_query(question))
    if not results:
        print(f"Nothing found. Run this first: python -m scripts.try_search index {repo_id}")
    for result in results:
        name = result["name"] or f"({result['kind']})"
        print(f"\n{result['score']:.3f}  {result['path']}:{result['start_line']}-{result['end_line']}  {name}")
        for line in result["text"].split("\n")[:PREVIEW_LINES]:
            print(f"    {line.rstrip()}")


# Reads the command line and runs the chosen command.
def main() -> None:
    # Windows terminals can't show every character; print "?" instead of crashing.
    sys.stdout.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(prog="python -m scripts.try_search")
    commands = parser.add_subparsers(dest="command", required=True)
    index_parser = commands.add_parser("index", help="chunk, embed and store a repo")
    index_parser.add_argument("repo_id", type=int)
    search_parser = commands.add_parser("search", help="search a repo that was indexed")
    search_parser.add_argument("repo_id", type=int)
    search_parser.add_argument("question")
    args = parser.parse_args()

    try:
        if args.command == "index":
            index_repository(args.repo_id)
        else:
            search_repository(args.repo_id, args.question)
    except (EmbeddingNotConfiguredError, EmbeddingDailyLimitReached) as exc:
        sys.exit(f"Stopped: {exc}")


if __name__ == "__main__":
    main()

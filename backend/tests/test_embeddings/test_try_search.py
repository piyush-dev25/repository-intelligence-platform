from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from app.services.embeddings.embedding_service import EmbeddingDailyLimitReached
from scripts import try_search


# Replaces the database, Cloudflare and Qdrant with fakes. Returns what was
# stored: file id -> (chunks, texts sent to the embedding service).
@pytest.fixture
def index(tmp_path, monkeypatch):
    stored = {}

    def run(files: dict[str, bytes | None], embed=lambda texts: [[1.0]] * len(texts)):
        rows = []
        for file_id, (path, content) in enumerate(files.items(), start=1):
            if content is not None:  # None = missing on disk
                (tmp_path / path).write_bytes(content)
            rows.append((SimpleNamespace(id=file_id, path=path), SimpleNamespace(language="css", entities=[])))

        sent = []

        def fake_embed(texts):
            sent.append(texts)
            return embed(texts)

        repository = SimpleNamespace(id=1, storage_path=str(tmp_path))
        monkeypatch.setattr(try_search, "SessionLocal", lambda: nullcontext())
        monkeypatch.setattr(try_search, "get_repository_by_id", lambda db, repo_id: repository)
        monkeypatch.setattr(try_search, "get_knowledge_with_files_by_repository", lambda db, repo_id: rows)
        monkeypatch.setattr(try_search.embedding_service, "embed_documents", fake_embed)
        monkeypatch.setattr(try_search.vector_data_access, "ensure_collection", lambda: None)
        monkeypatch.setattr(
            try_search.vector_data_access, "replace_file_chunks",
            lambda repo_id, file_id, chunks, vectors: stored.update({file_id: (chunks, sent[-1])}),
        )
        try_search.index_repository(1)
        return stored

    run.stored = stored
    return run


def test_bad_files_are_reported_and_the_rest_are_indexed(index, capsys):
    stored = index({"gone.css": None, "latin.css": b"a { content: '\xe9' }", "ok.css": b"a { color: red }"})

    assert list(stored) == [2, 3]
    assert stored[2][0][0].text == "a { content: '\ufffd' }"  # not UTF-8, but still searchable
    output = capsys.readouterr().out
    assert "Skipped gone.css" in output
    assert "Indexed 2 files, 2 chunks" in output


def test_windows_line_endings_are_kept_and_only_the_embedding_has_the_header(index):
    stored = index({"a.css": b"a {\r\n  color: red\r\n}"})
    [chunk], texts = stored[1]
    assert chunk.text == "a {\r\n  color: red\r\n}"
    assert (chunk.start_line, chunk.end_line) == (1, 3)
    assert texts == ["File: a.css\n\na {\r\n  color: red\r\n}"]


def test_daily_quota_stops_the_run(index):
    def quota(texts):
        raise EmbeddingDailyLimitReached("quota")

    with pytest.raises(EmbeddingDailyLimitReached):
        index({"a.css": b"a { color: red }", "b.css": b"b { color: red }"}, embed=quota)
    assert index.stored == {}

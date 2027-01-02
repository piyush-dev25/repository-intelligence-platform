from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from app.services.embeddings import index_service
from app.services.embeddings.embedding_service import EmbeddingDailyLimitReached, EmbeddingNotConfiguredError
from app.services.embeddings.index_service import EmbeddingPassResult, embed_repository

REPO_ID = 1


# A repo with files on disk, and in-memory stand-ins for Postgres, Cloudflare
# and Qdrant. Tests change files or set `fail`, then call run().
class World:
    def __init__(self, folder):
        self.folder = folder
        self.repository = SimpleNamespace(id=REPO_ID, storage_path=str(folder), embedded_file_count=0)
        self.rows = []
        self.unparsed_files = [] # files in Postgres that failed to parse in this run
        self.stored = {}         # file id -> chunks, i.e. what Qdrant holds
        self.sent = []           # paths sent to Cloudflare in the current run
        self.counts = []         # every embedded_file_count written in the current run
        self.fail = {}           # path -> error to raise when it is embedded

    def add(self, path, content=b"a { color: red }"):
        (self.folder / path).write_bytes(content)
        knowledge = SimpleNamespace(
            language="css", entities=[], source_content_hash=f"hash of {content!r}", embedded_key=None,
        )
        self.rows.append((SimpleNamespace(id=len(self.rows) + 1, path=path), knowledge))
        return knowledge

    def change(self, path, content):
        (self.folder / path).write_bytes(content)
        self.knowledge(path).source_content_hash = f"hash of {content!r}"

    def knowledge(self, path):
        return next(knowledge for file, knowledge in self.rows if file.path == path)

    def run(self):
        self.sent, self.counts = [], []
        return embed_repository(None, self.repository, self.rows)

    # --- the stand-ins ---
    def embed_documents(self, texts):
        path = texts[0].split("\n")[0].removeprefix("File: ") if texts else None
        if path in self.fail:
            raise self.fail[path]
        self.sent.append(path)
        return [[1.0]] * len(texts)

    def replace_file_chunks(self, repo_id, file_id, chunks, vectors):
        assert repo_id == REPO_ID and len(chunks) == len(vectors)
        self.stored[file_id] = chunks

    # All files of the repo, also those without a row in this run.
    def files_in_postgres(self):
        return [file for file, _ in self.rows] + self.unparsed_files

    def delete_missing(self, repo_id, existing_file_ids):
        assert repo_id == REPO_ID
        self.stored = {file_id: chunks for file_id, chunks in self.stored.items() if file_id in existing_file_ids}

    def save_key(self, db, knowledge, embedded_key):
        knowledge.embedded_key = embedded_key

    def clear_keys(self, db, repository_id):
        assert repository_id == REPO_ID
        for _, knowledge in self.rows:
            knowledge.embedded_key = None

    def save_count(self, db, repository, count):
        repository.embedded_file_count = count
        self.counts.append(count)


@pytest.fixture
def world(tmp_path, monkeypatch):
    world = World(tmp_path)
    vectors = index_service.vector_data_access
    monkeypatch.setattr(vectors, "ensure_collection", lambda: None)
    monkeypatch.setattr(vectors, "delete_points_of_missing_files", world.delete_missing)
    monkeypatch.setattr(index_service, "get_files_by_repository", lambda db, repo_id: world.files_in_postgres())
    monkeypatch.setattr(vectors, "has_chunks", lambda repo_id: any(world.stored.values()))
    monkeypatch.setattr(vectors, "replace_file_chunks", world.replace_file_chunks)
    monkeypatch.setattr(index_service.embedding_service, "embed_documents", world.embed_documents)
    monkeypatch.setattr(index_service, "update_knowledge_embedded_key", world.save_key)
    monkeypatch.setattr(index_service, "clear_embedded_keys", world.clear_keys)
    monkeypatch.setattr(index_service, "update_repository_embedded_count", world.save_count)
    return world


def add_files(world, *names):
    for name in names:
        world.add(f"{name}.css")


def paths(names):
    return [f"{name}.css" for name in names]


# ------------------------------------------------------ what gets stored

def test_first_run_stores_everything_and_counts_after_every_file(world):
    add_files(world, "a", "b", "c")

    assert world.run() == EmbeddingPassResult(embedded_count=3, daily_limit_reached=False)

    assert world.sent == paths("abc")
    assert set(world.stored) == {1, 2, 3}
    assert world.counts == [0, 1, 2, 3]
    assert all(len(knowledge.embedded_key) == 64 for _, knowledge in world.rows)


def test_unchanged_files_are_skipped_but_still_counted(world):
    add_files(world, "a", "b")
    world.run()

    assert world.run().embedded_count == 2
    assert world.sent == []
    assert world.counts == [2]


def test_changed_content_stores_only_that_file(world):
    add_files(world, "a", "b", "c")
    world.run()
    world.change("b.css", b"b { color: blue }")

    assert world.run().embedded_count == 3
    assert world.sent == ["b.css"]
    assert world.stored[2][0].text == "b { color: blue }"
    assert world.counts == [2, 3]


@pytest.mark.parametrize("setting, value", [("EMBEDDING_MODEL", "other-model"), ("CHUNKER_VERSION", 999)])
def test_new_model_or_chunker_version_stores_everything_again(world, monkeypatch, setting, value):
    add_files(world, "a", "b")
    world.run()
    monkeypatch.setattr(index_service, setting, value)

    world.run()
    assert world.sent == paths("ab")


def test_file_without_chunks_counts_as_done(world):
    world.add("empty.css", b"")
    world.add("a.css")

    assert world.run().embedded_count == 2
    assert world.stored[1] == []
    world.run()
    assert world.sent == []


def test_strange_bytes_keep_the_line_numbers_right(world):
    world.add("latin.css", b"/* caf\xe9\r\n\xff */\r\na {\r\n  color: red\r\n}")
    world.run()
    [chunk] = world.stored[1]
    assert (chunk.start_line, chunk.end_line) == (1, 5)
    assert chunk.text == "/* caf\ufffd\r\n\ufffd */\r\na {\r\n  color: red\r\n}"


# -------------------------------------------------- stopping and resuming

def test_run_after_an_interruption_only_does_the_rest(world):
    add_files(world, "a", "b", "c")
    world.fail = {"b.css": KeyboardInterrupt()}  # the process dies here
    with pytest.raises(KeyboardInterrupt):
        world.run()
    assert world.repository.embedded_file_count == 1

    world.fail = {}
    assert world.run().embedded_count == 3
    assert world.sent == paths("bc")


def test_wiped_qdrant_stores_everything_again(world):
    add_files(world, "a", "b")
    world.run()
    world.stored.clear()

    assert world.run().embedded_count == 2
    assert world.sent == paths("ab")
    assert world.counts == [0, 1, 2]


def test_wiped_qdrant_and_an_interruption_still_ends_complete(world):
    add_files(world, "a", "b", "c")
    world.run()
    world.stored.clear()
    world.fail = {"b.css": EmbeddingDailyLimitReached("quota")}
    world.run()

    # Qdrant has chunks again, so old keys left behind would be trusted now.
    world.fail = {}
    world.run()
    assert world.sent == paths("bc")
    assert set(world.stored) == {1, 2, 3}


def test_failed_replacement_is_redone_even_if_the_content_changes_back(world):
    add_files(world, "a", "b")
    world.run()
    world.change("a.css", b"new")
    world.fail = {"a.css": RuntimeError("down")}
    world.run()
    assert world.knowledge("a.css").embedded_key is None

    world.change("a.css", b"a { color: red }")
    world.fail = {}
    world.run()
    assert world.sent == ["a.css"]


# --------------------------------------------------------- removed files

def test_chunks_of_removed_files_go_and_unparsed_files_keep_theirs(world):
    add_files(world, "a", "b", "c")
    world.run()
    world.rows.pop(0)                                 # a.css is gone from the repo
    world.unparsed_files = [world.rows.pop(0)[0]]     # b.css exists, but failed to parse

    assert world.run().embedded_count == 1
    assert set(world.stored) == {2, 3}
    assert world.sent == []


def test_cleanup_runs_between_ensure_collection_and_has_chunks(world, monkeypatch):
    add_files(world, "a")
    order = []
    vectors = index_service.vector_data_access
    monkeypatch.setattr(vectors, "ensure_collection", lambda: order.append("ensure"))
    monkeypatch.setattr(vectors, "delete_points_of_missing_files", lambda repo_id, ids: order.append(("clean", ids)))
    monkeypatch.setattr(vectors, "has_chunks", lambda repo_id: order.append("has_chunks"))

    world.run()
    assert order == ["ensure", ("clean", [1]), "has_chunks"]


def test_only_leftovers_in_qdrant_count_as_nothing_stored(world):
    add_files(world, "a")
    world.run()
    world.stored = {99: world.stored[1]}  # only a removed file's chunks are left

    world.run()
    assert world.sent == ["a.css"]
    assert set(world.stored) == {1}


# --------------------------------------------------------------- problems

def test_daily_quota_stops_the_pass_and_reports_it(world):
    add_files(world, "a", "b", "c")
    world.fail = {"b.css": EmbeddingDailyLimitReached("quota")}

    assert world.run() == EmbeddingPassResult(embedded_count=1, daily_limit_reached=True)
    assert world.sent == ["a.css"]
    assert world.knowledge("b.css").embedded_key is None


@pytest.mark.parametrize("error", [
    EmbeddingNotConfiguredError("no key"),
    OperationalError("SELECT 1", {}, Exception("database is gone")),
])
def test_setup_and_database_errors_are_raised(world, error):
    add_files(world, "a", "b")
    world.fail = {"a.css": error}
    with pytest.raises(type(error)):
        world.run()
    assert world.sent == []


def test_unreachable_qdrant_is_raised(world, monkeypatch):
    def refuse():
        raise RuntimeError("Can't reach Qdrant")

    monkeypatch.setattr(index_service.vector_data_access, "ensure_collection", refuse)
    add_files(world, "a")
    with pytest.raises(RuntimeError, match="Can't reach Qdrant"):
        world.run()


def test_one_bad_file_does_not_stop_the_rest(world, capsys):
    add_files(world, "a", "b", "c")
    world.fail = {"b.css": RuntimeError("HTTP 400")}

    assert world.run() == EmbeddingPassResult(embedded_count=2, daily_limit_reached=False)
    assert world.sent == paths("ac")
    assert world.knowledge("b.css").embedded_key is None
    assert "Failed to embed b.css: HTTP 400" in capsys.readouterr().out


def test_three_failures_in_a_row_stop_the_pass_and_the_next_run_retries(world):
    add_files(world, "a", "b", "c", "d", "e")
    world.fail = {path: RuntimeError("down") for path in paths("bcd")}

    assert world.run() == EmbeddingPassResult(embedded_count=1, daily_limit_reached=False)
    assert world.sent == ["a.css"]  # e.css was never tried

    world.fail = {}
    assert world.run().embedded_count == 5
    assert world.sent == paths("bcde")


def test_a_success_resets_the_failure_count(world):
    add_files(world, "a", "b", "c", "d", "e", "f")
    world.fail = {path: RuntimeError("bad file") for path in paths("abde")}

    assert world.run().embedded_count == 2
    assert world.sent == paths("cf")

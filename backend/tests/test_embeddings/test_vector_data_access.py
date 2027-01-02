import pytest
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException

from app.data_access import vector_data_access as store
from app.services.embeddings.chunker import CodeChunk

COLLECTION = store.QDRANT_COLLECTION

# The in-memory Qdrant warns that it ignores indexes. Expected here.
pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")


# A fresh in-memory Qdrant with the collection already set up.
@pytest.fixture
def client(monkeypatch):
    memory_client = QdrantClient(":memory:")
    monkeypatch.setattr(store, "_client", memory_client)
    monkeypatch.setattr(store, "EMBEDDING_DIMENSIONS", 4)
    store.ensure_collection()
    return memory_client


def make_chunks(count, path="app/auth.py"):
    return [
        CodeChunk(path=path, language="python", name=f"f{i}", kind="function",
                  start_line=i * 10 + 1, end_line=i * 10 + 5, text=f"def f{i}():\r\n    pass  # é")
        for i in range(count)
    ]


# Stores `count` chunks, all with the same vector unless told otherwise.
def save(repo_id, file_id, count, vector=(1.0, 0.0, 0.0, 0.0), **kwargs):
    store.replace_file_chunks(repo_id, file_id, make_chunks(count, **kwargs), [list(vector)] * count)


def payloads(client):
    points, _ = client.scroll(COLLECTION, limit=1000)
    return [point.payload for point in points]


# ------------------------------------------------------------- collection

def test_collection_is_created_with_cosine_and_the_right_size(client):
    vectors = client.get_collection(COLLECTION).config.params.vectors
    assert vectors.size == 4
    assert vectors.distance == models.Distance.COSINE


def test_ensuring_twice_keeps_the_stored_chunks(client):
    save(1, 10, 2)
    store.ensure_collection()
    assert len(payloads(client)) == 2


def test_indexes_are_requested_for_repo_and_file(client, monkeypatch):
    fields = []
    monkeypatch.setattr(client, "create_payload_index", lambda name, field, **kwargs: fields.append(field))
    store.ensure_collection()
    assert fields == ["repo_id", "file_id"]


def test_wrong_vector_size_gives_a_clear_error_and_deletes_nothing(client, monkeypatch):
    save(1, 10, 2)
    monkeypatch.setattr(store, "EMBEDDING_DIMENSIONS", 8)
    with pytest.raises(RuntimeError, match=f"'{COLLECTION}' has vector size 4.*is 8"):
        store.ensure_collection()
    assert len(payloads(client)) == 2


def test_unreachable_qdrant_gives_a_clear_error(client, monkeypatch):
    def refuse(name):
        raise ResponseHandlingException(ConnectionRefusedError("[WinError 10061]"))

    monkeypatch.setattr(client, "collection_exists", refuse)
    with pytest.raises(RuntimeError, match="Can't reach Qdrant at .* Is Docker running"):
        store.ensure_collection()


def test_has_chunks_looks_at_one_repo_and_ignores_summaries(client):
    save(1, 10, 2)
    client.upsert(COLLECTION, [models.PointStruct(
        id=1, vector=[1.0, 0.0, 0.0, 0.0], payload={"repo_id": 2, "file_id": 20, "type": "summary"},
    )])
    assert store.has_chunks(1) is True
    assert store.has_chunks(2) is False


# -------------------------------------------------------------- replacing

def test_saving_twice_makes_no_duplicates(client):
    save(1, 10, 3)
    save(1, 10, 3)
    assert sorted(p["name"] for p in payloads(client)) == ["f0", "f1", "f2"]


def test_fewer_new_chunks_leave_no_leftovers(client):
    save(1, 10, 5)
    save(1, 10, 2)
    assert sorted(p["name"] for p in payloads(client)) == ["f0", "f1"]
    save(1, 10, 0)
    assert payloads(client) == []


def test_replacing_leaves_other_files_and_summaries_alone(client):
    save(1, 10, 2)
    save(1, 11, 3)
    save(2, 10, 1)  # same file id in another repo
    client.upsert(COLLECTION, [models.PointStruct(
        id=1, vector=[1.0, 0.0, 0.0, 0.0], payload={"repo_id": 1, "file_id": 10, "type": "summary"},
    )])

    save(1, 10, 0)

    left = sorted((p["repo_id"], p["file_id"], p["type"]) for p in payloads(client))
    assert left == [(1, 10, "summary"), (1, 11, "chunk"), (1, 11, "chunk"), (1, 11, "chunk"), (2, 10, "chunk")]


def test_count_mismatch_fails_before_anything_is_deleted(client):
    save(1, 10, 2)
    with pytest.raises(ValueError, match="3 chunks but 1 vectors"):
        store.replace_file_chunks(1, 10, make_chunks(3), [[1.0, 0.0, 0.0, 0.0]])
    assert len(payloads(client)) == 2


def test_a_file_with_many_chunks_is_stored_completely(client):
    save(1, 10, 150)  # more than one upload batch
    assert len(payloads(client)) == 150


# --------------------------------------------------------------- cleanup

# Adds a point that isn't a code chunk.
def save_summary(client, repo_id, file_id):
    client.upsert(COLLECTION, [models.PointStruct(
        id=1, vector=[1.0, 0.0, 0.0, 0.0], payload={"repo_id": repo_id, "file_id": file_id, "type": "summary"},
    )])


# The (repo, file) pairs that still have points.
def owners(client):
    return {(p["repo_id"], p["file_id"]) for p in payloads(client)}


def test_deleting_a_repo_removes_all_its_points_and_no_others(client):
    save(1, 10, 3)
    save(2, 20, 2)
    save_summary(client, 1, 11)

    store.delete_repository_points(1)
    assert [p["repo_id"] for p in payloads(client)] == [2, 2]


def test_missing_collection_is_nothing_to_clean_up(client):
    client.delete_collection(COLLECTION)
    store.delete_repository_points(1)
    assert store.delete_points_of_missing_repositories([1]) is False


def test_sweep_removes_only_repos_that_are_gone(client):
    for repo_id in (1, 2, 3, 4):
        save(repo_id, repo_id * 10, 2)
    save_summary(client, 4, 41)

    assert store.delete_points_of_missing_repositories([1, 3, 99]) is True
    assert owners(client) == {(1, 10), (3, 30)}


def test_sweep_refuses_an_empty_list(client):
    save(1, 10, 2)
    with pytest.raises(ValueError, match="Refusing"):
        store.delete_points_of_missing_repositories([])
    assert len(payloads(client)) == 2


def test_points_of_removed_files_go_and_everything_else_stays(client):
    save(1, 10, 2)
    save(1, 11, 2)
    save(1, 12, 1)
    save(2, 11, 1)  # same file id in another repo

    store.delete_points_of_missing_files(1, [10, 12])
    assert owners(client) == {(1, 10), (1, 12), (2, 11)}


def test_no_files_left_removes_all_points_of_that_repo_only(client):
    save(1, 10, 2)
    save(2, 20, 1)
    store.delete_points_of_missing_files(1, [])
    assert owners(client) == {(2, 20)}


# -------------------------------------------------------------- searching

def test_search_never_returns_another_repos_chunks(client):
    save(1, 10, 2, vector=(0.0, 1.0, 0.0, 0.0))  # a poor match, but the right repo
    save(2, 20, 5)                               # perfect matches in another repo

    results = store.search(1, [1.0, 0.0, 0.0, 0.0])

    assert len(results) == 2
    assert {result["repo_id"] for result in results} == {1}
    assert store.search(3, [1.0, 0.0, 0.0, 0.0]) == []


def test_best_match_comes_first_and_limit_is_respected(client):
    save(1, 10, 1, vector=(1.0, 1.0, 0.0, 0.0), path="close.py")
    save(1, 11, 1, vector=(1.0, 0.0, 0.0, 0.0), path="exact.py")
    save(1, 12, 1, vector=(0.0, 0.0, 1.0, 0.0), path="far.py")

    results = store.search(1, [1.0, 0.0, 0.0, 0.0], limit=2)

    assert [result["path"] for result in results] == ["exact.py", "close.py"]


def test_result_has_the_complete_payload(client):
    save(1, 10, 1)
    [result] = store.search(1, [1.0, 0.0, 0.0, 0.0])

    assert result.pop("score") == pytest.approx(1.0)
    assert result == {
        "repo_id": 1, "file_id": 10, "type": "chunk", "path": "app/auth.py", "language": "python",
        "name": "f0", "kind": "function", "start_line": 1, "end_line": 5,
        "text": "def f0():\r\n    pass  # é",  # exact text, no "File:" header
    }

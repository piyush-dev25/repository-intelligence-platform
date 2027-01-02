import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import main
from app.models.repository import RepositoryStatus
from app.services import repository_service
from app.services.repository_service import remove_repository, sweep_deleted_repositories

OWNER = 5


def qdrant_is_off(*args):
    raise ConnectionError("connection refused")


# -------------------------------------------------------- deleting a repo

# Replaces every delete step with a fake. Returns the repo, and the list that
# records which steps ran, in order.
@pytest.fixture
def deletion(monkeypatch):
    repo = SimpleNamespace(id=7, owner_id=OWNER, status=RepositoryStatus.ANALYZED)
    steps = []
    vectors = repository_service.vector_data_access
    monkeypatch.setattr(repository_service, "get_repository_by_id", lambda db, repo_id: repo)
    monkeypatch.setattr(vectors, "delete_repository_points", lambda repo_id: steps.append(("vectors", repo_id)))
    monkeypatch.setattr(
        repository_service, "delete_files_by_repository", lambda db, repo_id: steps.append(("file rows", repo_id)))
    monkeypatch.setattr(repository_service, "delete_repository_files", lambda repo_id: steps.append(("disk", repo_id)))
    monkeypatch.setattr(repository_service, "delete_repository", lambda db, r: steps.append(("repo row", r.id)))
    return SimpleNamespace(repo=repo, steps=steps)


def test_vectors_are_deleted_first(deletion, capsys):
    remove_repository(None, 7, OWNER)
    assert deletion.steps == [("vectors", 7), ("file rows", 7), ("disk", 7), ("repo row", 7)]
    assert capsys.readouterr().out == ""


def test_repo_is_still_deleted_when_qdrant_is_off(deletion, monkeypatch, capsys):
    monkeypatch.setattr(repository_service.vector_data_access, "delete_repository_points", qdrant_is_off)

    remove_repository(None, 7, OWNER)

    assert deletion.steps == [("file rows", 7), ("disk", 7), ("repo row", 7)]
    assert "Warning: could not delete the vectors of repository 7" in capsys.readouterr().out


def test_someone_elses_repo_loses_nothing(deletion):
    with pytest.raises(HTTPException) as caught:
        remove_repository(None, 7, OWNER + 1)
    assert caught.value.status_code == 404
    assert deletion.steps == []


def test_repo_being_processed_loses_nothing(deletion):
    deletion.repo.status = RepositoryStatus.ANALYZING
    with pytest.raises(HTTPException) as caught:
        remove_repository(None, 7, OWNER)
    assert caught.value.status_code == 409
    assert deletion.steps == []


# ---------------------------------------------------------- startup sweep

# Sets which repos Postgres has, and what the Qdrant call does. Returns the
# lists of ids the Qdrant call was given.
@pytest.fixture
def sweep(monkeypatch):
    received = []

    def setup(repo_ids, delete=lambda ids: True):
        def fake_delete(existing_repo_ids):
            received.append(existing_repo_ids)
            return delete(existing_repo_ids)

        monkeypatch.setattr(repository_service, "get_all_repository_ids", lambda db: repo_ids)
        monkeypatch.setattr(
            repository_service.vector_data_access, "delete_points_of_missing_repositories", fake_delete)
        return received

    return setup


def test_sweep_keeps_every_repo_in_postgres(sweep, capsys):
    received = sweep([1, 3])
    sweep_deleted_repositories(None)
    assert received == [[1, 3]]
    assert capsys.readouterr().out == ""


def test_sweep_is_skipped_when_postgres_has_no_repos(sweep, capsys):
    received = sweep([])
    sweep_deleted_repositories(None)
    assert received == []
    assert capsys.readouterr().out == "Startup: no repositories in the database - skipped the vector cleanup.\n"


@pytest.mark.parametrize("delete, message", [
    (lambda ids: False, "no Qdrant collection yet"),
    (qdrant_is_off, "Qdrant is not available"),
])
def test_sweep_problems_print_one_line(sweep, capsys, delete, message):
    sweep([1], delete)
    sweep_deleted_repositories(None)
    output = capsys.readouterr().out
    assert message in output
    assert output.count("\n") == 1


# Runs the real app's startup code, the same way the server does.
def test_app_resets_then_sweeps_and_starts_with_qdrant_off(sweep, monkeypatch):
    steps = []

    def refuse(ids):
        steps.append("sweep")
        qdrant_is_off()

    sweep([1], refuse)
    monkeypatch.setattr(main, "SessionLocal", lambda: SimpleNamespace(close=lambda: steps.append("close")))
    monkeypatch.setattr(main, "reset_interrupted_repositories", lambda db: steps.append("reset"))

    async def start():
        async with main.app.router.lifespan_context(main.app):
            steps.append("serving")

    asyncio.run(start())
    assert steps == ["reset", "sweep", "close", "serving"]

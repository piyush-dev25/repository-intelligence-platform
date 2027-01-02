from sqlalchemy import select, update
from sqlalchemy.orm import Session
from app.models.repository import Repository, RepositoryStatus
from datetime import datetime, timezone

# Saves a new repo row to the database.
def create_repository(db: Session, db_repo: Repository) -> Repository:
    db.add(db_repo)
    db.commit()
    db.refresh(db_repo)  # reloads it so we get the auto-generated id, timestamps, etc.
    return db_repo


# Finds one repo by its id. Returns None if it doesn't exist.
def get_repository_by_id(db: Session, repository_id: int) -> Repository | None:
    statement = select(Repository).where(Repository.id == repository_id)
    return db.execute(statement).scalar_one_or_none()


# Gets the ids of all repos, of every user.
def get_all_repository_ids(db: Session) -> list[int]:
    return list(db.execute(select(Repository.id)).scalars().all())


# Gets every repo that belongs to a given user.
def get_repositories_by_owner(db: Session, owner_id: int) -> list[Repository]:
    statement = select(Repository).where(Repository.owner_id == owner_id)
    return db.execute(statement).scalars().all()


# Updates a repo's pipeline status (and optionally an error message).
def update_repository_status(
    db: Session,
    db_repo: Repository,
    status: RepositoryStatus,
    error_message: str | None = None,
) -> Repository:
    db_repo.status = status
    db_repo.error_message = error_message
    db.commit()
    db.refresh(db_repo)
    return db_repo


# Updates where a repo's files actually live, once they've been stored.
def update_repository_storage_path(
    db: Session,
    db_repo: Repository,
    storage_path: str,
) -> Repository:
    db_repo.storage_path = storage_path
    db.commit()
    db.refresh(db_repo)
    return db_repo

# Deletes a repo's row from the database.
def delete_repository(db: Session, db_repo: Repository) -> None:
    db.delete(db_repo)
    db.commit()


# Writes the scan summary fields onto a repo, all at once, and marks it
# as scanned by stamping scan_completed_at with the current time.
def update_repository_scan_summary(
    db: Session,
    db_repo: Repository,
    total_files: int,
    total_directories: int,
    total_size_bytes: int,
    language_breakdown: dict[str, int],
    key_files: list[str],
) -> Repository:
    db_repo.total_files = total_files
    db_repo.total_directories = total_directories
    db_repo.total_size_bytes = total_size_bytes
    db_repo.language_breakdown = language_breakdown
    db_repo.key_files = key_files
    db_repo.scan_completed_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(db_repo)
    return db_repo


def update_repository_analysis_summary(
    db: Session,
    db_repo: Repository,
    analyzed_files_count: int,
    failed_files_count: int,
    skipped_files_count: int,
) -> Repository:
    db_repo.analyzed_files_count = analyzed_files_count
    db_repo.failed_files_count = failed_files_count
    db_repo.skipped_files_count = skipped_files_count

    db.commit()
    db.refresh(db_repo)
    return db_repo


# Saves how many of the repo's files are searchable right now, so a client
# polling the status endpoint sees the embedding pass move.
def update_repository_embedded_count(db: Session, db_repo: Repository, embedded_file_count: int) -> Repository:
    db_repo.embedded_file_count = embedded_file_count
    db.commit()
    db.refresh(db_repo)
    return db_repo


# Saves the repo-level summary. None clears it, e.g. when it went stale
# because new file summaries arrived but the repo summary couldn't be redone.
def update_repository_summary(db: Session, db_repo: Repository, repo_summary: str | None) -> Repository:
    db_repo.repo_summary = repo_summary
    db.commit()
    db.refresh(db_repo)
    return db_repo


# Marks every repo stuck mid-processing (scanning/analyzing) as failed, in
# one UPDATE. Used at server startup: background work dies with the server,
# so any repo still in those statuses can never finish on its own.
# Returns how many repos were reset.
def mark_interrupted_repositories_failed(db: Session, error_message: str) -> int:
    statement = (
        update(Repository)
        .where(Repository.status.in_([RepositoryStatus.SCANNING, RepositoryStatus.ANALYZING]))
        .values(
            status=RepositoryStatus.FAILED,
            error_message=error_message,
            updated_at=datetime.now(timezone.utc),
        )
    )
    result = db.execute(statement)
    db.commit()
    return result.rowcount
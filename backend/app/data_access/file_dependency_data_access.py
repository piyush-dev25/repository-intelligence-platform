from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models.file_dependency import FileDependency


# Swaps a repo's whole dependency graph for a freshly built one: deletes
# every old edge, inserts the new ones, and commits ONCE - so a crash midway
# never leaves the repo with half an old graph and half a new one.
def replace_repository_dependencies(
    db: Session,
    repository_id: int,
    dependencies: list[FileDependency],
) -> None:
    db.execute(delete(FileDependency).where(FileDependency.repository_id == repository_id))
    db.add_all(dependencies)
    db.commit()

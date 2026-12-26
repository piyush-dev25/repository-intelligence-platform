from fastapi import APIRouter, BackgroundTasks, Depends, File, status, UploadFile
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.schemas.graph import RepositoryGraphOut
from app.schemas.repository import RepositoryCreate, RepositoryOut, RepositoryStatusOut
from app.services.auth_service import get_current_user
from app.services.graph.graph_view_service import build_graph_view
from app.services.repository_service import (
    get_repository_for_owner,
    list_user_repositories,
    register_repository,
    ingest_uploaded_repository,
    ingest_git_repository,
    remove_repository,
    scan_repository,
    start_repository_analysis,
)

router = APIRouter(
    prefix="/repositories",
    tags=["Repositories"],
)

security = HTTPBearer()


# Registers a new repo for whoever's making the request.
@router.post(
    "",
    response_model=RepositoryOut,
    status_code=status.HTTP_201_CREATED,
)
def create_repository(
    repo_in: RepositoryCreate,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(db, credentials.credentials)
    return register_repository(db, current_user.id, repo_in)


# Lists every repo belonging to whoever's making the request.
@router.get(
    "",
    response_model=list[RepositoryOut],
)
def list_repositories(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(db, credentials.credentials)
    return list_user_repositories(db, current_user.id)


# Gets one specific repo - only if it belongs to whoever's asking.
@router.get(
    "/{repository_id}",
    response_model=RepositoryOut,
)
def get_repository(
    repository_id: int,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(db, credentials.credentials)
    return get_repository_for_owner(db, repository_id, current_user.id)

# Lightweight progress check for a repo - the client polls this while
# scanning/analysis runs in the background.
@router.get(
    "/{repository_id}/status",
    response_model=RepositoryStatusOut,
)
def get_repository_status(
    repository_id: int,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(db, credentials.credentials)
    return get_repository_for_owner(db, repository_id, current_user.id)

# Returns the repo's whole dependency graph (nodes + edges) for the
# frontend to draw. Empty lists, not an error, if it isn't analyzed yet.
@router.get(
    "/{repository_id}/graph",
    response_model=RepositoryGraphOut,
)
def get_repository_graph(
    repository_id: int,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(db, credentials.credentials)
    repository = get_repository_for_owner(db, repository_id, current_user.id)
    return build_graph_view(db, repository)

# Accepts an uploaded zip file for a repo that was registered as
# source_type "upload", saves + unzips it, and updates its status.
@router.post(
    "/{repository_id}/upload",
    response_model=RepositoryOut,
)
def upload_repository_file(
    repository_id: int,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
    auto_scan: bool = True,
):
    current_user = get_current_user(db, credentials.credentials)
    return ingest_uploaded_repository(db, repository_id, current_user.id, file, background_tasks, auto_scan)

# Clones a git repo for a repo that was registered as source_type "git",
# and updates its status accordingly.
@router.post(
    "/{repository_id}/clone",
    response_model=RepositoryOut,
)
def clone_repository_endpoint(
    repository_id: int,
    background_tasks: BackgroundTasks,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
    auto_scan: bool = True,
):
    current_user = get_current_user(db, credentials.credentials)
    return ingest_git_repository(db, repository_id, current_user.id, background_tasks, auto_scan)

# Deletes a repo entirely - database row and files on disk.
@router.delete(
    "/{repository_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_repository_endpoint(
    repository_id: int,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(db, credentials.credentials)
    remove_repository(db, repository_id, current_user.id)

# Scans a repo's files on disk and saves metadata (file list, languages,
# key files, totals). Repo must already have files (status: ingested).
@router.post(
    "/{repository_id}/scan",
    response_model=RepositoryOut,
)
def scan_repository_endpoint(
    repository_id: int,
    background_tasks: BackgroundTasks,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
    auto_analyze: bool = True,
):
    current_user = get_current_user(db, credentials.credentials)
    return scan_repository(db, repository_id, current_user.id, background_tasks, auto_analyze)

@router.post(
    "/{repository_id}/analyze",
    response_model=RepositoryOut,
)
def analyze_repository_endpoint(
    repository_id: int,
    background_tasks: BackgroundTasks,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    current_user = get_current_user(db, credentials.credentials)
    return start_repository_analysis(db, repository_id, current_user.id, background_tasks)
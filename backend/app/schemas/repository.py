from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.models.repository import RepositoryStatus, SourceType


# Fields every repo schema shares.
class RepositoryBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)


# What the user sends us when registering a new repo.
class RepositoryCreate(RepositoryBase):
    source_type: SourceType
    source_url: str | None = None  # only needed if source_type is 'git'

    # Extra check: if it's a git repo, source_url must be filled in.
    @model_validator(mode="after")
    def validate_source_url(self):
        if self.source_type == SourceType.GIT and not self.source_url:
            raise ValueError("source_url is required when source_type is 'git'")
        if self.source_type == SourceType.UPLOAD and self.source_url:
            raise ValueError("source_url must not be set when source_type is 'upload'")
        return self


# What we send back to the user (a full repo record).
class RepositoryOut(RepositoryBase):
    id: int
    owner_id: int
    source_type: SourceType
    source_url: str | None
    storage_path: str | None
    status: RepositoryStatus
    error_message: str | None
    total_files: int | None
    total_directories: int | None
    total_size_bytes: int | None
    language_breakdown: dict[str, int] | None
    key_files: list[str] | None
    scan_completed_at: datetime | None
    analyzed_files_count: int
    failed_files_count: int
    skipped_files_count: int
    repo_summary: str | None
    created_at: datetime
    updated_at: datetime

    # Lets Pydantic read this straight from a SQLAlchemy object.
    model_config = ConfigDict(from_attributes=True)


# Small response for the status endpoint - just what a client needs to
# poll progress, without the full repo record every few seconds.
class RepositoryStatusOut(BaseModel):
    id: int
    status: RepositoryStatus
    error_message: str | None
    total_files: int | None
    analyzed_files_count: int
    failed_files_count: int
    skipped_files_count: int
    embedded_file_count: int
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
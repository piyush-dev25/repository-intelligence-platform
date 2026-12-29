from datetime import datetime, timezone
from enum import Enum as PyEnum
from sqlalchemy import DateTime, Enum, ForeignKey, String, Text, JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.db.database import Base
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models.file_knowledge import FileKnowledge


# The two ways a repo can enter the system: a git URL, or an uploaded file.
class SourceType(str, PyEnum):
    GIT = "git"
    UPLOAD = "upload"


# Where a repo currently sits in the pipeline: upload -> scan -> embed -> ready.
class RepositoryStatus(str, PyEnum):
    PENDING = "pending"        # registered, no files yet
    INGESTED = "ingested"      # files are on disk (uploaded/cloned), not scanned
    SCANNING = "scanning"      # actively being scanned right now
    SCANNED = "scanned"        # structural scan complete, not embedded yet
    ANALYZING = "analyzing"    # actively extracting structure + generating summaries~
    ANALYZED = "analyzed"      # structural extraction + summaries done, not embedded yet
    PAUSED = "paused"          # daily LLM quota hit mid-analysis - re-run analysis later to resume
    EMBEDDING = "embedding"    # actively generating embeddings
    READY = "ready"            # fully processed, safe to query
    FAILED = "failed"          # something went wrong (see error_message)

class Repository(Base):
    __tablename__ = "repositories"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)

    # Links this repo to the user who added it. Points at users.id.
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)

    name: Mapped[str] = mapped_column(String(255))

    # How this repo got in: 'git' or 'upload'. Only one ever applies.
    source_type: Mapped[SourceType] = mapped_column(
        Enum(SourceType, name="source_type"),
    )

    # Only set when source_type is 'git'. Null for uploads.
    source_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)

    # Where the repo's files actually live once downloaded/unpacked.
    # Null at first — this gets filled in by a later pipeline step.
    storage_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    # Current pipeline stage. Starts at 'pending' the moment the row is created.
    status: Mapped[RepositoryStatus] = mapped_column(
        Enum(RepositoryStatus, name="repository_status"),
        default=RepositoryStatus.PENDING,
    )

    # Human-readable reason if status becomes 'failed'.
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

    # --- Scan results (filled in once scanning completes) ---
    total_files: Mapped[int | None] = mapped_column(nullable=True)
    total_directories: Mapped[int | None] = mapped_column(nullable=True)
    total_size_bytes: Mapped[int | None] = mapped_column(nullable=True)

    # e.g. {".py": 142, ".ts": 98} - counts per file extension
    language_breakdown: Mapped[dict[str, int] | None] = mapped_column(JSON, nullable=True)

    # e.g. ["README.md", "package.json"] - notable files found
    key_files: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)

    scan_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # Auto-updates every time the row changes, thanks to onupdate.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # --- Analysis results (Phase 4 - filled in once analysis completes) ---
    analyzed_files_count: Mapped[int] = mapped_column(default=0)
    failed_files_count: Mapped[int] = mapped_column(default=0)
    skipped_files_count: Mapped[int] = mapped_column(default=0)
    # Files whose code chunks are up to date in Qdrant, i.e. searchable.
    embedded_file_count: Mapped[int] = mapped_column(default=0)

    # --- Repo-level summary (Phase 4 - generated once file analysis completes) ---
    repo_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

class RepositoryFile(Base):
    __tablename__ = "repository_files"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)

    repository_id: Mapped[int] = mapped_column(
        ForeignKey("repositories.id"), index=True,
    )

    path: Mapped[str] = mapped_column(String(1024))
    extension: Mapped[str | None] = mapped_column(String(50), nullable=True)
    size_bytes: Mapped[int] = mapped_column()

    # Fingerprint of the file's content, used to detect whether a file
    # actually changed since its last scan - lets us skip re-summarizing
    # (Phase 4) unchanged files on a re-scan.
    content_hash: Mapped[str] = mapped_column(String(64))

    # A file may not have knowledge yet if it hasn't been analyzed
    # (Phase 4) - hence the | None, unlike the FileKnowledge side which
    # always has a file.
    knowledge: Mapped["FileKnowledge | None"] = relationship(back_populates="repository_file")
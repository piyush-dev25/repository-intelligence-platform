from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column
from app.db.database import Base


# The three kinds of edge a resolved import can become.
EDGE_INTERNAL = "internal"      # points at another file in the same repo
EDGE_EXTERNAL = "external"      # a package / library / CDN host outside the repo
EDGE_UNRESOLVED = "unresolved"  # looks internal (relative path, alias) but no file matched


# One edge in a repo's dependency graph: "source file imports X", where X
# is either another file in the repo (internal), an outside package
# (external), or something that couldn't be matched (unresolved).
#
# Deliberately has NO relationship() attributes: that way SQLAlchemy never
# tries to manage these rows when a file or repo is deleted, and Postgres's
# ON DELETE CASCADE on the foreign keys removes them instead.
class FileDependency(Base):
    __tablename__ = "file_dependencies"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)

    repository_id: Mapped[int] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"), index=True,
    )

    # The file that contains the import statement.
    source_file_id: Mapped[int] = mapped_column(
        ForeignKey("repository_files.id", ondelete="CASCADE"), index=True,
    )

    # The file being imported - only set for internal edges.
    target_file_id: Mapped[int | None] = mapped_column(
        ForeignKey("repository_files.id", ondelete="CASCADE"), nullable=True, index=True,
    )

    # "internal" | "external" | "unresolved" - a plain string, not a Postgres enum.
    kind: Mapped[str] = mapped_column(String(20))

    # Only set for external edges, e.g. "react", "@mui/material", "os", "cdn.example.com".
    external_name: Mapped[str | None] = mapped_column(String(512), nullable=True)

    # The module text exactly as written in the import, e.g. "../lib/thing".
    raw_module: Mapped[str] = mapped_column(String(2048))

    # Line of the (first) import statement that produced this edge.
    line: Mapped[int] = mapped_column()

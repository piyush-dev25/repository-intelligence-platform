from typing import Literal

from pydantic import BaseModel

from app.models.repository import RepositoryStatus


# One file in the repo, drawn as a node in the graph.
class FileNodeOut(BaseModel):
    id: str  # "file:<file_id>"
    type: Literal["file"] = "file"
    path: str
    name: str
    folder: str  # "" for a file at the repo root
    language: str | None  # None when the file has no extracted structure (e.g. logo.svg)
    dependencies_count: int  # distinct repo files this file imports
    dependents_count: int  # distinct repo files that import this file


# One outside package / library, shared by every file that imports it.
class ExternalNodeOut(BaseModel):
    id: str  # "ext:<external_name>"
    type: Literal["external"] = "external"
    name: str
    dependents_count: int


# One arrow in the graph: "source imports target". Both always exist in nodes.
class GraphEdgeOut(BaseModel):
    id: str  # "edge:<edge_id>"
    source: str
    target: str
    kind: Literal["internal", "external"]
    line: int


# An import that looks like it points inside the repo but matched no file.
# Kept out of edges, because there is no target node to draw it to.
class UnresolvedImportOut(BaseModel):
    source: str
    path: str
    raw_module: str
    line: int


# The whole dependency graph of a repo, ready for React Flow to draw.
class RepositoryGraphOut(BaseModel):
    repository_id: int
    status: RepositoryStatus
    nodes: list[FileNodeOut | ExternalNodeOut]
    edges: list[GraphEdgeOut]
    unresolved: list[UnresolvedImportOut]

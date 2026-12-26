"""Reads a repo's saved dependency graph and shapes it for the frontend.

Read-only: building and saving the graph lives in graph_service.py.
"""
import posixpath
from collections import defaultdict

from sqlalchemy.orm import Session

from app.data_access.file_dependency_data_access import get_dependencies_by_repository
from app.data_access.file_knowledge_data_access import get_knowledge_with_files_by_repository
from app.data_access.repository_file_data_access import get_imported_files_without_knowledge
from app.models.file_dependency import EDGE_EXTERNAL, EDGE_INTERNAL, EDGE_UNRESOLVED
from app.models.repository import Repository, RepositoryFile
from app.schemas.graph import (
    ExternalNodeOut,
    FileNodeOut,
    GraphEdgeOut,
    RepositoryGraphOut,
    UnresolvedImportOut,
)


# Node ids carry a prefix so a file and a package can never share an id.
def _file_node_id(file_id: int) -> str:
    return f"file:{file_id}"


def _external_node_id(name: str) -> str:
    return f"ext:{name}"


# Collects every file that gets a node, as file id -> (file, language):
# all files with knowledge, plus files that are imported but have none
# (e.g. logo.svg), which get language None.
def _load_graph_files(db: Session, repository_id: int) -> dict[int, tuple[RepositoryFile, str | None]]:
    graph_files: dict[int, tuple[RepositoryFile, str | None]] = {
        file.id: (file, knowledge.language)
        for file, knowledge in get_knowledge_with_files_by_repository(db, repository_id)
    }
    for file in get_imported_files_without_knowledge(db, repository_id):
        graph_files.setdefault(file.id, (file, None))
    return graph_files


# Builds the full graph response for one repo. Counts are kept as sets of
# file ids, so importing the same file twice still counts once. An edge
# whose file isn't in the node list is skipped: the queries run one after
# another, so a re-scan in between could remove a file, and a dangling edge
# would break the frontend.
def build_graph_view(db: Session, repository: Repository) -> RepositoryGraphOut:
    dependencies = get_dependencies_by_repository(db, repository.id)
    graph_files = _load_graph_files(db, repository.id)

    edges: list[GraphEdgeOut] = []
    unresolved: list[UnresolvedImportOut] = []
    imported_by_file: dict[int, set[int]] = defaultdict(set)      # file -> files it imports
    importers_of_file: dict[int, set[int]] = defaultdict(set)     # file -> files importing it
    importers_of_external: dict[str, set[int]] = defaultdict(set)  # package -> files importing it

    for dependency in sorted(dependencies, key=lambda d: d.id):
        source_id = dependency.source_file_id
        if source_id not in graph_files:
            continue

        if dependency.kind == EDGE_UNRESOLVED:
            unresolved.append(UnresolvedImportOut(
                source=_file_node_id(source_id),
                path=graph_files[source_id][0].path,
                raw_module=dependency.raw_module,
                line=dependency.line,
            ))
            continue

        if dependency.kind == EDGE_INTERNAL:
            target_id = dependency.target_file_id
            if target_id not in graph_files:
                continue
            imported_by_file[source_id].add(target_id)
            importers_of_file[target_id].add(source_id)
            target = _file_node_id(target_id)
        elif dependency.kind == EDGE_EXTERNAL:
            importers_of_external[dependency.external_name].add(source_id)
            target = _external_node_id(dependency.external_name)
        else:
            continue

        edges.append(GraphEdgeOut(
            id=f"edge:{dependency.id}",
            source=_file_node_id(source_id),
            target=target,
            kind=dependency.kind,
            line=dependency.line,
        ))

    file_nodes = [
        FileNodeOut(
            id=_file_node_id(file.id),
            path=file.path,
            name=posixpath.basename(file.path),
            folder=posixpath.dirname(file.path),
            language=language,
            dependencies_count=len(imported_by_file[file.id]),
            dependents_count=len(importers_of_file[file.id]),
        )
        for file, language in sorted(graph_files.values(), key=lambda pair: pair[0].path)
    ]
    external_nodes = [
        ExternalNodeOut(id=_external_node_id(name), name=name, dependents_count=len(importers))
        for name, importers in sorted(importers_of_external.items())
    ]

    return RepositoryGraphOut(
        repository_id=repository.id,
        status=repository.status,
        nodes=file_nodes + external_nodes,
        edges=edges,
        unresolved=unresolved,
    )

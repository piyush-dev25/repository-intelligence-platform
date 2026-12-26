"""Pass 2 of analysis: builds and saves a repo's dependency graph (no LLM)."""
from pathlib import Path

from sqlalchemy.orm import Session

from app.data_access.file_dependency_data_access import replace_repository_dependencies
from app.data_access.file_knowledge_data_access import get_knowledge_with_files_by_repository
from app.models.file_dependency import EDGE_INTERNAL, FileDependency
from app.models.repository import Repository, RepositoryFile
from app.services.graph.alias_loader import load_alias_rules
from app.services.graph.resolver import AliasRule, resolve_import


# Rebuilds the repo's whole dependency graph from the imports saved in
# Pass 1: resolves every import of every file and replaces the old edges
# with the new ones. A file that fails to resolve is logged and skipped;
# rows still holding pre-5.3 raw-string imports are skipped too (they
# refresh on the next analysis). Returns how many edges were saved.
def build_dependency_graph(db: Session, repository: Repository, files: list[RepositoryFile]) -> int:
    repo_files = {f.path for f in files}
    id_by_path = {f.path: f.id for f in files}
    alias_rules = load_alias_rules(Path(repository.storage_path))

    edges: list[FileDependency] = []
    for repository_file, knowledge in get_knowledge_with_files_by_repository(db, repository.id):
        imports = knowledge.imports or []
        if not imports:
            continue
        if any(not isinstance(imp, dict) for imp in imports):
            print(f"Skipping graph for {repository_file.path}: imports are in the old format (re-run analysis)")
            continue
        try:
            edges.extend(_edges_for_file(
                repository.id, repository_file, knowledge.language, imports,
                repo_files, id_by_path, alias_rules,
            ))
        except Exception as e:
            print(f"Failed to resolve imports for {repository_file.path}: {e}")

    replace_repository_dependencies(db, repository.id, edges)
    return len(edges)


# Resolves one file's imports into edge rows. Drops links from a file to
# itself, and keeps just one edge per (kind, target) - the first one, i.e.
# the lowest line, since imports arrive in line order.
def _edges_for_file(
    repository_id: int,
    repository_file: RepositoryFile,
    language: str,
    imports: list[dict],
    repo_files: set[str],
    id_by_path: dict[str, int],
    alias_rules: list[AliasRule],
) -> list[FileDependency]:
    edges: list[FileDependency] = []
    seen: set[tuple] = set()

    for imp in imports:
        for resolved in resolve_import(repository_file.path, language, imp, repo_files, alias_rules):
            target_file_id = id_by_path[resolved.target_path] if resolved.kind == EDGE_INTERNAL else None
            if target_file_id is not None and target_file_id == repository_file.id:
                continue  # self-link

            key = (resolved.kind, target_file_id or resolved.external_name or imp["module"])
            if key in seen:
                continue
            seen.add(key)

            edges.append(FileDependency(
                repository_id=repository_id,
                source_file_id=repository_file.id,
                target_file_id=target_file_id,
                kind=resolved.kind,
                external_name=resolved.external_name,
                raw_module=imp["module"],
                line=imp["line"],
            ))
    return edges

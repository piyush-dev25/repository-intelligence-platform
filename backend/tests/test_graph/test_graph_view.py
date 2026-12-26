from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import repository as repository_api
from app.models.repository import RepositoryStatus
from app.services import repository_service
from app.services.graph import graph_view_service


# Shorthand for a fake RepositoryFile row.
def make_file(file_id, path):
    return SimpleNamespace(id=file_id, path=path)


# Shorthands for fake FileDependency rows, one per edge kind.
def internal(edge_id, source, target, line=1):
    return SimpleNamespace(
        id=edge_id, source_file_id=source, target_file_id=target,
        kind="internal", external_name=None, raw_module="./x", line=line,
    )


def external(edge_id, source, name, line=1):
    return SimpleNamespace(
        id=edge_id, source_file_id=source, target_file_id=None,
        kind="external", external_name=name, raw_module=name, line=line,
    )


def unresolved(edge_id, source, raw_module, line=1):
    return SimpleNamespace(
        id=edge_id, source_file_id=source, target_file_id=None,
        kind="unresolved", external_name=None, raw_module=raw_module, line=line,
    )


# Runs build_graph_view() with the three queries replaced by fake rows and
# returns the response as plain JSON-style data.
#   analyzed: (file, language) pairs that have a FileKnowledge row
#   imported_only: imported files without knowledge
@pytest.fixture
def view_graph(monkeypatch):
    def run(analyzed=(), imported_only=(), edges=(), status=RepositoryStatus.ANALYZED):
        rows = [(file, SimpleNamespace(language=language)) for file, language in analyzed]
        monkeypatch.setattr(graph_view_service, "get_knowledge_with_files_by_repository", lambda db, rid: rows)
        monkeypatch.setattr(graph_view_service, "get_imported_files_without_knowledge", lambda db, rid: list(imported_only))
        monkeypatch.setattr(graph_view_service, "get_dependencies_by_repository", lambda db, rid: list(edges))

        repository = SimpleNamespace(id=7, status=status)
        return graph_view_service.build_graph_view(None, repository).model_dump(mode="json")

    return run


# Indexes the response's nodes by id, for easy lookups.
def nodes_by_id(graph):
    return {node["id"]: node for node in graph["nodes"]}


def test_files_without_edges_still_appear(view_graph):
    graph = view_graph(analyzed=[(make_file(1, "src/lonely.py"), "python")])

    assert graph["nodes"] == [{
        "id": "file:1", "type": "file", "path": "src/lonely.py", "name": "lonely.py",
        "folder": "src", "language": "python", "dependencies_count": 0, "dependents_count": 0,
    }]
    assert graph["edges"] == []


def test_imported_non_code_file_appears_with_null_language(view_graph):
    graph = view_graph(
        analyzed=[(make_file(1, "app.js"), "javascript")],
        imported_only=[make_file(2, "logo.svg")],
        edges=[internal(1, 1, 2, line=4)],
    )

    logo = nodes_by_id(graph)["file:2"]
    assert logo["language"] is None
    assert logo["dependents_count"] == 1
    assert graph["edges"] == [
        {"id": "edge:1", "source": "file:1", "target": "file:2", "kind": "internal", "line": 4},
    ]


# The filtering itself happens in SQL (get_imported_files_without_knowledge);
# this checks the service adds no file nodes beyond what the queries return.
def test_non_code_file_nobody_imports_is_left_out(view_graph):
    graph = view_graph(
        analyzed=[(make_file(1, "app.js"), "javascript")],
        imported_only=[make_file(2, "logo.svg")],  # README.md (id 3) is not returned
        edges=[internal(1, 1, 2)],
    )

    assert [node["path"] for node in graph["nodes"]] == ["app.js", "logo.svg"]


def test_external_node_is_shared(view_graph):
    graph = view_graph(
        analyzed=[(make_file(1, "a.js"), "javascript"), (make_file(2, "b.js"), "javascript")],
        edges=[external(1, 1, "react"), external(2, 2, "react"), external(3, 2, "lodash")],
    )

    externals = [node for node in graph["nodes"] if node["type"] == "external"]
    assert externals == [
        {"id": "ext:lodash", "type": "external", "name": "lodash", "dependents_count": 1},
        {"id": "ext:react", "type": "external", "name": "react", "dependents_count": 2},
    ]
    assert [edge["target"] for edge in graph["edges"]] == ["ext:react", "ext:react", "ext:lodash"]


def test_file_counts_are_distinct_and_ignore_externals(view_graph):
    graph = view_graph(
        analyzed=[(make_file(i, f"{name}.py"), "python") for i, name in enumerate("abc", start=1)],
        edges=[
            internal(1, 1, 2),
            internal(2, 1, 2, line=9),  # same pair again -> still counts once
            internal(3, 1, 3),
            internal(4, 2, 3),
            external(5, 1, "os"),
            external(6, 3, "os"),
        ],
    )

    counts = {
        node["path"]: (node["dependencies_count"], node["dependents_count"])
        for node in graph["nodes"] if node["type"] == "file"
    }
    assert counts == {"a.py": (2, 0), "b.py": (1, 1), "c.py": (0, 2)}


def test_unresolved_imports_are_listed_separately(view_graph):
    graph = view_graph(
        analyzed=[(make_file(1, "src/app.js"), "javascript")],
        edges=[unresolved(1, 1, "./missing", line=3)],
    )

    assert graph["unresolved"] == [
        {"source": "file:1", "path": "src/app.js", "raw_module": "./missing", "line": 3},
    ]
    assert graph["edges"] == []
    assert list(nodes_by_id(graph)) == ["file:1"]
    assert graph["nodes"][0]["dependencies_count"] == 0


def test_no_dangling_edges(view_graph):
    graph = view_graph(
        analyzed=[(make_file(1, "a.py"), "python"), (make_file(2, "b.py"), "python")],
        edges=[
            internal(1, 1, 2),
            internal(2, 1, 99),       # target file is gone
            internal(3, 98, 2),       # source file is gone
            external(4, 98, "os"),    # source file is gone
            unresolved(5, 98, "./x"),  # source file is gone
            external(6, 2, "json"),
        ],
    )

    nodes = nodes_by_id(graph)
    assert [edge["id"] for edge in graph["edges"]] == ["edge:1", "edge:6"]
    assert all(edge["source"] in nodes and edge["target"] in nodes for edge in graph["edges"])
    assert graph["unresolved"] == []
    # Dropped edges don't affect counts, and leave no stray external node.
    assert nodes["file:1"]["dependencies_count"] == 1
    assert nodes["file:2"]["dependents_count"] == 1
    assert "ext:os" not in nodes


@pytest.mark.parametrize("status", [RepositoryStatus.PENDING, RepositoryStatus.ANALYZING])
def test_empty_graph_returns_status(view_graph, status):
    assert view_graph(status=status) == {
        "repository_id": 7, "status": status.value, "nodes": [], "edges": [], "unresolved": [],
    }


def test_order_is_stable_and_folders_are_correct(view_graph):
    graph = view_graph(
        analyzed=[(make_file(1, "src/lib/z.js"), "javascript"), (make_file(2, "main.js"), "javascript")],
        imported_only=[make_file(3, "assets/logo.svg")],
        edges=[
            external(12, 1, "zod"), unresolved(11, 1, "./b"), internal(9, 1, 3),
            unresolved(4, 2, "./a"), external(2, 2, "axios"),
        ],
    )

    assert [node["id"] for node in graph["nodes"]] == ["file:3", "file:2", "file:1", "ext:axios", "ext:zod"]
    # Numeric order: 9 before 12, which plain text sorting would get wrong.
    assert [edge["id"] for edge in graph["edges"]] == ["edge:2", "edge:9", "edge:12"]
    assert [item["raw_module"] for item in graph["unresolved"]] == ["./a", "./b"]
    assert [(n["folder"], n["name"]) for n in graph["nodes"] if n["type"] == "file"] == [
        ("assets", "logo.svg"), ("", "main.js"), ("src/lib", "z.js"),
    ]


def test_route_hides_other_users_repos(monkeypatch):
    repo = SimpleNamespace(id=7, owner_id=1, status=RepositoryStatus.ANALYZED)
    monkeypatch.setattr(repository_service, "get_repository_by_id", lambda db, rid: repo)
    monkeypatch.setattr(repository_api, "get_current_user", lambda db, token: SimpleNamespace(id=2))
    monkeypatch.setattr(repository_api, "build_graph_view", lambda db, r: pytest.fail("graph was built"))

    with pytest.raises(HTTPException) as exc_info:
        repository_api.get_repository_graph(7, SimpleNamespace(credentials="token"), None)

    assert exc_info.value.status_code == 404

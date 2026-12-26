from types import SimpleNamespace

import pytest

from app.services.graph import graph_service


# Shorthand for one import entry, in the shape the extractors produce.
def imp(module, names=(), is_relative=False, line=1):
    return {"module": module, "names": list(names), "is_relative": is_relative, "line": line}


# Runs build_dependency_graph() over fake files/knowledge with every DB and
# disk touchpoint replaced. `knowledge` maps path -> (language, imports).
# Returns the edges that would have been saved, and the repo id they were
# saved for.
@pytest.fixture
def run_graph(monkeypatch):
    def run(all_paths: list[str], knowledge: dict[str, tuple[str, list]]):
        files = [SimpleNamespace(id=i, path=p) for i, p in enumerate(all_paths, start=1)]
        by_path = {f.path: f for f in files}
        rows = [
            (by_path[path], SimpleNamespace(language=language, imports=imports))
            for path, (language, imports) in knowledge.items()
        ]
        saved = {}

        def fake_replace(db, repository_id, edges):
            saved["calls"] = saved.get("calls", 0) + 1
            saved["repository_id"] = repository_id
            saved["edges"] = edges

        monkeypatch.setattr(graph_service, "get_knowledge_with_files_by_repository", lambda db, rid: rows)
        monkeypatch.setattr(graph_service, "replace_repository_dependencies", fake_replace)
        monkeypatch.setattr(graph_service, "load_alias_rules", lambda root: [])

        repository = SimpleNamespace(id=7, storage_path="unused")
        count = graph_service.build_dependency_graph(None, repository, files)
        assert count == len(saved["edges"])
        return saved, by_path

    return run


# Turns saved edge rows into comparable tuples.
def summarize(edges):
    return [(e.source_file_id, e.kind, e.target_file_id, e.external_name, e.raw_module, e.line) for e in edges]


def test_dedupe_keeps_first_line_and_distinct_targets(run_graph):
    saved, by_path = run_graph(
        ["a.py", "b.py"],
        {"a.py": ("python", [
            imp("b", line=1),
            imp("os", line=2),
            imp("b", line=5),        # duplicate internal -> dropped
            imp("os.path", line=6),  # same external "os" -> dropped
            imp("json", line=7),     # different external -> kept
        ])},
    )
    a, b = by_path["a.py"].id, by_path["b.py"].id
    assert summarize(saved["edges"]) == [
        (a, "internal", b, None, "b", 1),
        (a, "external", None, "os", "os", 2),
        (a, "external", None, "json", "json", 7),
    ]


def test_self_link_dropped(run_graph):
    saved, by_path = run_graph(
        ["pkg/__init__.py", "pkg/mod.py"],
        # `from . import Thing` inside pkg/__init__.py resolves to itself.
        {"pkg/__init__.py": ("python", [imp(".", ["Thing"], True), imp(".", ["mod"], True, line=2)])},
    )
    assert summarize(saved["edges"]) == [
        (by_path["pkg/__init__.py"].id, "internal", by_path["pkg/mod.py"].id, None, ".", 2),
    ]


def test_one_file_failing_does_not_stop_others(run_graph, monkeypatch):
    real_resolve = graph_service.resolve_import

    def flaky_resolve(importing_path, *args):
        if importing_path == "bad.js":
            raise RuntimeError("boom")
        return real_resolve(importing_path, *args)

    monkeypatch.setattr(graph_service, "resolve_import", flaky_resolve)
    saved, by_path = run_graph(
        ["bad.js", "good.js", "lib.js"],
        {
            "bad.js": ("javascript", [imp("./lib", is_relative=True)]),
            "good.js": ("javascript", [imp("./lib", is_relative=True)]),
        },
    )
    assert summarize(saved["edges"]) == [
        (by_path["good.js"].id, "internal", by_path["lib.js"].id, None, "./lib", 1),
    ]


def test_old_string_imports_are_skipped(run_graph):
    saved, by_path = run_graph(
        ["old.py", "new.py"],
        {
            "old.py": ("python", ["import os", "import sys"]),  # pre-5.3 raw strings
            "new.py": ("python", [imp("os")]),
        },
    )
    assert summarize(saved["edges"]) == [(by_path["new.py"].id, "external", None, "os", "os", 1)]


def test_unresolved_edges_dedupe_on_raw_module_and_replace_called_once(run_graph):
    saved, by_path = run_graph(
        ["app.js"],
        {"app.js": ("javascript", [
            imp("./missing", is_relative=True, line=1),
            imp("./other", is_relative=True, line=2),
            imp("./missing", is_relative=True, line=3),
        ])},
    )
    app = by_path["app.js"].id
    assert summarize(saved["edges"]) == [
        (app, "unresolved", None, None, "./missing", 1),
        (app, "unresolved", None, None, "./other", 2),
    ]
    assert saved["calls"] == 1
    assert saved["repository_id"] == 7
    assert all(e.repository_id == 7 for e in saved["edges"])

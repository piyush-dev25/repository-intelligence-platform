"""Turns one structured import into graph targets.

PURE: no database, no disk. Everything it needs (the repo's file list, the
alias rules) is passed in, which makes every rule easy to unit-test.

All paths are repo-relative POSIX strings, the same as RepositoryFile.path
(e.g. "app/services/llm_service.py"; a file at the root is just "main.py").
"""
import posixpath
import sys
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.models.file_dependency import EDGE_EXTERNAL, EDGE_INTERNAL, EDGE_UNRESOLVED


# One tsconfig/jsconfig path alias, e.g. "@/*" -> ["./src/*"] in a config
# at the repo root becomes AliasRule(base_dir="", prefix="@/", target_dir="src").
# base_dir is the folder holding the config - the rule only applies to files
# inside it ("" = repo root, applies everywhere).
@dataclass(frozen=True)
class AliasRule:
    base_dir: str
    prefix: str
    target_dir: str


# One place an import points to. Exactly one of target_path / external_name
# is set, depending on kind (neither for "unresolved").
@dataclass(frozen=True)
class ResolvedImport:
    kind: str
    target_path: str | None = None
    external_name: str | None = None


JS_LANGUAGES = {"javascript", "typescript", "tsx"}
WEB_LANGUAGES = {"html", "css"}
JS_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx")


# Entry point: resolves one import from one file. Returns a list because a
# single Python from-import can point at several files; [] means "ignore
# this import" (e.g. a data: URL, or a language we don't resolve).
def resolve_import(
    importing_path: str,
    language: str,
    imp: dict,
    repo_files: set[str],
    alias_rules: list[AliasRule],
) -> list[ResolvedImport]:
    module = imp["module"]
    if language == "python":
        return _resolve_python(importing_path, module, imp.get("names") or [], repo_files)
    if language in JS_LANGUAGES:
        return _resolve_js(importing_path, module, repo_files, alias_rules)
    if language in WEB_LANGUAGES:
        return _resolve_web(importing_path, language, module, repo_files)
    return []


# ---------------------------------------------------------------- shared

# The folder a repo-relative file lives in ("" for a file at the root).
def _folder_of(path: str) -> str:
    return posixpath.dirname(path)


# Joins a relative path onto a folder and cleans up "." / ".." parts.
# Returns None if the result would climb above the repo root, because such
# a path can never be a file in this repo.
def _join_and_normalize(base_dir: str, relative: str) -> str | None:
    joined = posixpath.normpath(posixpath.join(base_dir, relative))
    if joined == ".." or joined.startswith("../"):
        return None
    return "" if joined == "." else joined


# Shorthand constructors so the language helpers read cleanly.
def _internal(path: str) -> ResolvedImport:
    return ResolvedImport(kind=EDGE_INTERNAL, target_path=path)


def _external(name: str) -> ResolvedImport:
    return ResolvedImport(kind=EDGE_EXTERNAL, external_name=name)


def _unresolved() -> ResolvedImport:
    return ResolvedImport(kind=EDGE_UNRESOLVED)


# ---------------------------------------------------------------- python

# Python imports. `module` keeps its leading dots for relative imports
# (".", "..models"). For `from pkg import a, b`, each name is first tried as
# a submodule file (pkg/a.py); names that aren't submodules fall back to
# pkg itself - one result for pkg, not one per name.
def _resolve_python(importing_path: str, module: str, names: list[str], repo_files: set[str]) -> list[ResolvedImport]:
    is_relative = module.startswith(".")

    if not is_relative:
        # Standard-library modules are never repo files, even if the repo
        # happens to contain e.g. app/utils/logging.py - skip the search.
        first_segment = module.split(".")[0]
        if first_segment in sys.stdlib_module_names:
            return [_external(first_segment)]

    # Finds the file for a dotted module path (relative or absolute).
    def find(dotted: str) -> str | None:
        if is_relative:
            return _find_python_relative(importing_path, dotted, repo_files)
        return _find_python_absolute(importing_path, dotted, repo_files)

    results: list[ResolvedImport] = []
    seen: set[str] = set()
    needs_package_itself = not names  # plain `import x` -> resolve x

    for name in names:
        if name == "*":
            needs_package_itself = True
            continue
        # "." + "sibling" -> ".sibling"; "..models" + "User" -> "..models.User"; "pkg" + "a" -> "pkg.a"
        submodule = module + name if module.endswith(".") else f"{module}.{name}"
        path = find(submodule)
        if path is not None:
            if path not in seen:
                seen.add(path)
                results.append(_internal(path))
        else:
            needs_package_itself = True

    if needs_package_itself:
        path = find(module)
        if path is not None:
            if path not in seen:
                results.append(_internal(path))
        elif not results:
            # Nothing at all matched. (If some names DID resolve as
            # submodules, the package is a folder with no __init__.py -
            # those submodule edges are enough, so we add nothing here.)
            if is_relative:
                results.append(_unresolved())
            else:
                results.append(_external(module.split(".")[0]))

    return results


# The two files a dotted Python path can live in: a/b.py or a/b/__init__.py.
def _python_candidates(base: str) -> list[str]:
    if base == "":
        return ["__init__.py"]
    return [f"{base}.py", f"{base}/__init__.py"]


# Relative import: each leading dot is a level (1 = the importing file's
# own folder, every extra dot = one folder up); the rest is a dotted path.
def _find_python_relative(importing_path: str, dotted: str, repo_files: set[str]) -> str | None:
    rest = dotted.lstrip(".")
    levels = len(dotted) - len(rest)
    climb = "/".join([".."] * (levels - 1))
    base = _join_and_normalize(_folder_of(importing_path), posixpath.join(climb, rest.replace(".", "/")))
    if base is None:
        return None  # climbed above the repo root
    # Bare dots ("from . import x" falling back to the package itself) mean
    # the folder's own __init__.py - never a same-named .py one level up.
    candidates = [posixpath.join(base, "__init__.py")] if rest == "" else _python_candidates(base)
    for candidate in candidates:
        if candidate in repo_files:
            return candidate
    return None


# Absolute import: the repo's top-level package may sit in a subfolder
# (e.g. backend/app/...), so match any file whose path ENDS with a/b/c.py
# or a/b/c/__init__.py on whole path segments (so "myapp/" never matches
# "app."). Several matches -> the one sharing the most leading folders with
# the importing file; ties -> shortest path, then alphabetical.
def _find_python_absolute(importing_path: str, dotted: str, repo_files: set[str]) -> str | None:
    suffixes = _python_candidates(dotted.replace(".", "/"))
    matches = [
        path for path in repo_files
        if any(path == suffix or path.endswith("/" + suffix) for suffix in suffixes)
    ]
    if not matches:
        return None

    importing_parts = _folder_of(importing_path).split("/")

    # Sort key: most shared leading folders first, then shortest, then A-Z.
    def rank(path: str) -> tuple[int, int, str]:
        shared = 0
        for a, b in zip(importing_parts, _folder_of(path).split("/")):
            if a != b or a == "":
                break
            shared += 1
        return (-shared, len(path), path)

    return min(matches, key=rank)


# ---------------------------------------------------------------- js / ts

# JS/TS/TSX imports: relative ("./x", "../x", and bare "." / ".."), from the
# repo root ("/x"), via a tsconfig alias ("@/x"), or else an outside package.
# Decided from the module text, not the extractor's is_relative flag.
def _resolve_js(importing_path: str, module: str, repo_files: set[str], alias_rules: list[AliasRule]) -> list[ResolvedImport]:
    if module in (".", ".."):
        module += "/"

    if module.startswith("./") or module.startswith("../"):
        base = _join_and_normalize(_folder_of(importing_path), module)
    elif module.startswith("/"):
        base = _join_and_normalize("", module.lstrip("/"))
    else:
        rule = _matching_alias(importing_path, module, alias_rules)
        if rule is None:
            return [_external(_js_external_name(module))]
        base = _join_and_normalize(rule.target_dir, module[len(rule.prefix):])

    path = _guess_js_file(base, repo_files) if base is not None else None
    return [_internal(path)] if path is not None else [_unresolved()]


# Tries the file names a JS import path can mean, in order: the exact
# path, then path + .ts/.tsx/.js/.jsx, then path/index + each. First hit wins.
def _guess_js_file(base: str, repo_files: set[str]) -> str | None:
    if base and base in repo_files:
        return base
    for ext in JS_EXTENSIONS:
        if base and f"{base}{ext}" in repo_files:
            return f"{base}{ext}"
    index_base = posixpath.join(base, "index") if base else "index"
    for ext in JS_EXTENSIONS:
        if f"{index_base}{ext}" in repo_files:
            return f"{index_base}{ext}"
    return None


# Picks the alias rule for this import: only rules whose config folder
# contains the importing file (or that sit at the root) count; the longest
# matching prefix wins, and on a tie the nearest (deepest) config wins.
def _matching_alias(importing_path: str, module: str, alias_rules: list[AliasRule]) -> AliasRule | None:
    candidates = [
        rule for rule in alias_rules
        if module.startswith(rule.prefix)
        and (rule.base_dir == "" or importing_path.startswith(rule.base_dir + "/"))
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda rule: (len(rule.prefix), len(rule.base_dir)))


# Package name for an outside JS import: "react/dom" -> "react",
# "@mui/material/Button" -> "@mui/material", "node:fs" -> "fs".
def _js_external_name(module: str) -> str:
    if module.startswith("node:"):
        module = module[len("node:"):]
    parts = module.split("/")
    if module.startswith("@") and len(parts) >= 2:
        return "/".join(parts[:2])
    return parts[0]


# ---------------------------------------------------------------- html / css

# HTML <script src>/<link href> and CSS @import: URLs become external nodes
# named by their host, data: URLs are ignored, everything else is a path
# relative to the importing file ("/x" = from the web root, see
# _find_web_root_path), exact match only. A CSS import that matches no file
# and doesn't look like one ("tailwindcss/base") is an outside package.
def _resolve_web(importing_path: str, language: str, module: str, repo_files: set[str]) -> list[ResolvedImport]:
    cleaned = module.split("#", 1)[0].split("?", 1)[0].strip()
    if not cleaned or cleaned.lower().startswith("data:"):
        return []

    lowered = cleaned.lower()
    if lowered.startswith(("http://", "https://", "//")):
        host = urlsplit(cleaned).hostname
        return [_external(host)] if host else [_unresolved()]

    if cleaned.startswith("/"):
        path = _find_web_root_path(importing_path, cleaned, repo_files)
    else:
        path = _join_and_normalize(_folder_of(importing_path), cleaned)

    if path and path in repo_files:
        return [_internal(path)]
    if language == "css" and not cleaned.startswith((".", "/")) and not lowered.endswith(".css"):
        return [_external(_js_external_name(cleaned))]
    return [_unresolved()]


# Finds the file a "/x" path means. "/" is the web app's root, which may be a
# subfolder of the repo (e.g. client/), so start at the importing file's folder
# and walk up to the repo root. Each folder is tried as <folder>/x, then
# <folder>/public/x, because tools like Vite serve public/ from "/".
def _find_web_root_path(importing_path: str, module: str, repo_files: set[str]) -> str | None:
    target = _join_and_normalize("", module.lstrip("/"))
    if not target:
        return None  # just "/", or climbed above the root

    folder = _folder_of(importing_path)
    while True:
        for candidate in (posixpath.join(folder, target), posixpath.join(folder, "public", target)):
            if candidate in repo_files:
                return candidate
        if folder == "":
            return None
        folder = _folder_of(folder)

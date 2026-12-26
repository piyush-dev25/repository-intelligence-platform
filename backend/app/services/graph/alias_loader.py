"""Reads tsconfig.json / jsconfig.json path aliases from a repo on disk.

Kept separate from resolver.py so the resolver stays pure (no disk access).
"""
import json
import os
import posixpath
from pathlib import Path

from app.services.graph.resolver import AliasRule
from app.services.scanner_service import IGNORED_FOLDERS


CONFIG_FILENAMES = {"tsconfig.json", "jsconfig.json"}


# Walks the repo (skipping node_modules and the scanner's other ignored
# folders) and turns every tsconfig/jsconfig "paths" entry into AliasRules.
# A config that can't be read or parsed is logged and skipped - one broken
# file shouldn't stop the others from loading.
def load_alias_rules(repo_root: Path) -> list[AliasRule]:
    rules: list[AliasRule] = []
    for current_folder, subfolders, filenames in os.walk(repo_root):
        subfolders[:] = sorted(f for f in subfolders if f not in IGNORED_FOLDERS)
        for filename in sorted(filenames):
            if filename not in CONFIG_FILENAMES:
                continue
            config_path = Path(current_folder) / filename
            config_dir = Path(current_folder).relative_to(repo_root).as_posix()
            config_dir = "" if config_dir == "." else config_dir
            try:
                data = json.loads(_strip_jsonc(config_path.read_text(encoding="utf-8")))
                rules.extend(_rules_from_config(config_dir, data))
            except Exception as e:
                print(f"Skipping alias config {config_path}: {e}")
    return rules


# tsconfig files are "JSON with comments": this removes // and /* */
# comments and trailing commas (a comma followed only by whitespace and
# then } or ]) so the standard json module can parse the result. Walks the
# text one character at a time and tracks whether it's inside a string, so
# "https://example.com" in a value is never mistaken for a comment.
def _strip_jsonc(text: str) -> str:
    out: list[str] = []
    i, n = 0, len(text)
    in_string = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])  # keep the escaped char, e.g. \"
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
        elif ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end  # keep the newline itself
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
        elif ch == ",":
            # Look past whitespace AND comments for a closing bracket.
            j = i + 1
            while j < n:
                if text[j].isspace():
                    j += 1
                elif text.startswith("//", j):
                    end = text.find("\n", j)
                    j = n if end == -1 else end
                elif text.startswith("/*", j):
                    end = text.find("*/", j + 2)
                    j = n if end == -1 else end + 2
                else:
                    break
            if j < n and text[j] in "}]":
                i += 1  # trailing comma - drop it
            else:
                out.append(ch)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


# Converts one parsed config's compilerOptions.paths into AliasRules.
# Only the common "prefix/*" -> ["dir/*", ...] form is supported (first
# target only); anything else is skipped. Targets are resolved against
# baseUrl (default ".", itself relative to the config's folder) and stored
# as repo-relative POSIX folders.
def _rules_from_config(config_dir: str, data: dict) -> list[AliasRule]:
    options = data.get("compilerOptions") or {}
    paths = options.get("paths") or {}
    if not isinstance(paths, dict):
        return []
    base_url = options.get("baseUrl") or "."

    rules: list[AliasRule] = []
    for pattern, targets in paths.items():
        if not (isinstance(pattern, str) and pattern.endswith("/*") and len(pattern) > 2):
            continue
        if not (isinstance(targets, list) and targets and isinstance(targets[0], str)):
            continue
        target = targets[0]
        if target == "*":
            target_folder = ""  # "*" alone = the baseUrl folder itself
        elif target.endswith("/*"):
            target_folder = target[:-2]
        else:
            continue

        target_dir = posixpath.normpath(posixpath.join(config_dir, base_url, target_folder))
        if target_dir == ".." or target_dir.startswith("../") or target_dir.startswith("/"):
            continue  # points outside the repo
        rules.append(AliasRule(
            base_dir=config_dir,
            prefix=pattern[:-1],  # "@/*" -> "@/"
            target_dir="" if target_dir == "." else target_dir,
        ))
    return rules

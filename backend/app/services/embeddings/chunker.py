"""Cuts one source file into chunks for semantic search.

PURE: no database, no disk, no network, no LLM. The file's text and the
entities the extractors found are passed in, chunks come out.

Two promises everything here protects, because chat answers cite chunks by
line range: no line belongs to two chunks, and a chunk's text is exactly the
source lines it claims to be (only a single over-long line is ever cut).

Inside this file line numbers are 0-based list indexes; only CodeChunk uses
the 1-based numbers users see.
"""
import re
from dataclasses import dataclass

# Longest text one chunk may hold. Longer pieces are split into parts.
MAX_CHUNK_CHARS = 4000

# A top-level block of "code" shorter than this is merged with a neighbour,
# because a two-line chunk says too little to be found by a search.
MIN_CODE_CHUNK_CHARS = 200

# Raise this by one whenever the same file would now give different chunks:
# after changing the rules here, build_embedding_text(), or the line numbers
# the extractors report. The next analysis then stores every file again.
CHUNKER_VERSION = 1

JS_LANGUAGES = {"javascript", "typescript", "tsx"}
# Languages whose entities decide the chunks. HTML/CSS are cut by lines only.
ENTITY_LANGUAGES = {"python"} | JS_LANGUAGES

# How each language writes comments: (line marker, block start, block end).
_COMMENT_STYLES: dict[str, tuple[str | None, str | None, str | None]] = {
    "python": ("#", None, None),
    "javascript": ("//", "/*", "*/"),
    "typescript": ("//", "/*", "*/"),
    "tsx": ("//", "/*", "*/"),
    "css": (None, "/*", "*/"),
    "html": (None, "<!--", "-->"),
}


# One searchable piece of a file. Lines are 1-based and inclusive.
@dataclass(frozen=True)
class CodeChunk:
    path: str
    language: str
    name: str | None  # None for "code" chunks
    kind: str  # "function" | "method" | "class" | "code"
    start_line: int
    end_line: int
    text: str


# A named or unnamed range of lines (0-based, inclusive) on its way to
# becoming one or more chunks.
@dataclass(frozen=True)
class _Span:
    name: str | None
    kind: str
    start: int
    end: int


# Entry point: cuts a file into chunks, sorted by position. Functions,
# methods and classes come first; whatever lines they leave over become
# "code" chunks. Splits on "\n" only, because that is how Tree-sitter counts
# lines - str.splitlines() also breaks on characters like "\f".
def chunk_file(path: str, language: str, source_text: str, entities: list[dict]) -> list[CodeChunk]:
    lines = source_text.split("\n")
    spans = _entity_spans(lines, language, entities) if language in ENTITY_LANGUAGES else []
    spans += _leftover_spans(lines, language, spans)

    chunks = []
    for span in sorted(spans, key=lambda s: s.start):
        for start, end in _split_range(lines, span.start, span.end):
            text = "\n".join(lines[start:end + 1])[:MAX_CHUNK_CHARS]
            if not text.strip():
                continue  # nothing but blank lines
            chunks.append(CodeChunk(
                path=path, language=language, name=span.name, kind=span.kind,
                start_line=start + 1, end_line=end + 1, text=text,
            ))
    return chunks


# The text actually sent to the embedding model: the chunk plus a short
# header, so a search for a file or function name can match too. Kept out of
# chunk.text, because that is shown to users as a citation.
def build_embedding_text(chunk: CodeChunk) -> str:
    header = f"File: {chunk.path}"
    if chunk.name:
        header += f"\n{chunk.kind}: {chunk.name}"
    return f"{header}\n\n{chunk.text}"


# ------------------------------------------------- functions and classes

# Turns the extractor's entities into non-overlapping spans.
def _entity_spans(lines: list[str], language: str, entities: list[dict]) -> list[_Span]:
    functions, classes = _pick_outermost(lines, entities)
    everything = functions + classes

    spans = [
        _Span(f.name, f.kind, _attached_start(lines, language, f, everything), f.end)
        for f in functions
    ]
    owned = {i for span in spans for i in range(span.start, span.end + 1)}

    # Classes come outer-first, so an outer class claims its lines before the
    # classes nested in it. A nested class that has methods gets its own chunk,
    # so the outer one must stop before it.
    starts = {c: _attached_start(lines, language, c, everything) for c in classes}
    has_methods = {c: any(_contains(c, f) for f in functions) for c in classes}
    for cls in classes:
        if cls.start in owned:
            continue  # already part of the outer class's chunk
        nested_starts = {starts[c] for c in classes if c != cls and has_methods[c] and _contains(cls, c)}
        end = cls.start
        while end < cls.end and end + 1 not in owned and end + 1 not in nested_starts:
            end += 1
        while _is_blank(lines[end]):
            end -= 1
        spans.append(_Span(cls.name, "class", starts[cls], end))
        owned.update(range(starts[cls], end + 1))
    return spans


# Decides which entities can get a chunk at all, returned as (functions,
# classes). Anything inside a function stays part of that function. A
# function inside a class is always a "method" - the Python extractor
# reports decorated methods as plain functions.
def _pick_outermost(lines: list[str], entities: list[dict]) -> tuple[list[_Span], list[_Span]]:
    candidates = []
    for entity in entities:
        start, end = entity["start_line"] - 1, min(entity["end_line"], len(lines)) - 1
        if entity["kind"] in ("function", "method", "class") and start <= end:
            candidates.append(_Span(entity["name"], entity["kind"], start, end))
    candidates.sort(key=lambda s: (s.start, -s.end))  # outer before inner

    functions: list[_Span] = []
    classes: list[_Span] = []
    function_end = -1  # last line covered by a function seen so far
    for span in candidates:
        if span.end <= function_end:
            continue  # inside an earlier function
        enclosing = [c for c in classes if _contains(c, span)]
        if span.kind == "class":
            classes.append(span)
            continue

        # If it starts on the line where the previous function ends, that line
        # is already taken: begin one line later.
        start = max(span.start, function_end + 1)
        function_end = span.end
        if any(c.start == span.start for c in enclosing):
            continue  # shares the class's first line, so it stays in the class chunk
        functions.append(_Span(span.name, "method" if enclosing else span.kind, start, span.end))
    return functions, classes


# True if `inner` lies completely within `outer`.
def _contains(outer: _Span, inner: _Span) -> bool:
    return outer.start <= inner.start and inner.end <= outer.end


# First line of a function/class once the decorators and comments directly
# above it are included. Looks no further up than a blank line, the end of an
# earlier function/class, or the first line of the class it sits in.
def _attached_start(lines: list[str], language: str, span: _Span, everything: list[_Span]) -> int:
    floor = 0
    for other in everything:
        if other.end < span.start:
            floor = max(floor, other.end + 1)
        elif other != span and other.kind == "class" and _contains(other, span):
            floor = max(floor, other.start + 1)

    top = span.start
    while top > floor and not _is_blank(lines[top - 1]):
        top -= 1

    # Take the highest line from which everything down to the function is
    # decorators and comments; ordinary code above that is left alone.
    for candidate in range(top, span.start):
        i = candidate
        while i is not None and i < span.start:
            i = _comment_end(lines, i, span.start, language) or _decorator_end(lines, i, span.start, language)
        if i is not None:
            return candidate
    return span.start


# If a decorator starts at line i, returns the line after it (it may span
# several lines), else None. "@Input() name: string;" is a class field with
# a decorator on it, not a decorator for what follows - hence the ";" check.
def _decorator_end(lines: list[str], i: int, limit: int, language: str) -> int | None:
    if not lines[i].lstrip().startswith("@"):
        return None
    end = _statement_end(lines, i, limit, language)
    if end is None or lines[end - 1].rstrip().endswith(";"):
        return None
    return end


# ------------------------------------------------------- leftover lines

# Every continuous run of lines no function or class took becomes "code"
# spans: one per top-level block (e.g. one Express route), or one for the
# whole run in HTML/CSS. Blocks with nothing worth searching for are skipped.
def _leftover_spans(lines: list[str], language: str, taken: list[_Span]) -> list[_Span]:
    spans = []
    next_free = 0
    boundaries = sorted((s.start, s.end) for s in taken) + [(len(lines), len(lines))]
    for taken_start, taken_end in boundaries:
        run_start, run_end = _trim_blank_edges(lines, next_free, taken_start - 1)
        next_free = taken_end + 1
        if run_start > run_end:
            continue  # nothing but blank lines

        blocks = [(run_start, run_end)]
        if language in ENTITY_LANGUAGES:
            blocks = _top_level_blocks(lines, run_start, run_end, language)
        for block_start, block_end in blocks:
            start, end = _trim_blank_edges(lines, block_start, block_end)
            if not _is_noise(lines, start, end, language):
                spans.append(_Span(None, "code", start, end))
    return spans


# An unindented line that still belongs to the block above it: a closing
# bracket ("});") or the next branch of an if/try ("else:").
_CONTINUES_BLOCK = re.compile(r"[)\]}]|(?:else|elif|except|finally)\b")


# Cuts a run into its top-level blocks, as (start, end) pairs that together
# cover the whole run. A block starts at an unindented line after a blank
# line, unless that line continues the block above or sits inside a block
# comment. Blocks that are too short are then merged with a neighbour.
def _top_level_blocks(lines: list[str], start: int, end: int, language: str) -> list[tuple[int, int]]:
    starts = [start]
    i = start
    while i <= end:
        line = lines[i]
        if (
            i > start
            and _is_blank(lines[i - 1])
            and not _is_blank(line)
            and not line[0].isspace()
            and not _CONTINUES_BLOCK.match(line)
        ):
            starts.append(i)
        i = _comment_end(lines, i, end + 1, language) or i + 1  # jumps over a whole comment

    # Size of a block without the blank lines around it.
    def is_short(block: tuple[int, int]) -> bool:
        first, last = _trim_blank_edges(lines, *block)
        return len("\n".join(lines[first:last + 1])) < MIN_CODE_CHUNK_CHARS

    blocks: list[tuple[int, int]] = []
    for block_start, next_start in zip(starts, starts[1:] + [end + 1]):
        if blocks and is_short(blocks[-1]):
            block_start = blocks.pop()[0]
        blocks.append((block_start, next_start - 1))

    # The last block has no next one to merge with, so it joins the previous.
    if len(blocks) > 1 and is_short(blocks[-1]):
        last_end = blocks.pop()[1]
        blocks[-1] = (blocks[-1][0], last_end)
    return blocks


_CLOSING_BRACKETS = re.compile(r"[\s\])};,]+")

_JS_NAME = r"(?!(?:true|false|null|undefined|this|class|function|async|new)\b)[A-Za-z_$][\w$]*(?:\.[\w$]+)*"
_JS_NAME_LIST = r"\{(?:[\w$\s,]|//[^\n]*\n)*\}"
_JS_REQUIRE = r"""require\(\s*["'][^"']*["']\s*\)(?:\.[\w$]+)*"""

# Whole statements that only bring names in or pass them on. Matched against
# the full statement, so anything with real code in it doesn't match.
_IMPORT_OR_EXPORT: dict[str, list[re.Pattern]] = {
    "python": [re.compile(r"(?:import\s|from\s+[\w.]+\s+import\b)[^;#]*(?:#.*)?", re.DOTALL)],
    "css": [re.compile(r"""@import\s+(?:"[^"]*"|'[^']*'|url\([^)]*\))[^;{]*;?""")],
}
for _language in JS_LANGUAGES:
    _IMPORT_OR_EXPORT[_language] = [re.compile(pattern + r"\s*;?\s*(?://[^\n]*)?") for pattern in (
        # import a from "a"   (but not the dynamic import("a") or import.meta)
        r"import\b(?!\s*[(.])[^;]*",
        # const a = require("a")
        r"(?:(?:const|let|var)\s+[\w$\s{},:]+=\s*)?" + _JS_REQUIRE,
        # export { a, b }   export { a } from "a"   export * from "a"
        r"""export\s+(?:type\s+)?(?:\*(?:\s+as\s+[\w$]+)?|\{[^{}]*\})(?:\s*from\s*["'][^"']*["'])?""",
        # export default App   export = App
        r"export\s*(?:default\s|=)\s*" + _JS_NAME,
        # module.exports = App   exports.a = a   module.exports = { a, b }
        r"(?:(?:module\.)?exports(?:\.[\w$]+)?\s*=\s*)+"
        rf"(?:{_JS_REQUIRE}|{_JS_NAME}|{_JS_NAME_LIST})",
    )]


# True if lines start..end hold only blank lines, comments, imports, bare
# exports and closing brackets - i.e. nothing a search should find.
def _is_noise(lines: list[str], start: int, end: int, language: str) -> bool:
    i: int | None = start
    while i is not None and i <= end:
        if _is_blank(lines[i]) or _CLOSING_BRACKETS.fullmatch(lines[i]):
            i += 1
        else:
            i = _comment_end(lines, i, end + 1, language) or _import_or_export_end(lines, i, end + 1, language)
    return i is not None


# If an import or bare export starts at line i, returns the line after it, else None.
def _import_or_export_end(lines: list[str], i: int, limit: int, language: str) -> int | None:
    patterns = _IMPORT_OR_EXPORT.get(language, [])
    if not re.match(r"\s*(?:import|from|export|module|const|let|var|require|@import)", lines[i]):
        return None  # cheap check first: most lines aren't one
    end = _statement_end(lines, i, limit, language)
    if end is None:
        return None
    statement = "\n".join(lines[i:end]).strip()
    return end if any(pattern.fullmatch(statement) for pattern in patterns) else None


# ----------------------------------------------------------- line helpers

def _is_blank(line: str) -> bool:
    return not line.strip()


# Moves both ends of a range inwards past blank lines, so citations start and
# end on real code. An all-blank range comes back empty (start > end).
def _trim_blank_edges(lines: list[str], start: int, end: int) -> tuple[int, int]:
    while start <= end and _is_blank(lines[start]):
        start += 1
    while end >= start and _is_blank(lines[end]):
        end -= 1
    return start, end


# If a comment starts at line i, returns the line after it (block comments
# may span several lines), else None. A comment followed by code on the same
# line counts as code. Looks only at lines before `limit`.
def _comment_end(lines: list[str], i: int, limit: int, language: str) -> int | None:
    line_marker, block_start, block_end = _COMMENT_STYLES.get(language, (None, None, None))
    text = lines[i].strip()
    if line_marker and text.startswith(line_marker):
        return i + 1
    if not block_start or not text.startswith(block_start):
        return None

    text = text[len(block_start):]
    while block_end not in text:
        i += 1
        if i >= limit:
            return None
        text = lines[i].strip()
    return i + 1 if text.split(block_end, 1)[1] == "" else None


_STRING = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`''')


# Finds where the statement starting at line i ends: the first line where
# every opened bracket is closed again (and no "\" continues it). Brackets in
# strings and comments don't count. Returns the line after it, or None if
# the brackets never balance before `limit`.
def _statement_end(lines: list[str], i: int, limit: int, language: str) -> int | None:
    line_marker = _COMMENT_STYLES.get(language, (None, None, None))[0]
    depth = 0
    for index in range(i, limit):
        code = _STRING.sub("", lines[index])
        if line_marker:
            code = code.split(line_marker, 1)[0]
        depth += sum(code.count(b) for b in "([{") - sum(code.count(b) for b in ")]}")
        if depth <= 0 and not code.rstrip().endswith("\\"):
            return index + 1
    return None


# Cuts a line range into parts that fit MAX_CHUNK_CHARS, as (start, end)
# pairs that together cover the whole range. Takes as many lines as fit, then
# prefers to stop at the last blank line - unless that would leave the part
# under half full. A line that is too long by itself gets its own part.
def _split_range(lines: list[str], start: int, end: int) -> list[tuple[int, int]]:
    parts = []
    while start <= end:
        size = len(lines[start])
        part_end = start
        blank_end = None  # last blank line that still leaves the part half full
        while part_end < end and size + 1 + len(lines[part_end + 1]) <= MAX_CHUNK_CHARS:
            part_end += 1
            size += 1 + len(lines[part_end])  # +1 for the "\n" joining them
            if _is_blank(lines[part_end]) and size >= MAX_CHUNK_CHARS / 2:
                blank_end = part_end
        if part_end < end and blank_end is not None:
            part_end = blank_end
        parts.append((start, part_end))
        start = part_end + 1
    return parts

import re
from pathlib import Path

import pytest

from app.services.embeddings.chunker import (
    MAX_CHUNK_CHARS,
    MIN_CODE_CHUNK_CHARS,
    CodeChunk,
    build_embedding_text,
    chunk_file,
)
from app.services.extractors.registry import get_extractor

# What a line may look like if it ends up in no chunk. Written separately
# from the chunker's own rules on purpose, so it can catch mistakes in them.
COMMENT_LINE = {"python": r"#.*", "javascript": r"//.*", "typescript": r"//.*", "tsx": r"//.*"}
BLOCK_COMMENT = re.compile(r"/\*.*?\*/|<!--.*?-->", re.DOTALL)
IMPORT_OR_EXPORT_LINE = (
    r"import\b.*|from\b.*|@import\b.*|(const|let|var)\b.*\brequire\(.*|require\(.*"
    r"|export (default [\w$.]+;?|(type )?[{*].*)"
    r"|(module\.)?exports[\w$.]* = ([\w$.]+;?|\{[\w$, ]*(\};?)?)"
    r"|\}? ?from ['\"].*|\} = require\(.*"
    r"|(const|let|var) \{"  # opens a multi-line `const { a } = require("x")`
    r"|[\w$]+( as [\w$]+)?,?( +#.*)?"  # one name inside a multi-line import/export
)
CLOSING_LINE = r"[\s)\]};,]+"


# Runs the file through its real extractor, chunks it, and checks the rules
# that must hold for every file. Every test goes through here.
def chunk(path: str, source: str) -> list[CodeChunk]:
    parsed = get_extractor(path).extract(source.encode("utf-8"))
    chunks = chunk_file(path, parsed["language"], source, parsed["entities"])
    check_invariants(source, parsed["language"], chunks)
    return chunks


# The "must always be true" rules: sorted, no shared lines, exact text, within
# the limit, and nothing left out except lines not worth searching.
def check_invariants(source: str, language: str, chunks: list[CodeChunk]) -> None:
    lines = source.split("\n")
    covered: set[int] = set()
    assert [c.start_line for c in chunks] == sorted(c.start_line for c in chunks)

    for c in chunks:
        assert 1 <= c.start_line <= c.end_line <= len(lines)
        own_lines = set(range(c.start_line, c.end_line + 1))
        assert not own_lines & covered, f"lines shared between chunks: {own_lines & covered}"
        covered |= own_lines

        exact = "\n".join(lines[c.start_line - 1:c.end_line])
        if c.start_line == c.end_line and len(exact) > MAX_CHUNK_CHARS:
            assert c.text == exact[:MAX_CHUNK_CHARS]  # minified line
        else:
            assert c.text == exact
        assert len(c.text) <= MAX_CHUNK_CHARS
        assert c.text.strip()
        assert c.kind in ("function", "method", "class", "code")
        assert (c.name is None) == (c.kind == "code")

    # Blank out block comments (keeping their line breaks), then look at what's left.
    if language != "python":
        source = BLOCK_COMMENT.sub(lambda m: "\n" * m.group().count("\n"), source)
    allowed = re.compile("|".join(filter(None, [COMMENT_LINE.get(language), IMPORT_OR_EXPORT_LINE, CLOSING_LINE])))
    for number, line in enumerate(source.split("\n"), start=1):
        if number not in covered and line.strip():
            assert allowed.fullmatch(line.strip()), f"line {number} was dropped: {line!r}"


# Compact view of the result, for comparing against expected values.
def summary(chunks: list[CodeChunk]) -> list[tuple]:
    return [(c.kind, c.name, c.start_line, c.end_line) for c in chunks]


# ---------------------------------------------------- functions, classes

def test_python_functions_and_nested_function():
    source = """\
def outer():
    def inner():
        return 1
    return inner


async def second():
    return 2
"""
    assert summary(chunk("a.py", source)) == [
        ("function", "outer", 1, 4),
        ("function", "second", 7, 8),
    ]


def test_class_and_methods():
    source = """\
class Service:
    \"\"\"Does things.\"\"\"
    retries = 3

    def __init__(self):
        self.x = 1

    timeout = 5

    def run(self):
        def helper():
            pass
        return helper
"""
    assert summary(chunk("a.py", source)) == [
        ("class", "Service", 1, 3),
        ("method", "__init__", 5, 6),
        ("code", None, 8, 8),
        ("method", "run", 10, 13),
    ]


def test_class_without_methods_is_one_chunk():
    source = "class Config:\n    a = 1\n\n    b = 2\n\nx = Config()\n"
    assert summary(chunk("a.py", source)) == [("class", "Config", 1, 4), ("code", None, 6, 6)]


def test_nested_class_with_methods_gets_its_own_chunk():
    source = """\
class Outer:
    a = 1

    @final
    class Inner:
        b = 2
        def im(self):
            pass

    def om(self):
        pass
"""
    assert summary(chunk("a.py", source)) == [
        ("class", "Outer", 1, 2),
        ("class", "Inner", 4, 6),
        ("method", "im", 7, 8),
        ("method", "om", 10, 11),
    ]


def test_nested_class_without_methods():
    before = "class Model:\n    class Config:\n        a = 1\n\n    def m(self):\n        pass\n"
    assert summary(chunk("a.py", before)) == [("class", "Model", 1, 3), ("method", "m", 5, 6)]

    after = "class Model:\n    def m(self):\n        pass\n\n    class Config:\n        a = 1\n"
    assert summary(chunk("a.py", after)) == [
        ("class", "Model", 1, 1), ("method", "m", 2, 3), ("class", "Config", 5, 6),
    ]


def test_class_inside_function_stays_inside():
    source = "def make():\n    class Local:\n        def m(self):\n            pass\n    return Local\n"
    assert summary(chunk("a.py", source)) == [("function", "make", 1, 5)]


def test_interface_becomes_code():
    source = "interface User {\n  id: number;\n}\n\nfunction get(): User {\n  return x;\n}\n"
    assert summary(chunk("a.ts", source)) == [("code", None, 1, 3), ("function", "get", 5, 7)]


# ------------------------------------------------- decorators, comments

def test_decorators_and_comments_are_attached():
    source = """\
app = FastAPI()

# Lists users.
@app.get(
    "/users/:)",  # a bracket in a string and a comment :(
    response_model=list[User],
)
@cached
# Slow.
def list_users():
    pass

# A saved user.
@dataclass
class User:
    id: int
    @property
    def label(self):
        return "x"

    # Builds one.
    @classmethod
    def build(cls):
        pass
"""
    assert summary(chunk("a.py", source)) == [
        ("code", None, 1, 1),
        ("function", "list_users", 3, 11),
        ("class", "User", 13, 16),
        ("method", "label", 17, 19),  # "method" even though the extractor says "function"
        ("method", "build", 21, 24),
    ]


def test_blank_line_stops_attaching():
    source = "# Far away.\n\n# Close.\ndef f():\n    pass\n"
    assert summary(chunk("a.py", source)) == [("function", "f", 3, 5)]


def test_ordinary_code_above_is_not_attached():
    source = "x = 1\n# About f.\ndef f():\n    pass\ny = 2\ndef g():\n    pass\n"
    assert summary(chunk("a.py", source)) == [
        ("code", None, 1, 1), ("function", "f", 2, 4), ("code", None, 5, 5), ("function", "g", 6, 7),
    ]


def test_typescript_decorators_and_block_comments():
    source = """\
/**
 * A card.
 */
@Component({
  selector: "card",
})
export class Card {
  @Input() title: string;
  /* Runs on click. */
  @HostListener("click")
  onClick() {
    return 1;
  }
}
"""
    assert summary(chunk("a.ts", source)) == [
        ("class", "Card", 1, 8),
        ("method", "onClick", 9, 13),
    ]


# ------------------------------------------------------------- JS shapes

def test_react_component_is_one_chunk():
    source = """\
import { useState } from "react";

export default function Counter({ start }) {
  const [n, setN] = useState(start);

  const increment = () => setN(n + 1);
  function reset() {
    setN(start);
  }

  return <button onClick={increment}>{n}</button>;
}
"""
    assert summary(chunk("a.jsx", source)) == [("function", "Counter", 3, 12)]
    assert summary(chunk("a.tsx", source)) == [("function", "Counter", 3, 12)]


def test_express_routes_without_entities_are_covered():
    source = """\
const express = require("express");
const router = express.Router();

router.get("/users", async (req, res) => {
  res.json(await User.find());
});

router.post("/users", (req, res) => {
  res.status(201).end();
});

module.exports = router;
"""
    assert get_extractor("a.js").extract(source.encode())["entities"] == []
    chunks = chunk("a.js", source)
    assert summary(chunks) == [("code", None, 1, 12)]
    assert 'router.get("/users"' in chunks[0].text
    assert 'router.post("/users"' in chunks[0].text


def test_definitions_sharing_a_line():
    assert summary(chunk("a.js", "class K { m() {} }\n")) == [("class", "K", 1, 1)]
    assert len(chunk("a.js", "function one() {} function two() {}\n")) == 1

    source = "function one() {\n  a();\n} function two() {\n  b();\n}\n"
    assert summary(chunk("a.js", source)) == [("function", "one", 1, 3), ("function", "two", 4, 5)]

    # A method that starts on the class's first line stays with the class.
    source = "class K { m() {\n    const h = () => 1;\n  }\n  n() {}\n}\n"
    assert summary(chunk("a.js", source)) == [("class", "K", 1, 3), ("method", "n", 4, 4)]


# ------------------------------------------- top-level blocks of "code"

# One Express route with a comment above it, always longer than
# MIN_CODE_CHUNK_CHARS. 10 lines, with blank lines inside - including one
# right before the closing "});".
def route(method: str, path: str) -> str:
    return f"""\
// Handles {method} {path}
router.{method}("{path}", requireLogin, async (req, res) => {{
  const habit = await Habit.findOne({{ _id: req.params.id, user: req.user.userId }});

  if (!habit) {{
    return res.status(404).json({{ message: "Habit not found" }});
  }}
  res.json(habit);

}});
"""


def test_each_express_route_is_one_chunk():
    setup = 'const express = require("express");\nconst router = express.Router();\n'
    routes = [route("get", "/a"), route("post", "/b"), route("delete", "/c")]
    source = "\n".join([setup + "// Shared by all routes. ".ljust(MIN_CODE_CHUNK_CHARS, ".") + "\n", *routes])
    chunks = chunk("a.js", source)

    assert summary(chunks) == [
        ("code", None, 1, 3),
        ("code", None, 5, 14),
        ("code", None, 16, 25),
        ("code", None, 27, 36),
    ]
    assert [c.text + "\n" for c in chunks[1:]] == routes


def test_short_neighbouring_blocks_merge():
    long_block = "settings = {\n" + "    'some_key': 'some value',\n" * 8 + "}\n"
    assert len(long_block) > MIN_CODE_CHUNK_CHARS

    # a + b + the long block: still short until the long one joins.
    source = f"a = 1\n\nb = 2\n\n{long_block}\n{long_block}"
    assert summary(chunk("a.py", source)) == [("code", None, 1, 14), ("code", None, 16, 25)]


def test_short_last_block_merges_into_previous():
    source = route("get", "/a") + "\n" + route("post", "/b") + "\nmodule.exports = router;\n"
    assert summary(chunk("a.js", source)) == [("code", None, 1, 10), ("code", None, 12, 23)]


def test_else_after_a_blank_line_stays_with_its_if():
    branch = "    configure('something long enough')\n" * 6
    source = f"if DEBUG:\n{branch}\nelse:\n{branch}"
    assert summary(chunk("a.py", source)) == [("code", None, 1, 15)]


def test_long_licence_comment_is_still_skipped():
    paragraph = "Licensed under some licence, in a long and unindented paragraph.\n" * 5
    source = f"/*\n{paragraph}\n{paragraph}\n{paragraph}*/\n\n{route('get', '/a')}"
    assert summary(chunk("a.js", source)) == [("code", None, 21, 30)]


def test_block_over_the_limit_is_split_at_blank_lines():
    row = '  register("some name", { value: "some value" });\n'
    source = "setup(() => {\n" + (row * 5 + "\n") * 40 + "});\n"
    chunks = chunk("a.js", source)

    assert len(chunks) > 1
    assert "\n".join(c.text for c in chunks) == source.rstrip("\n")
    assert all(c.text.endswith("\n") for c in chunks[:-1])


def test_html_and_css_are_not_cut_into_blocks():
    rule = ".card {\n" + "  margin: 0 auto 0 auto;\n" * 10 + "}\n"
    assert summary(chunk("a.css", f"{rule}\n{rule}")) == [("code", None, 1, 25)]

    section = "<section>\n" + "  <p>Some paragraph text</p>\n" * 10 + "</section>\n"
    assert summary(chunk("a.html", f"{section}\n{section}")) == [("code", None, 1, 25)]


# --------------------------------------------------------- skipped runs

@pytest.mark.parametrize("path, source", [
    ("a.py", "# Imports.\nimport os\nfrom a import (\n    b,\n    c as d,  # why\n)\nfrom x import y\n"),
    ("a.js", 'import {\n  a,\n  b as c,\n} from "x";\nimport "./y.css";\nconst z = require("z");\n'),
    ("a.js", 'const {\n  a,\n  b,\n} = require("x");\n\n/*\n * Notes.\n */\n'),
    ("a.ts", 'import type { A } from "https://esm.sh/a";\nimport b from "b"\n'),
    ("a.css", '@import url("https://fonts.example.com/css?wght@400;700");\n/* Theme. */\n'),
])
def test_runs_without_real_code_are_skipped(path, source):
    assert chunk(path, source) == []


@pytest.mark.parametrize("export", [
    "export default App;",
    "export default App",
    "export { a, b };",
    "export {\n  a,\n  b as c,\n};",
    'export * from "./all";',
    'export { a } from "./a";',
    "module.exports = router;",
    "module.exports = { a, b };",
    "module.exports = {\n  a,\n  b,\n};",
    "exports.a = a;",
])
def test_bare_exports_are_skipped(export):
    source = f"function a() {{\n  return 1;\n}}\n\n{export}\n"
    assert summary(chunk("a.js", source)) == [("function", "a", 1, 3)]


@pytest.mark.parametrize("export", [
    "export default connect(mapState)(App);",
    "export const LIMIT = 5;",
    "export default { port: 3000 };",
    "module.exports = { port: 3000 };",
    "module.exports = createApp(config);",
    "exports.debug = true;",
])
def test_exports_with_real_code_are_kept(export):
    source = f"function a() {{\n  return 1;\n}}\n\n{export}\n"
    chunks = chunk("a.js", source)
    assert summary(chunks) == [("function", "a", 1, 3), ("code", None, 5, 5)]
    assert chunks[1].text == export


@pytest.mark.parametrize("path, source", [
    ("a.js", 'import("./lazy").then(run);\n'),
    ("a.js", 'require("dotenv").config();\n'),
    ("a.py", "import os; os.remove('x')\n"),
    ("a.css", "/* note */ .a { color: red; }\n"),
])
def test_code_that_resembles_an_import_or_comment_is_kept(path, source):
    assert summary(chunk(path, source)) == [("code", None, 1, 1)]


# ------------------------------------------------------------ splitting

def test_long_function_is_split_without_losing_anything():
    body = "".join(f"    value_{i} = compute({i})\n" + ("\n" if i % 10 == 9 else "") for i in range(400))
    source = f"@task\ndef big():\n{body}    return 1\n"
    chunks = chunk("a.py", source)

    assert len(chunks) > 2
    assert {(c.kind, c.name) for c in chunks} == {("function", "big")}
    assert "\n".join(c.text for c in chunks) == source.rstrip("\n")
    assert all(b.start_line == a.end_line + 1 for a, b in zip(chunks, chunks[1:]))
    assert all(c.text.endswith("\n") for c in chunks[:-1])  # each part ends at a blank line


def test_blank_line_near_the_top_does_not_make_a_tiny_part():
    body = "".join(f"    value_{i} = compute({i})\n" for i in range(300))
    source = f"def big():\n    first = 1\n\n{body}"
    chunks = chunk("a.py", source)

    assert len(chunks) > 1
    assert all(len(c.text) > MAX_CHUNK_CHARS * 0.9 for c in chunks[:-1])
    assert "\n".join(c.text for c in chunks) == source.rstrip("\n")


def test_long_code_run_splits_at_blank_lines():
    block = 'app.get("/x", (req, res) => {\n  res.send("some response text");\n});\n'
    chunks = chunk("a.js", "\n".join([block] * 150))

    assert len(chunks) > 1
    assert {c.kind for c in chunks} == {"code"}
    assert all(c.text.startswith("app.get(") for c in chunks)  # no route is cut in half


def test_minified_line_is_cut_to_the_limit():
    source = "var a = 1;\nvar b = [" + "1," * 5000 + "1];\nvar c = 3;\n"
    chunks = chunk("a.js", source)
    assert summary(chunks) == [("code", None, 1, 1), ("code", None, 2, 2), ("code", None, 3, 3)]
    assert len(chunks[1].text) == MAX_CHUNK_CHARS


# --------------------------------------------- HTML, CSS, odd file shapes

def test_html_and_css_ignore_entities():
    html = '<html>\n<body>\n  <nav id="top"></nav>\n\n  <main>Hi</main>\n</body>\n</html>\n'
    assert summary(chunk("a.html", html)) == [("code", None, 1, 7)]

    # "#header" is a selector here, not a comment.
    css = "#header {\n  color: red;\n}\n\n.a {\n  margin: 0;\n}\n"
    assert summary(chunk("a.css", css)) == [("code", None, 1, 7)]
    assert summary(chunk("a.css", "#header { color: red; }\n")) == [("code", None, 1, 1)]


def test_crlf_file():
    source = "import os\r\n\r\n# Note.\r\n@dec\r\ndef a():\r\n    pass\r\n\r\nx = 1\r\n"
    chunks = chunk("a.py", source)
    assert summary(chunks) == [("function", "a", 3, 6), ("code", None, 8, 8)]
    assert chunks[0].text == "# Note.\r\n@dec\r\ndef a():\r\n    pass\r"


def test_line_numbers_ignore_other_line_break_characters():
    source = 'x = "a\u2028b"\n\x0c\ndef f():\n    pass\n'
    assert len(source.splitlines()) != len(source.split("\n")) - 1  # splitlines() would miscount
    assert summary(chunk("a.py", source)) == [("code", None, 1, 1), ("function", "f", 3, 4)]


@pytest.mark.parametrize("source", ["", "\n", "  \n\n\t\n"])
def test_empty_file_has_no_chunks(source):
    assert chunk("a.py", source) == []
    assert chunk("a.css", source) == []


@pytest.mark.parametrize(
    "path", sorted(Path("tests/fixtures").rglob("sample.*")), ids=lambda p: p.relative_to("tests/fixtures").as_posix(),
)
def test_existing_fixtures_follow_the_rules(path):
    chunk(path.name, path.read_bytes().decode("utf-8"))


# ------------------------------------------------------- embedding text

def test_build_embedding_text():
    named = CodeChunk("app/user.py", "python", "get_user", "method", 3, 4, "def get_user():\n    pass")
    assert build_embedding_text(named) == (
        "File: app/user.py\nmethod: get_user\n\ndef get_user():\n    pass"
    )

    unnamed = CodeChunk("app/main.py", "python", None, "code", 1, 1, "x = 1")
    assert build_embedding_text(unnamed) == "File: app/main.py\n\nx = 1"
    assert unnamed.text == "x = 1"

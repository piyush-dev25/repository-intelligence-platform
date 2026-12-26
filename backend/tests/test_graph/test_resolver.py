from app.services.graph.resolver import AliasRule, ResolvedImport, resolve_import


# Shorthand for one import entry, in the shape the extractors produce.
def imp(module, names=(), is_relative=False, line=1):
    return {"module": module, "names": list(names), "is_relative": is_relative, "line": line}


# Expected-result shorthands.
def internal(path):
    return ResolvedImport(kind="internal", target_path=path)


def external(name):
    return ResolvedImport(kind="external", external_name=name)


UNRESOLVED = ResolvedImport(kind="unresolved")


# Resolves one import against a small fake repo.
def resolve(importing_path, language, the_import, files, aliases=()):
    return resolve_import(importing_path, language, the_import, set(files), list(aliases))


# ---------------------------------------------------------------- python

PY_REPO = [
    "app/__init__.py",
    "app/api/__init__.py",
    "app/api/routes.py",
    "app/api/deps.py",
    "app/api/sibling.py",
    "app/api/models/__init__.py",
    "app/core/__init__.py",
    "app/core/config.py",
    "app/services/__init__.py",
    "app/services/llm_service.py",
    "top.py",
]


def test_python_relative_one_dot():
    assert resolve("app/api/routes.py", "python", imp(".deps", ["get_db"], True), PY_REPO) == [
        internal("app/api/deps.py"),
    ]


def test_python_relative_package_init():
    assert resolve("app/api/routes.py", "python", imp(".models", ["User"], True), PY_REPO) == [
        internal("app/api/models/__init__.py"),
    ]


def test_python_relative_two_dots_submodule_first():
    assert resolve("app/api/routes.py", "python", imp("..core", ["config"], True), PY_REPO) == [
        internal("app/core/config.py"),
    ]


def test_python_from_dot_import_submodule():
    assert resolve("app/api/routes.py", "python", imp(".", ["sibling"], True), PY_REPO) == [
        internal("app/api/sibling.py"),
    ]


def test_python_from_dot_import_name_falls_back_to_package_init():
    assert resolve("app/api/routes.py", "python", imp(".", ["Thing"], True), PY_REPO) == [
        internal("app/api/__init__.py"),
    ]


def test_python_relative_not_found_is_unresolved():
    assert resolve("app/api/routes.py", "python", imp(".missing", ["x"], True), PY_REPO) == [UNRESOLVED]


def test_python_relative_above_root_is_unresolved():
    assert resolve("top.py", "python", imp("..", ["x"], True), PY_REPO) == [UNRESOLVED]


def test_python_absolute_dotted_import():
    assert resolve("app/api/routes.py", "python", imp("app.core.config"), PY_REPO) == [
        internal("app/core/config.py"),
    ]


def test_python_absolute_when_package_is_in_a_subfolder():
    files = ["backend/app/__init__.py", "backend/app/core/config.py", "backend/main.py"]
    assert resolve("backend/main.py", "python", imp("app.core.config"), files) == [
        internal("backend/app/core/config.py"),
    ]


def test_python_absolute_matches_whole_segments_only():
    files = ["myapp/core/config.py", "main.py"]
    # "myapp/core/config.py" ends with "app/core/config.py" as text, but not on a segment boundary.
    assert resolve("main.py", "python", imp("app.core.config"), files) == [external("app")]


def test_python_absolute_picks_closest_match():
    files = [
        "service_a/utils/helpers.py",
        "service_b/utils/helpers.py",
        "service_b/jobs/run.py",
    ]
    assert resolve("service_b/jobs/run.py", "python", imp("utils.helpers"), files) == [
        internal("service_b/utils/helpers.py"),
    ]


def test_python_from_import_submodule_first_then_one_package_result():
    result = resolve(
        "app/api/routes.py", "python",
        imp("app.services", ["llm_service", "Foo", "Bar"]),
        PY_REPO,
    )
    assert result == [
        internal("app/services/llm_service.py"),
        internal("app/services/__init__.py"),  # once, for both Foo and Bar
    ]


def test_python_namespace_package_returns_only_submodules():
    files = ["pkg/a.py", "main.py"]  # pkg has no __init__.py
    assert resolve("main.py", "python", imp("pkg", ["a", "helper"]), files) == [internal("pkg/a.py")]


def test_python_star_import_resolves_package():
    assert resolve("main.py", "python", imp("x", ["*"]), ["main.py"]) == [external("x")]


def test_python_external_uses_first_segment():
    assert resolve("main.py", "python", imp("requests.adapters"), ["main.py"]) == [external("requests")]
    assert resolve("main.py", "python", imp("os.path"), ["main.py"]) == [external("os")]


def test_python_stdlib_never_resolves_to_repo_file():
    files = ["app/utils/logging.py", "app/main.py"]
    assert resolve("app/main.py", "python", imp("logging"), files) == [external("logging")]


# ---------------------------------------------------------------- js / ts

JS_REPO = [
    "src/app.tsx",
    "src/utils.ts",
    "src/utils.js",
    "src/styles.css",
    "src/components/index.tsx",
    "src/components/button.tsx",
    "src/pages/home.tsx",
    "src/pages/index.ts",
    "src/index.js",
    "abs/path.ts",
]


def test_js_relative_extension_order_prefers_ts():
    assert resolve("src/app.tsx", "tsx", imp("./utils", is_relative=True), JS_REPO) == [internal("src/utils.ts")]


def test_js_relative_index_file():
    assert resolve("src/app.tsx", "tsx", imp("./components", is_relative=True), JS_REPO) == [
        internal("src/components/index.tsx"),
    ]


def test_js_exact_path_wins():
    assert resolve("src/app.tsx", "tsx", imp("./styles.css", is_relative=True), JS_REPO) == [
        internal("src/styles.css"),
    ]


def test_js_bare_dot_and_dot_dot():
    # The extractor marks "." and ".." as not relative; the resolver still treats them as folders.
    assert resolve("src/pages/home.tsx", "tsx", imp("."), JS_REPO) == [internal("src/pages/index.ts")]
    assert resolve("src/pages/home.tsx", "tsx", imp(".."), JS_REPO) == [internal("src/index.js")]


def test_js_parent_relative():
    assert resolve("src/pages/home.tsx", "typescript", imp("../utils", is_relative=True), JS_REPO) == [
        internal("src/utils.ts"),
    ]


def test_js_root_absolute_path():
    assert resolve("src/app.tsx", "typescript", imp("/abs/path", is_relative=True), JS_REPO) == [
        internal("abs/path.ts"),
    ]


def test_js_relative_above_root_is_unresolved():
    assert resolve("src/app.tsx", "javascript", imp("../../x", is_relative=True), JS_REPO) == [UNRESOLVED]


def test_js_relative_missing_is_unresolved():
    assert resolve("src/app.tsx", "javascript", imp("./nope", is_relative=True), JS_REPO) == [UNRESOLVED]


def test_js_external_names():
    assert resolve("src/app.tsx", "javascript", imp("react"), JS_REPO) == [external("react")]
    assert resolve("src/app.tsx", "javascript", imp("@mui/material/Button"), JS_REPO) == [external("@mui/material")]
    assert resolve("src/app.tsx", "javascript", imp("node:fs"), JS_REPO) == [external("fs")]
    assert resolve("src/app.tsx", "javascript", imp("lodash/fp"), JS_REPO) == [external("lodash")]


# ---------------------------------------------------------------- aliases

def test_alias_resolves_with_extension_guessing():
    rules = [AliasRule(base_dir="", prefix="@/", target_dir="src")]
    assert resolve("src/pages/home.tsx", "tsx", imp("@/components/button"), JS_REPO, rules) == [
        internal("src/components/button.tsx"),
    ]


def test_alias_only_applies_inside_its_config_folder():
    files = ["frontend/src/lib/api.ts", "frontend/src/app.tsx", "other/main.ts"]
    rules = [AliasRule(base_dir="frontend", prefix="@/", target_dir="frontend/src")]
    assert resolve("frontend/src/app.tsx", "tsx", imp("@/lib/api"), files, rules) == [
        internal("frontend/src/lib/api.ts"),
    ]
    # Outside frontend/, the rule doesn't apply -> treated as a package.
    assert resolve("other/main.ts", "typescript", imp("@/lib/api"), files, rules) == [external("@/lib")]


def test_alias_longest_prefix_wins():
    files = ["src/ui/button.tsx", "design/button.tsx", "src/app.tsx"]
    rules = [
        AliasRule(base_dir="", prefix="@/", target_dir="src"),
        AliasRule(base_dir="", prefix="@/ui/", target_dir="design"),
    ]
    assert resolve("src/app.tsx", "tsx", imp("@/ui/button"), files, rules) == [internal("design/button.tsx")]


def test_alias_match_without_file_is_unresolved():
    rules = [AliasRule(base_dir="", prefix="@/", target_dir="src")]
    assert resolve("src/app.tsx", "tsx", imp("@/missing"), JS_REPO, rules) == [UNRESOLVED]


# ---------------------------------------------------------------- html / css

WEB_REPO = ["index.html", "css/site.css", "css/base.css", "static/app.js", "pages/about.html"]


def test_web_strips_query_and_fragment():
    assert resolve("index.html", "html", imp("css/site.css?v=2#top", is_relative=True), WEB_REPO) == [
        internal("css/site.css"),
    ]


def test_web_relative_to_importing_folder():
    assert resolve("css/site.css", "css", imp("base.css", is_relative=True), WEB_REPO) == [
        internal("css/base.css"),
    ]


def test_web_root_path():
    assert resolve("pages/about.html", "html", imp("/static/app.js"), WEB_REPO) == [internal("static/app.js")]


def test_web_cdn_urls_become_external_hosts():
    assert resolve("index.html", "html", imp("https://cdn.example.com/lib.css"), WEB_REPO) == [
        external("cdn.example.com"),
    ]
    assert resolve("index.html", "html", imp("//cdn.example.com/favicon.ico"), WEB_REPO) == [
        external("cdn.example.com"),
    ]


def test_web_data_url_is_ignored():
    assert resolve("index.html", "html", imp("data:,"), WEB_REPO) == []


def test_web_above_root_is_unresolved():
    assert resolve("index.html", "html", imp("../x.css", is_relative=True), WEB_REPO) == [UNRESOLVED]


def test_web_missing_file_is_unresolved():
    assert resolve("index.html", "css", imp("nope.css", is_relative=True), WEB_REPO) == [UNRESOLVED]


def test_web_root_path_in_a_subfolder_app():
    files = ["client/index.html", "client/src/main.jsx", "client/public/vite.svg"]
    assert resolve("client/index.html", "html", imp("/src/main.jsx"), files) == [internal("client/src/main.jsx")]
    assert resolve("client/index.html", "html", imp("/vite.svg"), files) == [internal("client/public/vite.svg")]


def test_web_root_path_from_root_level_file():
    files = ["index.html", "src/main.jsx", "public/vite.svg"]
    assert resolve("index.html", "html", imp("/src/main.jsx"), files) == [internal("src/main.jsx")]
    assert resolve("index.html", "html", imp("/vite.svg"), files) == [internal("public/vite.svg")]


def test_web_root_path_closest_folder_wins():
    files = ["logo.svg", "client/public/logo.svg", "client/pages/about.html"]
    # client/public/ is closer than the repo root, even though it's a public/ match.
    assert resolve("client/pages/about.html", "html", imp("/logo.svg"), files) == [internal("client/public/logo.svg")]
    # Within one folder, the direct file is tried before public/.
    assert resolve("client/pages/about.html", "html", imp("/logo.svg"), files + ["client/logo.svg"]) == [
        internal("client/logo.svg"),
    ]


def test_web_root_path_missing_is_unresolved():
    files = ["client/index.html", "client/src/main.jsx"]
    assert resolve("client/index.html", "html", imp("/missing.js"), files) == [UNRESOLVED]
    assert resolve("client/index.html", "html", imp("/"), files) == [UNRESOLVED]
    assert resolve("client/index.html", "html", imp("/../client/src/main.jsx"), files) == [UNRESOLVED]


def test_css_package_imports_are_external():
    assert resolve("css/site.css", "css", imp("tailwindcss"), WEB_REPO) == [external("tailwindcss")]
    assert resolve("css/site.css", "css", imp("tailwindcss/base"), WEB_REPO) == [external("tailwindcss")]
    assert resolve("css/site.css", "css", imp("@scope/pkg/x"), WEB_REPO) == [external("@scope/pkg")]


def test_css_real_file_wins_over_package():
    files = ["css/site.css", "css/tailwindcss/base"]
    assert resolve("css/site.css", "css", imp("tailwindcss/base"), files) == [internal("css/tailwindcss/base")]


def test_css_file_name_is_never_a_package():
    assert resolve("css/site.css", "css", imp("theme.css"), WEB_REPO + ["css/theme.css"]) == [
        internal("css/theme.css"),
    ]
    assert resolve("css/site.css", "css", imp("theme.css"), WEB_REPO) == [UNRESOLVED]
    assert resolve("css/site.css", "css", imp("theme.css?v=2"), WEB_REPO) == [UNRESOLVED]


def test_css_missing_path_is_unresolved_not_a_package():
    for module in ("./missing", "../missing", "/missing"):
        assert resolve("css/site.css", "css", imp(module), WEB_REPO) == [UNRESOLVED]


def test_html_bare_name_is_never_a_package():
    assert resolve("index.html", "html", imp("tailwindcss"), WEB_REPO) == [UNRESOLVED]
    assert resolve("index.html", "html", imp("tailwindcss/base"), WEB_REPO) == [UNRESOLVED]


def test_unknown_language_is_ignored():
    assert resolve("main.go", "go", imp("fmt"), ["main.go"]) == []

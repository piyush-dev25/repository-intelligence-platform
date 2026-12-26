import json

from app.services.graph.alias_loader import _strip_jsonc, load_alias_rules
from app.services.graph.resolver import AliasRule


ROOT_TSCONFIG = """\
{
  // Next.js style config
  "compilerOptions": {
    /* block comment */
    "baseUrl": ".",
    "paths": {
      "@/*": ["./src/*",],   // trailing comma inside the array
      "exact-alias": ["./src/exact.ts"],
      "~/*": ["./lib/*", "./fallback/*"],
    },
  },
  "homepage": "https://example.com/docs", // "//" inside a string is NOT a comment
}
"""


# Writes a file under tmp_path, creating folders as needed.
def write(tmp_path, relative, text):
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_strip_jsonc_handles_comments_trailing_commas_and_urls():
    data = json.loads(_strip_jsonc(ROOT_TSCONFIG))
    assert data["homepage"] == "https://example.com/docs"
    assert data["compilerOptions"]["paths"]["@/*"] == ["./src/*"]


def test_root_tsconfig_with_comments_and_trailing_commas(tmp_path):
    write(tmp_path, "tsconfig.json", ROOT_TSCONFIG)
    assert load_alias_rules(tmp_path) == [
        AliasRule(base_dir="", prefix="@/", target_dir="src"),
        # "exact-alias" skipped (no wildcard); "~/*" uses only its first target.
        AliasRule(base_dir="", prefix="~/", target_dir="lib"),
    ]


def test_nested_config_baseurl_and_jsconfig(tmp_path):
    write(tmp_path, "frontend/tsconfig.json", '{"compilerOptions": {"baseUrl": "src", "paths": {"@/*": ["*"]}}}')
    write(tmp_path, "site/jsconfig.json", '{"compilerOptions": {"paths": {"#/*": ["./js/*"]}}}')
    assert load_alias_rules(tmp_path) == [
        AliasRule(base_dir="frontend", prefix="@/", target_dir="frontend/src"),
        AliasRule(base_dir="site", prefix="#/", target_dir="site/js"),
    ]


def test_node_modules_configs_are_ignored(tmp_path):
    write(tmp_path, "node_modules/some-lib/tsconfig.json", '{"compilerOptions": {"paths": {"x/*": ["./x/*"]}}}')
    assert load_alias_rules(tmp_path) == []


def test_broken_config_is_skipped_others_still_load(tmp_path, capsys):
    write(tmp_path, "broken/tsconfig.json", '{"compilerOptions": {')
    write(tmp_path, "good/tsconfig.json", '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}')
    assert load_alias_rules(tmp_path) == [AliasRule(base_dir="good", prefix="@/", target_dir="good/src")]
    assert "Skipping alias config" in capsys.readouterr().out

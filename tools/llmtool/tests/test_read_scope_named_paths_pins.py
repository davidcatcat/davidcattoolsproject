"""#3388: pin REPO_PATH_PATTERN parity with spec_preflight and named_paths/warning behaviour."""

import importlib.util
import re
import unittest
from pathlib import Path
from unittest import mock

from llmtool import read_scope_advice

_PREFLIGHT_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "spec_preflight.py"
_PREFLIGHT_SPEC = importlib.util.spec_from_file_location("spec_preflight", _PREFLIGHT_SCRIPT)
_spec_preflight = importlib.util.module_from_spec(_PREFLIGHT_SPEC)
_PREFLIGHT_SPEC.loader.exec_module(_spec_preflight)


class PatternDriftTest(unittest.TestCase):
    def test_pattern_drift_matches_spec_preflight(self):
        self.assertEqual(
            read_scope_advice.REPO_PATH_PATTERN.pattern,
            _spec_preflight.REPO_PATH_PATTERN.pattern,
        )
        self.assertEqual(
            read_scope_advice.REPO_PATH_PATTERN.flags,
            _spec_preflight.REPO_PATH_PATTERN.flags,
        )


class NamedPathsTest(unittest.TestCase):
    def test_named_paths_first_seen_order_without_duplicates(self):
        result = read_scope_advice.named_paths(
            "first docs/b.md then tools/a.py then docs/b.md",
            "next scripts/c.py and tools/a.py again",
        )
        self.assertEqual(result, ["docs/b.md", "tools/a.py", "scripts/c.py"])

    def test_named_paths_searches_nested_lists_tuples_and_json_and_skips_none(self):
        sources = [
            None,
            ["docs/a.md", None, ("tools/b.py", ["scripts/c.py"])],
            (None, {"nested": ".claude/d.json", "count": 3}),
            42,
        ]
        self.assertEqual(
            read_scope_advice.named_paths(*sources),
            ["docs/a.md", "tools/b.py", "scripts/c.py", ".claude/d.json"],
        )
        self.assertEqual(read_scope_advice.named_paths(None, [None, (None,)]), [])

    def test_named_paths_caps_each_text_at_max_text_chars(self):
        limit = read_scope_advice.MAX_TEXT_CHARS
        prefix = "docs/within.md "
        padded = prefix + (" " * (limit - len(prefix))) + "docs/beyond.md"
        self.assertEqual(
            read_scope_advice.named_paths(padded, "scripts/second.py"),
            ["docs/within.md", "scripts/second.py"],
        )

    def test_named_paths_drops_path_over_max_path_chars(self):
        limit = read_scope_advice.MAX_PATH_CHARS
        prefix = "docs/"
        suffix = ".md"
        exact = prefix + ("a" * (limit - len(prefix) - len(suffix))) + suffix
        too_long = prefix + ("b" * (limit - len(prefix) - len(suffix) + 1)) + suffix
        self.assertEqual(len(exact), limit)
        self.assertEqual(len(too_long), limit + 1)
        self.assertEqual(
            read_scope_advice.named_paths(f"{exact} {too_long}"),
            [exact],
        )

    def test_named_paths_drops_parent_directory_segment(self):
        self.assertEqual(
            read_scope_advice.named_paths("docs/../a.md docs/sub/../b.md"),
            [],
        )
        with mock.patch.object(
            read_scope_advice, "REPO_PATH_PATTERN", re.compile(r"\S+")
        ):
            self.assertEqual(
                read_scope_advice.named_paths("docs/../a.md docs/ok.md"),
                ["docs/ok.md"],
            )

    def test_named_paths_strips_leading_and_trailing_slash(self):
        with mock.patch.object(
            read_scope_advice, "REPO_PATH_PATTERN", re.compile(r"\S+")
        ):
            self.assertEqual(
                read_scope_advice.named_paths("/docs/a.md/ /docs/a.md scripts/b.py/"),
                ["docs/a.md", "scripts/b.py"],
            )

    def test_named_paths_boundary_embedded_in_longer_token(self):
        text = (
            "xdocs/a.md my-docs/a.md sub/docs/a.md .docs/a.md _scripts/a.py "
            "docs/a.mdx docs/a.md-bak docs/a.md/extra docs/a.md_2 docs/a.md.bak "
            "(docs/ok.md), scripts/ok.py:10, and tools/ok.json."
        )
        self.assertEqual(
            read_scope_advice.named_paths(text),
            ["docs/ok.md", "scripts/ok.py", "tools/ok.json"],
        )

    def test_named_paths_boundary_trailing_extension(self):
        text = (
            "docs/a.txt scripts/b.sh tools/c.yaml .claude/d.toml "
            "docs/v1.2/notes.v2.md scripts/mod.py tools/cfg.json"
        )
        self.assertEqual(
            read_scope_advice.named_paths(text),
            ["docs/v1.2/notes.v2.md", "scripts/mod.py", "tools/cfg.json"],
        )

    def test_named_paths_boundary_allowed_top_level_folders(self):
        text = (
            "src/a.py tests/b.py eval/c.py claude/d.json .github/e.json "
            "tools/a.py scripts/b.py docs/c.md .claude/d.json"
        )
        self.assertEqual(
            read_scope_advice.named_paths(text),
            ["tools/a.py", "scripts/b.py", "docs/c.md", ".claude/d.json"],
        )


class WarningTest(unittest.TestCase):
    _EXPECTED_HEADER = (
        "SCOPE_ADVICE (#2503): the dispatch continues; fix the spec and resend, or pass "
        "--read-scope-reason to record why it proceeds."
    )

    def test_warning_fixed_first_line(self):
        self.assertEqual(read_scope_advice.warning([]), self._EXPECTED_HEADER)

    def test_warning_renders_kind_path_and_note(self):
        items = [
            read_scope_advice.item(read_scope_advice.READ_MISSING),
            read_scope_advice.item(read_scope_advice.READ_MISSING, "docs/a.md"),
            read_scope_advice.item(read_scope_advice.ROUTE_NO_SHELL, note="no shell"),
            read_scope_advice.item(
                read_scope_advice.COMPANION_READ,
                "scripts/b.py",
                "read companion",
            ),
        ]
        lines = read_scope_advice.warning(items).splitlines()
        self.assertEqual(
            lines,
            [
                self._EXPECTED_HEADER,
                f"- {read_scope_advice.READ_MISSING}",
                f"- {read_scope_advice.READ_MISSING} docs/a.md",
                f"- {read_scope_advice.ROUTE_NO_SHELL}: no shell",
                f"- {read_scope_advice.COMPANION_READ} scripts/b.py: read companion",
            ],
        )


if __name__ == "__main__":
    unittest.main()

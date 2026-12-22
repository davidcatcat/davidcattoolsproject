"""Tests for the per-project Owner-approval URL patterns (#2793).

All values are synthetic, except the public self-development slug and its two
retain-release Issue numbers, which the parity cases compare with the current
lifecycle constants.
"""

import ast
from pathlib import Path
import socket  # noqa: F401  (loaded before the access patches below)
import subprocess  # noqa: F401  (loaded before the access patches below)
import sys
import unittest
from unittest.mock import patch

from llmtool import owner_approval_patterns as patterns_module

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import d6_worktree_lifecycle as lifecycle  # noqa: E402

build = patterns_module.build_owner_approval_patterns
Refusal = patterns_module.OwnerApprovalPatternError

SELF_SLUG = "davidcatcat/davidcattoolsproject"
SELF_ISSUES = (289, 529)
OTHER_SLUG = "example-owner/example.repo"
OTHER_ISSUES = (11, 22)


def _url(slug, issue, comment="7", kind="issues"):
    return ("https://github.com/" + slug + "/" + kind + "/" + str(issue) +
            "#issuecomment-" + comment)


def _self_samples():
    good = _url(SELF_SLUG, 529)
    return (
        _url(SELF_SLUG, 289),
        good,
        _url(SELF_SLUG, 529, comment="1234567890"),
        _url(SELF_SLUG, 352),
        _url(SELF_SLUG, 1256),
        _url(SELF_SLUG, 2890),
        _url(SELF_SLUG, 5290),
        _url(SELF_SLUG, 529, kind="pull"),
        _url(SELF_SLUG, 529, comment=""),
        _url(SELF_SLUG, 529, comment="abc"),
        _url(SELF_SLUG, ""),
        _url(SELF_SLUG, "abc"),
        _url(OTHER_SLUG, 529),
        _url("davidcatcatXdavidcattoolsproject", 529),
        _url(SELF_SLUG + "-fork", 529),
        _url(SELF_SLUG.upper(), 529),
        good.replace("https://", "http://"),
        good.replace("github.com", "githubXcom"),
        good.replace("#issuecomment-7", ""),
        good + "\n",
        good + "/extra",
        " " + good,
        "prefix" + good,
        "not-a-url",
        "",
    )


class OwnerApprovalPatternsTest(unittest.TestCase):
    def _assert_same_decisions(self, built, current):
        decisions = set()
        for sample in _self_samples():
            with self.subTest(sample=sample):
                expected = current.fullmatch(sample) is not None
                self.assertEqual(built.fullmatch(sample) is not None, expected)
                decisions.add(expected)
        # The samples must exercise both acceptance and rejection.
        self.assertEqual(decisions, {True, False})

    def test_self_slug_retain_release_matches_lifecycle_rule(self):
        built = build(SELF_SLUG, SELF_ISSUES).retain_release
        current = lifecycle._retain_release_re(
            {"slug": SELF_SLUG, "retain_release_issues": SELF_ISSUES})
        self._assert_same_decisions(built, current)
        self.assertEqual(built.pattern, current.pattern)
        self.assertEqual(built.flags, current.flags)

    def test_self_slug_discard_matches_lifecycle_rule(self):
        built = build(SELF_SLUG, SELF_ISSUES).discard
        current = lifecycle._discard_re({"slug": SELF_SLUG})
        self._assert_same_decisions(built, current)
        self.assertEqual(built.pattern, current.pattern)
        self.assertEqual(built.flags, current.flags)

    def test_retain_release_is_built_like_the_lifecycle_helper(self):
        for slug, issues in ((SELF_SLUG, SELF_ISSUES),
                             (OTHER_SLUG, OTHER_ISSUES),
                             (OTHER_SLUG, [33])):
            with self.subTest(slug=slug, issues=issues):
                helper = lifecycle._retain_release_re(
                    {"slug": slug, "retain_release_issues": issues})
                self.assertEqual(build(slug, issues).retain_release.pattern,
                                 helper.pattern)

    def test_selected_slug_controls_both_patterns(self):
        built = build(OTHER_SLUG, OTHER_ISSUES)
        for issue in OTHER_ISSUES:
            self.assertIsNotNone(
                built.retain_release.fullmatch(_url(OTHER_SLUG, issue)))
        self.assertIsNone(built.retain_release.fullmatch(_url(OTHER_SLUG, 33)))
        self.assertIsNotNone(built.discard.fullmatch(_url(OTHER_SLUG, 33)))
        for rejected in (
                _url(SELF_SLUG, 11),
                # The dot in the slug is literal, not a wildcard.
                _url("example-owner/exampleXrepo", 11),
                _url(OTHER_SLUG, 11, kind="pull")):
            with self.subTest(rejected=rejected):
                self.assertIsNone(built.retain_release.fullmatch(rejected))
                self.assertIsNone(built.discard.fullmatch(rejected))

    def test_configured_bounds_are_accepted(self):
        for issues in ([1], [10 ** 9], list(range(1, 9))):
            with self.subTest(issues=issues):
                built = build(OTHER_SLUG, issues)
                self.assertIsNotNone(built.retain_release.fullmatch(
                    _url(OTHER_SLUG, issues[-1])))

    def _assert_refused(self, slug, issues):
        with self.assertRaises(Refusal) as caught:
            build(slug, issues)
        error = caught.exception
        self.assertEqual(error.code, "TRUST_SCHEMA_INVALID")
        self.assertEqual(str(error), "TRUST_SCHEMA_INVALID")
        self.assertEqual(error.args, ("TRUST_SCHEMA_INVALID",))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        self.assertEqual(vars(error), {"code": "TRUST_SCHEMA_INVALID"})

    def test_unconfigured_values_refuse_like_the_lifecycle_helper(self):
        cases = (
            (None, OTHER_ISSUES),
            (OTHER_SLUG, None),
            (OTHER_SLUG, []),
            (OTHER_SLUG, ()),
            (None, None),
        )
        for slug, issues in cases:
            with self.subTest(slug=slug, issues=issues):
                with self.assertRaises(lifecycle.TrustError) as helper:
                    lifecycle._retain_release_re(
                        {"slug": slug, "retain_release_issues": issues})
                self.assertEqual(helper.exception.code, "TRUST_SCHEMA_INVALID")
                self._assert_refused(slug, issues)

    def test_malformed_slug_is_refused(self):
        for slug in (
                "", "example-owner", "/example-repo", "example-owner/",
                "example-owner//example-repo", "example-owner/example-repo/more",
                "example-owner/.", "example-owner/..", "../example-repo",
                "example-owner/example repo", "example-owner/example-repo\n",
                "example-owner/(?:a|b)", ".*/.*",
                b"example-owner/example-repo", 7, ["example-owner/example-repo"]):
            with self.subTest(slug=slug):
                self._assert_refused(slug, OTHER_ISSUES)

    def test_malformed_issues_are_refused(self):
        for issues in (
                [0], [-1], [True], [1.0], ["11"], ["[0-9]+"], [11, None],
                [[11]], [11, 11], [10 ** 9 + 1], list(range(1, 10)),
                11, "11", {11}, {11: 22}):
            with self.subTest(issues=issues):
                self._assert_refused(OTHER_SLUG, issues)

    def test_refusal_never_shows_the_offending_value(self):
        marker = "synthetic-offending-marker"
        for slug, issues in ((marker, OTHER_ISSUES), (OTHER_SLUG, [marker])):
            with self.subTest(slug=slug, issues=issues):
                with self.assertRaises(Refusal) as caught:
                    build(slug, issues)
                self.assertNotIn(marker, str(caught.exception))
                self.assertNotIn(marker, repr(caught.exception))

    def test_build_and_refusal_use_no_file_process_or_network(self):
        blocked = AssertionError("external access")
        with patch("builtins.open", side_effect=blocked), \
                patch("os.open", side_effect=blocked), \
                patch("os.stat", side_effect=blocked), \
                patch("subprocess.Popen", side_effect=blocked), \
                patch("socket.socket", side_effect=blocked):
            built = build(OTHER_SLUG, OTHER_ISSUES)
            with self.assertRaises(Refusal):
                build(None, OTHER_ISSUES)
        self.assertIsNotNone(built.discard.fullmatch(_url(OTHER_SLUG, 11)))

    def test_module_imports_only_pure_standard_modules(self):
        source = Path(patterns_module.__file__).read_text(encoding="utf-8")
        imported = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
        self.assertEqual(imported, {"re", "typing"})


if __name__ == "__main__":
    unittest.main()

"""Tests for ``llmtool/project_key_suggest.py``.

Every case uses synthetic slugs: no real repository, no owner- or
repository-specific literal and no credential-shaped value appears in
this file. Every successful suggestion is asserted to pass the existing
strict project key check (``check_key`` from ``llmtool/project_key.py``);
every refusal is asserted to carry only the fixed code
``PROJECT_KEY_INVALID`` and no input value. The code under test is pure
and performs no I/O; these tests call the function directly and register
nothing. The lowercasing-before-replacement order is covered with a
character whose lower-case form is the ASCII letter ``k`` (K, U+212A)
and with a character whose lower-case form expands to two characters
(the dotted capital I, U+0130).
"""

import unittest

import llmtool.project_key_suggest as project_key_suggest
from llmtool.project_key import (
    PROJECT_KEY_INVALID,
    ProjectKeyError,
    check_key,
)
from llmtool.project_key_suggest import suggest_project_key


class _Slug(str):
    """A ``str`` subclass, used to check type strictness."""


_TYPICAL = (
    ("acme/widget", "widget"),
    ("acme/Widget", "widget"),
    ("acme/My_Repo", "my-repo"),
    ("acme/My__Repo", "my-repo"),
    ("acme/My-Repo-123", "my-repo-123"),
    # K (U+212A) lowercases to the ASCII letter k: lowercasing happens
    # before the run replacement.
    ("acme/\u212ait", "kit"),
    ("acme/\u212ait-", "kit"),
    # The dotted capital I (U+0130) lowercases to "i" plus a dot.
    ("acme/A\u0130BC", "ai-bc"),
    ("acme/WIDGET 42!", "widget-42"),
    ("acme/...dots...", "dots"),
    ("acme/UP-per--case_9", "up-per-case-9"),
    ("acme/0", "0"),
    ("acme/café", "caf"),
    ("acme/" + "a" * 64, "a" * 64),
    ("acme/" + "a" * 65, "a" * 64),
    ("acme/" + "a" * 63 + "-bb", "a" * 63),
)

# Slugs whose name part normalizes to nothing valid.
_EMPTY_REMAINING_SLUGS = (
    "acme/___",
    "acme/---",
    "acme/...",
    "acme/!?",
    "acme/\u2026",
    # Characters whose lower-case form is not ASCII are dropped by the
    # run replacement, so nothing valid remains.
    "acme/\u017f\u00c4\u00d6\u00dc",
    "acme/" + "-" * 70,
)

# Slugs that are not of the form owner/name.
_MALFORMED_SLUGS = (
    "acme/",
    "/widget",
    "/",
    "",
    "widget",
    "a/b/c",
)

_NON_STRING_SLUGS = (
    None,
    7,
    3.5,
    b"acme/widget",
    ["acme", "widget"],
)


class TypicalSlugTest(unittest.TestCase):
    def test_typical_slugs_give_the_expected_suggestion(self):
        for slug, expected in _TYPICAL:
            with self.subTest(slug=slug):
                self.assertEqual(suggest_project_key(slug), expected)

    def test_every_suggestion_passes_the_existing_key_check(self):
        for slug, expected in _TYPICAL:
            with self.subTest(slug=slug):
                result = suggest_project_key(slug)
                self.assertIsInstance(result, str)
                self.assertEqual(check_key(result), expected)


class RefusalTest(unittest.TestCase):
    def _assert_refused(self, value):
        with self.assertRaises(ProjectKeyError) as ctx:
            suggest_project_key(value)
        self.assertEqual(ctx.exception.code, PROJECT_KEY_INVALID)
        message = str(ctx.exception)
        self.assertEqual(message, PROJECT_KEY_INVALID)
        if isinstance(value, str) and value:
            self.assertNotIn(value, message)

    def test_slugs_leaving_nothing_valid_refuse_with_the_fixed_code(self):
        for slug in _EMPTY_REMAINING_SLUGS:
            with self.subTest(slug=slug):
                self._assert_refused(slug)

    def test_malformed_slugs_refuse_with_the_fixed_code(self):
        for value in _MALFORMED_SLUGS:
            with self.subTest(value=value):
                self._assert_refused(value)

    def test_non_string_input_refuses_with_the_fixed_code(self):
        for value in _NON_STRING_SLUGS:
            with self.subTest(value=value):
                self._assert_refused(value)

    def test_str_subclass_is_refused(self):
        self._assert_refused(_Slug("acme/widget"))


class RefusalCodeTest(unittest.TestCase):
    def test_refusal_message_is_the_bare_code(self):
        with self.assertRaises(ProjectKeyError) as ctx:
            suggest_project_key("acme/___")
        message = str(ctx.exception)
        self.assertEqual(message, PROJECT_KEY_INVALID)
        self.assertRegex(message, r"\A[A-Z0-9_]+\Z")

    def test_refusal_code_is_the_existing_key_check_code(self):
        with self.assertRaises(ProjectKeyError) as ctx:
            check_key("")
        self.assertEqual(ctx.exception.code, PROJECT_KEY_INVALID)


class SuggestionOnlyTest(unittest.TestCase):
    def test_the_module_exposes_only_the_suggestion(self):
        self.assertEqual(
            project_key_suggest.__all__, ["suggest_project_key"])

    def test_the_same_slug_gives_the_same_suggestion(self):
        for slug, _ in _TYPICAL:
            with self.subTest(slug=slug):
                self.assertEqual(suggest_project_key(slug),
                                 suggest_project_key(slug))


if __name__ == '__main__':
    unittest.main()

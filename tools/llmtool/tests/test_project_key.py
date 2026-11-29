"""Synthetic tests for the strict A13.1 project-key checks."""

import unittest

from llmtool.project_key import (
    PROJECT_KEY_COLLISION,
    PROJECT_KEY_INVALID,
    ProjectKeyError,
    check_key,
    check_key_collision,
)


class KeyCheckTests(unittest.TestCase):
    def assert_refuses_invalid(self, value):
        with self.assertRaises(ProjectKeyError) as caught:
            check_key(value)
        self.assertEqual(caught.exception.code, PROJECT_KEY_INVALID)
        self.assertEqual(str(caught.exception), PROJECT_KEY_INVALID)

    def test_accepts_valid_keys(self):
        valid = (
            "a",
            "7",
            "abc",
            "a-b",
            "project-01",
            "a" * 64,
            "a" + "-" * 62 + "b",
        )
        for value in valid:
            with self.subTest(value=repr(value)):
                self.assertEqual(check_key(value), value)

    def test_refuses_type_substring_and_boundary_lengths(self):
        self.assert_refuses_invalid(None)
        self.assert_refuses_invalid(7)
        self.assert_refuses_invalid(b"abc")
        self.assert_refuses_invalid("")
        self.assert_refuses_invalid("a" * 65)

    def test_refuses_uppercase(self):
        self.assert_refuses_invalid("Abc")
        self.assert_refuses_invalid("abc-DEF")
        self.assert_refuses_invalid("A")

    def test_refuses_invalid_characters(self):
        for value in ("a b", "a_b", "a.b", "a/b", "a\tx"):
            with self.subTest(value=repr(value)):
                self.assert_refuses_invalid(value)

    def test_refuses_non_ascii(self):
        for value in ("caf\u00e9", "\u00fcber-7", "a\u2010b", "\u03b1"):
            with self.subTest(value=repr(value)):
                self.assert_refuses_invalid(value)

    def test_refuses_leading_or_trailing_hyphen(self):
        for value in ("-", "-abc", "abc-", "--a-b-"):
            with self.subTest(value=repr(value)):
                self.assert_refuses_invalid(value)

    def test_refuses_trailing_newline_and_other_scaffolding(self):
        for value in ("abc\n", "abc\n\n", "abc\r\n", " abc", "abc ", "\nabc"):
            with self.subTest(value=repr(value)):
                self.assert_refuses_invalid(value)

    def test_whole_string_match_refuses_embedded_newline_too(self):
        self.assert_refuses_invalid("ab\ncd")

    def test_raw_value_is_checked_not_trimmed_folded_or_normalized(self):
        # None of the raw forms of a strict key is accepted.
        self.assert_refuses_invalid("abc\n")
        self.assert_refuses_invalid(" ABC ")
        self.assert_refuses_invalid("ABC")
        self.assertEqual(check_key("abc"), "abc")

    def test_error_carries_code_not_value(self):
        sentinel = "bad value\n"
        with self.assertRaises(ProjectKeyError) as caught:
            check_key(sentinel)
        self.assertEqual(caught.exception.code, PROJECT_KEY_INVALID)
        self.assertEqual(str(caught.exception), PROJECT_KEY_INVALID)
        self.assertNotIn(sentinel, str(caught.exception))


class CollisionCheckTests(unittest.TestCase):
    def assert_refuses_collision(self, key, **kwargs):
        with self.assertRaises(ProjectKeyError) as caught:
            check_key_collision(key, **kwargs)
        self.assertEqual(caught.exception.code, PROJECT_KEY_COLLISION)
        self.assertEqual(str(caught.exception), PROJECT_KEY_COLLISION)

    def test_accepts_key_with_no_collision(self):
        self.assertIs(
            check_key_collision("new-key", ("other-key",), ("orphan",)), True)

    def test_refuses_registered_key_and_its_case_fold(self):
        self.assert_refuses_collision("abc", registered_keys=("abc",))
        self.assert_refuses_collision("abc", registered_keys=("ABC",))
        self.assert_refuses_collision("ABC", registered_keys=("abc",))
        self.assert_refuses_collision("abc-1", registered_keys=("ABC-1",))

    def test_refuses_entry_that_differs_only_in_case(self):
        self.assert_refuses_collision("abc", entry_names=("ABC",))
        self.assert_refuses_collision("ABC", entry_names=("abc",))
        self.assert_refuses_collision("a-b", entry_names=("A-b",))

    def test_refuses_orphan_entry(self):
        self.assert_refuses_collision("orphan", entry_names=("orphan",))
        self.assert_refuses_collision("orphan", entry_names=("ORPHAN",))
        self.assert_refuses_collision(
            "abc", registered_keys=("other",), entry_names=("ORPHAN", "abc"))

    def test_refuses_case_twin_entry(self):
        self.assert_refuses_collision("abc", entry_names=("abc", "ABC"))
        self.assert_refuses_collision("abc", entry_names=("AbC", "aBc"))
        self.assert_refuses_collision("abc", entry_names=("ABC", "abc"))

    def test_existing_key_own_entry_byte_for_byte_accepts(self):
        self.assertIs(check_key_collision("abc", entry_names=("abc",),
                                          existing=True), True)
        self.assertIs(check_key_collision(
            "abc", registered_keys=("other",), entry_names=("abc",),
            existing=True), True)

    def test_existing_key_refused_when_other_entry_is_case_twin(self):
        self.assert_refuses_collision(
            "abc", entry_names=("abc", "AbC"), existing=True)
        self.assert_refuses_collision(
            "abc", entry_names=("AbC", "abc"), existing=True)
        self.assert_refuses_collision(
            "abc", entry_names=("abc", "abc"), existing=True)

    def test_existing_key_refused_when_entry_differs_only_in_case(self):
        self.assert_refuses_collision("abc", entry_names=("ABC",), existing=True)
        self.assert_refuses_collision("ABC", entry_names=("abc",), existing=True)

    def test_existing_key_refused_when_entry_missing(self):
        self.assert_refuses_collision("abc", entry_names=(), existing=True)
        self.assert_refuses_collision("abc", entry_names=("other",),
                                      existing=True)

    def test_non_ascii_entry_names_never_collide(self):
        # ASCII-only folding: K does not fold to k (Unicode
        # lowercasing would), so a non-ASCII name must never produce
        # a case-folded collision with an ASCII key.
        self.assertIs(check_key_collision("k", entry_names=("\u012b",)), True)
        self.assertIs(
            check_key_collision("k", registered_keys=("\u012b",)), True)
        self.assertIs(
            check_key_collision(
                "k", entry_names=("k", "\u012b"), existing=True), True)

    def test_ascii_uppercase_folds_to_lower(self):
        # Real ASCII twins still collide.
        self.assert_refuses_collision("k", entry_names=("K",))
        self.assert_refuses_collision("k", entry_names=("k", "K"),
                                      existing=True)
        self.assertIs(check_key_collision("k", entry_names=("k",),
                                          existing=True), True)

    def test_inputs_are_treated_as_data_no_filesystem_access(self):
        # Entry names may be any string, including names of existing files
        # on this machine; the module must not touch the filesystem.
        self.assertIs(check_key_collision("new-key", entry_names=("", ".")), True)
        with self.assertRaises(ProjectKeyError) as caught:
            check_key_collision("abc", entry_names=("ABC",))
        self.assertEqual(caught.exception.code, PROJECT_KEY_COLLISION)
        self.assertEqual(str(caught.exception), PROJECT_KEY_COLLISION)


if __name__ == "__main__":
    unittest.main()

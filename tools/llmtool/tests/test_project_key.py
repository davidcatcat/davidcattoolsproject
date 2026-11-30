"""Synthetic tests for the strict A13.1 project-key checks."""

import unittest

from llmtool.project_key import (
    PROJECT_KEY_COLLISION,
    PROJECT_KEY_INVALID,
    PROJECT_REGISTRY_INVALID,
    ProjectKeyError,
    check_key,
    check_key_collision,
    check_registry,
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


class RegistryCheckTests(unittest.TestCase):
    # Synthetic fixtures; no real registry data.
    DIGEST_A = "0123456789abcdef" * 4
    DIGEST_B = "fedcba9876543210" * 4

    def assert_refuses(self, document):
        with self.assertRaises(ProjectKeyError) as caught:
            check_registry(document)
        self.assertEqual(caught.exception.code, PROJECT_REGISTRY_INVALID)
        self.assertEqual(str(caught.exception), PROJECT_REGISTRY_INVALID)

    def valid_document(self, legacy=None):
        return {
            "schema_version": 1,
            "projects": {
                "alpha": {"trust_sha256": self.DIGEST_A},
                "beta-2": {"trust_sha256": self.DIGEST_B},
            },
            "legacy_migration": legacy,
        }

    def test_accepts_valid_document(self):
        self.assertIs(check_registry(self.valid_document()), True)
        self.assertIs(
            check_registry(self.valid_document(
                {"project_id": "alpha",
                 "legacy_trust_sha256": self.DIGEST_B})), True)

    def test_refuses_wrong_document_type(self):
        for document in (None, 1, "registry", (), [], [self.valid_document()]):
            with self.subTest(document=repr(document)):
                self.assert_refuses(document)

    def test_refuses_dict_subclass_and_mutablemapping(self):
        class SubDict(dict):
            pass
        self.assert_refuses(SubDict(self.valid_document()))
        from collections import UserDict
        self.assert_refuses(UserDict(self.valid_document()))

    def test_refuses_missing_extra_and_renamed_top_level_keys(self):
        for missing in ("schema_version", "projects", "legacy_migration"):
            doc = self.valid_document()
            del doc[missing]
            with self.subTest(missing=missing):
                self.assert_refuses(doc)
        for extra in ("trust", "extra", "schema_version_x"):
            doc = self.valid_document()
            doc[extra] = None
            with self.subTest(extra=extra):
                self.assert_refuses(doc)
        doc = self.valid_document()
        doc["projects_v2"] = doc.pop("projects")
        self.assert_refuses(doc)

    def test_refuses_wrong_schema_version(self):
        for version in (0, 2, "1", True, False, 1.0, None, [1]):
            doc = self.valid_document()
            doc["schema_version"] = version
            with self.subTest(version=repr(version)):
                self.assert_refuses(doc)
        # 1 as a bool is specifically refused.
        doc = self.valid_document()
        doc["schema_version"] = True
        self.assert_refuses(doc)
        self.assertIs(check_key("1"), "1")

    def test_refuses_wrong_projects_type(self):
        for projects in (None, 1, "projects", (), [], ["alpha"]):
            doc = self.valid_document()
            doc["projects"] = projects
            with self.subTest(projects=repr(projects)):
                self.assert_refuses(doc)
        class SubDict(dict):
            pass
        doc = self.valid_document()
        doc["projects"] = SubDict(doc["projects"])
        self.assert_refuses(doc)

    def test_refuses_invalid_project_keys(self):
        for key in (None, 7, b"alpha", "", "Alpha", "a" * 65, "-abc",
                    "abc ", "abc\n", "a_b", "a b"):
            doc = self.valid_document()
            doc["projects"][key] = {"trust_sha256": self.DIGEST_A}
            with self.subTest(key=repr(key)):
                self.assert_refuses(doc)

    def test_refuses_wrong_entry_shape(self):
        doc = self.valid_document()
        doc["projects"]["alpha"] = None
        self.assert_refuses(doc)
        doc = self.valid_document()
        doc["projects"]["alpha"] = [self.DIGEST_A]
        self.assert_refuses(doc)
        doc = self.valid_document()
        doc["projects"]["alpha"] = {}
        self.assert_refuses(doc)
        doc = self.valid_document()
        doc["projects"]["alpha"] = {"trust_sha256": self.DIGEST_A,
                                    "name": "alpha"}
        self.assert_refuses(doc)
        doc = self.valid_document()
        doc["projects"]["alpha"] = {"name": "alpha"}
        self.assert_refuses(doc)
        class SubDict(dict):
            pass
        doc = self.valid_document()
        doc["projects"]["alpha"] = SubDict({"trust_sha256": self.DIGEST_A})
        self.assert_refuses(doc)

    def test_refuses_invalid_trust_digest(self):
        for digest in (None, 1, b"0" * 64, "", "0" * 63, "0" * 65,
                       "ABCDEF0123456789" * 4,
                       "0" * 63 + "g",
                       "0" * 31 + " " + "0" * 32,
                       "0" * 63 + "\n",
                       "0" * 63 + "\u00e9"):
            doc = self.valid_document()
            doc["projects"]["alpha"]["trust_sha256"] = digest
            with self.subTest(digest=repr(digest)):
                self.assert_refuses(doc)

    def test_refuses_wrong_legacy_migration_type(self):
        for legacy in (1, "alpha", [], "migrate", ()):
            doc = self.valid_document(legacy)
            with self.subTest(legacy=repr(legacy)):
                self.assert_refuses(doc)
        class SubDict(dict):
            pass
        doc = self.valid_document(
            SubDict({"project_id": "alpha",
                     "legacy_trust_sha256": self.DIGEST_B}))
        self.assert_refuses(doc)

    def test_refuses_wrong_legacy_migration_keys(self):
        base = {"project_id": "alpha", "legacy_trust_sha256": self.DIGEST_B}
        for missing in ("project_id", "legacy_trust_sha256"):
            legacy = dict(base)
            del legacy[missing]
            with self.subTest(missing=missing):
                self.assert_refuses(self.valid_document(legacy))
        for extra in ("target", "project_id_v2", "note"):
            legacy = dict(base)
            legacy[extra] = None
            with self.subTest(extra=extra):
                self.assert_refuses(self.valid_document(legacy))

    def test_refuses_legacy_project_id_not_in_projects(self):
        for project_id in (None, 7, "", "unknown", "ALPHA", "alpha ",
                           [1, 2]):
            doc = self.valid_document(
                {"project_id": project_id,
                 "legacy_trust_sha256": self.DIGEST_B})
            with self.subTest(project_id=repr(project_id)):
                self.assert_refuses(doc)

    def test_refuses_invalid_legacy_trust_digest(self):
        for digest in (None, 1, "0" * 63, "0" * 65,
                       "ABCDEF0123456789" * 4,
                       "0" * 63 + "g",
                       "0" * 63 + "\n"):
            doc = self.valid_document(
                {"project_id": "beta-2", "legacy_trust_sha256": digest})
            with self.subTest(digest=repr(digest)):
                self.assert_refuses(doc)

    def test_error_carries_code_not_document(self):
        doc = self.valid_document()
        doc["schema_version"] = "1"
        with self.assertRaises(ProjectKeyError) as caught:
            check_registry(doc)
        self.assertEqual(caught.exception.code, PROJECT_REGISTRY_INVALID)
        self.assertEqual(str(caught.exception), PROJECT_REGISTRY_INVALID)
        self.assertNotIn("alpha", str(caught.exception))


if __name__ == "__main__":
    unittest.main()

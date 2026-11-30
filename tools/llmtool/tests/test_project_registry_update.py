"""Synthetic unit tests for the pure A13.1 project registry update transform."""

from copy import deepcopy
import hashlib
import unittest

from llmtool.project_registry_update import (
    PROJECT_KEY_COLLISION,
    PROJECT_KEY_INVALID,
    PROJECT_LEGACY_ALREADY_MIGRATED,
    PROJECT_REGISTRY_INVALID,
    PROJECT_REGISTRY_MISSING,
    ProjectRegistryUpdateError,
    update_registry,
)

_DIGEST_A = "0123456789abcdef" * 4
_DIGEST_B = "fedcba9876543210" * 4
_SYNTHETIC_BYTES_A = b'{"synthetic": "alpha"}'
_SYNTHETIC_BYTES_B = b'{"synthetic": "beta"}'


class ProjectRegistryUpdateTests(unittest.TestCase):
    def assert_refuses(self, code, *args, **kwargs):
        with self.assertRaises(ProjectRegistryUpdateError) as caught:
            update_registry(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)
        return caught.exception

    def test_absent_registry_with_empty_entries_registers_without_marker(self):
        result = update_registry(None, "alpha-repo", _SYNTHETIC_BYTES_A)
        expected_digest = hashlib.sha256(_SYNTHETIC_BYTES_A).hexdigest()
        self.assertEqual(
            result,
            {
                "schema_version": 1,
                "projects": {"alpha-repo": {"trust_sha256": expected_digest}},
                "legacy_migration": None,
            },
        )

    def test_absent_registry_with_non_empty_entries_refuses_missing(self):
        self.assert_refuses(
            PROJECT_REGISTRY_MISSING,
            None,
            "alpha-repo",
            _SYNTHETIC_BYTES_A,
            entry_names=("orphan",),
        )

    def test_ordinary_registration_preserves_existing_records_and_input(self):
        original = {
            "schema_version": 1,
            "projects": {"alpha-repo": {"trust_sha256": _DIGEST_A}},
            "legacy_migration": None,
        }
        snapshot = deepcopy(original)

        result = update_registry(
            original,
            "beta-2",
            _SYNTHETIC_BYTES_B,
            entry_names=("alpha-repo",),
        )
        expected_digest = hashlib.sha256(_SYNTHETIC_BYTES_B).hexdigest()
        self.assertEqual(original, snapshot)
        self.assertEqual(
            result,
            {
                "schema_version": 1,
                "projects": {
                    "alpha-repo": {"trust_sha256": _DIGEST_A},
                    "beta-2": {"trust_sha256": expected_digest},
                },
                "legacy_migration": None,
            },
        )
        self.assertIsNot(result["projects"]["alpha-repo"], original["projects"]["alpha-repo"])

    def test_ordinary_registration_preserves_existing_migration_marker(self):
        original = {
            "schema_version": 1,
            "projects": {"alpha-repo": {"trust_sha256": _DIGEST_A}},
            "legacy_migration": {
                "project_id": "alpha-repo",
                "legacy_trust_sha256": _DIGEST_B,
            },
        }
        snapshot = deepcopy(original)

        result = update_registry(original, "beta-2", _SYNTHETIC_BYTES_B)
        self.assertEqual(original, snapshot)
        self.assertEqual(
            result["legacy_migration"],
            {
                "project_id": "alpha-repo",
                "legacy_trust_sha256": _DIGEST_B,
            },
        )
        self.assertIsNot(result["legacy_migration"], original["legacy_migration"])

    def test_migration_from_absent_registry_sets_marker(self):
        result = update_registry(
            None,
            "legacy-proj",
            _SYNTHETIC_BYTES_A,
            legacy_trust_sha256=_DIGEST_B,
        )
        expected_digest = hashlib.sha256(_SYNTHETIC_BYTES_A).hexdigest()
        self.assertEqual(
            result,
            {
                "schema_version": 1,
                "projects": {"legacy-proj": {"trust_sha256": expected_digest}},
                "legacy_migration": {
                    "project_id": "legacy-proj",
                    "legacy_trust_sha256": _DIGEST_B,
                },
            },
        )

    def test_migration_from_existing_registry_sets_marker_and_keeps_records(self):
        original = {
            "schema_version": 1,
            "projects": {"alpha-repo": {"trust_sha256": _DIGEST_A}},
            "legacy_migration": None,
        }
        snapshot = deepcopy(original)

        result = update_registry(
            original,
            "legacy-proj",
            _SYNTHETIC_BYTES_B,
            legacy_trust_sha256=_DIGEST_B,
        )
        expected_digest = hashlib.sha256(_SYNTHETIC_BYTES_B).hexdigest()
        self.assertEqual(original, snapshot)
        self.assertEqual(
            result,
            {
                "schema_version": 1,
                "projects": {
                    "alpha-repo": {"trust_sha256": _DIGEST_A},
                    "legacy-proj": {"trust_sha256": expected_digest},
                },
                "legacy_migration": {
                    "project_id": "legacy-proj",
                    "legacy_trust_sha256": _DIGEST_B,
                },
            },
        )

    def test_migration_refuses_when_marker_already_set(self):
        original = {
            "schema_version": 1,
            "projects": {"alpha-repo": {"trust_sha256": _DIGEST_A}},
            "legacy_migration": {
                "project_id": "alpha-repo",
                "legacy_trust_sha256": _DIGEST_B,
            },
        }
        self.assert_refuses(
            PROJECT_LEGACY_ALREADY_MIGRATED,
            original,
            "beta-2",
            _SYNTHETIC_BYTES_B,
            legacy_trust_sha256=_DIGEST_A,
        )

    def test_refuses_invalid_project_key(self):
        for bad_key in (None, 123, "", "Alpha", "-abc", "abc-", "abc\n", "a/b"):
            with self.subTest(bad_key=repr(bad_key)):
                self.assert_refuses(
                    PROJECT_KEY_INVALID,
                    None,
                    bad_key,
                    _SYNTHETIC_BYTES_A,
                )

    def test_refuses_key_collisions_against_registry_and_entries(self):
        doc = {
            "schema_version": 1,
            "projects": {"alpha-repo": {"trust_sha256": _DIGEST_A}},
            "legacy_migration": None,
        }
        self.assert_refuses(
            PROJECT_KEY_COLLISION,
            doc,
            "alpha-repo",
            _SYNTHETIC_BYTES_A,
        )
        self.assert_refuses(
            PROJECT_KEY_COLLISION,
            doc,
            "orphan-dir",
            _SYNTHETIC_BYTES_A,
            entry_names=("ORPHAN-DIR",),
        )

    def test_refuses_invalid_registry_document(self):
        for bad_doc in (
            {},
            [],
            "registry",
            {"schema_version": 2, "projects": {}, "legacy_migration": None},
            {
                "schema_version": 1,
                "projects": {"BadKey": {"trust_sha256": _DIGEST_A}},
                "legacy_migration": None,
            },
            {
                "schema_version": 1,
                "projects": {"alpha": {"trust_sha256": _DIGEST_A}},
                "legacy_migration": {
                    "project_id": "missing",
                    "legacy_trust_sha256": _DIGEST_B,
                },
            },
        ):
            with self.subTest(bad_doc=repr(bad_doc)):
                self.assert_refuses(
                    PROJECT_REGISTRY_INVALID,
                    bad_doc,
                    "beta-2",
                    _SYNTHETIC_BYTES_B,
                )

    def test_refuses_invalid_trust_bytes_entry_names_and_legacy_digest(self):
        for bad_bytes in (None, "not-bytes", 42, bytearray(b"abc")):
            with self.subTest(bad_bytes=repr(bad_bytes)):
                self.assert_refuses(
                    PROJECT_REGISTRY_INVALID,
                    None,
                    "alpha-repo",
                    bad_bytes,
                )

        for bad_entries in (None, "orphan", b"orphan", [123], ("ok", None)):
            with self.subTest(bad_entries=repr(bad_entries)):
                self.assert_refuses(
                    PROJECT_REGISTRY_INVALID,
                    None,
                    "alpha-repo",
                    _SYNTHETIC_BYTES_A,
                    entry_names=bad_entries,
                )

        for bad_digest in ("", "0" * 63, "0" * 65, _DIGEST_A.upper(), 123, _DIGEST_A + "\n"):
            with self.subTest(bad_digest=repr(bad_digest)):
                self.assert_refuses(
                    PROJECT_REGISTRY_INVALID,
                    None,
                    "alpha-repo",
                    _SYNTHETIC_BYTES_A,
                    legacy_trust_sha256=bad_digest,
                )

    def test_refusal_never_exposes_offending_values(self):
        sentinel_key = "BAD_SENTINEL_KEY"
        err = self.assert_refuses(
            PROJECT_KEY_INVALID,
            None,
            sentinel_key,
            _SYNTHETIC_BYTES_A,
        )
        self.assertNotIn(sentinel_key, str(err))

        sentinel_entry = "ORPHAN_SENTINEL"
        err = self.assert_refuses(
            PROJECT_REGISTRY_MISSING,
            None,
            "alpha-repo",
            _SYNTHETIC_BYTES_A,
            entry_names=(sentinel_entry,),
        )
        self.assertNotIn(sentinel_entry, str(err))


if __name__ == "__main__":
    unittest.main()

"""Tests for check_project_operation and check_trust_digest_unchanged."""

import unittest

from llmtool.project_operation_checks import (
    check_project_operation,
    check_trust_digest_unchanged,
)
from llmtool.trust import TrustError


class ProjectOperationChecksTest(unittest.TestCase):
    def _assert_error(self, code, func, *args):
        with self.assertRaises(TrustError) as caught:
            func(*args)
        self.assertEqual(caught.exception.code, code)

    def test_unsupported_project_operations_refused(self):
        for operation in (
            "update_project",
            "revalidate_project",
            "unregister_project",
            "rollback_migration",
        ):
            with self.subTest(operation=operation):
                self._assert_error(
                    "PROJECT_OPERATION_UNSUPPORTED",
                    check_project_operation,
                    operation,
                )

    def test_unknown_operation_name_refused_with_same_code(self):
        for operation in (
            "create_project",
            "migrate_project",
            "rollback",
            "update",
            "unregister",
            "update_project_extra",
        ):
            with self.subTest(operation=operation):
                self._assert_error(
                    "PROJECT_OPERATION_UNSUPPORTED",
                    check_project_operation,
                    operation,
                )

    def test_non_string_operation_refused_with_same_code(self):
        for operation in (None, 7, b"update_project", ["update_project"]):
            with self.subTest(operation=operation):
                self._assert_error(
                    "PROJECT_OPERATION_UNSUPPORTED",
                    check_project_operation,
                    operation,
                )

    def test_differing_trust_digests_refused(self):
        # Synthetic digests only: short label bytes, never real content.
        self._assert_error(
            "TRUST_CHANGED_DURING_RUN",
            check_trust_digest_unchanged,
            b"synthetic-digest-run-a",
            b"synthetic-digest-run-b",
        )
        self._assert_error(
            "TRUST_CHANGED_DURING_RUN",
            check_trust_digest_unchanged,
            b"\x00" * 32,
            b"\x01" + b"\x00" * 31,
        )

    def test_non_byte_digests_refused(self):
        for pair in (("digest-a", "digest-a"), (b"digest-a", "digest-a")):
            with self.subTest(pair=pair):
                self._assert_error(
                    "TRUST_CHANGED_DURING_RUN",
                    check_trust_digest_unchanged,
                    pair[0],
                    pair[1],
                )

    def test_equal_trust_digests_pass(self):
        digest = b"synthetic-digest-" + b"\x00" * 24
        check_trust_digest_unchanged(digest, digest)
        check_trust_digest_unchanged(b"\x00" * 32, b"\x00" * 32)


if __name__ == "__main__":
    unittest.main()

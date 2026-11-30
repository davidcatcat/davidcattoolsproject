"""Tests for the A13.1 repository role permission classifier.

Tracking #2793.  The classifier receives the repository ``permissions``
mapping as an argument, so no network, git, gh or filesystem access is
performed or needed.
"""

from pathlib import Path
import unittest

from llmtool.project_github_permissions import (
    AI_PERMISSION_EXCESSIVE,
    AI_PERMISSION_MISSING,
    AI_ROLE,
    GITHUB_PERMISSIONS_UNVERIFIABLE,
    OWNER_PERMISSION_MISSING,
    OWNER_ROLE,
    PASS,
    classify_repository_permissions,
)


class ClassifyRepositoryPermissionsTests(unittest.TestCase):
    def test_ai_passes_on_exact_role_shape(self):
        self.assertEqual(
            classify_repository_permissions(
                {"pull": True, "push": True, "admin": False}, AI_ROLE
            ),
            PASS,
        )

    def test_ai_push_false_is_permission_missing(self):
        for permissions in (
            {"pull": True, "push": False, "admin": False},
            {"pull": False, "push": False, "admin": False},
        ):
            with self.subTest(permissions=permissions):
                self.assertEqual(
                    classify_repository_permissions(permissions, AI_ROLE),
                    AI_PERMISSION_MISSING,
                )

    def test_ai_admin_true_is_permission_excessive(self):
        for permissions in (
            {"pull": True, "push": True, "admin": True},
            {"pull": False, "push": True, "admin": True},
        ):
            with self.subTest(permissions=permissions):
                self.assertEqual(
                    classify_repository_permissions(permissions, AI_ROLE),
                    AI_PERMISSION_EXCESSIVE,
                )

    def test_ai_admin_true_is_reported_before_push_false(self):
        permissions = {"pull": True, "push": False, "admin": True}
        self.assertEqual(
            classify_repository_permissions(permissions, AI_ROLE),
            AI_PERMISSION_EXCESSIVE,
        )

    def test_owner_passes_when_admin_and_push_are_true(self):
        for permissions in (
            {"pull": True, "push": True, "admin": True},
            {"pull": False, "push": True, "admin": True},
        ):
            with self.subTest(permissions=permissions):
                self.assertEqual(
                    classify_repository_permissions(permissions, OWNER_ROLE),
                    PASS,
                )

    def test_owner_admin_false_is_permission_missing(self):
        for permissions in (
            {"pull": True, "push": True, "admin": False},
            {"pull": False, "push": True, "admin": False},
        ):
            with self.subTest(permissions=permissions):
                self.assertEqual(
                    classify_repository_permissions(permissions, OWNER_ROLE),
                    OWNER_PERMISSION_MISSING,
                )

    def test_owner_push_false_is_permission_missing(self):
        for permissions in (
            {"pull": True, "push": False, "admin": True},
            {"pull": False, "push": False, "admin": True},
            {"pull": True, "push": False, "admin": False},
        ):
            with self.subTest(permissions=permissions):
                self.assertEqual(
                    classify_repository_permissions(permissions, OWNER_ROLE),
                    OWNER_PERMISSION_MISSING,
                )

    def test_missing_mapping_is_unverifiable(self):
        for permissions in (None, [], "push", 42):
            with self.subTest(permissions=permissions):
                self.assertEqual(
                    classify_repository_permissions(permissions, AI_ROLE),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )
                self.assertEqual(
                    classify_repository_permissions(permissions, OWNER_ROLE),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_missing_flags_are_unverifiable(self):
        cases = (
            ({}, AI_ROLE),
            ({"pull": True}, AI_ROLE),
            ({"pull": True, "admin": False}, AI_ROLE),
            ({"push": True, "admin": False}, AI_ROLE),
            ({"pull": True, "push": True}, AI_ROLE),
            ({}, OWNER_ROLE),
            ({"admin": True}, OWNER_ROLE),
            ({"push": True}, OWNER_ROLE),
        )
        for permissions, role in cases:
            with self.subTest(permissions=permissions, role=role):
                self.assertEqual(
                    classify_repository_permissions(permissions, role),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_non_boolean_flags_are_unverifiable(self):
        cases = (
            ({"pull": "true", "push": True, "admin": False}, AI_ROLE),
            ({"pull": True, "push": 1, "admin": False}, AI_ROLE),
            ({"pull": True, "push": True, "admin": 0}, AI_ROLE),
            ({"pull": None, "push": True, "admin": False}, AI_ROLE),
            ({"pull": True, "push": ["push"], "admin": False}, AI_ROLE),
            ({"pull": True, "push": "yes", "admin": False}, AI_ROLE),
            ({"admin": True, "push": "true"}, OWNER_ROLE),
            ({"admin": 1, "push": True}, OWNER_ROLE),
            ({"admin": True, "push": 0}, OWNER_ROLE),
            ({"admin": "true", "push": True}, OWNER_ROLE),
        )
        for permissions, role in cases:
            with self.subTest(permissions=permissions, role=role):
                self.assertEqual(
                    classify_repository_permissions(permissions, role),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_unknown_role_is_unverifiable(self):
        permissions = {"pull": True, "push": True, "admin": False}
        for role in ("ai ", "AI", "ownerly", 1, None):
            with self.subTest(role=role):
                self.assertEqual(
                    classify_repository_permissions(permissions, role),
                    GITHUB_PERMISSIONS_UNVERIFIABLE,
                )

    def test_module_source_has_no_process_file_or_network_access(self):
        source_path = (
            Path(__file__).parents[1] / "llmtool" / "project_github_permissions.py"
        )
        source = source_path.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "os.environ", "open(", "urllib",
                          "requests", "socket"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()

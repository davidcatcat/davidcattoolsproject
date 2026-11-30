"""Tests for the project-scoped operation permission and target branch gates.

An allow from either gate is only an upper bound. It is not a pass of the
other applicable gates, including repository identity, GitHub identity, CI
evidence, approval references and Owner authorization.
"""

import unittest

from llmtool.project_policy_gate import (
    OPERATIONS,
    require_operation_permission,
    require_target_branch,
)
from llmtool.trust import TrustError


ALLOWED = frozenset({
    "worktree_write",
    "branch_push",
    "pull_request_write",
    "issue_write",
    "merge",
})


def _refused(test, code, call):
    with test.assertRaises(TrustError) as caught:
        call()
    test.assertEqual(caught.exception.code, code)


class OperationPermissionTest(unittest.TestCase):
    """An allow is only an upper bound, never a pass of the other gates."""

    def test_all_five_operations_allow_when_exactly_true(self):
        self.assertEqual(OPERATIONS, ALLOWED)
        for operation in sorted(ALLOWED):
            with self.subTest(operation=operation):
                require_operation_permission({operation: True}, operation)

    def test_false_refuses(self):
        for operation in sorted(ALLOWED):
            with self.subTest(operation=operation):
                _refused(
                    self,
                    "PROJECT_PERMISSION_DENIED",
                    lambda operation=operation: require_operation_permission(
                        {operation: False}, operation
                    ),
                )

    def test_absent_operation_refuses(self):
        _refused(
            self,
            "PROJECT_PERMISSION_DENIED",
            lambda: require_operation_permission({}, "merge"),
        )

    def test_non_exact_true_values_refuse(self):
        for value in (1, 0, "true", [], {}, None):
            with self.subTest(value=value):
                _refused(
                    self,
                    "PROJECT_PERMISSION_DENIED",
                    lambda value=value: require_operation_permission(
                        {"merge": value}, "merge"
                    ),
                )

    def test_unknown_operation_refuses_even_when_true(self):
        for operation in ("publish", "issue_write ", "", None, 1, ["merge"]):
            with self.subTest(operation=operation):
                _refused(
                    self,
                    "PROJECT_PERMISSION_DENIED",
                    lambda operation=operation: require_operation_permission(
                        {str(operation): True}, operation
                    ),
                )

    def test_non_mapping_permissions_refuse(self):
        for permissions in (None, [], "merge", True):
            with self.subTest(permissions=permissions):
                _refused(
                    self,
                    "PROJECT_PERMISSION_DENIED",
                    lambda permissions=permissions: require_operation_permission(
                        permissions, "merge"
                    ),
                )

    def test_docstring_states_upper_bound_only(self):
        docstring = require_operation_permission.__doc__
        self.assertIn("upper bound", docstring)
        self.assertIn("not a pass", docstring)


class TargetBranchTest(unittest.TestCase):
    """An exact target match is only an upper bound on the other gates."""

    def test_equal_target_passes(self):
        for requested in ("main", "release/1.2", "a" * 200):
            with self.subTest(requested=requested):
                require_target_branch(requested, requested)

    def test_different_target_refuses(self):
        for requested in ("develop", "release/1.2", "Main", "main ", " main", ""):
            with self.subTest(requested=requested):
                _refused(
                    self,
                    "PROJECT_TARGET_BRANCH_MISMATCH",
                    lambda requested=requested: require_target_branch(
                        "main", requested
                    ),
                )

    def test_non_string_targets_refuse(self):
        for target, requested in (
            ("main", None),
            ("main", 1),
            (None, "main"),
            (1, 1),
            (True, True),
        ):
            with self.subTest(target=target, requested=requested):
                _refused(
                    self,
                    "PROJECT_TARGET_BRANCH_MISMATCH",
                    lambda target=target, requested=requested: require_target_branch(
                        target, requested
                    ),
                )

    def test_docstring_states_upper_bound_only(self):
        docstring = require_target_branch.__doc__
        self.assertIn("upper bound", docstring)
        self.assertIn("not a pass", docstring)


if __name__ == "__main__":
    unittest.main()

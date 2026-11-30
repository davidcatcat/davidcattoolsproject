from pathlib import Path
import unittest

import llmtool.project_branch_binding as binding_module
import llmtool.project_github_identity as github_identity_module
from llmtool.project_branch_binding import (
    TaskBranchBindingError,
    validate_task_branch_binding,
)
from llmtool.project_github_identity import ProjectTargetBranchError


def _assert_rejects(test, func, exc_type, code, **kwargs):
    with test.assertRaises(exc_type) as caught:
        func(**kwargs)
    test.assertEqual(caught.exception.code, code)


class ValidateTaskBranchBindingTests(unittest.TestCase):
    def test_accepts_bound_branch_that_is_not_the_target(self):
        self.assertIsNone(validate_task_branch_binding(
            branch="llmtool/task-123",
            branch_prefix="llmtool/",
            target_branch="main",
        ))

    def test_accepts_when_the_prefix_is_not_the_target(self):
        self.assertIsNone(validate_task_branch_binding(
            branch="feature-x",
            branch_prefix="dev",
            target_branch="main",
        ))

    def test_accepts_a_none_prefix(self):
        self.assertIsNone(validate_task_branch_binding(
            branch="feature-x",
            branch_prefix=None,
            target_branch="main",
        ))

    def test_accepts_names_that_only_start_or_end_with_the_target(self):
        for branch in ("main-fix", "feat/main", "main/fix", "fixmain"):
            with self.subTest(branch=branch):
                self.assertIsNone(validate_task_branch_binding(
                    branch=branch,
                    branch_prefix="llmtool/",
                    target_branch="main",
                ))
        for prefix in ("main-namespace", "ns/main"):
            with self.subTest(prefix=prefix):
                self.assertIsNone(validate_task_branch_binding(
                    branch="feature-x",
                    branch_prefix=prefix,
                    target_branch="main",
                ))

    def test_comparison_is_exact_and_case_sensitive(self):
        for branch in ("Main", "MAIN", "mainx", "xmain"):
            with self.subTest(branch=branch):
                self.assertIsNone(validate_task_branch_binding(
                    branch=branch,
                    branch_prefix=None,
                    target_branch="main",
                ))
        for prefix in ("Main", "MAIN"):
            with self.subTest(prefix=prefix):
                self.assertIsNone(validate_task_branch_binding(
                    branch="feature-x",
                    branch_prefix=prefix,
                    target_branch="main",
                ))

    def test_branch_equal_to_target_refuses_task_binding_mismatch(self):
        for branch in ("main", "trunk"):
            with self.subTest(branch=branch):
                _assert_rejects(
                    self,
                    validate_task_branch_binding,
                    TaskBranchBindingError,
                    "TASK_BINDING_MISMATCH",
                    branch=branch,
                    branch_prefix="llmtool/",
                    target_branch=branch,
                )

    def test_prefix_equal_to_target_refuses_task_binding_mismatch(self):
        for prefix in ("main", "trunk"):
            with self.subTest(prefix=prefix):
                _assert_rejects(
                    self,
                    validate_task_branch_binding,
                    TaskBranchBindingError,
                    "TASK_BINDING_MISMATCH",
                    branch="llmtool/task-123",
                    branch_prefix=prefix,
                    target_branch=prefix,
                )

    def test_non_string_or_empty_branch_refuses_task_binding_mismatch(self):
        for value in ("", None, 1, ["main"]):
            with self.subTest(value=value):
                _assert_rejects(
                    self,
                    validate_task_branch_binding,
                    TaskBranchBindingError,
                    "TASK_BINDING_MISMATCH",
                    branch=value,
                    branch_prefix=None,
                    target_branch="main",
                )

    def test_non_string_or_empty_prefix_refuses_task_binding_mismatch(self):
        for value in ("", None, 1, ["llmtool/"]):
            with self.subTest(value=value):
                _assert_rejects(
                    self,
                    validate_task_branch_binding,
                    TaskBranchBindingError,
                    "TASK_BINDING_MISMATCH",
                    branch="feature-x",
                    branch_prefix=value,
                    target_branch="main",
                )

    def test_invalid_target_branch_refuses_project_target_branch_invalid(self):
        for target in ("", "@", None, "a..b", "bad ref", "main ", 1):
            with self.subTest(target=target):
                _assert_rejects(
                    self,
                    validate_task_branch_binding,
                    ProjectTargetBranchError,
                    "PROJECT_TARGET_BRANCH_INVALID",
                    branch="feature-x",
                    branch_prefix="llmtool/",
                    target_branch=target,
                )

    def test_invalid_target_is_checked_before_the_binding(self):
        for bad_branch in (None, "", 1):
            with self.subTest(bad_branch=bad_branch):
                _assert_rejects(
                    self,
                    validate_task_branch_binding,
                    ProjectTargetBranchError,
                    "PROJECT_TARGET_BRANCH_INVALID",
                    branch=bad_branch,
                    branch_prefix="llmtool/",
                    target_branch="bad ref",
                )

    def test_refusal_message_never_contains_the_offending_value(self):
        for kwargs in (
            {"branch": "main", "branch_prefix": "llmtool/",
             "target_branch": "main"},
            {"branch": "feature-x", "branch_prefix": "main",
             "target_branch": "main"},
            {"branch": None, "branch_prefix": "llmtool/",
             "target_branch": "main"},
            {"branch": "feature-x", "branch_prefix": "",
             "target_branch": "main"},
            {"branch": "feature-x", "branch_prefix": "llmtool/",
             "target_branch": "bad ref"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(Exception) as caught:
                    validate_task_branch_binding(**kwargs)
                message = str(caught.exception)
                for value in kwargs.values():
                    # An empty string is a substring of every message, so
                    # only non-empty offending values can be asserted here.
                    if isinstance(value, str) and value:
                        self.assertNotIn(value, message)

    def test_module_source_has_no_process_file_git_or_network_access(self):
        source = Path(__file__).resolve().parents[1].joinpath(
            "llmtool", "project_branch_binding.py"
        ).read_text(encoding="utf-8")
        for forbidden in (
            "subprocess",
            "os.environ",
            "open(",
            ".exists(",
            ".is_dir(",
            ".read_text(",
            "socket",
            "urllib",
            "requests",
            "github_get",
            "gh ",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)

    def test_target_branch_validation_is_reused_from_project_github_identity(self):
        self.assertIs(
            binding_module._valid_target_branch,
            github_identity_module._valid_target_branch,
        )
        self.assertIs(
            binding_module.ProjectTargetBranchError,
            github_identity_module.ProjectTargetBranchError,
        )


if __name__ == "__main__":
    unittest.main()

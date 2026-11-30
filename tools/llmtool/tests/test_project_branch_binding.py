import inspect
from dataclasses import FrozenInstanceError
from pathlib import Path
import unittest

from llmtool.project_branch_binding import (
    DeveloperBranchBinding,
    TaskBindingError,
    project_branch_binding,
)


VALID_BRANCH = "feature/branch-2793"
VALID_PREFIX = "task/"


class ProjectBranchBindingTests(unittest.TestCase):
    def test_valid_branch_without_prefix(self):
        binding = project_branch_binding(VALID_BRANCH)
        self.assertIsInstance(binding, DeveloperBranchBinding)
        self.assertEqual(binding.developer_branch, VALID_BRANCH)
        self.assertIsNone(binding.branch_prefix)

    def test_valid_branch_with_prefix(self):
        binding = project_branch_binding(VALID_BRANCH, VALID_PREFIX)
        self.assertIsInstance(binding, DeveloperBranchBinding)
        self.assertEqual(binding.developer_branch, VALID_BRANCH)
        self.assertEqual(binding.branch_prefix, VALID_PREFIX)

    def test_valid_binding_is_frozen(self):
        binding = project_branch_binding(VALID_BRANCH, VALID_PREFIX)
        with self.assertRaises(FrozenInstanceError):
            binding.developer_branch = "changed"

    def test_various_valid_branch_names_are_accepted(self):
        for branch in ("main", "release/2026.11", "A13-1", "dev/2793"):
            with self.subTest(branch=branch):
                self.assertEqual(
                    project_branch_binding(branch).developer_branch,
                    branch,
                )

    def test_branch_named_like_a_target_branch_is_accepted(self):
        # This check never compares against the target branch; a later
        # child step performs that comparison.
        binding = project_branch_binding("trunk")
        self.assertEqual(binding.developer_branch, "trunk")

    def test_non_string_branch_refuses_task_binding_mismatch(self):
        for value in (None, 1, 1.5, True, [], [VALID_BRANCH],
                      (VALID_BRANCH,), b"feature/x"):
            with self.subTest(value=value):
                with self.assertRaises(TaskBindingError) as caught:
                    project_branch_binding(value)
                self.assertEqual(
                    caught.exception.code, "TASK_BINDING_MISMATCH"
                )

    def test_empty_branch_refuses_task_binding_mismatch(self):
        with self.assertRaises(TaskBindingError) as caught:
            project_branch_binding("")
        self.assertEqual(caught.exception.code, "TASK_BINDING_MISMATCH")

    def test_non_string_prefix_refuses_task_binding_mismatch(self):
        for value in (1, b"task/", [VALID_PREFIX], (VALID_PREFIX,),
                      {"prefix": VALID_PREFIX}):
            with self.subTest(value=value):
                with self.assertRaises(TaskBindingError) as caught:
                    project_branch_binding(VALID_BRANCH, value)
                self.assertEqual(
                    caught.exception.code, "TASK_BINDING_MISMATCH"
                )

    def test_empty_prefix_refuses_task_binding_mismatch(self):
        with self.assertRaises(TaskBindingError) as caught:
            project_branch_binding(VALID_BRANCH, "")
        self.assertEqual(caught.exception.code, "TASK_BINDING_MISMATCH")

    def test_explicit_none_prefix_is_treated_as_absent(self):
        binding = project_branch_binding(VALID_BRANCH, None)
        self.assertIsNone(binding.branch_prefix)

    def test_check_does_not_compare_against_target_branch(self):
        signature = inspect.signature(project_branch_binding)
        self.assertNotIn("target_branch", signature.parameters)
        self.assertNotIn("target_branch", self._source())

    def test_module_source_has_no_process_file_git_or_network_access(self):
        source = self._source()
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

    @staticmethod
    def _source():
        source_path = (
            Path(__file__).parents[1]
            / "llmtool"
            / "project_branch_binding.py"
        )
        return source_path.read_text(encoding="utf-8")


if __name__ == "__main__":
    unittest.main()

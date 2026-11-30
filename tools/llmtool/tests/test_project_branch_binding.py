"""Tests for the Developer branch binding validation.

Every value here is synthetic; no repository URL, owner literal or
credential-shaped string appears. The module under test is read from
this test file's own location, never from the cwd or HOME.
"""

from dataclasses import FrozenInstanceError
from pathlib import Path
import unittest

from llmtool.project_branch_binding import (
    DeveloperBranchBinding,
    TaskBindingMismatchError,
    project_branch_binding,
)


VALID_BRANCH = "feature/a13-1"
VALID_PREFIX = "feature/"


class ProjectBranchBindingTests(unittest.TestCase):
    def _expect_mismatch(self, developer_branch, branch_prefix=None):
        """Refuse a binding and check the real error code is reported."""
        with self.assertRaises(TaskBindingMismatchError) as caught:
            project_branch_binding(developer_branch, branch_prefix)
        self.assertEqual(caught.exception.code, "TASK_BINDING_MISMATCH")

    def test_valid_branch_without_prefix_returns_both_fields(self):
        binding = project_branch_binding(VALID_BRANCH)
        self.assertIsInstance(binding, DeveloperBranchBinding)
        self.assertEqual(binding.developer_branch, VALID_BRANCH)
        self.assertIsNone(binding.branch_prefix)

    def test_valid_branch_with_prefix_returns_both_fields(self):
        binding = project_branch_binding(VALID_BRANCH, VALID_PREFIX)
        self.assertIsInstance(binding, DeveloperBranchBinding)
        self.assertEqual(binding.developer_branch, VALID_BRANCH)
        self.assertEqual(binding.branch_prefix, VALID_PREFIX)

    def test_binding_record_is_frozen(self):
        binding = project_branch_binding(VALID_BRANCH, VALID_PREFIX)
        with self.assertRaises(FrozenInstanceError):
            binding.developer_branch = "changed"

    def test_omitted_prefix_returns_none_field(self):
        binding = project_branch_binding(VALID_BRANCH)
        self.assertEqual(binding.developer_branch, VALID_BRANCH)
        self.assertIsNone(binding.branch_prefix)

    def test_explicit_none_prefix_refuses_task_binding_mismatch(self):
        # An explicit ``None`` is a non-string prefix and is refused; only
        # omitting the argument is treated as "no prefix".
        self._expect_mismatch(VALID_BRANCH, None)

    def test_non_string_branch_refuses_task_binding_mismatch(self):
        for value in (None, 1, ["feature/a13-1"], b"feature/a13-1", True):
            with self.subTest(value=value):
                self._expect_mismatch(value)

    def test_empty_branch_refuses_task_binding_mismatch(self):
        self._expect_mismatch("")

    def test_non_string_prefix_refuses_task_binding_mismatch(self):
        for value in (None, 1, ["feature/"], b"feature/"):
            with self.subTest(value=value):
                self._expect_mismatch(VALID_BRANCH, value)

    def test_empty_prefix_refuses_task_binding_mismatch(self):
        self._expect_mismatch(VALID_BRANCH, "")

    def test_branch_is_not_compared_against_any_target_branch(self):
        # The check takes no target; a branch whose name matches whatever a
        # later comparison would see is still bound here.
        target_like = "feature/a13-1"
        binding = project_branch_binding(target_like, target_like)
        self.assertEqual(binding.developer_branch, target_like)
        self.assertEqual(binding.branch_prefix, target_like)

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
            "target_branch",
            "github.com",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)

    def test_module_source_has_no_home_paths(self):
        source = self._source()
        self.assertNotIn("/Users/", source)
        self.assertNotIn("/home/", source)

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
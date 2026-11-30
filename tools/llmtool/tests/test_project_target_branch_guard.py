from pathlib import Path
import unittest

import llmtool.project_target_branch_guard as guard_module
from llmtool.project_github_identity import (
    ProjectTargetBranchError,
    _valid_target_branch,
)
from llmtool.project_target_branch_guard import (
    ProjectTargetBranchUnsupportedError,
    require_supported_target_branch,
)


VALID_NON_MAIN = ("trunk", "release/2026.11", "feature-a13.1", "A13-1")

INVALID_BRANCHES = (
    "",
    None,
    "@",
    "refs/heads/trunk",
    "-leading-dash",
    "has space",
    "two..dots",
    "trailing.",
    "part.lock",
)

NON_BOOL_AUDITED_VALUES = (None, 0, 1, "true", "false", [], (), object())


class AuditedCallerTests(unittest.TestCase):
    def test_audited_caller_allows_main_and_returns_it_unchanged(self):
        self.assertEqual(require_supported_target_branch("main", True), "main")

    def test_audited_caller_allows_any_valid_non_main_branch(self):
        for branch in VALID_NON_MAIN:
            with self.subTest(branch=branch):
                self.assertEqual(
                    require_supported_target_branch(branch, True),
                    branch,
                )


class UnauditedCallerTests(unittest.TestCase):
    def test_unaudited_caller_allows_main_and_returns_it_unchanged(self):
        self.assertEqual(require_supported_target_branch("main", False), "main")

    def test_unaudited_caller_refuses_each_valid_non_main_branch(self):
        for branch in VALID_NON_MAIN:
            with self.subTest(branch=branch):
                with self.assertRaises(
                    ProjectTargetBranchUnsupportedError
                ) as caught:
                    require_supported_target_branch(branch, False)
                self.assertEqual(
                    caught.exception.code,
                    "PROJECT_TARGET_BRANCH_UNSUPPORTED",
                )

    def test_unaudited_caller_does_not_default_a_missing_branch(self):
        for branch in ("", None):
            with self.subTest(branch=branch):
                with self.assertRaises(ProjectTargetBranchError) as caught:
                    require_supported_target_branch(branch, False)
                self.assertEqual(
                    caught.exception.code,
                    "PROJECT_TARGET_BRANCH_INVALID",
                )


class InvalidBranchTests(unittest.TestCase):
    def test_invalid_branch_refuses_for_audited_and_unaudited_callers(self):
        for branch in INVALID_BRANCHES:
            for audited in (True, False):
                with self.subTest(branch=branch, audited=audited):
                    self.assertFalse(_valid_target_branch(branch))
                    with self.assertRaises(ProjectTargetBranchError) as caught:
                        require_supported_target_branch(branch, audited)
                    self.assertEqual(
                        caught.exception.code,
                        "PROJECT_TARGET_BRANCH_INVALID",
                    )


class AuditedFlagTests(unittest.TestCase):
    def test_non_bool_audited_flag_refuses_unsupported(self):
        for audited in NON_BOOL_AUDITED_VALUES:
            for branch in ("main", "trunk"):
                with self.subTest(audited=audited, branch=branch):
                    with self.assertRaises(
                        ProjectTargetBranchUnsupportedError
                    ) as caught:
                        require_supported_target_branch(branch, audited)
                    self.assertEqual(
                        caught.exception.code,
                        "PROJECT_TARGET_BRANCH_UNSUPPORTED",
                    )


class RefusalMessageTests(unittest.TestCase):
    def test_unsupported_refusal_does_not_show_the_offending_branch(self):
        branch = "synthetic-feature-not-main"
        with self.assertRaises(
            ProjectTargetBranchUnsupportedError
        ) as caught:
            require_supported_target_branch(branch, False)
        self.assertNotIn(branch, str(caught.exception))
        self.assertNotIn(branch, repr(caught.exception.args))

    def test_invalid_refusal_does_not_show_the_offending_branch(self):
        branch = "synthetic has space"
        with self.assertRaises(ProjectTargetBranchError) as caught:
            require_supported_target_branch(branch, True)
        self.assertNotIn(branch, str(caught.exception))
        self.assertNotIn(branch, repr(caught.exception.args))


class ModuleBoundaryTests(unittest.TestCase):
    def test_module_reuses_existing_branch_validation(self):
        source = self._source()
        self.assertIs(
            guard_module._valid_target_branch,
            _valid_target_branch,
        )
        self.assertNotIn("def _valid_target_branch", source)

    def test_module_source_has_no_file_repository_or_network_access(self):
        source = self._source()
        for forbidden in (
            "subprocess",
            "os.environ",
            "open(",
            ".exists(",
            ".is_dir(",
            ".read_text(",
            ".write_text(",
            "socket",
            "urllib",
            "requests",
            "github_get",
            "git ",
            "gh ",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)

    @staticmethod
    def _source():
        source_path = (
            Path(__file__).parents[1]
            / "llmtool"
            / "project_target_branch_guard.py"
        )
        return source_path.read_text(encoding="utf-8")


if __name__ == "__main__":
    unittest.main()

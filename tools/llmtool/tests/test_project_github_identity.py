from dataclasses import FrozenInstanceError
from pathlib import Path
import unittest

import llmtool.project_github_identity as project_identity_module
from llmtool.github_identity import GitHubIdentityError, _GITHUB_LOGIN_PATTERN
from llmtool.project_github_identity import (
    ProjectGitHubIdentity,
    ProjectTargetBranchError,
    project_github_identity,
    valid_registration_target_branch,
)


VALID = {
    "owner_login": "example-owner",
    "ai_login": "example-ai",
    "ai_gh_config_dir": "/Users/example/.config/gh-ai",
    "target_branch": "trunk",
    "task_branch_prefix": "llmtool/",
    "reviewer_branch_prefix": "review/",
}

INVALID_TARGET_BRANCHES = (
    "",
    "@",
    "refs/heads/main",
    "-leading-dash",
    "--option-like",
    "has space",
    "has~tilde",
    "has^caret",
    "has:colon",
    "has?question",
    "has*star",
    "has[bracket",
    "has\\backslash",
    "has\ttab",
    "has\x7fdel",
    "two..dots",
    "has@{sequence",
    "trailing.",
    "/leading",
    "trailing/",
    "double//slash",
    ".hidden/part",
    "part/.hidden",
    "part.lock",
    "part.lock/inner",
)


def _record(**overrides):
    values = dict(VALID)
    values.update(overrides)
    return project_github_identity(**values)


class ProjectGitHubIdentityTests(unittest.TestCase):
    def test_valid_record_returns_all_four_fields(self):
        identity = _record()
        self.assertIsInstance(identity, ProjectGitHubIdentity)
        self.assertEqual(identity.owner_login, "example-owner")
        self.assertEqual(identity.ai_login, "example-ai")
        self.assertEqual(
            identity.ai_gh_config_dir,
            "/Users/example/.config/gh-ai",
        )
        self.assertEqual(identity.target_branch, "trunk")

    def test_valid_record_is_frozen(self):
        identity = _record()
        with self.assertRaises(FrozenInstanceError):
            identity.target_branch = "changed"

    def test_valid_branch_names_are_accepted(self):
        for branch in ("main", "release/2026.11", "feature-a13.1", "A13-1"):
            with self.subTest(branch=branch):
                self.assertEqual(_record(target_branch=branch).target_branch, branch)

    def test_login_pattern_and_error_are_reused_from_github_identity(self):
        self.assertIs(
            project_identity_module._GITHUB_LOGIN_PATTERN,
            _GITHUB_LOGIN_PATTERN,
        )
        source = self._source()
        self.assertNotIn("_GITHUB_LOGIN_PATTERN =", source)
        self.assertNotIn("import re", source)

    def test_invalid_logins_refuse_github_identity_invalid(self):
        cases = (
            ("", VALID["ai_login"]),
            ("bad login", VALID["ai_login"]),
            (None, VALID["ai_login"]),
            (VALID["owner_login"], "bad login"),
            (VALID["owner_login"], VALID["owner_login"]),
            (VALID["owner_login"] + "-" * 40, VALID["ai_login"]),
        )
        for owner, ai in cases:
            with self.subTest(owner=owner, ai=ai):
                with self.assertRaises(GitHubIdentityError) as caught:
                    _record(owner_login=owner, ai_login=ai)
                self.assertEqual(caught.exception.code, "GITHUB_IDENTITY_INVALID")

    def test_non_absolute_or_non_string_config_dir_refuses(self):
        for value in ("", "relative/.config/gh-ai", None, Path("/abs/path")):
            with self.subTest(value=value):
                with self.assertRaises(GitHubIdentityError) as caught:
                    _record(ai_gh_config_dir=value)
                self.assertEqual(caught.exception.code, "GITHUB_IDENTITY_INVALID")

    def test_invalid_target_branches_refuse_project_target_branch_invalid(self):
        for branch in INVALID_TARGET_BRANCHES:
            with self.subTest(branch=branch):
                with self.assertRaises(ProjectTargetBranchError) as caught:
                    _record(target_branch=branch)
                self.assertEqual(
                    caught.exception.code,
                    "PROJECT_TARGET_BRANCH_INVALID",
                )

    def test_record_builder_refuses_what_the_full_registration_rule_refuses(self):
        # These pass the ref-format check alone but fail the full rule.
        cases = (
            "café",  # non-ASCII letter
            "a b",  # unicode no-break space
            "a b",  # unicode em space
            "a　b",  # unicode ideographic space
            ".hidden",  # leading dot
            "_hidden",  # leading underscore
            "a" * 201,  # longer than 200 characters
            "a#b",  # character outside the registration charset
            "main\n",  # trailing newline
        )
        for branch in cases:
            with self.subTest(branch=branch):
                with self.assertRaises(ProjectTargetBranchError) as caught:
                    _record(target_branch=branch)
                self.assertEqual(
                    caught.exception.code,
                    "PROJECT_TARGET_BRANCH_INVALID",
                )

    def test_record_builder_accepts_what_the_full_registration_rule_accepts(self):
        for branch in ("a" * 200, "A", "0", "a/b_c.d-e", "release/1.2"):
            with self.subTest(branch=branch):
                self.assertTrue(valid_registration_target_branch(branch))
                self.assertEqual(
                    _record(target_branch=branch).target_branch, branch)

    def test_target_branch_starting_with_hyphen_refuses(self):
        # git check-ref-format --branch rejects a branch name beginning "-".
        for branch in ("-leading-dash", "--option-like", "-", "-main"):
            with self.subTest(branch=branch):
                with self.assertRaises(ProjectTargetBranchError) as caught:
                    _record(target_branch=branch)
                self.assertEqual(
                    caught.exception.code,
                    "PROJECT_TARGET_BRANCH_INVALID",
                )

    def test_non_string_target_branch_refuses(self):
        for value in (None, 1, ["trunk"]):
            with self.subTest(value=value):
                with self.assertRaises(ProjectTargetBranchError):
                    _record(target_branch=value)

    def test_target_branch_equal_to_task_prefix_refuses(self):
        with self.assertRaises(ProjectTargetBranchError) as caught:
            _record(target_branch="release", task_branch_prefix="release")
        self.assertEqual(caught.exception.code, "PROJECT_TARGET_BRANCH_INVALID")

    def test_target_branch_equal_to_reviewer_prefix_refuses(self):
        with self.assertRaises(ProjectTargetBranchError) as caught:
            _record(target_branch="release", reviewer_branch_prefix="release")
        self.assertEqual(caught.exception.code, "PROJECT_TARGET_BRANCH_INVALID")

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
            / "project_github_identity.py"
        )
        return source_path.read_text(encoding="utf-8")


class ValidRegistrationTargetBranchTests(unittest.TestCase):
    def test_accepted_names_pass_the_full_registration_rule(self):
        for branch in ("main", "release/1.2", "a" * 200):
            with self.subTest(branch=branch):
                self.assertTrue(valid_registration_target_branch(branch))

    def test_refused_names_fail_the_full_registration_rule(self):
        cases = (
            "a" * 201,  # longer than 200 characters
            ".hidden",  # leading dot
            "_hidden",  # leading underscore
            "-main",    # leading hyphen
            "a//b",     # consecutive slashes
            "a/.b",     # component that starts with a dot
            "a/b.lock/c",  # .lock component that is not the last
            "release candidate 1.2",  # release candidate name
            "main branch",  # embedded space
            "main\n",   # trailing newline
            "",         # empty string
        )
        for branch in cases:
            with self.subTest(branch=branch):
                self.assertFalse(valid_registration_target_branch(branch))

    def test_non_string_values_refuse(self):
        for value in (None, 1, True, ["main"], b"main"):
            with self.subTest(value=value):
                self.assertFalse(valid_registration_target_branch(value))


if __name__ == "__main__":
    unittest.main()

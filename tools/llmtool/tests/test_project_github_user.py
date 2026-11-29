from pathlib import Path
import unittest

from llmtool.project_github_user import (
    PROJECT_GITHUB_IDENTITY_MISMATCH,
    PROJECT_IDENTITY_UNVERIFIED,
    ProjectGitHubUser,
    ProjectGitHubUserError,
    verify_project_github_user,
)


class ProjectGitHubUserTests(unittest.TestCase):
    def test_exact_match_with_dataclasses_and_mappings(self):
        recorded = ProjectGitHubUser(login="example-user", user_id=1001)
        probe = ProjectGitHubUser(login="example-user", user_id=1001)
        self.assertEqual(verify_project_github_user(probe, recorded), probe)

        result = verify_project_github_user(
            {"login": "example-user", "user_id": 1001},
            {"login": "example-user", "user_id": 1001},
        )
        self.assertEqual(result, ProjectGitHubUser(login="example-user", user_id=1001))

    def test_login_comparison_ignores_ascii_case(self):
        recorded = {"login": "Example-User", "user_id": 1001}
        probe = {"login": "eXaMpLe-uSeR", "user_id": 1001}
        result = verify_project_github_user(probe, recorded)
        self.assertEqual(result, ProjectGitHubUser(login="eXaMpLe-uSeR", user_id=1001))

    def test_mismatch_cases_raise_mismatch_code(self):
        recorded = {"login": "example-user", "user_id": 1001}
        cases = (
            {"login": "other-user", "user_id": 1001},
            {"login": "example-user", "user_id": 1002},
            {"login": "other-user", "user_id": 1002},
        )
        for probe in cases:
            with self.subTest(probe=probe):
                with self.assertRaises(ProjectGitHubUserError) as caught:
                    verify_project_github_user(probe, recorded)
                self.assertEqual(caught.exception.code, PROJECT_GITHUB_IDENTITY_MISMATCH)
                self.assertEqual(str(caught.exception), PROJECT_GITHUB_IDENTITY_MISMATCH)

    def test_missing_or_partial_probe_raises_unverified(self):
        recorded = {"login": "example-user", "user_id": 1001}
        cases = (
            None,
            {},
            {"login": "example-user"},
            {"user_id": 1001},
            {"login": None, "user_id": 1001},
            {"login": "example-user", "user_id": None},
        )
        for probe in cases:
            with self.subTest(probe=probe):
                with self.assertRaises(ProjectGitHubUserError) as caught:
                    verify_project_github_user(probe, recorded)
                self.assertEqual(caught.exception.code, PROJECT_IDENTITY_UNVERIFIED)
                self.assertEqual(str(caught.exception), PROJECT_IDENTITY_UNVERIFIED)

    def test_malformed_probe_raises_unverified(self):
        recorded = {"login": "example-user", "user_id": 1001}
        cases = (
            "example-user",
            1001,
            ["example-user", 1001],
            object(),
            {"login": "example-user", "user_id": True},
            {"login": "example-user", "user_id": False},
            {"login": "example-user", "user_id": "1001"},
            {"login": "example-user", "user_id": 1001.0},
            {"login": "example-user", "user_id": 0},
            {"login": "example-user", "user_id": -1},
            {"login": 1001, "user_id": 1001},
            {"login": "", "user_id": 1001},
            {"login": "example user", "user_id": 1001},
            {"login": "example-user\n", "user_id": 1001},
            {"login": "-example-user", "user_id": 1001},
            {"login": "exámple-user", "user_id": 1001},
            {"login": "a" * 40, "user_id": 1001},
        )
        for probe in cases:
            with self.subTest(probe=probe):
                with self.assertRaises(ProjectGitHubUserError) as caught:
                    verify_project_github_user(probe, recorded)
                self.assertEqual(caught.exception.code, PROJECT_IDENTITY_UNVERIFIED)

    def test_missing_or_malformed_recorded_identity_raises_unverified(self):
        probe = {"login": "example-user", "user_id": 1001}
        cases = (
            None,
            {},
            {"login": "example-user"},
            {"user_id": 1001},
            {"login": "example-user", "user_id": True},
            {"login": "example-user", "user_id": 0},
            {"login": "", "user_id": 1001},
        )
        for recorded in cases:
            with self.subTest(recorded=recorded):
                with self.assertRaises(ProjectGitHubUserError) as caught:
                    verify_project_github_user(probe, recorded)
                self.assertEqual(caught.exception.code, PROJECT_IDENTITY_UNVERIFIED)

    def test_module_source_has_no_http_process_or_file_access(self):
        source_path = Path(__file__).parents[1] / "llmtool" / "project_github_user.py"
        source = source_path.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "os.environ", "open(", "urllib", "http.client", "requests", "socket"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()

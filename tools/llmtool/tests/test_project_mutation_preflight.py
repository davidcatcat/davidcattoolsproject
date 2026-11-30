"""Ordered pre-mutation checks for a selected project.

Every Git, origin-URL and GitHub result comes from a fake reader. The root
identity check uses a temporary directory so no real repository is needed.
No test starts a subprocess or uses the network.
"""

import copy
import os
import tempfile
import unittest

from llmtool import project_mutation_preflight as preflight
from llmtool.project_github_user import (
    PROJECT_GITHUB_IDENTITY_MISMATCH,
    PROJECT_IDENTITY_UNVERIFIED,
    ProjectGitHubUserError,
)
from llmtool.project_root_stat import PROJECT_ROOT_STALE, ProjectRootStatError
from llmtool.trust import TrustError


class _FakeReaders:
    def __init__(self, project):
        self.project = project
        origins = list(project["repository"]["allowed_origins"])
        self.calls = []
        self.fetch_urls = list(origins)
        self.push_urls = list(origins)
        self.seen_slugs = []
        self.repository = {
            "host": project["repository_identity"]["host"],
            "repository_id": project["repository_identity"]["repository_id"],
            "slug": project["repository"]["slug"],
        }
        self.user = dict(project["github_identity"])
        self.git_answers = {
            ("rev-parse", "--show-toplevel"): project["canonical_root"],
            ("rev-parse", "--path-format=absolute", "--git-common-dir"):
                os.path.join(project["canonical_root"], ".git"),
            ("rev-parse", "--absolute-git-dir"):
                os.path.join(project["canonical_root"], ".git"),
        }

    def git_reader(self, *args):
        self.calls.append("git")
        return self.git_answers[args]

    def origin_urls_reader(self):
        self.calls.append("origin")
        return self.fetch_urls, self.push_urls

    def repository_reader(self, slug):
        self.calls.append("repository")
        self.seen_slugs.append(slug)
        return self.repository

    def github_user_reader(self):
        self.calls.append("user")
        return self.user

    def run(self):
        return preflight.verify_project_mutation_preflight(
            self.project,
            git_reader=self.git_reader,
            origin_urls_reader=self.origin_urls_reader,
            repository_reader=self.repository_reader,
            github_user_reader=self.github_user_reader,
        )


class ProjectMutationPreflightTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        canonical_root = os.path.join(self.temp.name, "canonical")
        git_dir = os.path.join(canonical_root, ".git")
        os.mkdir(canonical_root)
        os.mkdir(git_dir)
        root_info = os.lstat(canonical_root)
        git_info = os.lstat(git_dir)
        self.project = {
            "canonical_root": canonical_root,
            "root_identity": {
                "canonical_root": {
                    "device": root_info.st_dev,
                    "inode": root_info.st_ino,
                },
                "git_dir": {
                    "device": git_info.st_dev,
                    "inode": git_info.st_ino,
                },
            },
            "repository_identity": {
                "host": "github.com",
                "repository_id": 101,
            },
            "repository": {
                "slug": "example-owner/example-repo",
                "allowed_origins": [
                    "https://github.com/example-owner/example-repo.git",
                ],
            },
            "github_identity": {"login": "example-bot", "user_id": 202},
        }
        self.readers = _FakeReaders(self.project)

    def assertRefusal(self, error_type, code):
        with self.assertRaises(error_type) as caught:
            self.readers.run()
        self.assertEqual(str(caught.exception), code)
        return caught.exception

    def test_pass_runs_every_check_in_order(self):
        self.assertTrue(self.readers.run())
        self.assertEqual(
            self.readers.calls,
            ["git", "git", "git", "origin", "repository", "user"],
        )
        self.assertEqual(
            self.readers.seen_slugs,
            [self.project["repository"]["slug"]],
        )

    def test_git_repository_failure_stops_before_origin(self):
        for key, value, call_count in (
            (("rev-parse", "--show-toplevel"), "/elsewhere", 1),
            (("rev-parse", "--path-format=absolute", "--git-common-dir"),
             "/x/.git", 2),
            (("rev-parse", "--absolute-git-dir"), "/x/.git", 3),
        ):
            with self.subTest(key=key):
                self.readers.calls.clear()
                original = self.readers.git_answers[key]
                self.readers.git_answers[key] = value
                try:
                    self.assertRefusal(TrustError, "TRUST_REPOSITORY_INVALID")
                finally:
                    self.readers.git_answers[key] = original
                self.assertEqual(self.readers.calls, ["git"] * call_count)

    def test_malformed_git_reader_result_stops_before_origin(self):
        key = ("rev-parse", "--show-toplevel")
        self.readers.git_answers[key] = None
        self.assertRefusal(TrustError, "TRUST_REPOSITORY_INVALID")
        self.assertEqual(self.readers.calls, ["git"])

    def test_origin_failure_stops_before_root_and_later_checks(self):
        self.readers.push_urls = ["https://example.invalid/other.git"]
        self.assertRefusal(TrustError, "TRUST_REPOSITORY_INVALID")
        self.assertEqual(
            self.readers.calls,
            ["git", "git", "git", "origin"],
        )

    def test_root_failure_stops_before_repository_and_user(self):
        self.project["root_identity"]["canonical_root"]["inode"] += 1
        self.assertRefusal(ProjectRootStatError, PROJECT_ROOT_STALE)
        self.assertEqual(
            self.readers.calls,
            ["git", "git", "git", "origin"],
        )

    def test_repository_identity_failure_stops_before_user(self):
        self.readers.repository["repository_id"] += 1
        self.assertRefusal(TrustError, "PROJECT_IDENTITY_STALE")
        self.assertEqual(
            self.readers.calls,
            ["git", "git", "git", "origin", "repository"],
        )

    def test_malformed_repository_observation_is_unverified(self):
        self.readers.repository = {}
        self.assertRefusal(TrustError, PROJECT_IDENTITY_UNVERIFIED)
        self.assertEqual(
            self.readers.calls,
            ["git", "git", "git", "origin", "repository"],
        )

    def test_user_failure_is_the_last_check(self):
        self.readers.user["user_id"] += 1
        self.assertRefusal(ProjectGitHubUserError, PROJECT_GITHUB_IDENTITY_MISMATCH)
        self.assertEqual(
            self.readers.calls,
            ["git", "git", "git", "origin", "repository", "user"],
        )

    def test_malformed_user_probe_is_unverified(self):
        self.readers.user = {}
        self.assertRefusal(ProjectGitHubUserError, PROJECT_IDENTITY_UNVERIFIED)

    def test_readers_are_called_again_on_every_run(self):
        self.assertTrue(self.readers.run())
        first = list(self.readers.calls)
        self.assertTrue(self.readers.run())
        self.assertEqual(self.readers.calls, first + first)

    def test_refusals_show_only_the_fixed_code(self):
        cases = (
            ("git", lambda project, readers: readers.git_answers.update(
                {("rev-parse", "--show-toplevel"): "/elsewhere"}), TrustError),
            ("origin", lambda project, readers: setattr(
                readers, "push_urls", ["https://example.invalid/x"]), TrustError),
            ("root", lambda project, readers: project["root_identity"]["git_dir"].update(
                inode=-1), ProjectRootStatError),
            ("repository", lambda project, readers: readers.repository.update(
                repository_id=999), TrustError),
            ("user", lambda project, readers: readers.user.update(
                login="other-bot"), ProjectGitHubUserError),
        )
        for label, change, error_type in cases:
            with self.subTest(label):
                project = copy.deepcopy(self.project)
                readers = _FakeReaders(project)
                change(project, readers)
                with self.assertRaises(error_type) as caught:
                    readers.run()
                message = str(caught.exception)
                self.assertEqual(message, message.strip())
                self.assertNotIn("github.com", message)
                self.assertNotIn("example", message)
                self.assertNotIn(self.temp.name, message)


if __name__ == "__main__":
    unittest.main()

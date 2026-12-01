"""Tests for the A13.1 registration plan step (section 2.4).

All values are synthetic. The four readers (Git, repository query, user query, directory stat) are
fakes, so no real Git runs. Root directories are
created in a temporary directory because the reused trust schema validation
checks them on the filesystem.
"""

import copy
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import trust
from llmtool.project_context import ProjectContextError
from llmtool.project_register_plan import (
    ProjectRegisterPlanError,
    build_registration_plan,
)


NEW_SLUG = "example-owner/new-repo"
OLD_SLUG = "example-owner/old-repo"
LEGACY_SLUG = "example-owner/legacy-repo"
USER = {"login": "example-user", "user_id": 7}


class FakeStat:
    """Stable synthetic identities per path; no filesystem access."""

    def __init__(self):
        self.identities = {}
        self.failing = set()

    def __call__(self, path):
        if path in self.failing:
            raise OSError(path)
        return dict(self.identity(path))

    def identity(self, path):
        return self.identities.setdefault(
            path, {"device": 1, "inode": len(self.identities) + 1})


class FakeRepositories:
    def __init__(self):
        self.replies = {
            slug: {"host": "github.com", "repository_id": number, "slug": slug}
            for number, slug in enumerate((NEW_SLUG, OLD_SLUG, LEGACY_SLUG), 101)
        }
        self.queried = []

    def __call__(self, slug):
        self.queried.append(slug)
        return dict(self.replies[slug])


class FakeGit:
    """Answers the Git commands of the local repository checks.

    The checkout root is taken from the ``-C`` option of each command, so the
    defaults are consistent for whichever root a test uses. Nothing is run.
    """

    ALL_FETCH = ("remote", "get-url", "--all", "origin")
    ALL_PUSH = ("remote", "get-url", "--push", "--all", "origin")

    def __init__(self, origin):
        self.origin = origin
        self.calls = []
        self.environments = []
        self.top = None
        self.common_dir = None
        self.git_dir = None
        self.origin_reply = origin
        self.fetch_urls = [origin]
        self.push_urls = [origin]
        self.raw = {}
        self.failing = set()

    def __call__(self, command, env):
        self.calls.append(tuple(command))
        self.environments.append(env)
        root = command[4]
        expected_git = os.path.join(root, ".git")
        arguments = tuple(command[5:])
        text = {
            ("rev-parse", "--show-toplevel"):
                root if self.top is None else self.top,
            ("rev-parse", "--path-format=absolute", "--git-common-dir"):
                expected_git if self.common_dir is None else self.common_dir,
            ("rev-parse", "--absolute-git-dir"):
                expected_git if self.git_dir is None else self.git_dir,
            ("remote", "get-url", "origin"): self.origin_reply,
            self.ALL_FETCH: "\n".join(self.fetch_urls),
            self.ALL_PUSH: "\n".join(self.push_urls),
        }[arguments]
        if arguments in self.failing:
            return {"returncode": 2, "stdout": b""}
        if arguments in self.raw:
            return self.raw[arguments]
        return {"returncode": 0, "stdout": (text + "\n").encode()}


def _raising(*_args):
    raise RuntimeError("synthetic reader failure")


class RegistrationPlanTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = os.path.realpath(temporary.name)
        self.home = self._directory("home")
        self.stat = FakeStat()
        self.repositories = FakeRepositories()
        self.git = FakeGit(f"https://github.com/{NEW_SLUG}.git")
        self.values = self._values("new-project", "new", NEW_SLUG)

    def _directory(self, *parts):
        path = self.base
        for part in parts:
            path = os.path.join(path, part)
            if not os.path.isdir(path):
                os.mkdir(path)
            os.chmod(path, 0o700)
        return path

    def _values(self, key, folder, slug):
        return {
            "schema_version": 1,
            "project_id": key,
            "canonical_root": self._directory(folder, "canonical"),
            "workspace_root": self._directory(folder, "workspace"),
            "tasks_root": self._directory(folder, "workspace", "tasks"),
            "repository": {
                "slug": slug,
                "allowed_origins": [f"https://github.com/{slug}.git"],
            },
            "target_branch": "main",
            "github_identity": dict(USER),
            "permissions": {
                "worktree_write": False,
                "branch_push": False,
                "pull_request_write": False,
                "issue_write": False,
                "merge": False,
            },
            "ci_trust": None,
            "tools": {"git": None, "gh_path": None, "lsof": None},
        }

    def _registered(self):
        """Return registry arguments holding one synthetic registered project."""
        document = self._values("old-project", "old", OLD_SLUG)
        document["repository_identity"] = {"host": "github.com",
                                           "repository_id": 102}
        document["root_identity"] = {
            "canonical_root": {"device": 1, "inode": 901},
            "git_dir": {"device": 1, "inode": 902},
        }
        digest = hashlib.sha256(b"synthetic registered project").hexdigest()
        return {
            "registry_document": {
                "schema_version": 1,
                "projects": {"old-project": {"trust_sha256": digest}},
                "legacy_migration": None,
            },
            "entry_names": ["old-project"],
            "registered_documents": {"old-project": document},
        }

    def _legacy(self, slug=LEGACY_SLUG):
        root = os.path.join(self.base, "legacy")
        return {
            "canonical_root": os.path.join(root, "canonical"),
            "workspace_root": os.path.join(root, "workspace"),
            "tasks_root": os.path.join(root, "workspace", "tasks"),
            "repository": {"slug": slug},
        }

    def _plan(self, **overrides):
        arguments = {
            "user_values": self.values,
            "home": self.home,
            "registry_document": None,
            "entry_names": [],
            "registered_documents": {},
            "legacy_trust": None,
            "read_git": self.git,
            "query_repository": self.repositories,
            "query_user": lambda: dict(USER),
            "stat_directory": self.stat,
        }
        arguments.update(overrides)
        return build_registration_plan(**arguments)

    def assertRefused(self, code, **overrides):
        with self.assertRaises(ProjectRegisterPlanError) as caught:
            self._plan(**overrides)
        error = caught.exception
        self.assertEqual(error.code, code)
        # The code is the only detail: no value and no chained exception.
        self.assertEqual(error.args, (code,))
        self.assertIsNone(error.__cause__)
        self.assertTrue(error.__suppress_context__)


class SuccessTests(RegistrationPlanTestCase):
    def test_first_registration_returns_consistent_plan(self):
        plan = self._plan()

        document = plan.trust_document
        for name, value in self.values.items():
            self.assertEqual(document[name], value, name)
        self.assertEqual(document["repository_identity"],
                         {"host": "github.com", "repository_id": 101})
        canonical = self.values["canonical_root"]
        self.assertEqual(document["root_identity"], {
            "canonical_root": self.stat.identity(canonical),
            "git_dir": self.stat.identity(os.path.join(canonical, ".git")),
        })
        self.assertEqual(json.loads(plan.trust_bytes), document)
        self.assertEqual(plan.trust_sha256,
                         hashlib.sha256(plan.trust_bytes).hexdigest())
        self.assertEqual(plan.registry_document, {
            "schema_version": 1,
            "projects": {"new-project": {"trust_sha256": plan.trust_sha256}},
            "legacy_migration": None,
        })
        self.assertRegex(plan.plan_digest, r"\A[0-9a-f]{64}\Z")

    def test_adds_to_registry_without_mutating_inputs(self):
        registered = self._registered()
        before = copy.deepcopy((self.values, registered))

        plan = self._plan(**registered)

        self.assertEqual((self.values, registered), before)
        projects = plan.registry_document["projects"]
        self.assertEqual(set(projects), {"old-project", "new-project"})
        self.assertEqual(
            projects["old-project"],
            registered["registry_document"]["projects"]["old-project"])

    def test_writes_nothing(self):
        registered = self._registered()

        def snapshot():
            return sorted(
                (root, tuple(sorted(dirs)), tuple(sorted(files)))
                for root, dirs, files in os.walk(self.base))

        before = snapshot()
        self._plan(**registered, legacy_trust=self._legacy())
        self.assertEqual(snapshot(), before)

    def test_digest_is_stable_for_equal_inputs(self):
        self.assertEqual(self._plan().plan_digest, self._plan().plan_digest)

    def test_digest_changes_with_the_trust_document(self):
        first = self._plan()
        self.values["permissions"]["merge"] = True
        second = self._plan()

        self.assertNotEqual(first.trust_sha256, second.trust_sha256)
        self.assertNotEqual(first.plan_digest, second.plan_digest)

    def test_digest_changes_with_the_registry_alone(self):
        first = self._plan()
        second = self._plan(**self._registered())

        self.assertEqual(first.trust_sha256, second.trust_sha256)
        self.assertNotEqual(first.plan_digest, second.plan_digest)

    def test_separate_unmigrated_legacy_repository_is_queried(self):
        self._plan(legacy_trust=self._legacy())

        self.assertEqual(self.repositories.queried, [NEW_SLUG, LEGACY_SLUG])

    def test_migration_marker_skips_the_legacy_check(self):
        registered = self._registered()
        registered["registry_document"]["legacy_migration"] = {
            "project_id": "old-project",
            "legacy_trust_sha256": hashlib.sha256(b"synthetic legacy").hexdigest(),
        }

        plan = self._plan(**registered, legacy_trust=self._legacy(NEW_SLUG))

        self.assertEqual(self.repositories.queried, [NEW_SLUG])
        self.assertEqual(
            plan.registry_document["legacy_migration"],
            registered["registry_document"]["legacy_migration"])


class InputAndRegistryRefusalTests(RegistrationPlanTestCase):
    def test_missing_user_value(self):
        del self.values["ci_trust"]
        self.assertRefused("PROJECT_INPUT_REQUIRED")

    def test_missing_home_or_user_values(self):
        self.assertRefused("PROJECT_INPUT_REQUIRED", home=None)
        self.assertRefused("PROJECT_INPUT_REQUIRED", user_values=None)

    def test_observed_or_unknown_values_are_not_accepted(self):
        for name in ("repository_identity", "root_identity", "unknown"):
            with self.subTest(name=name):
                self.assertRefused("TRUST_SCHEMA_INVALID",
                                   user_values={**self.values, name: {}})

    def test_invalid_key(self):
        self.values["project_id"] = "Not/A/Key"
        self.assertRefused("PROJECT_KEY_INVALID")
        self.assertEqual(self.repositories.queried, [])

    def test_key_collides_with_registered_project(self):
        registered = self._registered()
        self.values["project_id"] = "old-project"
        self.assertRefused("PROJECT_KEY_COLLISION", **registered)

    def test_key_collides_with_directory_entry(self):
        registered = self._registered()
        registered["entry_names"] = ["old-project", "NEW-PROJECT"]
        self.assertRefused("PROJECT_KEY_COLLISION", **registered)

    def test_registry_missing_with_entries(self):
        self.assertRefused("PROJECT_REGISTRY_MISSING",
                           entry_names=["leftover"])

    def test_registry_invalid(self):
        self.assertRefused("PROJECT_REGISTRY_INVALID",
                           registry_document={"schema_version": 1})
        self.assertRefused("PROJECT_REGISTRY_INVALID", entry_names="entry")


class ContentRefusalTests(RegistrationPlanTestCase):
    def test_schema_version(self):
        self.values["schema_version"] = 2
        self.assertRefused("TRUST_SCHEMA_VERSION_UNSUPPORTED")

    def test_schema_value(self):
        self.values["permissions"]["merge"] = 1
        self.assertRefused("TRUST_SCHEMA_INVALID")
        self.assertEqual(self.repositories.queried, [])

    def test_missing_root(self):
        self.values["canonical_root"] = os.path.join(self.base, "absent")
        self.assertRefused("TRUST_PATH_INVALID")

    def test_overlapping_roots(self):
        self.values["canonical_root"] = self.values["workspace_root"]
        self.assertRefused("TRUST_PATHS_OVERLAP")

    def test_ci_trust(self):
        self.values["ci_trust"] = {
            "mode": "unknown",
            "github_actions_app_id": 15368,
            "workflows": [],
            "not_run_checks": [],
        }
        self.assertRefused("TRUST_CI_INVALID")

    def test_tool(self):
        self.values["tools"]["git"] = "relative/git"
        self.assertRefused("TRUST_TOOL_INVALID")

    def test_unusable_tool_path(self):
        self.values["tools"]["git"] = self.base + "/tool\x00name"
        with self.assertRaises(ProjectRegisterPlanError) as caught:
            self._plan()
        self.assertIn(caught.exception.code,
                      ("TRUST_SCHEMA_INVALID", "TRUST_TOOL_INVALID"))
        self.assertNotIn(self.base, str(caught.exception))

    def test_home(self):
        self.assertRefused("TRUST_HOME_INVALID", home="relative/home")

    def test_oversized_document(self):
        def text(number):
            return chr(0x1F600) * 99 + str(number)

        self.values["ci_trust"] = {
            "mode": "github-hosted",
            "github_actions_app_id": 15368,
            "workflows": [
                {
                    "path": f".github/workflows/synthetic{number}.yml",
                    "name": text(number),
                    "runner_names": None,
                    "runner_labels": ["ubuntu-latest"],
                    "code_check": text(number),
                    "docs_check": text(number + 4),
                }
                for number in range(4)
            ],
            "not_run_checks": [text(number) for number in range(8)],
        }
        self.assertRefused("TRUST_TOO_LARGE")


class ContextRefusalTests(RegistrationPlanTestCase):
    _CONSTRUCTOR = "llmtool.project_register_plan.project_context_from_trust_document"

    def test_context_is_constructed_from_the_validated_document(self):
        with mock.patch(self._CONSTRUCTOR) as constructor:
            self._plan()

        constructor.assert_called_once()
        (document,), _ = constructor.call_args
        self.assertEqual(document["project_id"], self.values["project_id"])
        self.assertEqual(document["canonical_root"],
                         self.values["canonical_root"])

    def test_context_refusal_returns_its_fixed_code(self):
        with mock.patch(self._CONSTRUCTOR, side_effect=ProjectContextError()):
            self.assertRefused("PROJECT_CONTEXT_INVALID")

    def test_context_refusal_happens_before_any_observation(self):
        with mock.patch(self._CONSTRUCTOR, side_effect=ProjectContextError()):
            self.assertRefused("PROJECT_CONTEXT_INVALID")
        self.assertEqual(self.repositories.queried, [])
        self.assertEqual(self.stat.identities, {})
        self.assertEqual(self.git.calls, [])

    def test_unexpected_context_failure_is_refused_without_detail(self):
        with mock.patch(self._CONSTRUCTOR,
                        side_effect=ValueError(self.base)):
            self.assertRefused("PROJECT_CONTEXT_INVALID")


class LocalRepositoryTests(RegistrationPlanTestCase):
    """Section 3.2 items 1 and 2, answered only by the injected Git reader."""

    def test_checks_use_the_reader_and_start_no_process(self):
        with mock.patch("subprocess.run") as run, \
                mock.patch("subprocess.Popen") as popen:
            self._plan()

        run.assert_not_called()
        popen.assert_not_called()
        root = self.values["canonical_root"]
        prefix = ("/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-C", root)
        self.assertEqual([call[:5] for call in self.git.calls],
                         [prefix] * len(self.git.calls))
        self.assertEqual([call[5:] for call in self.git.calls], [
            ("rev-parse", "--show-toplevel"),
            ("rev-parse", "--path-format=absolute", "--git-common-dir"),
            ("rev-parse", "--absolute-git-dir"),
            ("remote", "get-url", "origin"),
            FakeGit.ALL_FETCH,
            FakeGit.ALL_PUSH,
        ])

    def test_environment_is_the_one_trust_verification_supplies(self):
        self._plan()

        self.assertEqual(len(self.git.environments), 6)
        self.assertEqual(self.git.environments[0]["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(self.git.environments[4], self.git.environments[0])
        self.assertEqual(self.git.environments[5], self.git.environments[0])

    def test_trust_module_is_restored_after_success_and_refusal(self):
        self._plan()
        self.assertIs(trust.subprocess, subprocess)

        self.git.top = "/elsewhere"
        self.assertRefused("TRUST_REPOSITORY_INVALID")
        self.assertIs(trust.subprocess, subprocess)

    def test_wrong_top_level(self):
        self.git.top = os.path.join(self.values["canonical_root"], "nested")
        self.assertRefused("TRUST_REPOSITORY_INVALID")
        self.assertEqual(self.repositories.queried, [])
        self.assertEqual(self.stat.identities, {})

    def test_wrong_common_git_directory(self):
        self.git.common_dir = os.path.join(self.base, "other", ".git")
        self.assertRefused("TRUST_REPOSITORY_INVALID")

    def test_wrong_absolute_git_directory(self):
        self.git.git_dir = os.path.join(self.base, "other", ".git")
        self.assertRefused("TRUST_REPOSITORY_INVALID")

    def test_origin_outside_allowed_origins(self):
        # Valid for this slug in general, but not in this document's list.
        self.git.origin_reply = f"git@github.com:{NEW_SLUG}.git"
        self.assertRefused("TRUST_REPOSITORY_INVALID")
        self.assertEqual(self.repositories.queried, [])

    def test_origin_of_another_repository(self):
        self.git.origin_reply = f"https://github.com/{OLD_SLUG}.git"
        self.assertRefused("TRUST_REPOSITORY_INVALID")

    def test_extra_fetch_url(self):
        self.git.fetch_urls = [self.git.origin, "https://example.invalid/x.git"]
        self.assertRefused("TRUST_REPOSITORY_INVALID")

    def test_push_url_outside_allowed_origins(self):
        self.git.push_urls = ["https://example.invalid/x.git"]
        self.assertRefused("TRUST_REPOSITORY_INVALID")

    def test_extra_push_url(self):
        self.git.push_urls = [self.git.origin, f"git@github.com:{NEW_SLUG}.git"]
        self.assertRefused("TRUST_REPOSITORY_INVALID")

    def test_allowed_origin_listed_twice_is_accepted(self):
        self.git.push_urls = [self.git.origin, self.git.origin]
        self.assertEqual(self._plan().trust_document["repository"]["slug"],
                         NEW_SLUG)

    def test_no_url_output(self):
        for arguments in (FakeGit.ALL_FETCH, FakeGit.ALL_PUSH):
            with self.subTest(arguments=arguments):
                self.git.raw = {arguments: {"returncode": 0, "stdout": b"\n"}}
                self.assertRefused("TRUST_REPOSITORY_INVALID")

    def test_git_command_fails(self):
        every_command = (
            ("rev-parse", "--show-toplevel"),
            ("rev-parse", "--path-format=absolute", "--git-common-dir"),
            ("rev-parse", "--absolute-git-dir"),
            ("remote", "get-url", "origin"),
            FakeGit.ALL_FETCH,
            FakeGit.ALL_PUSH,
        )
        for arguments in every_command:
            with self.subTest(arguments=arguments):
                self.git.failing = {arguments}
                self.assertRefused("TRUST_REPOSITORY_INVALID")

    def test_reader_fails_or_replies_incompletely(self):
        replies = [
            None,
            {},
            {"returncode": 0},
            {"stdout": b"x"},
            {"returncode": True, "stdout": b"x"},
            {"returncode": 0, "stdout": "text, not bytes"},
            {"returncode": 0, "stdout": b"\xff\xfe"},
        ]
        self.assertRefused("TRUST_REPOSITORY_INVALID", read_git=_raising)
        for reply in replies:
            with self.subTest(reply=reply):
                self.assertRefused("TRUST_REPOSITORY_INVALID",
                                   read_git=lambda _command, _env: reply)
        self.assertIs(trust.subprocess, subprocess)

    def test_later_url_reply_that_is_not_text(self):
        self.git.raw = {FakeGit.ALL_PUSH: {"returncode": 0, "stdout": b"\xff"}}
        self.assertRefused("TRUST_REPOSITORY_INVALID")

    def test_refusal_shows_no_value(self):
        self.git.top = self.base + "/synthetic-place"
        with self.assertRaises(ProjectRegisterPlanError) as caught:
            self._plan()
        self.assertNotIn("synthetic-place", str(caught.exception))
        self.assertNotIn(self.base, repr(caught.exception))


class IdentityRefusalTests(RegistrationPlanTestCase):
    def test_repository_query_fails(self):
        self.assertRefused("PROJECT_IDENTITY_UNVERIFIED",
                           query_repository=_raising)

    def test_repository_query_incomplete(self):
        complete = self.repositories.replies[NEW_SLUG]
        replies = [None, {}]
        replies += [{**complete, "host": "example.invalid"},
                    {**complete, "repository_id": True},
                    {**complete, "slug": None},
                    {**complete, "slug": "not a slug"}]
        for reply in replies:
            with self.subTest(reply=reply):
                self.assertRefused("PROJECT_IDENTITY_UNVERIFIED",
                                   query_repository=lambda _slug: reply)

    def test_repository_slug_differs(self):
        self.repositories.replies[NEW_SLUG]["slug"] = "example-owner/renamed"
        self.assertRefused("PROJECT_IDENTITY_STALE")

    def test_repository_slug_case_is_ignored(self):
        self.repositories.replies[NEW_SLUG]["slug"] = NEW_SLUG.upper()
        self.assertEqual(
            self._plan().trust_document["repository"]["slug"], NEW_SLUG)

    def test_root_or_git_directory_stat_fails(self):
        canonical = self.values["canonical_root"]
        for path in (canonical, os.path.join(canonical, ".git")):
            with self.subTest(path=path):
                self.stat.failing = {path}
                self.assertRefused("PROJECT_IDENTITY_UNVERIFIED")

    def test_stat_reply_incomplete(self):
        self.assertRefused("PROJECT_IDENTITY_UNVERIFIED",
                           stat_directory=lambda _path: {"device": 1})

    def test_user_query_fails_or_is_incomplete(self):
        self.assertRefused("PROJECT_IDENTITY_UNVERIFIED", query_user=_raising)
        self.assertRefused("PROJECT_IDENTITY_UNVERIFIED",
                           query_user=lambda: {"login": USER["login"]})

    def test_user_differs(self):
        self.assertRefused("PROJECT_GITHUB_IDENTITY_MISMATCH",
                           query_user=lambda: {**USER, "user_id": 8})


class UniquenessRefusalTests(RegistrationPlanTestCase):
    def test_registered_document_missing(self):
        registered = self._registered()
        registered["registered_documents"] = {}
        self.assertRefused("PROJECT_UNIQUENESS_UNVERIFIED", **registered)

    def test_registered_document_invalid_or_for_another_key(self):
        for name, value in (("project_id", "other"), ("target_branch", "")):
            with self.subTest(name=name):
                registered = self._registered()
                registered["registered_documents"]["old-project"][name] = value
                self.assertRefused("PROJECT_UNIQUENESS_UNVERIFIED", **registered)

    def test_registered_root_chain_cannot_be_observed(self):
        registered = self._registered()
        document = registered["registered_documents"]["old-project"]
        self.stat.failing = {document["workspace_root"]}
        self.assertRefused("PROJECT_UNIQUENESS_UNVERIFIED", **registered)

    def test_repository_id_collision(self):
        registered = self._registered()
        self.repositories.replies[NEW_SLUG]["repository_id"] = 102
        self.assertRefused("PROJECT_IDENTITY_COLLISION", **registered)

    def test_slug_collision(self):
        registered = self._registered()
        document = registered["registered_documents"]["old-project"]
        document["repository"] = {
            "slug": NEW_SLUG.upper(),
            "allowed_origins": [f"https://github.com/{NEW_SLUG.upper()}.git"],
        }
        self.assertRefused("PROJECT_IDENTITY_COLLISION", **registered)

    def test_root_spelling_collision(self):
        registered = self._registered()
        document = registered["registered_documents"]["old-project"]
        self.values["canonical_root"] = document["canonical_root"]
        self.assertRefused("PROJECT_IDENTITY_COLLISION", **registered)

    def test_root_identity_collision(self):
        registered = self._registered()
        document = registered["registered_documents"]["old-project"]
        self.stat.identities[self.values["workspace_root"]] = (
            self.stat.identity(document["workspace_root"]))
        self.assertRefused("PROJECT_IDENTITY_COLLISION", **registered)


class LegacyRefusalTests(RegistrationPlanTestCase):
    def test_targets_the_legacy_repository(self):
        self.assertRefused("PROJECT_LEGACY_MIGRATION_REQUIRED",
                           legacy_trust=self._legacy(NEW_SLUG))

    def test_overlaps_a_legacy_root(self):
        legacy = self._legacy()
        legacy["canonical_root"] = self.values["canonical_root"]
        self.assertRefused("PROJECT_LEGACY_MIGRATION_REQUIRED",
                           legacy_trust=legacy)

    def test_shares_a_legacy_root_identity(self):
        legacy = self._legacy()
        self.stat.identities[legacy["canonical_root"]] = (
            self.stat.identity(self.values["canonical_root"]))
        self.assertRefused("PROJECT_IDENTITY_COLLISION", legacy_trust=legacy)

    def test_legacy_values_incomplete(self):
        for name in ("canonical_root", "workspace_root", "tasks_root",
                     "repository"):
            with self.subTest(name=name):
                legacy = self._legacy()
                del legacy[name]
                self.assertRefused("PROJECT_UNIQUENESS_UNVERIFIED",
                                   legacy_trust=legacy)

    def test_legacy_root_not_normalized(self):
        legacy = self._legacy()
        legacy["canonical_root"] = "relative/root"
        self.assertRefused("PROJECT_UNIQUENESS_UNVERIFIED",
                           legacy_trust=legacy)

    def test_legacy_root_cannot_be_observed(self):
        legacy = self._legacy()
        self.stat.failing = {legacy["canonical_root"]}
        self.assertRefused("PROJECT_UNIQUENESS_UNVERIFIED", legacy_trust=legacy)

    def test_legacy_query_fails(self):
        del self.repositories.replies[LEGACY_SLUG]
        self.assertRefused("PROJECT_IDENTITY_UNVERIFIED",
                           legacy_trust=self._legacy())

    def test_legacy_slug_differs(self):
        self.repositories.replies[LEGACY_SLUG]["slug"] = "example-owner/moved"
        self.assertRefused("PROJECT_IDENTITY_STALE",
                           legacy_trust=self._legacy())


if __name__ == "__main__":
    unittest.main()

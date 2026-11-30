"""Tests for the legacy migration plan step (A13.1 section 5.3, steps 1 to 5).

All values are synthetic. GitHub and stat facts come from fake readers,
``trust.verify_repository`` is mocked (no Git runs), and the roots checked by
project trust validation are empty directories in a temporary directory.
"""

import hashlib
import json
import os
import tempfile
import unittest
from unittest import mock

from llmtool import trust
from llmtool.project_github_user import ProjectGitHubUserError
from llmtool.project_key import ProjectKeyError
from llmtool.project_migrate_plan import MigrationPlan, build_migration_plan
from llmtool.project_root_uniqueness import ProjectRootUniquenessError
from llmtool.trust import TrustError

_SLUG = "example-owner/example-repo"
_KEY = "example-project"
_OTHER_KEY = "other-project"
_LEGACY_DIGEST = "a" * 64
_FS_ROOT = (1, 1)
_OTHER_CANONICAL = "/synthetic/other/canonical"
_OTHER_WORKSPACE = "/synthetic/other/workspace"


class _Readers:
    """Fake readers; each queued reading is used once, then the default."""

    def __init__(self, chains):
        self.repository = {
            "host": "github.com", "repository_id": 4242, "slug": _SLUG,
        }
        self.user = {"login": "example-user", "user_id": 77}
        self.chains = chains
        self.repository_queue = []
        self.chain_queues = {}
        self.calls = []

    def read_github_repository(self, slug):
        self.calls.append(("repository", slug))
        if self.repository_queue:
            return self.repository_queue.pop(0)
        return dict(self.repository)

    def read_github_user(self):
        self.calls.append(("user",))
        return self.user

    def read_root_chain(self, path):
        self.calls.append(("chain", path))
        if self.chain_queues.get(path):
            return self.chain_queues[path].pop(0)
        return self.chains[path]


class MigrationPlanTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = os.path.realpath(temporary.name)
        self.home = self._directory("home")
        self.canonical = self._directory("canonical")
        self.workspace = self._directory("workspace")
        self.tasks = self._directory("workspace", "tasks")
        self.git_dir = os.path.join(self.canonical, ".git")

        self.readers = _Readers({
            os.sep: [_FS_ROOT],
            self.canonical: [(1, 10), (1, 2), _FS_ROOT],
            self.git_dir: [(1, 11), (1, 10), (1, 2), _FS_ROOT],
            self.workspace: [(1, 20), (1, 2), _FS_ROOT],
            _OTHER_CANONICAL: [(1, 30), (1, 3), _FS_ROOT],
            _OTHER_WORKSPACE: [(1, 40), (1, 3), _FS_ROOT],
        })

        patcher = mock.patch.object(trust, "verify_repository", return_value=True)
        self.verify_repository = patcher.start()
        self.addCleanup(patcher.stop)

        self.legacy = self._legacy()

    def _directory(self, *parts):
        path = os.path.join(self.base, *parts)
        os.mkdir(path)
        os.chmod(path, 0o700)
        return path

    def _legacy(self, **overrides):
        values = {
            "schema_version": 1,
            "canonical_root": self.canonical,
            "workspace_root": self.workspace,
            "tasks_root": self.tasks,
            "repository": trust._readonly({
                "slug": _SLUG,
                "allowed_origins": [f"https://github.com/{_SLUG}.git"],
                "approval_refs": {
                    "reviewer_host_policy_issue": 1,
                    "worker_dispatch_issue": 2,
                    "worker_dispatch_evidence_pr": 3,
                    "retain_release_issues": [4, 5],
                },
            }),
            "ci_trust": trust._readonly({
                "mode": "github-hosted",
                "github_actions_app_id": 15368,
                "workflows": [{
                    "path": ".github/workflows/example.yml",
                    "name": "Example",
                    "runner_names": None,
                    "runner_labels": ["ubuntu-latest"],
                    "code_check": "code",
                    "docs_check": "docs",
                }],
                "not_run_checks": [],
            }),
            "tools": trust._readonly({"git": None, "gh_path": None, "lsof": None}),
            "sha256": _LEGACY_DIGEST,
            "binding_sha256": "c" * 64,
        }
        values.update(overrides)
        return trust.TrustConfig(**values)

    def _arguments(self, **overrides):
        arguments = {
            "project_id": _KEY,
            "registry": None,
            "project_entry_names": [],
            "legacy": self.legacy,
            "target_branch": "main",
            "github_identity": {"login": "example-user", "user_id": 77},
            "permissions": {
                "worktree_write": True,
                "branch_push": False,
                "pull_request_write": False,
                "issue_write": False,
                "merge": False,
            },
            "read_github_repository": self.readers.read_github_repository,
            "read_github_user": self.readers.read_github_user,
            "read_root_chain": self.readers.read_root_chain,
            "uid": os.geteuid(),
            "home": self.home,
        }
        arguments.update(overrides)
        return arguments

    def _plan(self, **overrides):
        return build_migration_plan(**self._arguments(**overrides))

    def _registry(self, *keys, marker=None):
        return {
            "schema_version": 1,
            "projects": {key: {"trust_sha256": "d" * 64} for key in keys},
            "legacy_migration": marker,
        }

    def _other_document(self, **overrides):
        document = {
            "project_id": _OTHER_KEY,
            "repository_identity": {"host": "github.com", "repository_id": 9000},
            "repository": {"slug": "other-owner/other-repo"},
            "canonical_root": _OTHER_CANONICAL,
            "workspace_root": _OTHER_WORKSPACE,
        }
        document.update(overrides)
        return document

    def _with_other(self, document=None, **overrides):
        arguments = {
            "registry": self._registry(_OTHER_KEY),
            "project_entry_names": [_OTHER_KEY],
            "registered_projects": {
                _OTHER_KEY: document or self._other_document(),
            },
        }
        arguments.update(overrides)
        return arguments

    def assertRefused(self, error_type, code, **overrides):
        with self.assertRaises(error_type) as caught:
            self._plan(**overrides)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)
        self.assertEqual(caught.exception.args, (code,))
        return caught.exception


class SuccessTests(MigrationPlanTestCase):
    def test_returns_document_and_digests(self):
        plan = self._plan()

        self.assertIsInstance(plan, MigrationPlan)
        self.assertEqual(plan.project_id, _KEY)
        document = plan.trust_document
        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(document["project_id"], _KEY)
        self.assertEqual(document["canonical_root"], self.canonical)
        self.assertEqual(document["workspace_root"], self.workspace)
        self.assertEqual(document["tasks_root"], self.tasks)
        self.assertEqual(document["repository"]["slug"], _SLUG)
        self.assertIs(type(document["repository"]), dict)
        self.assertEqual(
            document["repository"]["approval_refs"]["retain_release_issues"], [4, 5])
        self.assertIs(type(document["ci_trust"]["workflows"]), list)
        self.assertEqual(document["target_branch"], "main")
        self.assertEqual(
            document["repository_identity"],
            {"host": "github.com", "repository_id": 4242})
        self.assertEqual(document["root_identity"], {
            "canonical_root": {"device": 1, "inode": 10},
            "git_dir": {"device": 1, "inode": 11},
        })
        self.assertNotIn("sha256", document)
        self.assertNotIn("binding_sha256", document)

        self.assertEqual(json.loads(plan.trust_bytes), document)
        self.assertEqual(
            plan.trust_sha256, hashlib.sha256(plan.trust_bytes).hexdigest())
        self.assertEqual(plan.legacy_trust_sha256, _LEGACY_DIGEST)
        self.assertRegex(plan.plan_digest, r"\A[0-9a-f]{64}\Z")
        self.verify_repository.assert_called_once_with(self.legacy)
        self.assertIn(("repository", _SLUG), self.readers.calls)

    def test_writes_nothing_and_leaves_inputs_unchanged(self):
        def snapshot():
            return sorted(
                (root, tuple(sorted(directories)), tuple(sorted(files)))
                for root, directories, files in os.walk(self.base))

        registry = self._registry(_OTHER_KEY)
        before = snapshot()
        self._plan(**self._with_other(registry=registry))
        self.assertEqual(snapshot(), before)
        self.assertEqual(registry, self._registry(_OTHER_KEY))

    def test_empty_registry_and_registered_project(self):
        self.assertEqual(
            self._plan(registry=self._registry()).project_id, _KEY)
        self.assertEqual(
            self._plan(**self._with_other()).project_id, _KEY)

    def test_slug_comparison_ignores_ascii_case(self):
        self.readers.repository["slug"] = _SLUG.upper()
        self.assertEqual(
            self._plan().trust_document["repository"]["slug"], _SLUG)

    def test_same_inputs_give_the_same_plan(self):
        self.assertEqual(self._plan(), self._plan())

    def test_plan_digest_changes_with_each_returned_value(self):
        baseline = self._plan()

        changed_document = self._plan(target_branch="release")
        self.assertNotEqual(changed_document.trust_sha256, baseline.trust_sha256)
        self.assertNotEqual(changed_document.plan_digest, baseline.plan_digest)

        changed_legacy = self._plan(legacy=self._legacy(sha256="b" * 64))
        self.assertEqual(changed_legacy.trust_sha256, baseline.trust_sha256)
        self.assertEqual(changed_legacy.legacy_trust_sha256, "b" * 64)
        self.assertNotEqual(changed_legacy.plan_digest, baseline.plan_digest)

        changed_key = self._plan(project_id="second-key")
        self.assertNotEqual(changed_key.plan_digest, baseline.plan_digest)


class KeyAndRegistryRefusalTests(MigrationPlanTestCase):
    def assertRefusedEarly(self, error_type, code, **overrides):
        self.assertRefused(error_type, code, **overrides)
        self.verify_repository.assert_not_called()
        self.assertEqual(self.readers.calls, [])

    def test_invalid_key(self):
        for key in (None, "", "Upper", "with/slash", "trailing\n"):
            with self.subTest(key=key):
                self.assertRefusedEarly(
                    ProjectKeyError, "PROJECT_KEY_INVALID", project_id=key)

    def test_invalid_registry(self):
        self.assertRefusedEarly(
            ProjectKeyError, "PROJECT_REGISTRY_INVALID",
            registry={"schema_version": 1, "projects": {}})

    def test_absent_registry_with_project_entries(self):
        self.assertRefusedEarly(
            TrustError, "PROJECT_REGISTRY_MISSING",
            project_entry_names=["orphan"])

    def test_marker_already_set(self):
        marker = {"project_id": _KEY, "legacy_trust_sha256": _LEGACY_DIGEST}
        self.assertRefusedEarly(
            TrustError, "PROJECT_LEGACY_ALREADY_MIGRATED",
            registry=self._registry(_KEY, marker=marker),
            project_entry_names=[_KEY])

    def test_key_collisions(self):
        cases = {
            "registered": (self._registry(_KEY), [_KEY]),
            "orphan": (self._registry(), [_KEY.upper()]),
            "registered entry missing": (self._registry(_OTHER_KEY), []),
            "registered entry twin": (
                self._registry(_OTHER_KEY), [_OTHER_KEY, _OTHER_KEY.upper()]),
        }
        for label, (registry, entries) in cases.items():
            with self.subTest(label):
                self.assertRefusedEarly(
                    ProjectKeyError, "PROJECT_KEY_COLLISION",
                    registry=registry, project_entry_names=entries)

    def test_entry_names_are_required(self):
        for entries in (None, "orphan", [1]):
            with self.subTest(entries=entries):
                self.assertRefusedEarly(
                    TrustError, "PROJECT_INPUT_REQUIRED",
                    project_entry_names=entries)


class LegacyAndDraftRefusalTests(MigrationPlanTestCase):
    def test_legacy_values_absent_or_not_loader_result(self):
        self.assertRefused(TrustError, "PROJECT_INPUT_REQUIRED", legacy=None)
        self.assertRefused(TrustError, "TRUST_SCHEMA_INVALID", legacy={})
        self.verify_repository.assert_not_called()

    def test_repository_verification_refusal(self):
        self.verify_repository.side_effect = TrustError("TRUST_REPOSITORY_INVALID")
        self.assertRefused(TrustError, "TRUST_REPOSITORY_INVALID")
        self.assertEqual(self.readers.calls, [])

    def test_required_user_values(self):
        for name in ("target_branch", "github_identity", "permissions"):
            with self.subTest(name=name):
                self.assertRefused(
                    TrustError, "PROJECT_INPUT_REQUIRED", **{name: None})

    def test_invalid_user_values(self):
        cases = {
            "target_branch": "-bad",
            "github_identity": {"login": "example-user"},
            "permissions": {"merge": False},
        }
        for name, value in cases.items():
            with self.subTest(name=name):
                self.assertRefused(
                    TrustError, "TRUST_SCHEMA_INVALID", **{name: value})

    def test_project_trust_root_refusal(self):
        self.assertRefused(
            TrustError, "TRUST_PATHS_OVERLAP",
            legacy=self._legacy(tasks_root=self.canonical))

    def test_oversized_document(self):
        with mock.patch.object(trust, "MAX_TRUST_BYTES", 8):
            self.assertRefused(TrustError, "TRUST_TOO_LARGE")


class IdentityRefusalTests(MigrationPlanTestCase):
    def _failing_reader(self, *_args):
        raise RuntimeError("synthetic reader detail")

    def test_reader_failures_report_only_the_code(self):
        for name in ("read_github_repository", "read_github_user",
                     "read_root_chain"):
            with self.subTest(name=name):
                error = self.assertRefused(
                    TrustError, "PROJECT_IDENTITY_UNVERIFIED",
                    **{name: self._failing_reader})
                self.assertTrue(error.__suppress_context__)

    def test_reader_fixed_code_is_kept(self):
        def refusing_reader():
            raise ProjectGitHubUserError("PROJECT_IDENTITY_UNVERIFIED")

        self.assertRefused(
            ProjectGitHubUserError, "PROJECT_IDENTITY_UNVERIFIED",
            read_github_user=refusing_reader)

    def test_incomplete_repository_reading(self):
        for reading in (None, {}, {"host": "github.com", "slug": _SLUG}):
            with self.subTest(reading=reading):
                self.readers.repository_queue = [reading]
                self.assertRefused(TrustError, "PROJECT_IDENTITY_UNVERIFIED")

    def test_incomplete_stat_reading(self):
        for chain in (None, [], [(1,)]):
            with self.subTest(chain=chain):
                self.readers.chains[self.git_dir] = chain
                self.assertRefused(TrustError, "PROJECT_IDENTITY_UNVERIFIED")

    def test_invalid_repository_id(self):
        self.readers.repository["repository_id"] = 0
        self.assertRefused(TrustError, "TRUST_SCHEMA_INVALID")

    def test_slug_differs(self):
        self.readers.repository["slug"] = "example-owner/renamed-repo"
        self.assertRefused(TrustError, "PROJECT_IDENTITY_STALE")

    def test_repository_id_changes_during_planning(self):
        first = dict(self.readers.repository)
        self.readers.repository_queue = [first]
        self.readers.repository["repository_id"] = 4343
        self.assertRefused(TrustError, "PROJECT_IDENTITY_STALE")

    def test_root_changes_during_planning(self):
        self.readers.chain_queues[self.git_dir] = [self.readers.chains[self.git_dir]]
        self.readers.chains[self.git_dir] = [(1, 99), (1, 10), (1, 2), _FS_ROOT]
        self.assertRefused(TrustError, "PROJECT_ROOT_STALE")

    def test_github_user_differs(self):
        self.readers.user = {"login": "example-user", "user_id": 78}
        self.assertRefused(
            ProjectGitHubUserError, "PROJECT_GITHUB_IDENTITY_MISMATCH")

    def test_github_user_incomplete(self):
        self.readers.user = {"login": "example-user"}
        self.assertRefused(ProjectGitHubUserError, "PROJECT_IDENTITY_UNVERIFIED")


class UniquenessRefusalTests(MigrationPlanTestCase):
    def test_registered_documents_must_match_the_registry(self):
        cases = {
            "omitted": None,
            "empty": {},
            "extra": {
                _OTHER_KEY: self._other_document(),
                "extra": self._other_document(project_id="extra"),
            },
            "wrong project": {
                _OTHER_KEY: self._other_document(project_id="different"),
            },
            "missing root": {
                _OTHER_KEY: self._other_document(workspace_root=None),
            },
        }
        for label, documents in cases.items():
            with self.subTest(label):
                self.assertRefused(
                    TrustError, "PROJECT_UNIQUENESS_UNVERIFIED",
                    **self._with_other(registered_projects=documents))

    def test_repository_id_or_slug_collision(self):
        cases = {
            "id": self._other_document(
                repository_identity={"host": "github.com", "repository_id": 4242}),
            "slug": self._other_document(repository={"slug": _SLUG.upper()}),
        }
        for label, document in cases.items():
            with self.subTest(label):
                self.assertRefused(
                    TrustError, "PROJECT_IDENTITY_COLLISION",
                    **self._with_other(document))

    def test_root_path_collision(self):
        nested = os.path.join(self.workspace, "nested")
        self.readers.chains[nested] = [(1, 50), (1, 3), _FS_ROOT]
        self.assertRefused(
            ProjectRootUniquenessError, "PROJECT_IDENTITY_COLLISION",
            **self._with_other(self._other_document(canonical_root=nested)))

    def test_root_device_inode_collision(self):
        self.readers.chains[_OTHER_CANONICAL] = [(1, 10), (1, 3), _FS_ROOT]
        self.assertRefused(
            ProjectRootUniquenessError, "PROJECT_IDENTITY_COLLISION",
            **self._with_other())

    def test_incomplete_chain(self):
        self.readers.chains[_OTHER_WORKSPACE] = [(1, 40), (1, 3)]
        self.assertRefused(
            ProjectRootUniquenessError, "PROJECT_UNIQUENESS_UNVERIFIED",
            **self._with_other())

    def test_unreadable_registered_root(self):
        del self.readers.chains[_OTHER_CANONICAL]
        self.assertRefused(
            TrustError, "PROJECT_UNIQUENESS_UNVERIFIED", **self._with_other())

    def test_unreadable_filesystem_root(self):
        del self.readers.chains[os.sep]
        self.assertRefused(TrustError, "PROJECT_UNIQUENESS_UNVERIFIED")


if __name__ == "__main__":
    unittest.main()

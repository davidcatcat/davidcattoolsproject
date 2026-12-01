"""Tests for the legacy self-development migration draft builder."""

import copy
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
from types import MappingProxyType
import unittest

from llmtool.project_migration_draft import (
    build_migration_draft,
    verify_legacy_digest_unchanged,
)
from llmtool.trust import TrustError


def _synthetic_legacy_mapping(canonical, workspace, tasks):
    return MappingProxyType({
        "schema_version": 1,
        "canonical_root": str(canonical),
        "workspace_root": str(workspace),
        "tasks_root": str(tasks),
        "repository": MappingProxyType({
            "slug": "example/project",
            "allowed_origins": (
                "git@github.com:example/project.git",
                "https://github.com/example/project.git",
            ),
            "approval_refs": MappingProxyType({
                "reviewer_host_policy_issue": 120,
                "worker_dispatch_issue": 289,
                "worker_dispatch_evidence_pr": 283,
                "retain_release_issues": (289, 352),
            }),
        }),
        "ci_trust": MappingProxyType({
            "mode": "github-hosted",
            "github_actions_app_id": 15368,
            "workflows": (
                MappingProxyType({
                    "path": ".github/workflows/code.yml",
                    "name": "Code CI",
                    "runner_names": None,
                    "runner_labels": ("ubuntu-latest",),
                    "code_check": "check (code)",
                    "docs_check": None,
                }),
                MappingProxyType({
                    "path": ".github/workflows/docs.yaml",
                    "name": "Docs CI",
                    "runner_names": None,
                    "runner_labels": ("ubuntu-latest",),
                    "code_check": None,
                    "docs_check": "check (docs)",
                }),
            ),
            "not_run_checks": (),
        }),
        "tools": MappingProxyType({"git": None, "gh_path": None, "lsof": None}),
        "sha256": hashlib.sha256(b"synthetic-legacy-bytes").hexdigest(),
        "binding_sha256": hashlib.sha256(b"synthetic-binding").hexdigest(),
    })


def _synthetic_user_inputs():
    return {
        "project_id": "example-project",
        "target_branch": "main",
        "github_identity": {"login": "example-user", "user_id": 2002},
        "permissions": {
            "worktree_write": False,
            "branch_push": False,
            "pull_request_write": False,
            "issue_write": False,
            "merge": False,
        },
        "repository_identity": {"host": "github.com", "repository_id": 1001},
        "root_identity": {
            "canonical_root": {"device": 1, "inode": 10},
            "git_dir": {"device": 1, "inode": 11},
        },
        "checks": [
            {"name": "unit", "mode": "local", "command": ["unit-runner"]},
        ],
    }


class ProjectMigrationDraftTest(unittest.TestCase):
    def setUp(self):
        if os.name != "posix" or not hasattr(os, "geteuid"):
            self.skipTest("project migration draft requires a POSIX identity")
        self.uid = os.geteuid()
        base = Path(tempfile.mkdtemp()).resolve()
        base.chmod(0o700)
        self.addCleanup(shutil.rmtree, base)
        self.home = base / "home"
        self.home.mkdir(mode=0o700)
        self.home.chmod(0o700)
        self.canonical = base / "canonical"
        self.canonical.mkdir(mode=0o700)
        self.canonical.chmod(0o700)
        self.workspace = base / "workspace"
        self.workspace.mkdir(mode=0o700)
        self.workspace.chmod(0o700)
        self.tasks = self.workspace / "tasks"
        self.tasks.mkdir(mode=0o700)
        self.tasks.chmod(0o700)
        self.legacy = _synthetic_legacy_mapping(self.canonical, self.workspace, self.tasks)
        self.inputs = _synthetic_user_inputs()

    def _build(self, legacy=None, inputs=None):
        return build_migration_draft(
            self.legacy if legacy is None else legacy,
            **(self.inputs if inputs is None else inputs),
            uid=self.uid,
            home=str(self.home),
        )

    def test_build_migration_draft_copies_legacy_values_and_converts_tuples(self):
        draft = self._build()
        self.assertEqual(draft["schema_version"], 1)
        self.assertNotIn("sha256", draft)
        self.assertNotIn("binding_sha256", draft)
        self.assertEqual(draft["project_id"], "example-project")
        self.assertEqual(draft["target_branch"], "main")
        self.assertEqual(draft["canonical_root"], str(self.canonical))
        self.assertEqual(draft["workspace_root"], str(self.workspace))
        self.assertEqual(draft["tasks_root"], str(self.tasks))
        self.assertIs(type(draft["repository"]), dict)
        self.assertIs(type(draft["repository"]["allowed_origins"]), list)
        self.assertEqual(
            draft["repository"]["allowed_origins"],
            [
                "git@github.com:example/project.git",
                "https://github.com/example/project.git",
            ],
        )
        self.assertIs(
            type(draft["repository"]["approval_refs"]["retain_release_issues"]),
            list,
        )
        self.assertEqual(
            draft["repository"]["approval_refs"]["retain_release_issues"],
            [289, 352],
        )
        self.assertIs(type(draft["ci_trust"]), dict)
        self.assertIs(type(draft["ci_trust"]["workflows"]), list)
        self.assertIs(type(draft["ci_trust"]["workflows"][0]), dict)
        self.assertIs(type(draft["ci_trust"]["workflows"][0]["runner_labels"]), list)
        self.assertIs(type(draft["ci_trust"]["not_run_checks"]), list)
        self.assertIs(type(draft["tools"]), dict)

    def test_checks_are_passed_into_the_document(self):
        draft = self._build()
        self.assertEqual(draft["checks"], self.inputs["checks"])
        self.assertIsNot(draft["checks"], self.inputs["checks"])

        empty = copy.deepcopy(self.inputs)
        empty["checks"] = []
        self.assertEqual(self._build(inputs=empty)["checks"], [])

    def test_invalid_checks_are_refused_with_the_checks_code(self):
        bad = copy.deepcopy(self.inputs)
        bad["checks"] = "not-a-list"
        with self.assertRaises(TrustError) as caught:
            self._build(inputs=bad)
        self.assertEqual(caught.exception.code, "PROJECT_CHECKS_INVALID")

    def test_schema_version_and_binding_digest_not_carried_over(self):
        legacy = dict(self.legacy)
        legacy["schema_version"] = 99
        legacy["binding_sha256"] = hashlib.sha256(b"synthetic-other-binding").hexdigest()
        draft = self._build(legacy=legacy)
        self.assertEqual(draft["schema_version"], 1)
        self.assertNotIn("binding_sha256", draft)

    def test_missing_required_input_raises_project_input_required(self):
        for field in (
            "project_id",
            "target_branch",
            "github_identity",
            "permissions",
            "repository_identity",
            "root_identity",
            "checks",
        ):
            with self.subTest(missing=field):
                omitted = copy.deepcopy(self.inputs)
                omitted.pop(field)
                with self.assertRaises(TrustError) as caught:
                    self._build(inputs=omitted)
                self.assertEqual(caught.exception.code, "PROJECT_INPUT_REQUIRED")

                as_none = copy.deepcopy(self.inputs)
                as_none[field] = None
                with self.assertRaises(TrustError) as caught_none:
                    self._build(inputs=as_none)
                self.assertEqual(caught_none.exception.code, "PROJECT_INPUT_REQUIRED")

        with self.assertRaises(TrustError) as caught_legacy:
            build_migration_draft(
                None,
                **self.inputs,
                uid=self.uid,
                home=str(self.home),
            )
        self.assertEqual(caught_legacy.exception.code, "PROJECT_INPUT_REQUIRED")

    def test_draft_is_validated_by_project_trust_schema(self):
        bad_inputs = copy.deepcopy(self.inputs)
        bad_inputs["permissions"]["merge"] = "yes"
        with self.assertRaises(TrustError) as caught:
            self._build(inputs=bad_inputs)
        self.assertEqual(caught.exception.code, "TRUST_SCHEMA_INVALID")

        bad_legacy = dict(self.legacy)
        bad_legacy["canonical_root"] = str(self.workspace)
        with self.assertRaises(TrustError) as caught_overlap:
            self._build(legacy=bad_legacy)
        self.assertEqual(caught_overlap.exception.code, "TRUST_PATHS_OVERLAP")

    def test_verify_legacy_digest_unchanged(self):
        digest_one = hashlib.sha256(b"synthetic-legacy-v1").hexdigest()
        digest_two = hashlib.sha256(b"synthetic-legacy-v2").hexdigest()

        self.assertTrue(verify_legacy_digest_unchanged(digest_one, digest_one))

        with self.assertRaises(TrustError) as caught:
            verify_legacy_digest_unchanged(digest_one, digest_two)
        self.assertEqual(caught.exception.code, "TRUST_CHANGED_DURING_RUN")

        for args in ((None, digest_one), (digest_one, None), ("", digest_one), (digest_one, "")):
            with self.subTest(args=args):
                with self.assertRaises(TrustError) as caught_missing:
                    verify_legacy_digest_unchanged(*args)
                self.assertEqual(caught_missing.exception.code, "PROJECT_INPUT_REQUIRED")


if __name__ == "__main__":
    unittest.main()

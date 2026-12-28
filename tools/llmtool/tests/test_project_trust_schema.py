"""Tests for the project-scoped trust object shape validator."""

import copy
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from llmtool.project_trust_schema import validate_project_trust
from llmtool.trust import TrustError


def _valid_project_document(canonical, workspace, tasks):
    return {
        "schema_version": 1,
        "project_id": "example-project",
        "repository_identity": {"host": "github.com", "repository_id": 1001},
        "root_identity": {
            "canonical_root": {"device": 1, "inode": 10},
            "git_dir": {"device": 1, "inode": 11},
        },
        "canonical_root": str(canonical),
        "workspace_root": str(workspace),
        "tasks_root": str(tasks),
        "repository": {
            "slug": "example/project",
            "allowed_origins": [
                "git@github.com:example/project.git",
                "https://github.com/example/project.git",
            ],
        },
        "target_branch": "main",
        "github_identity": {"login": "example-user", "user_id": 2002},
        "permissions": {
            "worktree_write": False,
            "branch_push": False,
            "pull_request_write": False,
            "issue_write": False,
            "merge": False,
        },
        "ci_trust": None,
        "checks": [],
        "tools": {"git": None, "gh_path": None, "lsof": None},
    }


def _sample_approval_refs():
    return {
        "reviewer_host_policy_issue": 120,
        "worker_dispatch_issue": 289,
        "worker_dispatch_evidence_pr": 283,
        "retain_release_issues": [289, 352],
    }


def _sample_ci_trust():
    return {
        "mode": "github-hosted",
        "github_actions_app_id": 15368,
        "workflows": [
            {
                "path": ".github/workflows/code.yml",
                "name": "Code CI",
                "runner_names": None,
                "runner_labels": ["ubuntu-latest"],
                "code_check": "check (code)",
                "docs_check": None,
            },
            {
                "path": ".github/workflows/docs.yaml",
                "name": "Docs CI",
                "runner_names": None,
                "runner_labels": ["ubuntu-latest"],
                "code_check": None,
                "docs_check": "check (docs)",
            },
        ],
        "not_run_checks": [],
    }


class ProjectTrustSchemaTest(unittest.TestCase):
    def setUp(self):
        if os.name != "posix" or not hasattr(os, "geteuid"):
            self.skipTest("project trust validator requires a POSIX identity")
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
        self.data = _valid_project_document(self.canonical, self.workspace, self.tasks)

    def _validate(self, value=None):
        validate_project_trust(
            self.data if value is None else value,
            uid=self.uid,
            home=str(self.home),
        )

    def _assert_error(self, value, code):
        with self.assertRaises(TrustError) as caught:
            self._validate(value)
        self.assertEqual(caught.exception.code, code)

    def test_valid_document_passes(self):
        self._validate()

    def test_optional_provider_declaration_preserved(self):
        original = copy.deepcopy(self.data)
        self._validate()
        self.assertEqual(self.data, original)
        for category in ("PUBLIC", "INTERNAL", "RESTRICTED", "LOCAL_ONLY"):
            with self.subTest(category=category):
                doc = dict(self.data, data_class=category, allowed_providers=["gw-agent"])
                self._validate(doc)
                self.assertEqual(doc["data_class"], category)
                self.assertEqual(doc["allowed_providers"], ["gw-agent"])
        self._validate(dict(self.data, data_class="PUBLIC", allowed_providers=[
            "claude", "codex", "agy", "opencode", "gw-agent",
        ]))

    def test_invalid_provider_declarations(self):
        for fields in (
            {"data_class": "PUBLIC"},
            {"allowed_providers": ["codex"]},
            {"data_class": "unknown", "allowed_providers": ["codex"]},
            {"data_class": [], "allowed_providers": ["codex"]},
            {"data_class": "PUBLIC", "allowed_providers": ["codex"], "extra": True},
        ):
            with self.subTest(fields=fields):
                self._assert_error({**self.data, **fields}, "TRUST_SCHEMA_INVALID")
        for providers in ([], None, "codex", ("codex",), ["codex", "unknown"],
                          ["claude-reviewer"], ["agy", "agy"], ["codex", {}]):
            with self.subTest(providers=providers):
                doc = dict(self.data, data_class="PUBLIC", allowed_providers=providers)
                self._assert_error(doc, "TRUST_SCHEMA_INVALID")

    def test_approval_refs_absent_and_present(self):
        self._validate()

        with_refs = copy.deepcopy(self.data)
        with_refs["repository"]["approval_refs"] = _sample_approval_refs()
        self._validate(with_refs)

        bad_refs = copy.deepcopy(self.data)
        bad_refs["repository"]["approval_refs"] = {"reviewer_host_policy_issue": 0}
        self._assert_error(bad_refs, "TRUST_SCHEMA_INVALID")

    def test_ci_trust_null_and_valid_and_invalid(self):
        with_ci = copy.deepcopy(self.data)
        with_ci["ci_trust"] = _sample_ci_trust()
        self._validate(with_ci)

        code_only = copy.deepcopy(self.data)
        code_only["ci_trust"] = _sample_ci_trust()
        code_only["ci_trust"]["workflows"][1]["docs_check"] = None
        self._validate(code_only)

        bad_ci = copy.deepcopy(self.data)
        bad_ci["ci_trust"] = _sample_ci_trust()
        for workflow in bad_ci["ci_trust"]["workflows"]:
            workflow["code_check"] = None
            workflow["docs_check"] = None
        self._assert_error(bad_ci, "TRUST_CI_INVALID")

    def test_checks_missing_invalid_empty_and_valid(self):
        missing = copy.deepcopy(self.data)
        del missing["checks"]
        self._assert_error(missing, "TRUST_SCHEMA_INVALID")

        for bad_checks in (None, "x", {}, [1], [{"name": "a", "mode": "local"}]):
            with self.subTest(checks=bad_checks):
                doc = copy.deepcopy(self.data)
                doc["checks"] = bad_checks
                with self.assertRaises(TrustError) as caught:
                    self._validate(doc)
                self.assertTrue(caught.exception.code.startswith("PROJECT_CHECK"))

        doc = copy.deepcopy(self.data)
        doc["checks"] = None
        self._assert_error(doc, "PROJECT_CHECKS_INVALID")

        empty = copy.deepcopy(self.data)
        empty["checks"] = []
        self._validate(empty)

        valid = copy.deepcopy(self.data)
        valid["checks"] = [
            {"name": "unit", "mode": "local", "command": ["unit-runner"]},
        ]
        self._validate(valid)
        valid["checks"][0].update(tool_folders=["/opt/example"], internet=False)
        self._validate(valid)
        valid["checks"][0]["internet"] = "no"
        self._assert_error(valid, "PROJECT_CHECK_INTERNET_INVALID")

    def test_github_check_must_be_covered_by_ci_trust(self):
        doc = copy.deepcopy(self.data)
        doc["checks"] = [
            {"name": "ci", "mode": "github", "github_check": "check (code)"},
        ]
        self._assert_error(doc, "PROJECT_CHECK_GITHUB_UNTRUSTED")

        doc["ci_trust"] = _sample_ci_trust()
        self._validate(doc)

    def test_wrong_or_extra_keys_at_each_level(self):
        mutations = [
            lambda d: d.pop("project_id"),
            lambda d: d.update(extra=1),
            lambda d: d["repository_identity"].pop("host"),
            lambda d: d["repository_identity"].update(extra=1),
            lambda d: d["root_identity"].pop("git_dir"),
            lambda d: d["root_identity"].update(extra={}),
            lambda d: d["root_identity"]["canonical_root"].pop("device"),
            lambda d: d["root_identity"]["canonical_root"].update(extra=1),
            lambda d: d["root_identity"]["git_dir"].pop("inode"),
            lambda d: d["root_identity"]["git_dir"].update(extra=1),
            lambda d: d["repository"].pop("allowed_origins"),
            lambda d: d["repository"].update(extra="x"),
            lambda d: d["github_identity"].pop("user_id"),
            lambda d: d["github_identity"].update(extra="x"),
            lambda d: d["permissions"].pop("merge"),
            lambda d: d["permissions"].update(extra=False),
            lambda d: d["tools"].pop("lsof"),
            lambda d: d["tools"].update(extra=None),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                doc = copy.deepcopy(self.data)
                mutate(doc)
                self._assert_error(doc, "TRUST_SCHEMA_INVALID")

        nested_mutations = [
            lambda d: d["repository"]["approval_refs"].pop("worker_dispatch_issue"),
            lambda d: d["repository"]["approval_refs"].update(extra=1),
            lambda d: d["ci_trust"].pop("not_run_checks"),
            lambda d: d["ci_trust"].update(extra=1),
            lambda d: d["ci_trust"]["workflows"][0].pop("docs_check"),
            lambda d: d["ci_trust"]["workflows"][0].update(extra=1),
        ]
        for mutate in nested_mutations:
            with self.subTest(mutate=mutate):
                doc = copy.deepcopy(self.data)
                doc["repository"]["approval_refs"] = _sample_approval_refs()
                doc["ci_trust"] = _sample_ci_trust()
                mutate(doc)
                self._assert_error(doc, "TRUST_SCHEMA_INVALID")

    def test_schema_version_rejects_bool_and_other_versions(self):
        for bad_version in (True, False, 0, 2, "1"):
            with self.subTest(version=bad_version):
                doc = copy.deepcopy(self.data)
                doc["schema_version"] = bad_version
                self._assert_error(doc, "TRUST_SCHEMA_VERSION_UNSUPPORTED")

    def test_bool_as_int_and_numeric_bounds(self):
        mutations = [
            lambda d: d["repository_identity"].update(repository_id=True),
            lambda d: d["repository_identity"].update(repository_id=0),
            lambda d: d["repository_identity"].update(repository_id=-1),
            lambda d: d["github_identity"].update(user_id=True),
            lambda d: d["github_identity"].update(user_id=0),
            lambda d: d["root_identity"]["canonical_root"].update(device=False),
            lambda d: d["root_identity"]["canonical_root"].update(device=-1),
            lambda d: d["root_identity"]["canonical_root"].update(inode=True),
            lambda d: d["root_identity"]["git_dir"].update(inode=-1),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                doc = copy.deepcopy(self.data)
                mutate(doc)
                self._assert_error(doc, "TRUST_SCHEMA_INVALID")

        zero_ids = copy.deepcopy(self.data)
        zero_ids["root_identity"]["canonical_root"] = {"device": 0, "inode": 0}
        zero_ids["root_identity"]["git_dir"] = {"device": 0, "inode": 0}
        self._validate(zero_ids)

    def test_project_id_type_and_length_only(self):
        for bad_id in (123, None, "", "a" * 65):
            with self.subTest(project_id=bad_id):
                doc = copy.deepcopy(self.data)
                doc["project_id"] = bad_id
                self._assert_error(doc, "TRUST_SCHEMA_INVALID")

        doc = copy.deepcopy(self.data)
        doc["project_id"] = "a" * 64
        self._validate(doc)

    def test_bad_branch_and_login(self):
        bad_branches = [
            123,
            "",
            "a" * 201,
            "-leading-dash",
            ".leading-dot",
            "/leading-slash",
            "branch with space",
            "main\n",
        ]
        for branch in bad_branches:
            with self.subTest(branch=branch):
                doc = copy.deepcopy(self.data)
                doc["target_branch"] = branch
                self._assert_error(doc, "TRUST_SCHEMA_INVALID")

        bad_logins = [
            123,
            "",
            "a" * 40,
            "-leading-dash",
            "user_name",
            "user.name",
            "user\n",
        ]
        for login in bad_logins:
            with self.subTest(login=login):
                doc = copy.deepcopy(self.data)
                doc["github_identity"]["login"] = login
                self._assert_error(doc, "TRUST_SCHEMA_INVALID")

    def test_non_bool_permission(self):
        for bad_value in (0, 1, "false", None):
            with self.subTest(value=bad_value):
                doc = copy.deepcopy(self.data)
                doc["permissions"]["merge"] = bad_value
                self._assert_error(doc, "TRUST_SCHEMA_INVALID")

    def test_root_overlap_and_invalid_path(self):
        overlap = copy.deepcopy(self.data)
        overlap["canonical_root"] = str(self.workspace)
        self._assert_error(overlap, "TRUST_PATHS_OVERLAP")

        missing = copy.deepcopy(self.data)
        missing["canonical_root"] = str(self.canonical / "missing")
        self._assert_error(missing, "TRUST_PATH_INVALID")

    def test_bad_tool_path(self):
        doc = copy.deepcopy(self.data)
        doc["tools"]["git"] = "relative/git"
        self._assert_error(doc, "TRUST_TOOL_INVALID")


if __name__ == "__main__":
    unittest.main()

"""A project may name only one kind of check across its trusted workflows."""

import copy
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from llmtool import project_listing, trust
from llmtool.project_trust_schema import validate_project_trust
from llmtool.trust import TrustError


def _workflow(path=".github/workflows/code.yml", name="Code CI",
              code_check=None, docs_check=None, runner_names=None,
              runner_labels=None):
    return {
        "path": path,
        "name": name,
        "runner_names": runner_names,
        "runner_labels": ["ubuntu-latest"] if runner_labels is None else runner_labels,
        "code_check": code_check,
        "docs_check": docs_check,
    }


def _ci_trust(workflows):
    return {
        "mode": "github-hosted",
        "github_actions_app_id": 15368,
        "workflows": workflows,
        "not_run_checks": [],
    }


def _valid_project_document(canonical, workspace, tasks, ci_trust):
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
        "ci_trust": ci_trust,
        "checks": [],
        "tools": {"git": None, "gh_path": None, "lsof": None},
    }


def _legacy_trust_document(canonical, workspace, tasks, ci_trust):
    return {
        "schema_version": 1,
        "canonical_root": str(canonical),
        "workspace_root": str(workspace),
        "tasks_root": str(tasks),
        "repository": {
            "slug": "example/project",
            "allowed_origins": [
                "git@github.com:example/project.git",
                "https://github.com/example/project.git",
            ],
            "approval_refs": {
                "reviewer_host_policy_issue": 120,
                "worker_dispatch_issue": 289,
                "worker_dispatch_evidence_pr": 283,
                "retain_release_issues": [289, 352],
            },
        },
        "ci_trust": ci_trust,
        "tools": {"git": None, "gh_path": None, "lsof": None},
    }


class ProjectTrustOneCheckNameTest(unittest.TestCase):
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

    def _document(self, ci_trust, checks=()):
        document = _valid_project_document(
            self.canonical, self.workspace, self.tasks, ci_trust)
        document["checks"] = list(checks)
        return document

    def _validate(self, value):
        validate_project_trust(value, uid=self.uid, home=str(self.home))

    def _reader_answers(self, value):
        try:
            self._validate(copy.deepcopy(value))
            validated = None
        except TrustError as error:
            validated = error.code
        listing = project_listing._trust_document_error(copy.deepcopy(value))
        return validated, listing

    def test_only_code_name_is_accepted_and_stored_as_written(self):
        document = self._document(
            _ci_trust([_workflow(code_check="unit-tests")]),
            [{"name": "unit", "mode": "github", "github_check": "unit-tests"}],
        )
        original = copy.deepcopy(document)
        self.assertEqual(self._reader_answers(document), (None, None))
        self._validate(document)
        self.assertEqual(document, original)
        self.assertIsNone(document["ci_trust"]["workflows"][0]["docs_check"])
        self.assertNotIn("llmtool-legacy-check", json.dumps(document))

    def test_only_docs_name_is_accepted_and_stored_as_written(self):
        document = self._document(
            _ci_trust([_workflow(
                path=".github/workflows/docs.yaml", name="Docs CI",
                docs_check="docs-check")]),
            [{"name": "docs", "mode": "github", "github_check": "docs-check"}],
        )
        original = copy.deepcopy(document)
        self.assertEqual(self._reader_answers(document), (None, None))
        self._validate(document)
        self.assertEqual(document, original)
        self.assertIsNone(document["ci_trust"]["workflows"][0]["code_check"])
        self.assertNotIn("llmtool-legacy-check", json.dumps(document))

    def test_user_name_equal_to_an_internal_name_is_accepted(self):
        document = self._document(
            _ci_trust([_workflow(code_check="llmtool-legacy-check")]),
            [{"name": "unit", "mode": "github",
              "github_check": "llmtool-legacy-check"}],
        )
        original = copy.deepcopy(document)
        self.assertEqual(self._reader_answers(document), (None, None))
        self.assertEqual(document, original)

    def test_no_check_name_is_refused_by_both_readers(self):
        document = self._document(
            _ci_trust([_workflow()]),
        )
        self.assertEqual(
            self._reader_answers(document),
            ("TRUST_CI_INVALID", "TRUST_CI_INVALID"),
        )

    def test_duplicate_check_name_is_refused_by_both_readers(self):
        document = self._document(
            _ci_trust([
                _workflow(code_check="shared"),
                _workflow(path=".github/workflows/docs.yaml", name="Docs CI",
                          docs_check="shared"),
            ]),
        )
        self.assertEqual(
            self._reader_answers(document),
            ("TRUST_CI_INVALID", "TRUST_CI_INVALID"),
        )

    def test_wrong_runner_is_refused_by_both_readers(self):
        document = self._document(
            _ci_trust([_workflow(
                code_check="unit-tests", runner_names=["runner-one"])]),
        )
        self.assertEqual(
            self._reader_answers(document),
            ("TRUST_CI_INVALID", "TRUST_CI_INVALID"),
        )

    def test_four_checks_of_one_workflow_in_two_entries_accepted_as_written(self):
        document = self._document(
            _ci_trust([
                _workflow(name="Code CI First",
                          code_check="unit-tests", docs_check="lint"),
                _workflow(name="Code CI Second",
                          code_check="integration", docs_check="docs-build"),
            ]),
            [
                {"name": "unit", "mode": "github", "github_check": "unit-tests"},
                {"name": "lint", "mode": "github", "github_check": "lint"},
                {"name": "integration", "mode": "github",
                 "github_check": "integration"},
                {"name": "docs", "mode": "github", "github_check": "docs-build"},
            ],
        )
        original = copy.deepcopy(document)
        self.assertEqual(self._reader_answers(document), (None, None))
        self._validate(document)
        self.assertEqual(document, original)
        self.assertNotIn("llmtool-legacy-check", json.dumps(document))
        self.assertNotIn("llmtool-legacy-workflow", json.dumps(document))

    def test_only_code_names_in_two_entries_with_same_path_accepted_as_written(self):
        document = self._document(
            _ci_trust([
                _workflow(name="Code CI First", code_check="unit-tests"),
                _workflow(name="Code CI Second", code_check="integration"),
            ]),
            [
                {"name": "unit", "mode": "github", "github_check": "unit-tests"},
                {"name": "integration", "mode": "github",
                 "github_check": "integration"},
            ],
        )
        original = copy.deepcopy(document)
        self.assertEqual(self._reader_answers(document), (None, None))
        self._validate(document)
        self.assertEqual(document, original)
        for workflow in document["ci_trust"]["workflows"]:
            self.assertIsNone(workflow["docs_check"])
        self.assertNotIn("llmtool-legacy-check", json.dumps(document))
        self.assertNotIn("llmtool-legacy-workflow", json.dumps(document))

    def test_repeated_path_of_wrong_form_refused(self):
        document = self._document(
            _ci_trust([
                _workflow(path="workflows/code.yml", name="Code CI First",
                          code_check="unit-tests"),
                _workflow(path="workflows/code.yml", name="Code CI Second",
                          docs_check="docs-build"),
            ]),
            [{"name": "unit", "mode": "github", "github_check": "unit-tests"}],
        )
        self.assertEqual(
            self._reader_answers(document),
            ("TRUST_SCHEMA_INVALID", "TRUST_SCHEMA_INVALID"),
        )

    def test_llmtool_own_settings_still_require_both_names(self):
        cases = (
            ([_workflow(code_check="unit")], "TRUST_CI_INVALID"),
            ([_workflow(docs_check="docs")], "TRUST_CI_INVALID"),
            ([_workflow()], "TRUST_CI_INVALID"),
        )
        for workflows, expected in cases:
            with self.subTest(workflows=workflows):
                document = _legacy_trust_document(
                    self.canonical, self.workspace, self.tasks,
                    _ci_trust(copy.deepcopy(workflows)))
                with self.assertRaises(TrustError) as caught:
                    trust._validate_schema(document)
                self.assertEqual(caught.exception.code, expected)

        both = _legacy_trust_document(
            self.canonical, self.workspace, self.tasks,
            _ci_trust([
                _workflow(code_check="unit"),
                _workflow(path=".github/workflows/docs.yaml", name="Docs CI",
                          docs_check="docs"),
            ]),
        )
        trust._validate_schema(both)

    def test_llmtool_own_settings_still_refuse_a_repeated_path(self):
        document = _legacy_trust_document(
            self.canonical, self.workspace, self.tasks,
            _ci_trust([
                _workflow(code_check="unit"),
                _workflow(name="Docs CI", docs_check="docs"),
            ]),
        )
        with self.assertRaises(TrustError) as caught:
            trust._validate_schema(document)
        self.assertEqual(caught.exception.code, "TRUST_SCHEMA_INVALID")


if __name__ == "__main__":
    unittest.main()

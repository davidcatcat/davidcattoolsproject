"""Tests for the CI-evidence / approval-reference policy gate."""

import unittest

from llmtool.project_policy_unconfigured import check_project_policy_configured
from llmtool.trust import TrustError


def _project_document(ci_trust=None, repository=None):
    return {
        "schema_version": 1,
        "project_id": "example-project",
        "repository_identity": {"host": "github.com", "repository_id": 1001},
        "root_identity": {
            "canonical_root": {"device": 1, "inode": 10},
            "git_dir": {"device": 1, "inode": 11},
        },
        "canonical_root": "/home/user/canonical",
        "workspace_root": "/home/user/workspace",
        "tasks_root": "/home/user/workspace/tasks",
        "repository": {
            "slug": "example/project",
            "allowed_origins": [
                "git@github.com:example/project.git",
                "https://github.com/example/project.git",
            ],
        }
        if repository is None
        else repository,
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
        "tools": {"git": None, "gh_path": None, "lsof": None},
    }


class ProjectPolicyUnconfiguredTest(unittest.TestCase):
    def _assert_refused(self, project, *, needs_ci_evidence, needs_approval_ref):
        with self.assertRaises(TrustError) as caught:
            check_project_policy_configured(
                project,
                needs_ci_evidence=needs_ci_evidence,
                needs_approval_ref=needs_approval_ref,
            )
        self.assertEqual(caught.exception.code, "PROJECT_POLICY_UNCONFIGURED")

    def test_needs_ci_evidence_with_null_ci_trust_refuses(self):
        project = _project_document(ci_trust=None)
        self._assert_refused(
            project, needs_ci_evidence=True, needs_approval_ref=False
        )

    def test_needs_approval_ref_without_approval_refs_refuses(self):
        project = _project_document(ci_trust=None)
        self._assert_refused(
            project, needs_ci_evidence=False, needs_approval_ref=True
        )

    def test_configured_settings_pass(self):
        # Values here are shape-valid but deliberately synthetic: the gate
        # only checks that the settings exist, so obviously made-up numbers
        # exercise the same behaviour without reusing real reference values.
        project = _project_document(
            ci_trust={
                "mode": "github-hosted",
                "github_actions_app_id": 15368,
                "workflows": [
                    {
                        "path": ".github/workflows/synthetic.yml",
                        "name": "Synthetic CI",
                        "runner_names": None,
                        "runner_labels": ["ubuntu-latest"],
                        "code_check": "check (code)",
                        "docs_check": "check (docs)",
                    }
                ],
                "not_run_checks": [],
            },
            repository={
                "slug": "example/project",
                "allowed_origins": [
                    "git@github.com:example/project.git",
                    "https://github.com/example/project.git",
                ],
                "approval_refs": {
                    "reviewer_host_policy_issue": 90001,
                    "worker_dispatch_issue": 90002,
                    "worker_dispatch_evidence_pr": 90003,
                    "retain_release_issues": [90002, 90004],
                },
            },
        )
        check_project_policy_configured(
            project, needs_ci_evidence=True, needs_approval_ref=True
        )

    def test_not_required_settings_pass_even_when_unconfigured(self):
        project = _project_document(ci_trust=None)
        check_project_policy_configured(
            project, needs_ci_evidence=False, needs_approval_ref=False
        )


if __name__ == "__main__":
    unittest.main()

"""Tests for the project trust document adapter to ProjectContext."""

import unittest

from llmtool.project_context import (
    PROJECT_CONTEXT_INVALID,
    ProjectContext,
    ProjectContextError,
)
from llmtool.project_context_adapter import (
    project_context_from_trust_document,
)


ROOT = "/srv/canonical"
WORKSPACE = "/srv/workspaces"
TASKS = "/srv/workspaces/tasks"
SLUG = "owner/repo"
SSH_ORIGIN = "git@github.com:owner/repo.git"
HTTPS_ORIGIN = "https://github.com/owner/repo.git"


def _document():
    # A shape-valid project document carries the trust fields plus
    # registration fields; the adapter ignores the extra field.
    return {
        "project_id": "project-1",
        "canonical_root": ROOT,
        "workspace_root": WORKSPACE,
        "tasks_root": TASKS,
        "registration_id": "a13-1-registration",
        "repository": {
            "slug": SLUG,
            "allowed_origins": [SSH_ORIGIN],
        },
    }


class ProjectContextAdapterTests(unittest.TestCase):
    def test_valid_document_builds_project_context(self):
        context = project_context_from_trust_document(_document())
        self.assertEqual(context, ProjectContext(
            "project-1", SLUG, [SSH_ORIGIN], ROOT, WORKSPACE, TASKS))
        self.assertEqual(context.project_id, "project-1")
        self.assertEqual(context.canonical_root, ROOT)
        self.assertEqual(context.workspace_root, WORKSPACE)
        self.assertEqual(context.tasks_root, TASKS)

    def test_tuples_in_repository_become_lists(self):
        document = _document()
        document["repository"] = {
            "slug": SLUG,
            "allowed_origins": (SSH_ORIGIN, HTTPS_ORIGIN),
            "approval_refs": {
                "reviewer_host_policy_issue": 12,
                "worker_dispatch_issue": 34,
                "worker_dispatch_evidence_pr": 56,
                "retain_release_issues": [7, 8],
            },
        }
        # The construction only accepts lists for allowed_origins and
        # retain_release_issues; a tuple there would be refused, so the
        # adapter must deliver lists instead.
        context = project_context_from_trust_document(document)
        self.assertEqual(context.allowed_origins, (SSH_ORIGIN, HTTPS_ORIGIN))

    def test_missing_document_field_is_refused(self):
        for label, document in (
            ("missing trust field", {key: value
                                     for key, value in _document().items()
                                     if key != "tasks_root"}),
            ("missing repository", {key: value
                                    for key, value in _document().items()
                                    if key != "repository"}),
            ("missing project id", {key: value
                                    for key, value in _document().items()
                                    if key != "project_id"}),
            ("not a mapping", None),
        ):
            with self.subTest(label=label):
                with self.assertRaises(ProjectContextError) as caught:
                    project_context_from_trust_document(document)
                self.assertEqual(caught.exception.code, PROJECT_CONTEXT_INVALID)

    def test_rejection_by_construction_is_refused(self):
        document = _document()
        document["repository"]["allowed_origins"] = []
        with self.assertRaises(ProjectContextError) as caught:
            project_context_from_trust_document(document)
        self.assertEqual(caught.exception.code, PROJECT_CONTEXT_INVALID)


if __name__ == "__main__":
    unittest.main()
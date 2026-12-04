"""Cumulative A13 contract guard (issue #2793, package H4).

Earlier A13 packages each shipped their own guard; these two modules merged
later and nothing yet checks that they agree with each other and with the
project context they build on:

* :mod:`llmtool.project_context_adapter` builds a
  :class:`~llmtool.project_context.ProjectContext` from a project trust
  document, and
* :mod:`llmtool.d6_project_context` refuses paths that do not unambiguously
  belong to the explicitly selected project.

This module builds a project context from a synthetic trust-shaped document
through the adapter and shows that the resulting context satisfies the D6
project-context requirement for a path inside that project's tasks root. It
also shows the two modules refuse consistently: a document the adapter
refuses yields no context, and a path outside the project's roots, an unknown
project key and a non-normalised path are each refused by the D6 requirement
with its own error type.

Every expected value below is derived from the synthetic document this test
builds; nothing is copied from a constant of the modules under test (only
the fixed refusal codes documented by those modules are asserted, and only
together with the documented error type). The checks here are pure string and
mapping checks: no network access, no real home directory and no file outside
the temporary directory the test itself creates. The test data carries no
credential-shaped strings (Owner #763 A rule): the git origins are synthetic
and derived from the document's own slug.
"""

import os
import tempfile
import unittest

from llmtool.d6_project_context import (
    D6ProjectContextError,
    require_d6_project_context,
)
from llmtool.project_context import (
    ProjectContext,
    ProjectContextError,
)
from llmtool.project_context_adapter import project_context_from_trust_document


def make_document(base_dir):
    """Return the synthetic trust-shaped project trust document.

    Every expected value in this module is derived from this document.
    """
    slug = "orgname/alpha-1"
    return {
        "project_id": "alpha-1",
        "canonical_root": os.path.join(base_dir, "canonical"),
        "workspace_root": os.path.join(base_dir, "workspace"),
        "tasks_root": os.path.join(base_dir, "workspace", "tasks"),
        "repository": {
            "slug": slug,
            "allowed_origins": [
                "git@github.com:%s.git" % slug,
                "https://github.com/%s.git" % slug,
            ],
            "approval_refs": {
                "reviewer_host_policy_issue": 4210,
                "worker_dispatch_issue": 4211,
                "worker_dispatch_evidence_pr": 4212,
                "retain_release_issues": [4217, 4218],
            },
        },
        # Further registration fields are present but must be ignored.
        "registration": {"owner": "team-a13"},
    }


class AdapterBuildsContextTest(unittest.TestCase):
    """A context built from the synthetic document satisfies D6."""

    def test_context_fields_match_document(self):
        with tempfile.TemporaryDirectory() as base_dir:
            document = make_document(base_dir)
            context = project_context_from_trust_document(document)
            self.assertIs(type(context), ProjectContext)
            self.assertEqual(context.project_id, document["project_id"])
            self.assertEqual(context.slug, document["repository"]["slug"])
            self.assertEqual(
                list(context.allowed_origins),
                document["repository"]["allowed_origins"],
            )
            self.assertEqual(context.canonical_root,
                             document["canonical_root"])
            self.assertEqual(context.workspace_root,
                             document["workspace_root"])
            self.assertEqual(context.tasks_root, document["tasks_root"])

    def test_d6_accepts_path_inside_tasks_root(self):
        with tempfile.TemporaryDirectory() as base_dir:
            document = make_document(base_dir)
            context = project_context_from_trust_document(document)
            task_path = os.path.join(context.tasks_root, "2793", "check.md")
            # The D6 requirement must return None for this path: it is
            # absolute, normalised, inside the tasks root (hence also inside
            # the workspace root) and inside no root of any other project.
            self.assertIsNone(
                require_d6_project_context(
                    document["project_id"], task_path,
                    {document["project_id"]: context},
                )
            )


class AdapterAndD6RefuseConsistentlyTest(unittest.TestCase):

    def test_adapter_refusal_yields_no_context(self):
        with tempfile.TemporaryDirectory() as base_dir:
            document = make_document(base_dir)

            # 1. A document that is not a mapping (a list of the document's
            #    values): the adapter raises the fixed ProjectContextError
            #    before any construction runs, so no context exists for the
            #    D6 requirement to select.
            with self.assertRaises(ProjectContextError) as adapter_exc:
                project_context_from_trust_document(
                    list(document.values()))
            self.assertEqual(
                adapter_exc.exception.code, "PROJECT_CONTEXT_INVALID")

            # 2. A document missing one required trust field is refused the
            #    same way.
            incomplete = dict(document)
            del incomplete["tasks_root"]
            with self.assertRaises(ProjectContextError) as missing_exc:
                project_context_from_trust_document(incomplete)
            self.assertEqual(
                missing_exc.exception.code, "PROJECT_CONTEXT_INVALID")

            # 3. A document whose values the ProjectContext construction
            #    itself refuses (project id outside the printable range) is
            #    refused with the same fixed code, and it also cannot be
            #    used to register a D6 project entry.
            invalid = dict(document)
            invalid["project_id"] = "alpha \x7f"
            with self.assertRaises(ProjectContextError) as build_exc:
                project_context_from_trust_document(invalid)
            self.assertEqual(
                build_exc.exception.code, "PROJECT_CONTEXT_INVALID")
            with self.assertRaises(ProjectContextError) as register_exc:
                ProjectContext.from_trust(
                    invalid["project_id"],
                    {key: document[key]
                     for key in ("canonical_root", "workspace_root",
                                 "tasks_root", "repository")},
                )
            self.assertEqual(
                register_exc.exception.code, "PROJECT_CONTEXT_INVALID")

    def test_d6_refuses_path_outside_project_roots(self):
        with tempfile.TemporaryDirectory() as base_dir:
            document = make_document(base_dir)
            context = project_context_from_trust_document(document)
            projects = {document["project_id"]: context}
            # A sibling of the workspace root: absolute and normalised, but
            # inside neither root of the selected project.
            outside_path = os.path.join(
                os.path.dirname(document["workspace_root"]), "elsewhere")
            self.assertFalse(
                outside_path.startswith(document["canonical_root"]))
            self.assertFalse(
                outside_path.startswith(document["workspace_root"]))
            with self.assertRaises(D6ProjectContextError) as exc:
                require_d6_project_context(
                    document["project_id"], outside_path, projects)
            self.assertIs(type(exc.exception), D6ProjectContextError)
            self.assertTrue(
                isinstance(exc.exception, ValueError),
                "D6 refusals must be sanitized ValueErrors")
            self.assertEqual(exc.exception.code, "D6_PROJECT_CONTEXT_INVALID")

    def test_d6_refuses_unknown_project_key(self):
        with tempfile.TemporaryDirectory() as base_dir:
            document = make_document(base_dir)
            context = project_context_from_trust_document(document)
            projects = {document["project_id"]: context}
            # The path is fine; the key simply is not registered.
            task_path = os.path.join(context.tasks_root, "2793", "check.md")
            unknown_key = "unregistered-1"
            self.assertNotIn(unknown_key, projects)
            with self.assertRaises(D6ProjectContextError) as exc:
                require_d6_project_context(unknown_key, task_path, projects)
            self.assertEqual(exc.exception.code, "D6_PROJECT_CONTEXT_INVALID")

    def test_d6_refuses_non_normalized_path(self):
        with tempfile.TemporaryDirectory() as base_dir:
            document = make_document(base_dir)
            context = project_context_from_trust_document(document)
            projects = {document["project_id"]: context}

            # The same location as the workspace root, spelled with a
            # non-normalised ".." segment: the resolved location would be
            # acceptable, the spelling itself is not.
            raw_path = os.path.join(context.workspace_root, "..",
                                    os.path.basename(context.workspace_root))
            self.assertEqual(os.path.normpath(raw_path),
                             context.workspace_root)
            self.assertNotEqual(os.path.normpath(raw_path), raw_path)
            with self.assertRaises(D6ProjectContextError) as exc:
                require_d6_project_context(
                    document["project_id"], raw_path, projects)
            self.assertEqual(exc.exception.code, "D6_PROJECT_CONTEXT_INVALID")

            # A relative path is equally not a resolved, normalised absolute
            # path and is refused the same way.
            with self.assertRaises(D6ProjectContextError) as rel_exc:
                require_d6_project_context(
                    document["project_id"],
                    os.path.join("workspace", "tasks"), projects)
            self.assertEqual(rel_exc.exception.code,
                             "D6_PROJECT_CONTEXT_INVALID")


if __name__ == "__main__":
    unittest.main()

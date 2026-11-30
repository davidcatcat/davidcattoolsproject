"""Tests for the A13.1 external-project bootstrap gate.

All values are synthetic; no credential-shaped data is used.
"""

import unittest

from llmtool.project_bootstrap_gate import (
    D6_PROJECT_CONTEXT_INVALID,
    ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED,
    ProjectBootstrapGateError,
    project_bootstrap_allowed,
)
from llmtool.project_context import ProjectContext


def _context():
    return ProjectContext.from_trust("example-project", {
        "canonical_root": "/synthetic/canonical",
        "workspace_root": "/synthetic/workspace",
        "tasks_root": "/synthetic/workspace/tasks",
        "repository": {
            "slug": "example-org/example-project",
            "allowed_origins": [
                "https://github.com/example-org/example-project.git",
            ],
        },
    })


class ProjectBootstrapGateTest(unittest.TestCase):
    def _assert_refused(self, code, *, legacy_entry, project_context):
        with self.assertRaises(ProjectBootstrapGateError) as caught:
            project_bootstrap_allowed(
                legacy_entry=legacy_entry,
                project_context=project_context,
            )
        self.assertEqual(caught.exception.code, code)
        # The fixed code is the whole refusal, so no input value is shown.
        self.assertEqual(str(caught.exception), code)
        self.assertEqual(caught.exception.args, (code,))

    def test_refusal_codes_are_fixed(self):
        self.assertEqual(
            ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED,
            "ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED",
        )
        self.assertEqual(D6_PROJECT_CONTEXT_INVALID, "D6_PROJECT_CONTEXT_INVALID")

    def test_legacy_entry_without_project_context_is_allowed(self):
        self.assertIs(
            project_bootstrap_allowed(legacy_entry=True, project_context=None),
            True,
        )

    def test_legacy_entry_with_project_context_is_unsupported(self):
        self._assert_refused(
            ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED,
            legacy_entry=True,
            project_context=_context(),
        )

    def test_registered_project_without_legacy_entry_is_unsupported(self):
        self._assert_refused(
            ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED,
            legacy_entry=False,
            project_context=_context(),
        )

    def test_no_selection_is_invalid_context(self):
        self._assert_refused(
            D6_PROJECT_CONTEXT_INVALID,
            legacy_entry=False,
            project_context=None,
        )

    def test_non_boolean_legacy_flag_is_not_a_legacy_entry(self):
        for flag in (None, 0, 1, "synthetic-flag", object()):
            with self.subTest(flag_type=type(flag).__name__):
                self._assert_refused(
                    D6_PROJECT_CONTEXT_INVALID,
                    legacy_entry=flag,
                    project_context=None,
                )
                self._assert_refused(
                    ENV_BOOTSTRAP_EXTERNAL_UNSUPPORTED,
                    legacy_entry=flag,
                    project_context=_context(),
                )

    def test_selection_that_is_not_a_project_context_is_invalid(self):
        for selection in (False, "", "synthetic-selection", {}, object()):
            for legacy_entry in (True, False):
                with self.subTest(
                    selection_type=type(selection).__name__,
                    legacy_entry=legacy_entry,
                ):
                    self._assert_refused(
                        D6_PROJECT_CONTEXT_INVALID,
                        legacy_entry=legacy_entry,
                        project_context=selection,
                    )


if __name__ == "__main__":
    unittest.main()

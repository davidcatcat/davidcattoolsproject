"""Tests for the A13.1 section 2.1 task-approved tooling override gate.

All values are synthetic; no credential-shaped data is used.
"""

import unittest

from llmtool.d6_tooling_override import (
    D6_PROJECT_CONTEXT_INVALID,
    D6ToolingOverrideError,
    ENV_BOOTSTRAP_SOURCE_UNTRUSTED,
    d6_tooling_override_allowed,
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


class D6ToolingOverrideTest(unittest.TestCase):
    def _assert_refused(
        self,
        code,
        *,
        legacy_entry,
        project_context,
        approved_tooling_override,
        task_object_store_script,
    ):
        with self.assertRaises(D6ToolingOverrideError) as caught:
            d6_tooling_override_allowed(
                legacy_entry=legacy_entry,
                project_context=project_context,
                approved_tooling_override=approved_tooling_override,
                task_object_store_script=task_object_store_script,
            )
        self.assertEqual(caught.exception.code, code)
        # The fixed code is the whole refusal, so no input value is shown.
        self.assertEqual(str(caught.exception), code)
        self.assertEqual(caught.exception.args, (code,))

    def test_refusal_codes_are_fixed(self):
        self.assertEqual(
            ENV_BOOTSTRAP_SOURCE_UNTRUSTED,
            "ENV_BOOTSTRAP_SOURCE_UNTRUSTED",
        )
        self.assertEqual(D6_PROJECT_CONTEXT_INVALID, "D6_PROJECT_CONTEXT_INVALID")

    def test_legacy_entry_allows_override_and_object_store_script(self):
        for override in (False, True):
            for object_store in (False, True):
                with self.subTest(override=override, object_store=object_store):
                    self.assertIs(
                        d6_tooling_override_allowed(
                            legacy_entry=True,
                            project_context=None,
                            approved_tooling_override=override,
                            task_object_store_script=object_store,
                        ),
                        True,
                    )

    def test_selected_project_allows_only_tooling_domain_without_override(self):
        for legacy_entry in (False, True):
            with self.subTest(legacy_entry=legacy_entry):
                self.assertIs(
                    d6_tooling_override_allowed(
                        legacy_entry=legacy_entry,
                        project_context=_context(),
                        approved_tooling_override=False,
                        task_object_store_script=False,
                    ),
                    True,
                )

    def test_selected_project_refuses_override_or_object_store_script(self):
        # Even with legacy_entry=True, a selected ProjectContext is never
        # treated as self-development.
        for legacy_entry in (False, True):
            for override, object_store in (
                (True, False),
                (False, True),
                (True, True),
            ):
                with self.subTest(
                    legacy_entry=legacy_entry,
                    override=override,
                    object_store=object_store,
                ):
                    self._assert_refused(
                        ENV_BOOTSTRAP_SOURCE_UNTRUSTED,
                        legacy_entry=legacy_entry,
                        project_context=_context(),
                        approved_tooling_override=override,
                        task_object_store_script=object_store,
                    )

    def test_no_selection_is_invalid_context(self):
        for override in (False, True):
            for object_store in (False, True):
                with self.subTest(override=override, object_store=object_store):
                    self._assert_refused(
                        D6_PROJECT_CONTEXT_INVALID,
                        legacy_entry=False,
                        project_context=None,
                        approved_tooling_override=override,
                        task_object_store_script=object_store,
                    )

    def test_non_boolean_legacy_flag_is_not_a_legacy_entry(self):
        for flag in (None, 0, 1, "synthetic-flag", object()):
            with self.subTest(flag_type=type(flag).__name__):
                self._assert_refused(
                    D6_PROJECT_CONTEXT_INVALID,
                    legacy_entry=flag,
                    project_context=None,
                    approved_tooling_override=False,
                    task_object_store_script=False,
                )
                self._assert_refused(
                    ENV_BOOTSTRAP_SOURCE_UNTRUSTED,
                    legacy_entry=flag,
                    project_context=_context(),
                    approved_tooling_override=True,
                    task_object_store_script=False,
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
                        approved_tooling_override=False,
                        task_object_store_script=False,
                    )

    def test_non_boolean_override_or_source_flags_fail_closed(self):
        for bad_flag in (None, 0, 1, "synthetic-value", object()):
            with self.subTest(bad_flag_type=type(bad_flag).__name__):
                self._assert_refused(
                    ENV_BOOTSTRAP_SOURCE_UNTRUSTED,
                    legacy_entry=True,
                    project_context=None,
                    approved_tooling_override=bad_flag,
                    task_object_store_script=False,
                )
                self._assert_refused(
                    ENV_BOOTSTRAP_SOURCE_UNTRUSTED,
                    legacy_entry=True,
                    project_context=None,
                    approved_tooling_override=False,
                    task_object_store_script=bad_flag,
                )
                self._assert_refused(
                    ENV_BOOTSTRAP_SOURCE_UNTRUSTED,
                    legacy_entry=False,
                    project_context=_context(),
                    approved_tooling_override=bad_flag,
                    task_object_store_script=False,
                )
                self._assert_refused(
                    ENV_BOOTSTRAP_SOURCE_UNTRUSTED,
                    legacy_entry=False,
                    project_context=_context(),
                    approved_tooling_override=False,
                    task_object_store_script=bad_flag,
                )


if __name__ == "__main__":
    unittest.main()

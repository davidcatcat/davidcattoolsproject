"""Tests for combined project selection and operation ownership scope.

All values are synthetic.
"""

import hashlib
import unittest

from llmtool.project_operation_scope import (
    PROJECT_CONTEXT_MISMATCH,
    ProjectOwnershipError,
    check_project_operation_scope,
)
from llmtool.trust import TrustError

_KEY = "example-project"
_OTHER_KEY = "other-project"
_TRUST_BYTES = b"synthetic trust file content"
_DIGEST = hashlib.sha256(_TRUST_BYTES).hexdigest()
_REGISTRY = {_KEY: _DIGEST}
_ROOTS = ("/srv/canonical", "/srv/workspaces", "/srv/tasks")
_SLUG = "owner/repo"


class ProjectOperationScopeTests(unittest.TestCase):
    def _assert_refuses(
        self,
        expected_exc,
        expected_code,
        *args,
        offending_values=(),
        **kwargs,
    ):
        with self.assertRaises(expected_exc) as caught:
            check_project_operation_scope(*args, **kwargs)
        self.assertEqual(caught.exception.code, expected_code)
        self.assertEqual(str(caught.exception), expected_code)
        for value in offending_values:
            self.assertNotIn(value, str(caught.exception))
            self.assertNotIn(value, repr(caught.exception))

    def test_accepts_matching_selection_and_paths_only(self):
        self.assertIsNone(
            check_project_operation_scope(
                _KEY,
                _REGISTRY,
                _TRUST_BYTES,
                _KEY,
                _ROOTS,
                _SLUG,
                paths=["/srv/canonical", "/srv/workspaces/task-1"],
                slugs=[],
            )
        )

    def test_accepts_matching_selection_and_slugs_only(self):
        self.assertIsNone(
            check_project_operation_scope(
                _KEY,
                _REGISTRY,
                _TRUST_BYTES,
                _KEY,
                _ROOTS,
                _SLUG,
                paths=[],
                slugs=["owner/repo", "OWNER/REPO"],
            )
        )

    def test_accepts_matching_selection_paths_and_slugs(self):
        self.assertIsNone(
            check_project_operation_scope(
                _KEY,
                _REGISTRY,
                _TRUST_BYTES,
                _KEY,
                _ROOTS,
                _SLUG,
                paths=("/srv/tasks/item", "/srv/canonical/sub"),
                slugs=("Owner/Repo",),
            )
        )

    def test_selection_runs_before_ownership_and_stops_first(self):
        # Even with empty paths and slugs (or invalid paths/slugs), selection
        # failures must surface first with their exact code.
        self._assert_refuses(
            TrustError,
            "PROJECT_SELECTION_REQUIRED",
            None,
            _REGISTRY,
            _TRUST_BYTES,
            _KEY,
            _ROOTS,
            _SLUG,
            paths=[],
            slugs=[],
        )
        self._assert_refuses(
            TrustError,
            "PROJECT_NOT_REGISTERED",
            _OTHER_KEY,
            _REGISTRY,
            _TRUST_BYTES,
            _KEY,
            _ROOTS,
            _SLUG,
            paths=["/srv/outside"],
            slugs=["other/repo"],
            offending_values=(_OTHER_KEY, "/srv/outside", "other/repo"),
        )
        self._assert_refuses(
            TrustError,
            "PROJECT_TRUST_DIGEST_MISMATCH",
            _KEY,
            _REGISTRY,
            b"tampered synthetic trust bytes",
            _KEY,
            _ROOTS,
            _SLUG,
            paths=["/srv/outside"],
            slugs=[],
            offending_values=("tampered", "/srv/outside"),
        )
        self._assert_refuses(
            TrustError,
            PROJECT_CONTEXT_MISMATCH,
            _KEY,
            _REGISTRY,
            _TRUST_BYTES,
            _OTHER_KEY,
            _ROOTS,
            _SLUG,
            paths=["/srv/canonical"],
            slugs=[_SLUG],
            offending_values=(_OTHER_KEY,),
        )

    def test_refuses_empty_paths_and_slugs(self):
        self._assert_refuses(
            ProjectOwnershipError,
            PROJECT_CONTEXT_MISMATCH,
            _KEY,
            _REGISTRY,
            _TRUST_BYTES,
            _KEY,
            _ROOTS,
            _SLUG,
            paths=[],
            slugs=[],
        )
        self._assert_refuses(
            ProjectOwnershipError,
            PROJECT_CONTEXT_MISMATCH,
            _KEY,
            _REGISTRY,
            _TRUST_BYTES,
            _KEY,
            _ROOTS,
            _SLUG,
        )

    def test_refuses_non_sequence_paths_or_slugs(self):
        for bad_paths in (None, "/srv/canonical", 123, {"/srv/canonical"}):
            with self.subTest(bad_paths=repr(bad_paths)):
                self._assert_refuses(
                    ProjectOwnershipError,
                    PROJECT_CONTEXT_MISMATCH,
                    _KEY,
                    _REGISTRY,
                    _TRUST_BYTES,
                    _KEY,
                    _ROOTS,
                    _SLUG,
                    paths=bad_paths,
                    slugs=[_SLUG],
                )
        for bad_slugs in (None, _SLUG, 123, {_SLUG}):
            with self.subTest(bad_slugs=repr(bad_slugs)):
                self._assert_refuses(
                    ProjectOwnershipError,
                    PROJECT_CONTEXT_MISMATCH,
                    _KEY,
                    _REGISTRY,
                    _TRUST_BYTES,
                    _KEY,
                    _ROOTS,
                    _SLUG,
                    paths=["/srv/canonical"],
                    slugs=bad_slugs,
                )

    def test_stops_on_first_bad_path_in_list(self):
        self._assert_refuses(
            ProjectOwnershipError,
            PROJECT_CONTEXT_MISMATCH,
            _KEY,
            _REGISTRY,
            _TRUST_BYTES,
            _KEY,
            _ROOTS,
            _SLUG,
            paths=["/srv/canonical", "/srv/outside", "/srv/workspaces"],
            slugs=[_SLUG],
            offending_values=("/srv/outside",),
        )

    def test_stops_on_first_bad_slug_in_list(self):
        self._assert_refuses(
            ProjectOwnershipError,
            PROJECT_CONTEXT_MISMATCH,
            _KEY,
            _REGISTRY,
            _TRUST_BYTES,
            _KEY,
            _ROOTS,
            _SLUG,
            paths=["/srv/canonical"],
            slugs=[_SLUG, "other/repo"],
            offending_values=("other/repo",),
        )

    def test_refuses_none_item_inside_paths_or_slugs(self):
        self._assert_refuses(
            ProjectOwnershipError,
            PROJECT_CONTEXT_MISMATCH,
            _KEY,
            _REGISTRY,
            _TRUST_BYTES,
            _KEY,
            _ROOTS,
            _SLUG,
            paths=["/srv/canonical", None],
            slugs=[],
        )
        self._assert_refuses(
            ProjectOwnershipError,
            PROJECT_CONTEXT_MISMATCH,
            _KEY,
            _REGISTRY,
            _TRUST_BYTES,
            _KEY,
            _ROOTS,
            _SLUG,
            paths=[],
            slugs=[_SLUG, None],
        )


if __name__ == "__main__":
    unittest.main()

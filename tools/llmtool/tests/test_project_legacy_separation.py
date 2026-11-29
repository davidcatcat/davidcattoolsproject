"""Unit tests for pure legacy-separation checks during ordinary registration."""

from __future__ import annotations

import unittest

from llmtool.project_legacy_separation import (
    ProjectRoots,
    RepositoryIdentity,
    check_legacy_separation,
)
from llmtool.trust import TrustError


def _legacy_identity(*, repository_id=101, slug="example/legacy-repo", host="github.com"):
    return RepositoryIdentity(repository_id=repository_id, slug=slug, host=host)


def _legacy_roots(
    *,
    canonical_root="/srv/legacy/canonical",
    workspace_root="/srv/legacy/workspace",
    tasks_root="/srv/legacy/workspace/tasks",
):
    return ProjectRoots(
        canonical_root=canonical_root,
        workspace_root=workspace_root,
        tasks_root=tasks_root,
    )


def _reg_identity(*, repository_id=202, slug="example/new-project", host="github.com"):
    return RepositoryIdentity(repository_id=repository_id, slug=slug, host=host)


def _reg_roots(
    *,
    canonical_root="/srv/projects/new-project/canonical",
    workspace_root="/srv/projects/new-project/workspace",
    tasks_root="/srv/projects/new-project/workspace/tasks",
):
    return ProjectRoots(
        canonical_root=canonical_root,
        workspace_root=workspace_root,
        tasks_root=tasks_root,
    )


class ProjectLegacySeparationTest(unittest.TestCase):
    def _assert_refused(self, expected_code, *args, **kwargs):
        with self.assertRaises(TrustError) as ctx:
            check_legacy_separation(*args, **kwargs)
        self.assertEqual(ctx.exception.code, expected_code)
        self.assertEqual(str(ctx.exception), expected_code)

    def test_distinct_unmigrated_project_passes(self):
        result = check_legacy_separation(
            _legacy_identity(),
            _legacy_roots(),
            _reg_identity(),
            _reg_roots(),
            migration_marker_set=False,
        )
        self.assertIsNone(result)

    def test_sibling_prefix_roots_do_not_overlap(self):
        result = check_legacy_separation(
            _legacy_identity(),
            _legacy_roots(
                canonical_root="/srv/repo",
                workspace_root="/srv/work",
                tasks_root=None,
            ),
            _reg_identity(),
            _reg_roots(
                canonical_root="/srv/repo-two",
                workspace_root="/srv/work-two",
                tasks_root=None,
            ),
            migration_marker_set=False,
        )
        self.assertIsNone(result)

    def test_same_repository_id_refuses_migration_required(self):
        self._assert_refused(
            "PROJECT_LEGACY_MIGRATION_REQUIRED",
            _legacy_identity(repository_id=101, slug="example/legacy-repo"),
            _legacy_roots(),
            _reg_identity(repository_id=101, slug="example/renamed-project"),
            _reg_roots(),
            migration_marker_set=False,
        )

    def test_same_slug_ignoring_ascii_case_refuses_migration_required(self):
        self._assert_refused(
            "PROJECT_LEGACY_MIGRATION_REQUIRED",
            _legacy_identity(repository_id=101, slug="Example/Legacy-Repo"),
            _legacy_roots(),
            _reg_identity(repository_id=202, slug="example/legacy-repo"),
            _reg_roots(),
            migration_marker_set=False,
        )

    def test_equal_roots_refuse_migration_required(self):
        self._assert_refused(
            "PROJECT_LEGACY_MIGRATION_REQUIRED",
            _legacy_identity(),
            _legacy_roots(canonical_root="/srv/shared/canonical"),
            _reg_identity(),
            _reg_roots(canonical_root="/srv/shared/canonical"),
            migration_marker_set=False,
        )

    def test_nested_child_root_refuses_migration_required(self):
        self._assert_refused(
            "PROJECT_LEGACY_MIGRATION_REQUIRED",
            _legacy_identity(),
            _legacy_roots(workspace_root="/srv/legacy/workspace"),
            _reg_identity(),
            _reg_roots(canonical_root="/srv/legacy/workspace/subproject"),
            migration_marker_set=False,
        )

    def test_parent_containing_legacy_root_refuses_migration_required(self):
        self._assert_refused(
            "PROJECT_LEGACY_MIGRATION_REQUIRED",
            _legacy_identity(),
            _legacy_roots(canonical_root="/srv/legacy/canonical"),
            _reg_identity(),
            _reg_roots(workspace_root="/srv/legacy"),
            migration_marker_set=False,
        )

    def test_missing_legacy_identity_refuses_uniqueness_unverified(self):
        self._assert_refused(
            "PROJECT_UNIQUENESS_UNVERIFIED",
            None,
            _legacy_roots(),
            _reg_identity(),
            _reg_roots(),
            migration_marker_set=False,
        )

    def test_missing_legacy_repository_id_refuses_uniqueness_unverified(self):
        self._assert_refused(
            "PROJECT_UNIQUENESS_UNVERIFIED",
            _legacy_identity(repository_id=None),
            _legacy_roots(),
            _reg_identity(),
            _reg_roots(),
            migration_marker_set=False,
        )

    def test_bool_repository_id_refuses_uniqueness_unverified(self):
        self._assert_refused(
            "PROJECT_UNIQUENESS_UNVERIFIED",
            _legacy_identity(repository_id=True),
            _legacy_roots(),
            _reg_identity(),
            _reg_roots(),
            migration_marker_set=False,
        )

    def test_missing_legacy_slug_refuses_uniqueness_unverified(self):
        self._assert_refused(
            "PROJECT_UNIQUENESS_UNVERIFIED",
            _legacy_identity(slug=None),
            _legacy_roots(),
            _reg_identity(),
            _reg_roots(),
            migration_marker_set=False,
        )

    def test_missing_legacy_roots_refuses_uniqueness_unverified(self):
        self._assert_refused(
            "PROJECT_UNIQUENESS_UNVERIFIED",
            _legacy_identity(),
            None,
            _reg_identity(),
            _reg_roots(),
            migration_marker_set=False,
        )

    def test_unnormalized_legacy_root_refuses_uniqueness_unverified(self):
        self._assert_refused(
            "PROJECT_UNIQUENESS_UNVERIFIED",
            _legacy_identity(),
            _legacy_roots(canonical_root="/srv/legacy/../canonical"),
            _reg_identity(),
            _reg_roots(),
            migration_marker_set=False,
        )

    def test_migration_marker_set_allows_matching_identity_and_roots(self):
        result = check_legacy_separation(
            _legacy_identity(),
            _legacy_roots(),
            _legacy_identity(),
            _legacy_roots(),
            migration_marker_set=True,
        )
        self.assertIsNone(result)

    def test_migration_marker_set_allows_missing_legacy_data(self):
        result = check_legacy_separation(
            None,
            None,
            _reg_identity(),
            _reg_roots(),
            migration_marker_set=True,
        )
        self.assertIsNone(result)

    def test_non_bool_migration_marker_refuses_uniqueness_unverified(self):
        self._assert_refused(
            "PROJECT_UNIQUENESS_UNVERIFIED",
            _legacy_identity(),
            _legacy_roots(),
            _reg_identity(),
            _reg_roots(),
            migration_marker_set=None,
        )


if __name__ == "__main__":
    unittest.main()

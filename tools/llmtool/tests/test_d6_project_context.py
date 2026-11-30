"""Tests for the fail-closed D6 project-context check."""

import os
import unittest

from llmtool.d6_project_context import (
    D6_PROJECT_CONTEXT_INVALID,
    D6ProjectContextError,
    require_d6_project_context,
)
from llmtool.project_context import ProjectContext


def _context(project_id, base):
    return ProjectContext(
        project_id=project_id,
        slug=f"owner/{project_id}",
        allowed_origins=[f"git@github.com:owner/{project_id}.git"],
        canonical_root=f"{base}/canonical",
        workspace_root=f"{base}/workspace",
        tasks_root=f"{base}/workspace/tasks",
    )


class D6ProjectContextTests(unittest.TestCase):
    def setUp(self):
        self.proj_a = _context("proj-a", "/srv/proj-a")
        self.proj_b = _context("proj-b", "/srv/proj-b")
        self.projects = {
            "proj-a": self.proj_a,
            "proj-b": self.proj_b,
        }

    def assertInvalid(self, call):
        with self.assertRaises(D6ProjectContextError) as caught:
            call()
        self.assertEqual(caught.exception.code, D6_PROJECT_CONTEXT_INVALID)
        self.assertEqual(str(caught.exception), D6_PROJECT_CONTEXT_INVALID)
        return caught.exception

    def test_code_is_fixed_and_upper_case(self):
        self.assertTrue(D6_PROJECT_CONTEXT_INVALID.isupper())

    def test_passes_for_selected_canonical_and_workspace_roots(self):
        self.assertIsNone(
            require_d6_project_context(
                "proj-a", self.proj_a.canonical_root, self.projects
            )
        )
        self.assertIsNone(
            require_d6_project_context(
                "proj-a", f"{self.proj_a.canonical_root}/sub/file.py", self.projects
            )
        )
        self.assertIsNone(
            require_d6_project_context(
                "proj-a", self.proj_a.workspace_root, self.projects
            )
        )
        self.assertIsNone(
            require_d6_project_context(
                "proj-a", f"{self.proj_a.workspace_root}/task-1/mod.py", self.projects
            )
        )

    def test_passes_for_tasks_root_of_selected_project(self):
        self.assertIsNone(
            require_d6_project_context(
                "proj-a", self.proj_a.tasks_root, self.projects
            )
        )
        self.assertIsNone(
            require_d6_project_context(
                "proj-a", f"{self.proj_a.tasks_root}/task-1", self.projects
            )
        )

    def test_refuses_every_root_of_any_other_project(self):
        for selected, other in (
            ("proj-a", self.proj_b),
            ("proj-b", self.proj_a),
        ):
            for root in (other.canonical_root, other.workspace_root,
                         other.tasks_root):
                for path in (root, f"{root}/task-1"):
                    with self.subTest(selected=selected, path=path):
                        self.assertInvalid(
                            lambda k=selected, p=path: require_d6_project_context(
                                k, p, self.projects
                            )
                        )

    def test_refuses_other_project_roots_inside_selected_tasks_root(self):
        nested_base = f"{self.proj_a.tasks_root}/nested"
        mapping = {
            "proj-a": self.proj_a,
            "proj-nested": _context("proj-nested", nested_base),
        }
        nested = mapping["proj-nested"]
        for root in (nested.canonical_root, nested.workspace_root,
                     nested.tasks_root):
            with self.subTest(root=root):
                self.assertInvalid(
                    lambda p=root: require_d6_project_context(
                        "proj-a", p, mapping
                    )
                )

    def test_refuses_missing_or_unknown_project_key(self):
        for bad_key in (None, "", "unknown", 123, ["proj-a"]):
            with self.subTest(bad_key=repr(bad_key)):
                self.assertInvalid(
                    lambda k=bad_key: require_d6_project_context(
                        k, self.proj_a.canonical_root, self.projects
                    )
                )

    def test_refuses_empty_or_invalid_mapping_or_non_context_values(self):
        bad_mappings = (
            {},
            None,
            [],
            "not-a-mapping",
            {"proj-a": None},
            {"proj-a": "not-a-context"},
            {"proj-a": {"canonical_root": self.proj_a.canonical_root}},
            {"proj-a": self.proj_a, "proj-b": "not-a-context"},
            {123: self.proj_a},
            {"": self.proj_a},
        )
        for bad_mapping in bad_mappings:
            with self.subTest(bad_mapping=repr(bad_mapping)):
                self.assertInvalid(
                    lambda m=bad_mapping: require_d6_project_context(
                        "proj-a", self.proj_a.canonical_root, m
                    )
                )

    def test_refuses_mismatched_project_id_in_mapping(self):
        mismatched_cases = (
            ({"proj-a": self.proj_b}, "proj-a", self.proj_b.canonical_root),
            ({"proj-a": self.proj_b, "proj-b": self.proj_b}, "proj-a", self.proj_b.canonical_root),
            ({"proj-a": self.proj_b, "proj-b": self.proj_b}, "proj-a", self.proj_a.canonical_root),
            ({"proj-a": self.proj_a, "proj-other": self.proj_b}, "proj-a", self.proj_a.canonical_root),
        )
        for mapping, key, path in mismatched_cases:
            with self.subTest(mapping_keys=tuple(mapping), key=key, path=path):
                self.assertInvalid(
                    lambda m=mapping, k=key, p=path: require_d6_project_context(
                        k, p, m
                    )
                )

    def test_refuses_non_absolute_or_unnormalized_paths(self):
        bad_paths = [
            None,
            123,
            "",
            "srv/proj-a/canonical",
            f"{self.proj_a.canonical_root}/",
            "/srv/proj-a/./canonical",
            "/srv/proj-a/canonical/../canonical",
            f"{self.proj_a.canonical_root}\x00bad",
        ]
        if os.name == "posix":
            bad_paths.append("//srv/proj-a/canonical")
        for bad_path in bad_paths:
            with self.subTest(bad_path=repr(bad_path)):
                self.assertInvalid(
                    lambda p=bad_path: require_d6_project_context(
                        "proj-a", p, self.projects
                    )
                )

    def test_refuses_sibling_directory_string_prefix_match(self):
        for sibling in (
            f"{self.proj_a.canonical_root}-sibling",
            f"{self.proj_a.canonical_root}-sibling/file.py",
            f"{self.proj_a.workspace_root}2",
            f"{self.proj_a.workspace_root}_other/file.py",
        ):
            with self.subTest(sibling=sibling):
                self.assertInvalid(
                    lambda p=sibling: require_d6_project_context(
                        "proj-a", p, self.projects
                    )
                )

    def test_refuses_path_belonging_to_other_project(self):
        for other_path in (
            self.proj_b.canonical_root,
            f"{self.proj_b.canonical_root}/file.py",
            self.proj_b.workspace_root,
            self.proj_b.tasks_root,
            "/srv/unrelated/path",
        ):
            with self.subTest(other_path=other_path):
                self.assertInvalid(
                    lambda p=other_path: require_d6_project_context(
                        "proj-a", p, self.projects
                    )
                )

    def test_refuses_equal_root_collision(self):
        colliding = ProjectContext(
            project_id="proj-b",
            slug="owner/proj-b",
            allowed_origins=["git@github.com:owner/proj-b.git"],
            canonical_root=self.proj_a.canonical_root,
            workspace_root="/srv/proj-b/workspace",
            tasks_root="/srv/proj-b/workspace/tasks",
        )
        mapping = {"proj-a": self.proj_a, "proj-b": colliding}
        self.assertInvalid(
            lambda: require_d6_project_context(
                "proj-a", self.proj_a.canonical_root, mapping
            )
        )
        self.assertInvalid(
            lambda: require_d6_project_context(
                "proj-a", f"{self.proj_a.canonical_root}/src/app.py", mapping
            )
        )

    def test_refuses_nested_root_collisions(self):
        parent_proj = _context("proj-parent", "/srv/shared")
        child_nested = ProjectContext(
            project_id="proj-child",
            slug="owner/proj-child",
            allowed_origins=["git@github.com:owner/proj-child.git"],
            canonical_root="/srv/shared/canonical/nested",
            workspace_root="/srv/shared/workspace/nested",
            tasks_root="/srv/shared/workspace/nested/tasks",
        )
        mapping = {"proj-parent": parent_proj, "proj-child": child_nested}
        # Path inside child nested root is ambiguous when parent is selected.
        self.assertInvalid(
            lambda: require_d6_project_context(
                "proj-parent", "/srv/shared/canonical/nested/file.py", mapping
            )
        )
        # Path inside child nested root is ambiguous when child is selected (also inside parent).
        self.assertInvalid(
            lambda: require_d6_project_context(
                "proj-child", "/srv/shared/canonical/nested/file.py", mapping
            )
        )

    def test_refusal_never_includes_offending_values(self):
        secret_like_key = "synthetic-project-marker"
        synthetic_path = "/srv/synthetic-unregistered-dir/file"
        exc = self.assertInvalid(
            lambda: require_d6_project_context(
                secret_like_key, synthetic_path, self.projects
            )
        )
        self.assertNotIn(secret_like_key, str(exc))
        self.assertNotIn(synthetic_path, str(exc))


if __name__ == "__main__":
    unittest.main()

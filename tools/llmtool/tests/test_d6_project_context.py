"""Tests for fail-closed D6 project context resolution."""

import unittest

from llmtool.d6_project_context import (
    D6_PROJECT_CONTEXT_INVALID,
    D6ProjectContextError,
    resolve_d6_project_key,
)
from llmtool.project_context import ProjectContext


def _make_context(project_id, slug, canonical_root, workspace_root, tasks_root):
    return ProjectContext(
        project_id=project_id,
        slug=slug,
        allowed_origins=[f"git@github.com:{slug}.git"],
        canonical_root=canonical_root,
        workspace_root=workspace_root,
        tasks_root=tasks_root,
    )


class D6ProjectContextTests(unittest.TestCase):
    def setUp(self):
        self.project_one = _make_context(
            "project-one",
            "example/one",
            "/srv/p1/canonical",
            "/srv/p1/workspaces",
            "/srv/p1/tasks",
        )
        self.project_two = _make_context(
            "project-two",
            "example/two",
            "/srv/p2/canonical",
            "/srv/p2/workspaces",
            "/srv/p2/tasks",
        )
        self.projects = {
            "one": self.project_one,
            "two": self.project_two,
        }

    def assertInvalid(self, call, hidden_tokens=()):
        with self.assertRaises(D6ProjectContextError) as caught:
            call()
        exc = caught.exception
        self.assertIsInstance(exc, ValueError)
        self.assertEqual(exc.code, D6_PROJECT_CONTEXT_INVALID)
        self.assertEqual(str(exc), D6_PROJECT_CONTEXT_INVALID)
        self.assertEqual(exc.args, (D6_PROJECT_CONTEXT_INVALID,))
        for token in hidden_tokens:
            self.assertNotIn(token, str(exc))
            self.assertNotIn(token, repr(exc))
        return exc

    def test_code_is_fixed_and_upper_case(self):
        self.assertEqual(D6_PROJECT_CONTEXT_INVALID, "D6_PROJECT_CONTEXT_INVALID")
        self.assertTrue(D6_PROJECT_CONTEXT_INVALID.isupper())

    def test_resolves_single_matching_canonical_or_workspace_root(self):
        cases = (
            ("/srv/p1/canonical", "one"),
            ("/srv/p1/canonical/tools/app.py", "one"),
            ("/srv/p1/workspaces", "one"),
            ("/srv/p1/workspaces/work-a/file.txt", "one"),
            ("/srv/p2/canonical", "two"),
            ("/srv/p2/workspaces/work-b", "two"),
        )
        for path, expected_key in cases:
            with self.subTest(path=path):
                self.assertEqual(
                    resolve_d6_project_key(path, self.projects),
                    expected_key,
                )

    def test_refuses_tasks_root_not_covered_by_canonical_or_workspace(self):
        self.assertInvalid(
            lambda: resolve_d6_project_key("/srv/p1/tasks", self.projects),
            hidden_tokens=("tasks", "/srv/p1"),
        )
        self.assertInvalid(
            lambda: resolve_d6_project_key("/srv/p1/tasks/task-1", self.projects),
            hidden_tokens=("task-1",),
        )

    def test_refuses_empty_none_or_non_mapping_projects(self):
        bad_mappings = (
            None,
            {},
            [],
            [("one", self.project_one)],
            "not-a-mapping",
            42,
        )
        for projects in bad_mappings:
            with self.subTest(projects=repr(projects)):
                self.assertInvalid(
                    lambda projects=projects: resolve_d6_project_key(
                        "/srv/p1/canonical", projects
                    )
                )

    def test_refuses_non_project_context_value_even_after_valid_match(self):
        bad_mappings = (
            {"one": None},
            {"one": {"canonical_root": "/srv/p1/canonical"}},
            {"one": "project-one"},
            {"one": self.project_one, "two": "not-a-context"},
        )
        for projects in bad_mappings:
            with self.subTest(projects=repr(projects)):
                self.assertInvalid(
                    lambda projects=projects: resolve_d6_project_key(
                        "/srv/p1/canonical", projects
                    ),
                    hidden_tokens=("not-a-context", "project-one"),
                )

    def test_refuses_non_absolute_or_unnormalized_paths(self):
        bad_paths = (
            None,
            7,
            b"/srv/p1/canonical",
            "",
            "srv/p1/canonical",
            ".",
            "..",
            "/srv/p1/canonical/",
            "/srv/p1/./canonical",
            "/srv/p1/other/../canonical",
            "//srv/p1/canonical",
            "/srv/p1/canonical\x00suffix",
        )
        for path in bad_paths:
            with self.subTest(path=repr(path)):
                hidden = (path,) if isinstance(path, str) and path else ()
                self.assertInvalid(
                    lambda path=path: resolve_d6_project_key(path, self.projects),
                    hidden_tokens=hidden,
                )

    def test_refuses_unregistered_and_parent_paths_without_fallback(self):
        for path in ("/srv/unregistered/repo", "/srv", "/"):
            with self.subTest(path=path):
                self.assertInvalid(
                    lambda path=path: resolve_d6_project_key(path, self.projects),
                    hidden_tokens=("unregistered",),
                )

    def test_refuses_sibling_string_prefix_paths(self):
        sibling_paths = (
            "/srv/p1/canonical-other",
            "/srv/p1/canonical_2/file.py",
            "/srv/p1/workspaces-extra",
            "/srv/p2/workspaces_copy/item",
        )
        for path in sibling_paths:
            with self.subTest(path=path):
                self.assertInvalid(
                    lambda path=path: resolve_d6_project_key(path, self.projects),
                    hidden_tokens=(path,),
                )

    def test_refuses_equal_root_collisions(self):
        same_canonical = _make_context(
            "project-dup",
            "example/dup",
            "/srv/p1/canonical",
            "/srv/dup/workspaces",
            "/srv/dup/tasks",
        )
        cross_root = _make_context(
            "project-cross",
            "example/cross",
            "/srv/p1/workspaces",
            "/srv/cross/workspaces",
            "/srv/cross/tasks",
        )
        self.assertInvalid(
            lambda: resolve_d6_project_key(
                "/srv/p1/canonical/sub",
                {"one": self.project_one, "dup": same_canonical},
            ),
            hidden_tokens=("canonical",),
        )
        self.assertInvalid(
            lambda: resolve_d6_project_key(
                "/srv/p1/workspaces",
                {"one": self.project_one, "cross": cross_root},
            ),
            hidden_tokens=("workspaces",),
        )

    def test_refuses_nested_root_collisions(self):
        outer = _make_context(
            "project-outer",
            "example/outer",
            "/srv/shared",
            "/srv/outer-ws",
            "/srv/outer-tasks",
        )
        inner = _make_context(
            "project-inner",
            "example/inner",
            "/srv/shared/inner",
            "/srv/inner-ws",
            "/srv/inner-tasks",
        )
        self.assertInvalid(
            lambda: resolve_d6_project_key(
                "/srv/shared/inner",
                {"outer": outer, "inner": inner},
            ),
            hidden_tokens=("inner",),
        )
        self.assertInvalid(
            lambda: resolve_d6_project_key(
                "/srv/shared/inner/src/mod.py",
                {"outer": outer, "inner": inner},
            ),
            hidden_tokens=("mod.py",),
        )

        outer_ws = _make_context(
            "project-outer-ws",
            "example/outer-ws",
            "/srv/outer-canonical",
            "/srv/ws-parent",
            "/srv/outer-ws-tasks",
        )
        inner_in_ws = _make_context(
            "project-inner-ws",
            "example/inner-ws",
            "/srv/ws-parent/nested-repo",
            "/srv/inner-ws-other",
            "/srv/inner-ws-tasks",
        )
        self.assertInvalid(
            lambda: resolve_d6_project_key(
                "/srv/ws-parent/nested-repo/file.py",
                {"outer": outer_ws, "inner": inner_in_ws},
            ),
            hidden_tokens=("nested-repo",),
        )


if __name__ == "__main__":
    unittest.main()

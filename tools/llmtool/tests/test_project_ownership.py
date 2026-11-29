"""Tests for project-scoped path and repository ownership checks."""

import unittest

from llmtool.project_ownership import (
    PROJECT_CONTEXT_MISMATCH,
    ProjectOwnershipError,
    require_project_ownership,
)


ROOTS = ("/srv/canonical", "/srv/workspaces", "/srv/tasks")
SLUG = "owner/repo"


class ProjectOwnershipTests(unittest.TestCase):
    def assertCode(self, call):
        with self.assertRaises(ProjectOwnershipError) as caught:
            call()
        self.assertEqual(caught.exception.code, PROJECT_CONTEXT_MISMATCH)
        self.assertEqual(str(caught.exception), PROJECT_CONTEXT_MISMATCH)
        return caught.exception

    def test_code_is_fixed_and_upper_case(self):
        self.assertTrue(PROJECT_CONTEXT_MISMATCH.isupper())

    def test_accepts_a_path_equal_to_each_root(self):
        for root in ROOTS:
            with self.subTest(root=root):
                require_project_ownership(ROOTS, SLUG, path=root)

    def test_accepts_a_path_inside_each_root(self):
        for root in ROOTS:
            for path in (root + "/child", root + "/child/grandchild"):
                with self.subTest(path=path):
                    require_project_ownership(ROOTS, SLUG, path=path)

    def test_refuses_a_path_outside_every_root(self):
        cases = (
            "/srv/other",
            "/srv",
            "/srv/canonical-other",
            "/srv/workspaces2",
            "/srv/tasks2",
            "/srv/other/canonical",
            "/etc",
        )
        for path in cases:
            with self.subTest(path=path):
                self.assertCode(
                    lambda path=path: require_project_ownership(
                        ROOTS, SLUG, path=path))

    def test_refuses_a_path_that_is_not_already_resolved(self):
        cases = (
            "srv/canonical",
            "/srv/canonical/",
            "/srv/canonical/child/..",
            "/srv/canonical/../other",
            "/srv//canonical",
            "",
        )
        for path in cases:
            with self.subTest(path=path):
                self.assertCode(
                    lambda path=path: require_project_ownership(
                        ROOTS, SLUG, path=path))

    def test_refuses_a_non_string_path(self):
        for path in (2793, 101, True, b"/srv/canonical", ["/srv/canonical"]):
            with self.subTest(path=repr(path)):
                self.assertCode(
                    lambda path=path: require_project_ownership(
                        ROOTS, SLUG, path=path))

    def test_accepts_an_equal_repository_slug(self):
        require_project_ownership(ROOTS, SLUG, slug=SLUG)

    def test_accepts_a_repository_slug_differing_only_in_ascii_case(self):
        for slug in ("OWNER/REPO", "Owner/Repo", "owner/REPO", "oWnEr/rEpO"):
            with self.subTest(slug=slug):
                require_project_ownership(ROOTS, SLUG, slug=slug)

    def test_refuses_a_different_repository_slug(self):
        cases = (
            "owner/other",
            "other/repo",
            "owner/repo/extra",
            "owner_repo",
            "",
            "OWNER/REPO ",
        )
        for slug in cases:
            with self.subTest(slug=slug):
                self.assertCode(
                    lambda slug=slug: require_project_ownership(
                        ROOTS, SLUG, slug=slug))

    def test_refuses_a_non_string_repository_slug(self):
        for slug in (2793, 101, True, b"owner/repo", ["owner/repo"]):
            with self.subTest(slug=repr(slug)):
                self.assertCode(
                    lambda slug=slug: require_project_ownership(
                        ROOTS, SLUG, slug=slug))

    def test_checks_both_values_when_both_are_supplied(self):
        require_project_ownership(
            ROOTS, SLUG, path="/srv/workspaces/child", slug="OWNER/repo")
        self.assertCode(
            lambda: require_project_ownership(
                ROOTS, SLUG, path="/srv/workspaces/child", slug="owner/other"))
        self.assertCode(
            lambda: require_project_ownership(
                ROOTS, SLUG, path="/srv/other", slug="owner/repo"))

    def test_refuses_a_call_with_nothing_to_check(self):
        self.assertCode(lambda: require_project_ownership(ROOTS, SLUG))

    def test_refuses_an_empty_or_malformed_project_root_set(self):
        cases = (
            (),
            [],
            "/srv/canonical",
            ("srv/canonical",),
            ("/srv/canonical/",),
            ("/srv/canonical", 2793),
            ("/srv/canonical", "/srv/canonical/../other"),
            ("/srv/canonical", ""),
        )
        for roots in cases:
            with self.subTest(roots=repr(roots)):
                self.assertCode(
                    lambda roots=roots: require_project_ownership(
                        roots, SLUG, path="/srv/canonical"))

    def test_refuses_an_empty_or_non_string_selected_repository_slug(self):
        for slug in ("", 2793, True, None, ["owner/repo"]):
            with self.subTest(slug=repr(slug)):
                self.assertCode(
                    lambda slug=slug: require_project_ownership(
                        ROOTS, slug, path="/srv/canonical"))

    def test_equal_issue_or_branch_numbers_are_not_ownership_evidence(self):
        # The same issue or branch number may exist in two projects. A number
        # is neither a path nor a repository slug, so it never establishes
        # ownership of this project or another one.
        issue_number = 2793
        branch_number = 2793
        self.assertEqual(issue_number, branch_number)
        for value in (issue_number, branch_number, 0):
            with self.subTest(value=value):
                self.assertCode(
                    lambda value=value: require_project_ownership(
                        ROOTS, SLUG, path=value))
                self.assertCode(
                    lambda value=value: require_project_ownership(
                        ROOTS, SLUG, slug=value))
        self.assertCode(
            lambda: require_project_ownership(
                ROOTS, SLUG,
                path=f"/srv/other/canonical/{issue_number}"))


if __name__ == "__main__":
    unittest.main()

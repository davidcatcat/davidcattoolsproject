"""Tests for cross-project root uniqueness from supplied identity chains."""

import unittest

from llmtool.project_root_uniqueness import (
    PROJECT_IDENTITY_COLLISION,
    PROJECT_UNIQUENESS_UNVERIFIED,
    ProjectRootUniquenessError,
    require_unique_roots,
)


FILESYSTEM_ROOT = (1, 1)
CANONICAL = ("/srv/alpha", ((1, 10), FILESYSTEM_ROOT))
WORKSPACE = ("/srv/work/alpha", ((1, 20), (1, 2), FILESYSTEM_ROOT))
OTHER_CANONICAL = ("/srv/beta", ((1, 30), FILESYSTEM_ROOT))
OTHER_WORKSPACE = ("/srv/work/beta", ((1, 40), (1, 2), FILESYSTEM_ROOT))


def _root(path, *pairs):
    return (path, tuple(pairs))


def _project(canonical=CANONICAL, workspace=WORKSPACE):
    return {"canonical_root": canonical, "workspace_root": workspace}


def _projects(*items):
    return {f"project-{index}": item for index, item in enumerate(items)}


class ProjectRootUniquenessTests(unittest.TestCase):
    def assertCode(self, code, call):
        with self.assertRaises(ProjectRootUniquenessError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)
        self.assertEqual(caught.exception.args, (code,))
        return caught.exception

    def test_codes_are_fixed_upper_case_and_distinct(self):
        self.assertEqual(PROJECT_IDENTITY_COLLISION, "PROJECT_IDENTITY_COLLISION")
        self.assertEqual(PROJECT_UNIQUENESS_UNVERIFIED,
                         "PROJECT_UNIQUENESS_UNVERIFIED")
        self.assertTrue(PROJECT_IDENTITY_COLLISION.isupper())
        self.assertTrue(PROJECT_UNIQUENESS_UNVERIFIED.isupper())
        self.assertNotEqual(PROJECT_IDENTITY_COLLISION,
                            PROJECT_UNIQUENESS_UNVERIFIED)

    def test_accepts_empty_and_single_project(self):
        self.assertIsNone(require_unique_roots({}, FILESYSTEM_ROOT))
        self.assertIsNone(
            require_unique_roots(_projects(_project()), FILESYSTEM_ROOT))

    def test_accepts_disjoint_roots_with_a_shared_ancestor(self):
        projects = _projects(
            _project(),
            _project(OTHER_CANONICAL, OTHER_WORKSPACE),
        )
        self.assertIsNone(require_unique_roots(projects, FILESYSTEM_ROOT))

    def test_accepts_nested_roots_within_one_project(self):
        nested = _project(
            _root("/srv/alpha", (1, 10), FILESYSTEM_ROOT),
            _root("/srv/alpha/work", (1, 20), (1, 10), FILESYSTEM_ROOT),
        )
        self.assertIsNone(
            require_unique_roots(_projects(nested), FILESYSTEM_ROOT))

    def test_refuses_equal_identities_with_different_spellings(self):
        alpha = _project(
            _root("/srv/project-alpha", (7, 700), FILESYSTEM_ROOT),
            WORKSPACE,
        )
        beta = _project(
            _root("/mnt/project-alias", (7, 700), FILESYSTEM_ROOT),
            OTHER_WORKSPACE,
        )
        self.assertCode(
            PROJECT_IDENTITY_COLLISION,
            lambda: require_unique_roots(_projects(alpha, beta),
                                         FILESYSTEM_ROOT),
        )

    def test_refuses_root_inside_another_projects_chain(self):
        outer = _project(
            _root("/srv/outer", (2, 100), FILESYSTEM_ROOT),
            WORKSPACE,
        )
        inner = _project(
            _root("/srv/outer/nested", (2, 101), (2, 100), FILESYSTEM_ROOT),
            OTHER_WORKSPACE,
        )
        self.assertCode(
            PROJECT_IDENTITY_COLLISION,
            lambda: require_unique_roots(_projects(outer, inner),
                                         FILESYSTEM_ROOT),
        )

    def test_refuses_workspace_inside_another_projects_chain(self):
        outer = _project(
            _root("/srv/work", (1, 2), FILESYSTEM_ROOT),
            _root("/srv/work/outer", (3, 30), (1, 2), FILESYSTEM_ROOT),
        )
        inner = _project(
            OTHER_CANONICAL,
            _root("/srv/work/outer/alpha", (3, 31), (3, 30), (1, 2),
                  FILESYSTEM_ROOT),
        )
        self.assertCode(
            PROJECT_IDENTITY_COLLISION,
            lambda: require_unique_roots(_projects(outer, inner),
                                         FILESYSTEM_ROOT),
        )

    def test_refuses_collision_across_root_kinds(self):
        alpha = _project(CANONICAL, WORKSPACE)
        beta = _project(OTHER_CANONICAL, CANONICAL)
        self.assertCode(
            PROJECT_IDENTITY_COLLISION,
            lambda: require_unique_roots(_projects(alpha, beta),
                                         FILESYSTEM_ROOT),
        )

    def test_refuses_equal_path_spellings_with_distinct_identities(self):
        alpha = _project(
            _root("/srv/shared", (2, 1), FILESYSTEM_ROOT),
            WORKSPACE,
        )
        beta = _project(
            _root("/srv/shared", (2, 2), FILESYSTEM_ROOT),
            OTHER_WORKSPACE,
        )
        self.assertCode(
            PROJECT_IDENTITY_COLLISION,
            lambda: require_unique_roots(_projects(alpha, beta),
                                         FILESYSTEM_ROOT),
        )

    def test_refuses_nested_path_spellings_with_distinct_identities(self):
        alpha = _project(
            _root("/srv/shared", (2, 1), FILESYSTEM_ROOT),
            WORKSPACE,
        )
        beta = _project(
            _root("/srv/shared/nested", (2, 2), FILESYSTEM_ROOT),
            OTHER_WORKSPACE,
        )
        self.assertCode(
            PROJECT_IDENTITY_COLLISION,
            lambda: require_unique_roots(_projects(alpha, beta),
                                         FILESYSTEM_ROOT),
        )

    def test_refuses_filesystem_root_project_containing_another(self):
        alpha = _project(
            _root("/", FILESYSTEM_ROOT),
            WORKSPACE,
        )
        beta = _project(OTHER_CANONICAL, OTHER_WORKSPACE)
        self.assertCode(
            PROJECT_IDENTITY_COLLISION,
            lambda: require_unique_roots(_projects(alpha, beta),
                                         FILESYSTEM_ROOT),
        )

    def test_missing_chain_refuses_unverified(self):
        cases = (
            ("root value missing", {"workspace_root": WORKSPACE}),
            ("canonical missing",
             {"canonical_root": None, "workspace_root": WORKSPACE}),
            ("chain missing", _project(("/srv/alpha", None), WORKSPACE)),
            ("empty chain", _project(("/srv/alpha", ()), WORKSPACE)),
        )
        for label, project in cases:
            with self.subTest(label=label):
                self.assertCode(
                    PROJECT_UNIQUENESS_UNVERIFIED,
                    lambda project=project: require_unique_roots(
                        _projects(project), FILESYSTEM_ROOT),
                )

    def test_incomplete_chain_refuses_unverified(self):
        cases = (
            ("stops short", ((1, 10),)),
            ("wrong terminal", ((1, 10), (2, 2))),
            ("duplicate pair", ((1, 10), FILESYSTEM_ROOT, FILESYSTEM_ROOT)),
            ("root repeated", ((1, 10), (1, 10), FILESYSTEM_ROOT)),
            ("runs past root",
             ((1, 10), FILESYSTEM_ROOT, (2, 3), FILESYSTEM_ROOT)),
        )
        for label, chain in cases:
            with self.subTest(label=label):
                project = _project(("/srv/alpha", chain), WORKSPACE)
                self.assertCode(
                    PROJECT_UNIQUENESS_UNVERIFIED,
                    lambda project=project: require_unique_roots(
                        _projects(project), FILESYSTEM_ROOT),
                )

    def test_malformed_chain_pairs_refuse_unverified(self):
        bad_pairs = (
            (True, 2),
            (1, False),
            (-1, 2),
            (1, -2),
            (1.0, 2),
            ("1", 2),
            (1,),
            (1, 2, 3),
            "12",
        )
        for bad in bad_pairs:
            with self.subTest(pair=repr(bad)):
                project = _project(
                    ("/srv/alpha", (bad, FILESYSTEM_ROOT)), WORKSPACE)
                self.assertCode(
                    PROJECT_UNIQUENESS_UNVERIFIED,
                    lambda project=project: require_unique_roots(
                        _projects(project), FILESYSTEM_ROOT),
                )

    def test_invalid_filesystem_root_refuses_unverified(self):
        bad_roots = (None, (), (1,), (1, 2, 3), (True, 2), (1, -2), "12")
        for bad in bad_roots:
            with self.subTest(value=repr(bad)):
                self.assertCode(
                    PROJECT_UNIQUENESS_UNVERIFIED,
                    lambda bad=bad: require_unique_roots({}, bad),
                )

    def test_invalid_projects_container_refuses_unverified(self):
        for bad in (None, [], (), "projects", 7):
            with self.subTest(value=repr(bad)):
                self.assertCode(
                    PROJECT_UNIQUENESS_UNVERIFIED,
                    lambda bad=bad: require_unique_roots(bad, FILESYSTEM_ROOT),
                )

    def test_invalid_project_shape_refuses_unverified(self):
        cases = (
            ("not a mapping", None),
            ("list", []),
            ("missing workspace", {"canonical_root": CANONICAL}),
            ("unexpected key",
             {"canonical_root": CANONICAL, "workspace_root": WORKSPACE,
              "tasks_root": WORKSPACE}),
        )
        for label, project in cases:
            with self.subTest(label=label):
                self.assertCode(
                    PROJECT_UNIQUENESS_UNVERIFIED,
                    lambda project=project: require_unique_roots(
                        _projects(project), FILESYSTEM_ROOT),
                )

    def test_invalid_root_record_refuses_unverified(self):
        cases = (
            ("not a pair", None),
            ("one element", ("/srv/alpha",)),
            ("three elements", ("/srv/alpha", CANONICAL[1], "extra")),
            ("non-string path", (7, CANONICAL[1])),
            ("empty path", ("", CANONICAL[1])),
            ("chain as string", ("/srv/alpha", "chain")),
            ("chain as mapping", ("/srv/alpha", {"pairs": CANONICAL[1]})),
        )
        for label, root in cases:
            with self.subTest(label=label):
                project = _project(root, WORKSPACE)
                self.assertCode(
                    PROJECT_UNIQUENESS_UNVERIFIED,
                    lambda project=project: require_unique_roots(
                        _projects(project), FILESYSTEM_ROOT),
                )

    def test_validation_precedes_collision(self):
        alpha = _project()
        beta = _project(
            _root("/mnt/alpha-alias", (1, 10), FILESYSTEM_ROOT),
            OTHER_WORKSPACE,
        )
        gamma = _project(("/srv/gamma", None), OTHER_WORKSPACE)
        self.assertCode(
            PROJECT_UNIQUENESS_UNVERIFIED,
            lambda: require_unique_roots(_projects(alpha, beta, gamma),
                                         FILESYSTEM_ROOT),
        )

    def test_refusal_is_a_sanitized_value_error(self):
        alpha = _project(
            _root("/srv/project-alpha", (7, 700), FILESYSTEM_ROOT),
            WORKSPACE,
        )
        beta = _project(
            _root("/mnt/project-alias", (7, 700), FILESYSTEM_ROOT),
            OTHER_WORKSPACE,
        )
        error = self.assertCode(
            PROJECT_IDENTITY_COLLISION,
            lambda: require_unique_roots(_projects(alpha, beta),
                                         FILESYSTEM_ROOT),
        )
        self.assertIsInstance(error, ValueError)
        self.assertNotIn("/srv", repr(error))
        self.assertNotIn("project-alpha", repr(error))


if __name__ == "__main__":
    unittest.main()

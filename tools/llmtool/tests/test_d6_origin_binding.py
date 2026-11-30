"""Tests for the pure D6 origin binding check.

All values are synthetic. The check reuses ``verify_origin_urls`` for the
exact membership test, so the tests focus on site-specific refusal codes,
project selection and the refusal of unknown sites.
"""

import unittest

from llmtool.d6_origin_binding import (
    CREATE_SITE,
    D6_ORIGIN_BINDING_INVALID,
    D6_ORIGIN_INVALID,
    D6_SOURCE_BINDING_MISMATCH,
    D6OriginBindingError,
    REGISTERED_WORKTREE_SITE,
    REBIND_SITE,
    RELEASE_SITE,
    RETIRE_SITE,
    verify_origin_binding,
)
from llmtool.project_context import ProjectContext

SLUG = "example/project"
HTTPS = "https://github.com/example/project.git"
SSH = "git@github.com:example/project.git"
OTHER = "https://github.com/example/other.git"
LIFECYCLE_SITES = (CREATE_SITE, REBIND_SITE, RETIRE_SITE, RELEASE_SITE)


def project(origins=(HTTPS, SSH)):
    return ProjectContext(
        "synthetic-project",
        SLUG,
        list(origins),
        "/srv/synthetic/canonical",
        "/srv/synthetic/workspace",
        "/srv/synthetic/workspace/tasks",
    )


class D6OriginBindingTest(unittest.TestCase):
    def _refused(self, code, site, selected_project, fetch_urls, push_urls):
        with self.assertRaises(D6OriginBindingError) as caught:
            verify_origin_binding(site, selected_project, fetch_urls, push_urls)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)

    def test_each_site_accepts_every_allowed_fetch_and_push_url(self):
        selected_project = project()
        for site in (REGISTERED_WORKTREE_SITE,) + LIFECYCLE_SITES:
            with self.subTest(site=site):
                self.assertTrue(
                    verify_origin_binding(site, selected_project, [HTTPS], [SSH])
                )
                self.assertTrue(
                    verify_origin_binding(
                        site, selected_project, [HTTPS, SSH], [SSH, HTTPS]
                    )
                )

    def test_registered_worktree_refusal_uses_source_binding_mismatch(self):
        selected_project = project()
        self._refused(
            D6_SOURCE_BINDING_MISMATCH,
            REGISTERED_WORKTREE_SITE,
            selected_project,
            [OTHER],
            [SSH],
        )
        self._refused(
            D6_SOURCE_BINDING_MISMATCH,
            REGISTERED_WORKTREE_SITE,
            selected_project,
            [HTTPS],
            [OTHER],
        )
        self._refused(
            D6_SOURCE_BINDING_MISMATCH,
            REGISTERED_WORKTREE_SITE,
            selected_project,
            [],
            [SSH],
        )
        self._refused(
            D6_SOURCE_BINDING_MISMATCH,
            REGISTERED_WORKTREE_SITE,
            selected_project,
            [HTTPS],
            [],
        )

    def test_lifecycle_refusals_use_origin_invalid(self):
        selected_project = project()
        for site in LIFECYCLE_SITES:
            with self.subTest(site=site):
                self._refused(
                    D6_ORIGIN_INVALID, site, selected_project, [OTHER], [SSH]
                )
                self._refused(
                    D6_ORIGIN_INVALID, site, selected_project, [HTTPS], [OTHER]
                )

    def test_only_the_selected_project_origins_are_allowed(self):
        selected_project = project((HTTPS,))
        self.assertTrue(
            verify_origin_binding(
                CREATE_SITE, selected_project, [HTTPS], [HTTPS]
            )
        )
        self._refused(
            D6_ORIGIN_INVALID, CREATE_SITE, selected_project, [HTTPS], [SSH]
        )

    def test_unknown_site_is_refused_for_every_known_code_path(self):
        selected_project = project()
        for site in ("", "unknown", "registered-worktree", "create_worktree",
                     None, 1):
            with self.subTest(site=site):
                self._refused(
                    D6_ORIGIN_BINDING_INVALID,
                    site,
                    selected_project,
                    [HTTPS],
                    [SSH],
                )

    def test_missing_project_selection_is_refused(self):
        for selected_project in (None, object()):
            with self.subTest(project=selected_project):
                self._refused(
                    D6_ORIGIN_BINDING_INVALID,
                    CREATE_SITE,
                    selected_project,
                    [HTTPS],
                    [SSH],
                )

    def test_malformed_url_values_use_the_site_code(self):
        selected_project = project()
        self._refused(
            D6_SOURCE_BINDING_MISMATCH,
            REGISTERED_WORKTREE_SITE,
            selected_project,
            HTTPS,
            [SSH],
        )
        self._refused(
            D6_ORIGIN_INVALID, CREATE_SITE, selected_project, [HTTPS], HTTPS
        )
        self._refused(
            D6_ORIGIN_INVALID, CREATE_SITE, selected_project, [HTTPS, None], [SSH]
        )

    def test_url_comparison_stays_exact(self):
        selected_project = project()
        variation = HTTPS + "/"
        self._refused(
            D6_SOURCE_BINDING_MISMATCH,
            REGISTERED_WORKTREE_SITE,
            selected_project,
            [variation],
            [SSH],
        )
        self._refused(
            D6_ORIGIN_INVALID, CREATE_SITE, selected_project, [HTTPS], [variation]
        )


if __name__ == "__main__":
    unittest.main()

"""#2793 package H4: suggested project keys, key checks and paths agree.

The three merged A13 modules each have their own unit tests.  This module
checks them cumulatively: a key suggested from a repository slug must pass
the strict key check and must yield the documented registry paths without
a refusal.  Every slug, home value and expected action is built here from
the modules' documented behaviour; no private module name is imported.
The module is pure: it performs no file, network or process access and
runs under ``python -m unittest``.
"""

import unittest
from pathlib import PurePosixPath

from llmtool.project_key import (
    PROJECT_KEY_COLLISION,
    PROJECT_KEY_INVALID,
    ProjectKeyError,
    check_key,
    check_key_collision,
)
from llmtool.project_key_suggest import suggest_project_key
from llmtool.project_paths import registry_paths


#: A home value that shares no path component with any suggested key.
HOME = "/srv/a13-home"

#: Slugs built to exercise mixed case, punctuation runs, non-ASCII
#: letters and very long names.  Each name part is chosen so the result
#: is a strict key under the documented derivation.
SLUGS = (
    "Owner/My_Project",
    "owner/Repo.Name-v2",
    "other/repo---name",
    "owner/\u00dcber-Projekt",
    "owner/\u212a",
    "owner/" + "Ab" * 100,
    "owner/" + "a" * 63 + "-tail",
)

#: Raw values that the suggestion module must refuse and that are not
#: strict keys either, so the path module refuses the same value.  They are
#: ordinary malformed values, not credentials.
REFUSED_VALUES = (
    "Upper-No-Slash",
    "owner/",
    "/repo",
    "owner/repo/extra",
    "owner/!!!",
    "owner/\u1e9e",
    "",
    123,
)


def _expected_paths(home, key):
    """Build the four paths the path module's docstring describes."""
    root = PurePosixPath(home) / ".config" / "llmtool"
    return (
        root / "trust.json",
        root / "registry.json",
        root / "registry.lock",
        root / "projects" / key / "trust.json",
    )


class A13KeyPathContractTests(unittest.TestCase):
    def assertOnlyFixedCode(self, exc, code, raw):
        """A refusal exposes its fixed code and never the input value."""
        self.assertEqual(exc.code, code)
        self.assertEqual(str(exc), code)
        self.assertEqual(exc.args, (code,))
        if isinstance(raw, str):
            if raw:
                self.assertNotIn(raw, str(exc))
        else:
            self.assertNotIn(repr(raw), str(exc))

    def test_every_suggested_key_passes_check_and_builds_paths(self):
        for slug in SLUGS:
            with self.subTest(slug=slug):
                key = suggest_project_key(slug)
                self.assertEqual(check_key(key), key)
                self.assertGreaterEqual(len(key), 1)
                self.assertLessEqual(len(key), 64)

                paths = registry_paths(HOME, key)
                self.assertEqual(len(paths), 4)
                self.assertEqual(paths, _expected_paths(HOME, key))
                for path in paths:
                    self.assertIsInstance(path, PurePosixPath)

    def test_paths_stay_under_home_and_differ_between_keys(self):
        first = suggest_project_key(SLUGS[0])
        second = suggest_project_key(SLUGS[1])
        self.assertNotEqual(first, second)

        first_paths = registry_paths(HOME, first)
        second_paths = registry_paths(HOME, second)
        home = PurePosixPath(HOME)
        for path in first_paths + second_paths:
            self.assertIn(home, path.parents)

        self.assertNotEqual(first_paths, second_paths)
        # The three shared registry files are key-independent; only the
        # per-project trust file carries the key.
        self.assertEqual(first_paths[:3], second_paths[:3])
        self.assertNotEqual(first_paths[3], second_paths[3])

    def test_key_appears_only_in_the_documented_per_project_path(self):
        for slug in SLUGS:
            with self.subTest(slug=slug):
                key = suggest_project_key(slug)
                paths = registry_paths(HOME, key)
                for path in paths[:3]:
                    self.assertNotIn(key, path.parts)
                self.assertEqual(
                    paths[3].parts[-3:],
                    ("projects", key, "trust.json"))
                self.assertEqual(paths[3].parts.count(key), 1)

    def test_equal_suggested_keys_collide(self):
        # Two different slugs, including raw names that differ only by
        # ASCII case, can suggest the same key.
        pairs = (
            ("owner/My-Repo", "other/my_repo"),
            ("owner/Repo", "owner/repo"),
        )
        for first_slug, second_slug in pairs:
            with self.subTest(first=first_slug, second=second_slug):
                first = suggest_project_key(first_slug)
                second = suggest_project_key(second_slug)
                self.assertEqual(first, second)
                with self.assertRaises(ProjectKeyError) as caught:
                    check_key_collision(second, registered_keys=(first,))
                self.assertOnlyFixedCode(
                    caught.exception, PROJECT_KEY_COLLISION, second)
                with self.assertRaises(ProjectKeyError):
                    check_key_collision(second, entry_names=(first,))

    def test_ascii_case_variant_keys_collide(self):
        # The suggestion module lower-cases, so its keys are already lower
        # case.  The collision check documents ASCII case folding, so its
        # case-twin is built here from a suggested key.
        key = suggest_project_key("owner/Repo-One")
        twin = key.upper()
        self.assertNotEqual(twin, key)
        self.assertEqual(twin.lower(), key)
        for checked, registered in ((key, twin), (twin, key)):
            with self.subTest(checked=checked, registered=registered):
                with self.assertRaises(ProjectKeyError) as caught:
                    check_key_collision(checked, registered_keys=(registered,))
                self.assertOnlyFixedCode(
                    caught.exception, PROJECT_KEY_COLLISION, checked)

    def test_different_suggested_keys_do_not_collide(self):
        alpha = suggest_project_key("owner/alpha")
        beta = suggest_project_key("owner/beta")
        self.assertNotEqual(alpha, beta)
        self.assertTrue(
            check_key_collision(beta, registered_keys=(alpha,)))
        self.assertTrue(
            check_key_collision(beta, entry_names=(alpha,)))
        self.assertTrue(
            check_key_collision(alpha, registered_keys=(beta,)))

    def test_refused_values_never_become_paths(self):
        for value in REFUSED_VALUES:
            with self.subTest(value=value):
                with self.assertRaises(ProjectKeyError) as caught:
                    suggest_project_key(value)
                self.assertOnlyFixedCode(
                    caught.exception, PROJECT_KEY_INVALID, value)

                # The path module checks the key itself and refuses the
                # same raw value with the key check's own code before any
                # path is built.
                with self.assertRaises(ProjectKeyError) as caught:
                    registry_paths(HOME, value)
                self.assertOnlyFixedCode(
                    caught.exception, PROJECT_KEY_INVALID, value)

    def test_refusals_expose_only_the_fixed_code(self):
        with self.assertRaises(ProjectKeyError) as caught:
            check_key("Upper-Case")
        self.assertOnlyFixedCode(
            caught.exception, PROJECT_KEY_INVALID, "Upper-Case")

        key = suggest_project_key("owner/Repo")
        with self.assertRaises(ProjectKeyError) as caught:
            check_key_collision(key, registered_keys=(key,))
        self.assertOnlyFixedCode(
            caught.exception, PROJECT_KEY_COLLISION, key)


if __name__ == "__main__":
    unittest.main()

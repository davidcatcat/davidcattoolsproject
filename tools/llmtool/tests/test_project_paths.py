"""Synthetic tests for the A13.1 registry file layout."""

import unittest
from pathlib import PurePosixPath

from llmtool.project_key import (
    PROJECT_KEY_INVALID,
    ProjectKeyError,
)
from llmtool.project_paths import registry_paths


class RegistryPathsTests(unittest.TestCase):
    def test_returns_four_paths_in_fixed_order(self):
        legacy, registry, lock, project_trust = registry_paths(
            "/home/agent", "project-01")
        self.assertEqual(
            (legacy, registry, lock, project_trust),
            (
                PurePosixPath("/home/agent/.config/llmtool/trust.json"),
                PurePosixPath("/home/agent/.config/llmtool/registry.json"),
                PurePosixPath("/home/agent/.config/llmtool/registry.lock"),
                PurePosixPath(
                    "/home/agent/.config/llmtool/projects/project-01/"
                    "trust.json"),
            ))
        for path in (legacy, registry, lock, project_trust):
            self.assertIsInstance(path, PurePosixPath)

    def test_all_paths_live_under_the_config_root(self):
        paths = registry_paths("/home/agent", "abc-7")
        root = PurePosixPath("/home/agent/.config/llmtool")
        for path in paths:
            self.assertIn(root, path.parents)
        self.assertEqual(
            paths[3], root / "projects" / "abc-7" / "trust.json")

    def test_invalid_key_refused_with_project_key_code_before_paths_built(self):
        for value in ("Abc", "-abc", "abc-", "a b", "", "a" * 65, 7, None):
            with self.subTest(value=repr(value)):
                with self.assertRaises(ProjectKeyError) as caught:
                    registry_paths("/home/agent", value)
                self.assertEqual(
                    caught.exception.code, PROJECT_KEY_INVALID)
                self.assertEqual(str(caught.exception), PROJECT_KEY_INVALID)
                # Sanitized: the raw value never leaks into the message.
                if isinstance(value, str) and value:
                    self.assertNotIn(value, str(caught.exception))

    def test_str_subclass_key_refused_with_the_same_code(self):
        class Key(str):
            pass

        with self.assertRaises(ProjectKeyError) as caught:
            registry_paths("/home/agent", Key("abc"))
        self.assertEqual(caught.exception.code, PROJECT_KEY_INVALID)
        self.assertEqual(str(caught.exception), PROJECT_KEY_INVALID)

    def test_home_is_treated_as_raw_data_without_expansion(self):
        # "~/raw home" must be used byte for byte: no shell expansion,
        # no resolution, no filesystem access. The trailing-slash and
        # backslash forms are pure-path facts only.
        legacy, *_ = registry_paths("~/raw home", "abc")
        self.assertEqual(
            str(legacy), "~/raw home/.config/llmtool/trust.json")
        for home in ("/tmp/agent/", "C:/Users/agent"):
            with self.subTest(home=home):
                legacy, registry, lock, project_trust = registry_paths(
                    home, "abc")
                self.assertTrue(
                    all(isinstance(p, PurePosixPath)
                        for p in (legacy, registry, lock, project_trust)))


if __name__ == "__main__":
    unittest.main()

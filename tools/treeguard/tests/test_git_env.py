"""Tests for treeguard.git_env (issue #2787 G1 / E3).

Pin the controlled Git environment: exactly the six documented variables
with the documented values; the same result when the process environment
holds other Git or PATH variables; and a fresh dict on every call.

These tests write nothing, start no process, and never read credentials:
the only process-environment interaction is ``mock.patch.dict`` (an
in-memory, auto-restored override) used to pin environment independence.
"""

import os
import sys
import unittest
from unittest import mock

try:
    from treeguard import git_env
except ImportError:  # running with tools/treeguard itself on sys.path
    sys.path.insert(
        0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    from treeguard import git_env


_EXPECTED = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "file",
}


class GitEnvTests(unittest.TestCase):
    def test_returns_exactly_the_six_documented_variables(self):
        self.assertEqual(git_env.git_env(), _EXPECTED)

    def test_result_is_identical_when_environ_holds_other_git_or_path_variables(
        self,
    ):
        polluting = {
            "PATH": os.path.dirname(sys.executable),
            "GIT_CONFIG_GLOBAL": "/etc/hosts",
            "GIT_CONFIG_NOSYSTEM": "0",
            "GIT_ALLOW_PROTOCOL": "https",
            "GIT_OPTIONAL_LOCKS": "1",
            "GIT_TERMINAL_PROMPT": "1",
            "GIT_ASKPASS": "true",
        }
        with mock.patch.dict(os.environ, polluting):
            self.assertEqual(git_env.git_env(), _EXPECTED)

    def test_each_call_returns_a_new_dict(self):
        first = git_env.git_env()
        first["PATH"] = "mutated"
        first["GIT_ALLOW_PROTOCOL"] = "https"
        first.pop("GIT_OPTIONAL_LOCKS")
        second = git_env.git_env()
        self.assertIsNot(first, second)
        self.assertEqual(second, _EXPECTED)

    def test_module_is_pure_and_imports_nothing_external(self):
        # The module never reads the process environment and imports
        # nothing (in particular nothing from the other TreeGuard modules).
        for name in ("os", "subprocess", "open", "importlib"):
            self.assertFalse(hasattr(git_env, name), name)


if __name__ == "__main__":
    unittest.main()

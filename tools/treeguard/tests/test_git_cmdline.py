"""Tests for treeguard.git_cmdline (issue #2787 G1 / E3).

Pin the Git command line builder: for valid arguments the command line
is the fixed Git path (``/usr/bin/git``, issue #2787 E3), then the
three per-call config options of issue #2787 G1 in the order the issue
gives them, then the given arguments unchanged and in order; and the
environment equals the ``git_env.git_env()`` result.  Every invalid
input named in the goal returns ``None`` and never raises.

These tests write nothing, start no process, and never read
credentials; the module under test performs no process, file, network
or environment access.
"""

import os
import sys
import unittest

try:
    from treeguard import git_cmdline, git_env
except ImportError:  # running with tools/treeguard itself on sys.path
    sys.path.insert(
        0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    from treeguard import git_cmdline, git_env


_GIT_PATH = "/usr/bin/git"

# The three per-call config options of issue #2787 G1, in the order
# the issue gives them.
_PER_CALL_CONFIG = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "submodule.recurse=false",
)


class GitCmdlineTests(unittest.TestCase):
    def test_valid_arguments_build_fixed_path_config_then_arguments(self):
        command_line, environment = git_cmdline.git_cmdline(["status"])
        self.assertEqual(
            command_line,
            (_GIT_PATH, *_PER_CALL_CONFIG, "status"),
        )
        self.assertEqual(environment, git_env.git_env())

    def test_given_arguments_are_unchanged_and_in_order(self):
        # The subcommand comes first; later arguments (including ones
        # that start with a dash) are preserved unchanged and in order.
        args = ["push", "-c", "status", "--force", "-u", "origin", "main"]
        command_line, _environment = git_cmdline.git_cmdline(args)
        self.assertEqual(
            command_line,
            (_GIT_PATH, *_PER_CALL_CONFIG, *args),
        )

    def test_tuple_input_is_accepted_like_list_input(self):
        command_line, environment = git_cmdline.git_cmdline(("log", "-1"))
        self.assertEqual(
            command_line,
            (_GIT_PATH, *_PER_CALL_CONFIG, "log", "-1"),
        )
        self.assertEqual(environment, git_env.git_env())

    def test_environment_is_the_git_env_result_on_every_call(self):
        _command_line, first = git_cmdline.git_cmdline(["status"])
        _command_line, second = git_cmdline.git_cmdline(["status"])
        self.assertEqual(first, git_env.git_env())
        self.assertEqual(second, git_env.git_env())
        self.assertIsNot(first, second)

    def test_non_list_or_tuple_input_returns_none(self):
        for invalid in ("status", "status\x00", 123, None, {"a": 1}, {1}, b"status"):
            self.assertIsNone(git_cmdline.git_cmdline(invalid), repr(invalid))

    def test_empty_sequence_returns_none(self):
        self.assertIsNone(git_cmdline.git_cmdline([]))
        self.assertIsNone(git_cmdline.git_cmdline(()))

    def test_non_string_element_returns_none(self):
        self.assertIsNone(git_cmdline.git_cmdline(["status", 1]))
        self.assertIsNone(git_cmdline.git_cmdline(["status", None]))
        self.assertIsNone(git_cmdline.git_cmdline([1]))
        self.assertIsNone(git_cmdline.git_cmdline(("status", b"--porcelain")))

    def test_element_containing_nul_returns_none(self):
        self.assertIsNone(git_cmdline.git_cmdline(["sta\0tus"]))
        self.assertIsNone(git_cmdline.git_cmdline(["\x00"]))
        self.assertIsNone(git_cmdline.git_cmdline(["status", "a\x00b"]))

    def test_first_element_starting_with_dash_returns_none(self):
        self.assertIsNone(git_cmdline.git_cmdline(["-c", "status"]))
        self.assertIsNone(git_cmdline.git_cmdline(["--version"]))
        self.assertIsNone(git_cmdline.git_cmdline(("-C", "/tmp")))

    def test_empty_string_argument_is_valid_and_preserved(self):
        # An empty-string element is a string without a NUL character
        # and (unless it is the first element) does not start with a
        # dash, so it is valid input and is preserved unchanged.
        command_line, environment = git_cmdline.git_cmdline(["commit", ""])
        self.assertEqual(
            command_line,
            (_GIT_PATH, *_PER_CALL_CONFIG, "commit", ""),
        )
        self.assertEqual(environment, git_env.git_env())

    def test_invalid_input_never_raises(self):
        for invalid in (
            object(),
            ["status", object()],
            ["""\0"""],
        ):
            try:
                result = git_cmdline.git_cmdline(invalid)
            except Exception as exc:  # the contract: the function never raises
                self.fail(f"git_cmdline({invalid!r}) raised {exc!r}")
            self.assertIsNone(result, repr(invalid))

    def test_module_performs_no_external_access(self):
        # The module imports only git_env from TreeGuard and touches no
        # process, file, network or environment facilities itself.
        for name in ("os", "subprocess", "open", "importlib"):
            self.assertFalse(hasattr(git_cmdline, name), name)


if __name__ == "__main__":
    unittest.main()

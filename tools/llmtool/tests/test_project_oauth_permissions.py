"""Tests for the caller deny list validation for project OAuth permissions.

Tracking #2793.  The validator receives the caller-supplied deny list as
an argument, so no network, git, gh or filesystem access is performed or
needed; every value used below is synthetic.
"""

from pathlib import Path
import unittest

from llmtool.project_oauth_permissions import (
    GITHUB_PERMISSIONS_UNVERIFIABLE,
    ProjectOAuthPermissionsError,
    validate_caller_deny_list,
)


class _UnhashableStr(str):
    """A string that refuses hashing, standing in for an unhashable entry."""

    def __hash__(self):
        raise TypeError("synthetic unhashable entry")


class _RefusesIteration:
    """A non-iterable object standing in for a malformed deny list."""

    def __repr__(self):
        return "synthetic-non-iterable"


class ValidateCallerDenyListTests(unittest.TestCase):
    def test_valid_lists_are_returned_unchanged(self):
        for deny_list in (
            (),
            ["pull", "push"],
            frozenset({"pull"}),
            iter(["push"]),
            ("pull",),
        ):
            with self.subTest(deny_list=deny_list):
                self.assertIs(
                    validate_caller_deny_list(deny_list), deny_list
                )

    def test_valid_lists_may_hold_empty_or_duplicate_entries(self):
        for deny_list in ([], ["pull", "pull", ""]):
            with self.subTest(deny_list=deny_list):
                self.assertIs(
                    validate_caller_deny_list(deny_list), deny_list
                )

    def test_non_iterable_deny_lists_refuse(self):
        for deny_list in (
            None,
            42,
            1.5,
            b"pull push",
            ["pull"],
            _RefusesIteration(),
            lambda: ["pull"],
        ):
            with self.subTest(deny_list=repr(deny_list)):
                with self.assertRaises(ProjectOAuthPermissionsError):
                    validate_caller_deny_list(deny_list)

    def test_plain_string_refuses_because_its_characters_are_not_scopes(self):
        with self.assertRaises(ProjectOAuthPermissionsError):
            validate_caller_deny_list("pull")

    def test_non_string_entries_refuse(self):
        for deny_list in (
            [None],
            [42],
            [1.5],
            [True],
            [b"pull"],
            (["nested"],),
        ):
            with self.subTest(deny_list=deny_list):
                with self.assertRaises(ProjectOAuthPermissionsError):
                    validate_caller_deny_list(deny_list)

    def test_unhashable_entry_refuses(self):
        with self.assertRaises(ProjectOAuthPermissionsError):
            validate_caller_deny_list(["pull", _UnhashableStr("unhashable")])

    def test_refusal_code_is_github_permissions_unverifiable(self):
        error = None
        with self.assertRaises(ProjectOAuthPermissionsError):
            try:
                validate_caller_deny_list(["pull", _UnhashableStr("unhashable")])
            except ProjectOAuthPermissionsError as raised:
                error = raised
        self.assertEqual(error.code, GITHUB_PERMISSIONS_UNVERIFIABLE)
        self.assertEqual(str(error), GITHUB_PERMISSIONS_UNVERIFIABLE)

    def test_refusals_never_leak_the_offending_value(self):
        cases = (
            "synthetic-non-string-entry",
            42,
            None,
            _UnhashableStr("synthetic-unhashable-entry"),
            "synthetic-plain-string",
            _RefusesIteration(),
        )
        for value in cases:
            with self.subTest(value=repr(value)):
                with self.assertRaises(ProjectOAuthPermissionsError) as ctx:
                    validate_caller_deny_list(value)
                self.assertNotIn(repr(value), str(ctx.exception))
                self.assertNotIn(repr(value).lower(), str(ctx.exception).lower())

    def test_one_shot_iterable_is_consumed_exactly_once_and_not_emptied(self):
        def one_shot():
            yield "pull"
            yield "push"

        one_shot_ref = one_shot()
        self.assertIs(validate_caller_deny_list(one_shot_ref), one_shot_ref)
        with self.assertRaises(ProjectOAuthPermissionsError):
            validate_caller_deny_list(iterate_fail())

    def test_module_source_has_no_process_file_or_network_access(self):
        source_path = (
            Path(__file__).parents[1] / "llmtool" / "project_oauth_permissions.py"
        )
        source = source_path.read_text(encoding="utf-8")
        for forbidden in (
            "subprocess",
            "os.environ",
            "open(",
            "urllib",
            "requests",
            "socket",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


def iterate_fail():
    """Yield two strings then raise, proving a failing entry is refused."""
    yield "pull"
    raise TypeError("synthetic one-shot failure")
    yield "push"


if __name__ == "__main__":
    unittest.main()

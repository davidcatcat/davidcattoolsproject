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


class _ValueErrorHashStr(str):
    """A string whose ``__hash__`` raises ValueError, a hash failure case."""

    def __hash__(self):
        raise ValueError("synthetic hash failure")


class _SequenceOnlyList:
    """A sequence-protocol iterable: ``__getitem__`` until IndexError."""

    def __init__(self, entries):
        self._entries = list(entries)

    def __getitem__(self, index):
        return self._entries[index]


class _LeakingNext:
    """An iterator whose ``__next__`` raises a value-bearing
    :class:`ProjectOAuthPermissionsError`, a leaking-exception case."""

    def __iter__(self):
        return self

    def __next__(self):
        raise ProjectOAuthPermissionsError("synthetic-offending-value")


class ValidateCallerDenyListTests(unittest.TestCase):
    def test_valid_entries_are_returned_as_a_usable_list(self):
        for deny_list, expected in (
            ([], []),
            (["pull", "push"], ["pull", "push"]),
            (frozenset({"pull"}), ["pull"]),
            (iter(["push"]), ["push"]),
            (("pull",), ["pull"]),
        ):
            with self.subTest(expected=expected):
                result = validate_caller_deny_list(deny_list)
                self.assertIsInstance(result, list)
                self.assertEqual(result, expected)

    def test_valid_entries_may_hold_empty_or_duplicate_values(self):
        self.assertEqual(
            validate_caller_deny_list(["pull", "pull", ""]),
            ["pull", "pull", ""],
        )

    def test_valid_one_shot_iterable_stays_usable_after_validation(self):
        one_shot = one_shot_scope_iter()
        result = validate_caller_deny_list(one_shot)
        # Validation must not leave the caller with an exhausted iterable;
        # the returned representation is a fresh, fully consumable list of
        # the entries.
        self.assertIsNot(result, one_shot)
        self.assertEqual(result, ["pull", "push"])
        self.assertEqual(list(result), ["pull", "push"])

    def test_sequence_protocol_lists_are_accepted(self):
        for entries in ([], ["pull", "push"]):
            with self.subTest(entries=entries):
                self.assertEqual(
                    validate_caller_deny_list(_SequenceOnlyList(entries)),
                    entries,
                )

    def test_sequence_protocol_lists_with_non_string_entries_refuse(self):
        for entries in (["pull", 42], [None], [b"push"]):
            with self.subTest(entries=entries):
                with self.assertRaises(ProjectOAuthPermissionsError):
                    validate_caller_deny_list(_SequenceOnlyList(entries))

    def test_non_iterable_deny_lists_refuse(self):
        for deny_list in (
            None,
            42,
            1.5,
            b"pull push",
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

    def test_value_error_from_iterator_refuses_with_fixed_message(self):
        with self.assertRaises(ProjectOAuthPermissionsError) as ctx:
            validate_caller_deny_list(_value_error_iterator())
        self.assertEqual(ctx.exception.code, GITHUB_PERMISSIONS_UNVERIFIABLE)
        self.assertEqual(str(ctx.exception), GITHUB_PERMISSIONS_UNVERIFIABLE)
        self.assertNotIn("synthetic iterator failure", str(ctx.exception))

    def test_value_error_from_hash_refuses_with_fixed_message(self):
        with self.assertRaises(ProjectOAuthPermissionsError) as ctx:
            validate_caller_deny_list(["pull", _ValueErrorHashStr("synthetic")])
        self.assertEqual(ctx.exception.code, GITHUB_PERMISSIONS_UNVERIFIABLE)
        self.assertEqual(str(ctx.exception), GITHUB_PERMISSIONS_UNVERIFIABLE)
        self.assertNotIn("synthetic hash failure", str(ctx.exception))

    def test_iterator_raising_permissions_error_is_normalized(self):
        # An iterator that raises a value-bearing
        # ProjectOAuthPermissionsError must be normalized to the fixed
        # refusal code and must not leak the supplied message (F1).
        with self.assertRaises(ProjectOAuthPermissionsError) as ctx:
            validate_caller_deny_list(_LeakingNext())
        self.assertEqual(ctx.exception.code, GITHUB_PERMISSIONS_UNVERIFIABLE)
        self.assertEqual(str(ctx.exception), GITHUB_PERMISSIONS_UNVERIFIABLE)
        self.assertNotIn("synthetic-offending-value", str(ctx.exception))

    def test_refusal_code_is_github_permissions_unverifiable(self):
        with self.assertRaises(ProjectOAuthPermissionsError) as ctx:
            validate_caller_deny_list(["pull", _UnhashableStr("unhashable")])
        self.assertEqual(ctx.exception.code, GITHUB_PERMISSIONS_UNVERIFIABLE)
        self.assertEqual(str(ctx.exception), GITHUB_PERMISSIONS_UNVERIFIABLE)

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

    def test_one_shot_iterable_failure_refuses(self):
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


def one_shot_scope_iter():
    """Yield two synthetic scope names; a one-shot iterable."""
    yield "pull"
    yield "push"


def iterate_fail():
    """Yield two strings then raise, proving a failing entry is refused."""
    yield "pull"
    raise TypeError("synthetic one-shot failure")
    yield "push"


def _value_error_iterator():
    """Yield one string then raise ValueError, as a failing iterator."""
    yield "pull"
    raise ValueError("synthetic iterator failure")


if __name__ == "__main__":
    unittest.main()

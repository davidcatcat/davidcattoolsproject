"""Tests for treeguard.record_setaside (worktree record set-aside rule).

Pin the pure decision rule: only a record whose state is retired AND whose
three facts (Git still lists a worktree at the path, something exists at
the path, someone holds its lease) are all exactly ``False`` may be set
aside.  A record in any other state, or with any one of the other facts
against it, may not.  A missing fact, an unknown key, or a value that is
not the exact expected value (malformed) means it may not.

These tests pass plain in-memory dicts and scalars only: they write
nothing, start no process, and never read or contain credential-shaped
strings.
"""

import copy
import os
import sys
import unittest

try:
    from treeguard import record_setaside
except ImportError:  # running with tools/treeguard itself on sys.path
    sys.path.insert(
        0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    from treeguard import record_setaside


def _candidate(**overrides):
    """A fully set-aside-eligible record with optional fact overrides."""
    record = {
        "state": record_setaside.STATE_RETIRED,
        "git_lists_worktree": False,
        "path_exists": False,
        "has_lease": False,
    }
    for key, value in overrides.items():
        if value is _MISSING:
            del record[key]
        else:
            record[key] = value
    return record


_MISSING = object()  # sentinel: drop the fact from the record


class CanSetAsideTests(unittest.TestCase):
    # -- the eligible record ------------------------------------------------

    def test_retired_unlisted_unpathed_unleased_record_may_be_set_aside(self):
        self.assertTrue(
            record_setaside.can_set_aside(
                {
                    "state": record_setaside.STATE_RETIRED,
                    "git_lists_worktree": False,
                    "path_exists": False,
                    "has_lease": False,
                }
            )
        )

    def test_retired_is_documented_as_the_set_aside_state(self):
        self.assertEqual(record_setaside.STATE_RETIRED, "retired")

    def test_call_does_not_mutate_the_record(self):
        record = _candidate()
        before = copy.deepcopy(record)
        record_setaside.can_set_aside(record)
        self.assertEqual(record, before)

    # -- any other state means no -------------------------------------------

    def test_each_other_state_may_not_be_set_aside(self):
        for state in ("active", "pending", "RETIRED", "Retired", ""):
            with self.subTest(state=state):
                self.assertFalse(
                    record_setaside.can_set_aside(_candidate(state=state))
                )

    # -- any one of the other facts against it means no ----------------------

    def test_each_fact_true_may_not_be_set_aside(self):
        for key in ("git_lists_worktree", "path_exists", "has_lease"):
            with self.subTest(fact=key):
                self.assertFalse(
                    record_setaside.can_set_aside(_candidate(**{key: True}))
                )

    def test_each_truthy_non_bool_fact_may_not_be_set_aside(self):
        for key in ("git_lists_worktree", "path_exists", "has_lease"):
            for value in (1, 2, "yes", ["ok"], {"n": 1}):
                with self.subTest(fact=key, value=value):
                    self.assertFalse(
                        record_setaside.can_set_aside(
                            _candidate(**{key: value})
                        )
                    )

    def test_each_falsy_non_false_fact_may_not_be_set_aside(self):
        for key in ("git_lists_worktree", "path_exists", "has_lease"):
            for value in (0, "", [], None):
                with self.subTest(fact=key, value=value):
                    self.assertFalse(
                        record_setaside.can_set_aside(
                            _candidate(**{key: value})
                        )
                    )

    def test_state_must_be_exactly_the_retired_constant(self):
        self.assertFalse(
            record_setaside.can_set_aside(_candidate(state=1))
        )
        self.assertFalse(
            record_setaside.can_set_aside(_candidate(state=None))
        )
        self.assertFalse(
            record_setaside.can_set_aside(_candidate(state="retired "))
        )

    # -- missing, unknown or malformed facts mean no -------------------------

    def test_each_missing_fact_may_not_be_set_aside(self):
        for key in ("state", "git_lists_worktree", "path_exists", "has_lease"):
            with self.subTest(missing=key):
                self.assertFalse(
                    record_setaside.can_set_aside(_candidate(**{key: _MISSING}))
                )

    def test_unknown_key_may_not_be_set_aside(self):
        self.assertFalse(
            record_setaside.can_set_aside(
                _candidate(unknown_fact=True)
            )
        )
        self.assertFalse(
            record_setaside.can_set_aside(
                _candidate(path="/tmp/worktree-x")
            )
        )

    def test_malformed_record_shape_may_not_be_set_aside(self):
        for record in (
            None,
            True,
            "retired",
            ["retired", False, False, False],
            (),
            ("state", "retired"),
            {},
            {"state": {"state": "retired"}, "git_lists_worktree": False,
             "path_exists": False, "has_lease": False},
        ):
            with self.subTest(record=record):
                self.assertFalse(record_setaside.can_set_aside(record))

    def test_missing_and_unknown_together_may_not_be_set_aside(self):
        self.assertFalse(
            record_setaside.can_set_aside(
                _candidate(
                    has_lease=_MISSING,
                    git_lists_worktree=_MISSING,
                    extra=True,
                )
            )
        )

    # -- module purity --------------------------------------------------------

    def test_module_is_pure_and_imports_nothing_external(self):
        # The module performs no file, process, network or Git access and
        # imports nothing, so none of these names can appear on it.
        for name in (
            "os",
            "subprocess",
            "open",
            "importlib",
            "git",
            "shutil",
            "pathlib",
        ):
            self.assertFalse(hasattr(record_setaside, name), name)


if __name__ == "__main__":
    unittest.main()

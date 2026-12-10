"""Tests for treeguard.record_setaside (PR 3994).

Pin the pure set-aside decision rule for one TreeGuard worktree record:

* a record of a retired worktree, with its state exactly as TreeGuard's
  registry writes it (``RETIRED``) and read back from stored JSON (a plain
  string, never the module's constant object), that Git no longer lists,
  with nothing at its path and no lease, may be set aside;
* a record in any other state the registry writes, or with any one of the
  other facts against it, may not -- each case pinned with its own stable
  reason;
* a missing, unknown or malformed fact means it may not;
* the verdict carries every reason that holds the record, as the stable
  words from ``HOLD_REASONS`` in fact order, and never the record's path.

These tests are pure: they build plain in-memory dicts, round one record
through ``json.dumps`` / ``json.loads`` in memory only (nothing is written
to disk), open no file, start no process, and never read or contain
credential-shaped strings.
"""

import copy
import json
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

# Every fixture that may carry a path uses this value so that a verdict
# which leaked the record's path back to the caller is caught by
# ``_assert_never_carries_the_path``.  It is an ordinary, non-secret
# fixture string.
_FAKE_PATH = "/fake/record/path"

# The stable word each fact carries when it holds the record.
_FACT_REASONS = {
    "git_lists_worktree": "git_still_lists_worktree",
    "path_exists": "path_still_exists",
    "has_lease": "lease_held",
}


def _verdict(**facts):
    """Build a plain record with the four documented facts.

    ``state`` defaults to the registry's retired word and every other fact
    defaults to ``False``; pass a value to set any fact against the record.
    """
    facts.setdefault("state", "RETIRED")
    facts.setdefault("git_lists_worktree", False)
    facts.setdefault("path_exists", False)
    facts.setdefault("has_lease", False)
    return facts


def _stored_record():
    """Build a record the way storage would hand one back.

    The registry writes the record's state as the stable word ``RETIRED``
    and stores the record as JSON.  The registry
    knows the path; the module's four facts are all it reads.  Reading the JSON
    back yields a fresh plain string for the state: equal in value to the
    registry's word but never the very same object as
    ``record_setaside.STATE_RETIRED``.
    """
    raw = {
        "state": "RETIRED",
        "git_lists_worktree": False,
        "path_exists": False,
        "has_lease": False,
    }
    return json.loads(json.dumps(raw))


class _VerdictMixin(object):
    """Assertion helpers shared by the test classes below."""

    def _assert_never_carries_the_path(self, verdict):
        self.assertNotIn(_FAKE_PATH, repr(verdict))
        for reason in verdict.reasons:
            self.assertIn(reason, record_setaside.HOLD_REASONS)
            self.assertNotIn(_FAKE_PATH, reason)

    def _assert_allowed(self, record):
        verdict = record_setaside.can_set_aside(record)
        self.assertTrue(verdict.allowed)
        self.assertEqual(verdict.reasons, ())
        self._assert_never_carries_the_path(verdict)
        return verdict

    def _assert_refused(self, record, expected_reasons):
        verdict = record_setaside.can_set_aside(record)
        self.assertFalse(verdict.allowed)
        self.assertEqual(verdict.reasons, expected_reasons)
        self._assert_never_carries_the_path(verdict)
        return verdict


class SetAsideModuleShapeTests(_VerdictMixin, unittest.TestCase):
    """Pin the module's constants and the shape of its verdict."""

    def test_registry_state_words(self):
        # TreeGuard's registry writes a record's state as exactly these
        # four stable words and no other.
        self.assertEqual(
            (
                record_setaside.STATE_CREATING,
                record_setaside.STATE_ACTIVE,
                record_setaside.STATE_RETIRING,
                record_setaside.STATE_RETIRED,
            ),
            ("CREATING", "ACTIVE", "RETIRING", "RETIRED"),
        )

    def test_fact_keys_and_hold_reasons_are_stable_words(self):
        self.assertEqual(
            record_setaside.FACT_KEYS,
            ("state", "git_lists_worktree", "path_exists", "has_lease"),
        )
        self.assertEqual(
            record_setaside.HOLD_REASONS,
            (
                "record_malformed",
                "state_not_retired",
                "git_still_lists_worktree",
                "path_still_exists",
                "lease_held",
            ),
        )
        self.assertEqual(
            len(set(record_setaside.HOLD_REASONS)),
            len(record_setaside.HOLD_REASONS),
        )

    def test_verdict_is_not_a_bare_boolean(self):
        verdict = record_setaside.can_set_aside(_verdict())
        self.assertIsInstance(verdict, record_setaside.SetAsideVerdict)
        self.assertIsInstance(verdict.allowed, bool)
        self.assertIsInstance(verdict.reasons, tuple)
        refused = record_setaside.can_set_aside(_verdict(has_lease=True))
        self.assertIsInstance(refused, record_setaside.SetAsideVerdict)

    def test_module_is_pure_and_imports_nothing_external(self):
        # The module performs no file, process, network or Git access and
        # imports nothing, so none of these names can appear on it and no
        # test needs to monkeypatch anything to run the rule.
        for name in (
            "os",
            "subprocess",
            "open",
            "importlib",
            "json",
            "git",
            "shutil",
            "pathlib",
        ):
            self.assertFalse(hasattr(record_setaside, name), name)


class SetAsideAllowedTests(_VerdictMixin, unittest.TestCase):
    """A record of a retired worktree that no longer exists may be set
    aside."""

    def test_retired_state_read_back_from_stored_json_may_be_set_aside(self):
        # The state is the very word the registry writes (``RETIRED``),
        # read back from stored JSON: a plain string, never the very same
        # object as the module's constant.
        record = _stored_record()
        self.assertEqual(record["state"], "RETIRED")
        self.assertIsNot(record["state"], record_setaside.STATE_RETIRED)
        self._assert_allowed(record)

    def test_fresh_in_memory_record_may_be_set_aside(self):
        self._assert_allowed(_verdict())

    def test_call_does_not_mutate_the_record(self):
        record = _verdict()
        before = copy.deepcopy(record)
        self._assert_allowed(record)
        self.assertEqual(record, before)

    def test_stored_record_round_trip_is_stable(self):
        first = self._assert_allowed(_stored_record())
        again = record_setaside.can_set_aside(
            json.loads(json.dumps(_stored_record())))
        self.assertEqual(first, again)


class OtherStatesRefusedTests(_VerdictMixin, unittest.TestCase):
    """Any other state the registry writes may not be set aside."""

    def test_creating_may_not_be_set_aside(self):
        self._assert_refused(
            _verdict(state=record_setaside.STATE_CREATING),
            ("state_not_retired",),
        )

    def test_active_may_not_be_set_aside(self):
        self._assert_refused(
            _verdict(state=record_setaside.STATE_ACTIVE),
            ("state_not_retired",),
        )

    def test_retiring_may_not_be_set_aside(self):
        self._assert_refused(
            _verdict(state=record_setaside.STATE_RETIRING),
            ("state_not_retired",),
        )

    def test_state_is_compared_by_value_not_by_substring(self):
        # The state must equal the registry's word and nothing else: a
        # lowercase or padded word is not a state the registry writes.
        for state in ("retired", "Retired", "RETIRED ", " RETIRED"):
            with self.subTest(state=state):
                self._assert_refused(
                    _verdict(state=state), ("state_not_retired",))


class FactsAgainstItRefusedTests(_VerdictMixin, unittest.TestCase):
    """Any one of the other facts against the record may not be set
    aside."""

    def test_git_still_lists_the_worktree(self):
        self._assert_refused(
            _verdict(git_lists_worktree=True),
            ("git_still_lists_worktree",),
        )

    def test_something_still_exists_at_the_path(self):
        self._assert_refused(
            _verdict(path_exists=True), ("path_still_exists",))

    def test_a_lease_is_held(self):
        self._assert_refused(_verdict(has_lease=True), ("lease_held",))

    def test_each_single_fact_fails_on_its_own_reason_only(self):
        for key in ("git_lists_worktree", "path_exists", "has_lease"):
            with self.subTest(fact=key):
                self._assert_refused(
                    _verdict(**{key: True}),
                    (_FACT_REASONS[key],),
                )

    def test_every_fact_against_the_record_carries_every_reason(self):
        # "Every reason that holds the record": when every fact is against
        # the record, the verdict carries all of them, in ``FACT_KEYS``
        # order.
        self._assert_refused(
            _verdict(
                state=record_setaside.STATE_ACTIVE,
                git_lists_worktree=True,
                path_exists=True,
                has_lease=True,
            ),
            (
                "state_not_retired",
                "git_still_lists_worktree",
                "path_still_exists",
                "lease_held",
            ),
        )


class MalformedRecordRefusedTests(_VerdictMixin, unittest.TestCase):
    """A missing, unknown or malformed fact means it may not."""

    def _assert_malformed(self, record):
        self._assert_refused(record, ("record_malformed",))

    def test_empty_record(self):
        self._assert_malformed({})

    def test_each_missing_fact(self):
        for key in record_setaside.FACT_KEYS:
            with self.subTest(missing=key):
                record = _verdict()
                del record[key]
                self._assert_malformed(record)

    def test_unknown_key(self):
        self._assert_malformed(_verdict(**{"unknown_fact": True}))
        self._assert_malformed(_verdict(**{"path": _FAKE_PATH}))

    def test_record_with_registry_path_key_is_not_the_four_facts(self):
        # A record read back with the registry's own extra keys (such as
        # the path) is not a record of exactly the four documented facts,
        # so it is refused, and its path must not leak into the verdict.
        record = dict(_stored_record(), path=_FAKE_PATH)
        self._assert_malformed(record)

    def test_missing_and_unknown_together(self):
        self._assert_malformed(
            {"state": "RETIRED", "git_lists_worktree": False, "extra": True}
        )

    def test_not_a_dict(self):
        for record in (None, True, 3.0, "RETIRED", ["RETIRED", False],
                       ("state", "RETIRED")):
            with self.subTest(record=record):
                self._assert_malformed(record)

    def test_state_not_a_string(self):
        for state in (None, 0, 1, True, False, ["RETIRED"], ("RETIRED",)):
            with self.subTest(state=state):
                self._assert_refused(
                    _verdict(state=state), ("state_not_retired",))

    def test_truthy_values_are_not_the_literal_false(self):
        for value in (True, 1, 0.1, "false", "False", ["x"], ("x",),
                      {"x": 1}):
            for key in ("git_lists_worktree", "path_exists", "has_lease"):
                with self.subTest(fact=key, value=value):
                    self._assert_refused(
                        _verdict(**{key: value}),
                        (_FACT_REASONS[key],),
                    )

    def test_falsy_values_are_not_the_literal_false(self):
        for value in (0, 0.0, "", None, [], {}):
            for key in ("git_lists_worktree", "path_exists", "has_lease"):
                with self.subTest(fact=key, value=value):
                    self._assert_refused(
                        _verdict(**{key: value}),
                        (_FACT_REASONS[key],),
                    )


class VerdictCarriesEveryReasonTests(_VerdictMixin, unittest.TestCase):
    """The answer carries every reason, as stable words, never a path."""

    def test_every_reason_in_fact_order_independent_of_key_order(self):
        # Two facts against the record: both reasons, in ``FACT_KEYS``
        # order, which does not depend on the record's key order.
        record = {
            "has_lease": True,
            "path_exists": True,
            "state": "RETIRED",
            "git_lists_worktree": False,
        }
        self._assert_refused(record, ("path_still_exists", "lease_held"))

    def test_refusing_verdict_for_each_stable_reason(self):
        expected = {
            "record_malformed": {},
            "state_not_retired": _verdict(state="ACTIVE"),
            "git_still_lists_worktree": _verdict(git_lists_worktree=True),
            "path_still_exists": _verdict(path_exists=True),
            "lease_held": _verdict(has_lease=True),
        }
        for reason, record in expected.items():
            with self.subTest(reason=reason):
                verdict = self._assert_refused(record, (reason,))
                self.assertEqual(verdict.reasons, (reason,))

    def test_allowed_verdict_carries_no_reasons(self):
        self._assert_allowed(_stored_record())

    def test_a_path_like_value_is_never_echoed(self):
        # A verdict never carries a path or any other caller-supplied
        # value: a path-like value in a fact yields the stable word only,
        # and none of the module's stable words contains a path
        # character.
        verdict = self._assert_refused(
            _verdict(state=_FAKE_PATH), ("state_not_retired",))
        self.assertNotIn(_FAKE_PATH, repr(verdict))
        for reason in record_setaside.HOLD_REASONS:
            self.assertNotIn("/", reason)
            self.assertNotIn(_FAKE_PATH, reason)

    def test_verdict_equality_and_repr_are_stable(self):
        first = record_setaside.can_set_aside(_stored_record())
        second = record_setaside.can_set_aside(
            json.loads(json.dumps(_stored_record())))
        self.assertEqual(first, second)
        self.assertEqual(repr(first), repr(second))
        refused = record_setaside.can_set_aside(_verdict(has_lease=True))
        self.assertNotEqual(first, refused)
        self.assertIn("lease_held", repr(refused))
        self.assertNotIn(_FAKE_PATH, repr(refused))
        self.assertNotIn(_FAKE_PATH, repr(first))


if __name__ == "__main__":
    unittest.main()

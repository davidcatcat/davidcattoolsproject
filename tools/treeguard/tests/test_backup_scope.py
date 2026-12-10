"""Tests for treeguard.backup_scope.

Pin how much history a worktree backup must hold, decided from plain
facts about one worktree:

* a worktree whose commit is proved published needs no history;
* a worktree whose commit is proved unpublished, with a known
  published commit below it, needs only the commits after that one;
* every other case -- missing, unknown or malformed facts included --
  needs the whole history.

These tests write nothing, start no process, and never read
credentials; every input is a plain in-memory value.
"""

import os
import sys
import unittest

try:
    from treeguard import backup_scope
except ImportError:  # running with tools/treeguard itself on sys.path
    sys.path.insert(
        0, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    from treeguard import backup_scope


# Plain commit-identity-shaped facts (synthetic, no real data).
_COMMIT = "9f2c1ab"
_OLDER_COMMIT = "4b7d0ce"


def _facts(**overrides):
    """Return a facts dict with the given values for the two fact keys."""
    facts = {
        "commit_published": False,
        "latest_published_commit": _OLDER_COMMIT,
    }
    facts.update(overrides)
    return facts


class ProvedPublishedNeedsNoHistory(unittest.TestCase):
    def test_proved_published_needs_no_history(self):
        self.assertEqual(
            backup_scope.backup_scope(_facts(commit_published=True)),
            backup_scope.BackupScope("none", None),
        )

    def test_proved_published_needs_no_history_even_if_the_other_fact_is_bad(
        self,
    ):
        # A malformed boundary cannot turn a proved-published commit
        # into a history backup; the decision is "none" either way.
        facts = _facts(commit_published=True, latest_published_commit=None)
        self.assertEqual(
            backup_scope.backup_scope(facts),
            backup_scope.BackupScope("none", None),
        )

    def test_proved_published_ignores_other_keys_in_the_facts(self):
        facts = _facts(
            commit_published=True, reason="merged upstream", extra=42
        )
        self.assertEqual(
            backup_scope.backup_scope(facts),
            backup_scope.BackupScope("none", None),
        )


class ProvedUnpublishedWithKnownBoundary(unittest.TestCase):
    def test_needs_only_the_commits_after_the_known_published_commit(self):
        facts = _facts(
            commit_published=False,
            latest_published_commit=_OLDER_COMMIT,
        )
        self.assertEqual(
            backup_scope.backup_scope(facts),
            backup_scope.BackupScope("after", _OLDER_COMMIT),
        )

    def test_the_after_scope_carries_the_boundary_commit(self):
        result = backup_scope.backup_scope(_facts())
        self.assertEqual(result.kind, "after")
        self.assertEqual(result.since, _OLDER_COMMIT)


class OtherCasesNeedTheWholeHistory(unittest.TestCase):
    def test_missing_commit_published_needs_the_whole_history(self):
        facts = {"latest_published_commit": _OLDER_COMMIT}
        self.assertEqual(
            backup_scope.backup_scope(facts),
            backup_scope.BackupScope("all", None),
        )

    def test_unknown_commit_published_needs_the_whole_history(self):
        facts = _facts(commit_published=None)
        self.assertEqual(
            backup_scope.backup_scope(facts),
            backup_scope.BackupScope("all", None),
        )

    def test_malformed_commit_published_needs_the_whole_history(self):
        for bad in ("yes", "true", "True", 1, 0, "9f2c1ab", ["true"]):
            with self.subTest(commit_published=bad):
                facts = _facts(commit_published=bad)
                self.assertEqual(
                    backup_scope.backup_scope(facts),
                    backup_scope.BackupScope("all", None),
                )

    def test_no_facts_at_all_needs_the_whole_history(self):
        self.assertEqual(
            backup_scope.backup_scope({}),
            backup_scope.BackupScope("all", None),
        )

    def test_missing_boundary_needs_the_whole_history(self):
        facts = {"commit_published": False}
        self.assertEqual(
            backup_scope.backup_scope(facts),
            backup_scope.BackupScope("all", None),
        )

    def test_unknown_boundary_needs_the_whole_history(self):
        facts = _facts(latest_published_commit=None)
        self.assertEqual(
            backup_scope.backup_scope(facts),
            backup_scope.BackupScope("all", None),
        )

    def test_malformed_boundary_needs_the_whole_history(self):
        for bad in ("", "   ", "4b7d 0ce", 1234, [_OLDER_COMMIT]):
            with self.subTest(latest_published_commit=bad):
                facts = _facts(latest_published_commit=bad)
                self.assertEqual(
                    backup_scope.backup_scope(facts),
                    backup_scope.BackupScope("all", None),
                )

    def test_facts_that_are_not_a_dict_need_the_whole_history(self):
        for bad in (None, [], "facts", ("commit_published", False)):
            with self.subTest(facts=bad):
                self.assertEqual(
                    backup_scope.backup_scope(bad),
                    backup_scope.BackupScope("all", None),
                )


class DecisionShape(unittest.TestCase):
    def test_every_decision_uses_one_of_the_documented_kinds(self):
        cases = (
            backup_scope.backup_scope(_facts(commit_published=True)),
            backup_scope.backup_scope(_facts()),
            backup_scope.backup_scope({}),
        )
        for result in cases:
            self.assertIn(result.kind, backup_scope.SCOPE_KINDS)

    def test_only_the_after_scope_carries_a_since(self):
        none_scope = backup_scope.backup_scope(_facts(commit_published=True))
        self.assertIsNone(none_scope.since)
        self.assertEqual(
            backup_scope.backup_scope(_facts()).since, _OLDER_COMMIT
        )
        self.assertIsNone(backup_scope.backup_scope({}).since)

    def test_the_facts_are_not_mutated(self):
        facts = _facts()
        snapshot = dict(facts)
        backup_scope.backup_scope(facts)
        self.assertEqual(facts, snapshot)

    def test_module_is_pure_and_imports_nothing_external(self):
        # The module never reads the process environment and imports
        # nothing (in particular nothing from the other TreeGuard
        # modules) beyond the standard-library collections module.
        for name in ("os", "subprocess", "open", "importlib"):
            self.assertFalse(hasattr(backup_scope, name), name)


if __name__ == "__main__":
    unittest.main()

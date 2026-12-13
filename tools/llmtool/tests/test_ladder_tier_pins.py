"""Rule pins for spec_preflight.ladder_tier (Issue #3400).

Each test names one rule from the ladder_tier docstring and body. Entries are
synthetic and ordered oldest first. LADDER_MAX_TIER is read from the module so
the pins move with a tier change instead of hard-coding six.
"""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "spec_preflight.py"
sys.path.insert(0, str(ROOT))

SPEC = importlib.util.spec_from_file_location("spec_preflight_ladder_pins", SCRIPT)
spec_preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(spec_preflight)

ladder_tier = spec_preflight.ladder_tier
MAX_TIER = spec_preflight.LADDER_MAX_TIER


class LadderTierRuleTests(unittest.TestCase):
    """One test per ladder_tier rule; entries are synthetic and oldest first."""

    @staticmethod
    def row(tier, outcome, attempts=1, **extra):
        entry = {"tier": tier, "outcome": outcome, "attempts": attempts}
        entry.update(extra)
        return entry

    @staticmethod
    def promotion_rows(start=1, end=None):
        """Rows that walk the tier from start to end with three first-try SOLVEDs."""
        end = MAX_TIER if end is None else end
        rows = []
        for tier in range(start, end):
            rows.extend(LadderTierRuleTests.row(tier, "SOLVED") for _ in range(3))
        return rows

    def test_promotion_after_three_first_try_solved_never_above_max_tier(self):
        rows = self.promotion_rows()
        self.assertEqual(ladder_tier(rows), (MAX_TIER, 0, False))
        rows.extend(self.row(MAX_TIER, "SOLVED") for _ in range(3 * MAX_TIER))
        self.assertEqual(ladder_tier(rows)[0], MAX_TIER)

    def test_three_first_try_solved_at_tier_six_promote_to_seven_and_stop(self):
        rows = self.promotion_rows(end=6)
        rows.extend(self.row(6, "SOLVED") for _ in range(3))
        self.assertEqual(ladder_tier(rows), (7, 0, False))
        rows.extend(self.row(7, "SOLVED") for _ in range(3))
        self.assertEqual(ladder_tier(rows)[0], 7)

    def test_demotion_after_two_failed_never_below_one(self):
        rows = self.promotion_rows(end=2)
        rows.extend(self.row(2, "FAILED") for _ in range(2))
        self.assertEqual(ladder_tier(rows), (1, 0, False))
        rows.extend(self.row(1, "FAILED") for _ in range(2 * MAX_TIER))
        self.assertEqual(ladder_tier(rows), (1, 0, False))

    def test_unavailable_neither_counts_nor_breaks_a_streak(self):
        rows = [
            self.row(1, "SOLVED"),
            self.row(1, "SOLVED"),
            self.row(1, "UNAVAILABLE"),
            self.row(1, "SOLVED"),
        ]
        self.assertEqual(ladder_tier(rows), (2, 0, False))

    def test_non_first_try_solved_or_other_outcome_resets_the_streak(self):
        rows = [self.row(1, "SOLVED"), self.row(1, "SOLVED")]
        rows.append(self.row(1, "SOLVED", attempts=2))
        rows.append(self.row(1, "SOLVED"))
        self.assertEqual(ladder_tier(rows), (1, 1, False))

        rows = [self.row(1, "SOLVED"), self.row(1, "SOLVED")]
        rows.append(self.row(1, "BLOCKED"))
        rows.append(self.row(1, "SOLVED"))
        self.assertEqual(ladder_tier(rows), (1, 1, False))

    def test_only_rows_at_the_current_tier_count(self):
        rows = [self.row(2, "SOLVED") for _ in range(3)]
        rows.extend(self.row(3, "SOLVED") for _ in range(3))
        rows.append(self.row(1, "SOLVED"))
        self.assertEqual(ladder_tier(rows), (1, 1, False))

    def test_correction_and_note_rows_are_ignored(self):
        rows = [self.row(1, "SOLVED"), self.row(1, "SOLVED")]
        rows.extend(
            self.row(1, "SOLVED", kind=kind)
            for kind in ("CORRECTION extra", "note")
        )
        self.assertEqual(ladder_tier(rows), (1, 2, False))

    def test_newest_real_row_per_task_replaces_earlier_rows(self):
        # t1's newest row is FAILED, so its two older SOLVED rows must not count.
        rows = [
            self.row(1, "SOLVED", task="t1"),
            self.row(1, "SOLVED", task="t1"),
            self.row(1, "FAILED", task="t1"),
            self.row(1, "SOLVED", task="t2"),
            self.row(1, "SOLVED", task="t3"),
        ]
        self.assertEqual(ladder_tier(rows), (1, 2, False))

    def test_route_counts_only_matching_tiered_rows_and_no_route_counts_int_tiers(self):
        self.assertEqual(ladder_tier([self.row(1, "SOLVED")] * 3), (2, 0, False))
        self.assertEqual(
            ladder_tier([self.row(1, "SOLVED")] * 3, route="gw-agent"),
            (1, 0, False),
        )
        self.assertEqual(
            ladder_tier([self.row("gw-agent-1", "SOLVED")] * 3),
            (1, 0, False),
        )
        self.assertEqual(
            ladder_tier([self.row("gw-agent-1", "SOLVED")] * 3, route="gw-agent"),
            (2, 0, False),
        )
        self.assertEqual(
            ladder_tier(
                [
                    self.row("gw-agent-x", "SOLVED"),
                    self.row("gw-agent-", "SOLVED"),
                    self.row("other-1", "SOLVED"),
                ],
                route="gw-agent",
            ),
            (1, 0, False),
        )

    def test_non_dict_entries_are_ignored(self):
        rows = ["not a row", None, 7, self.row(1, "SOLVED"), self.row(1, "SOLVED")]
        self.assertEqual(ladder_tier(rows), (1, 2, False))

    def test_stable_is_true_only_at_max_tier_with_streak_of_three(self):
        below = self.promotion_rows(end=2) + [self.row(2, "SOLVED")] * 2
        self.assertEqual(ladder_tier(below), (2, 2, False))

        rows = self.promotion_rows()
        rows.extend(self.row(MAX_TIER, "SOLVED") for _ in range(2))
        self.assertEqual(ladder_tier(rows), (MAX_TIER, 2, False))
        rows.append(self.row(MAX_TIER, "SOLVED"))
        self.assertEqual(ladder_tier(rows), (MAX_TIER, 3, True))


if __name__ == "__main__":
    unittest.main()

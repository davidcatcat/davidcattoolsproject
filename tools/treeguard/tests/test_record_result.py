"""Unit tests for TreeGuard R4 pure record-result decision."""

from pathlib import Path
import sys
import unittest

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from treeguard.record_result import (  # noqa: E402
    REASON_ANCESTRY_UNKNOWN,
    REASON_INVALID_FACT_TYPE,
    REASON_INVALID_SHA,
    REASON_LEASE_GENERATION_MISMATCH,
    REASON_LEASE_HOLDER_MISMATCH,
    REASON_MISSING_FACT,
    REASON_NOT_DESCENDANT,
    REASON_NO_LEASE_RECORDED,
    REASON_ORDER,
    REQUIRED_FACT_KEYS,
    RecordResultDecision,
    decide_record_result,
)

_SHA40_BASE = "a" * 40
_SHA40_HEAD = "b" * 40
_SHA64_BASE = "0123456789abcdef" * 4
_SHA64_HEAD = "fedcba9876543210" * 4


def _valid_facts(**overrides):
    facts = {
        "base_sha": _SHA40_BASE,
        "new_head_sha": _SHA40_HEAD,
        "descends_from_base": True,
        "lease_holder_token": "holder-alpha",
        "lease_generation": 3,
        "caller_token": "holder-alpha",
        "caller_generation": 3,
    }
    facts.update(overrides)
    return facts


class RecordResultDecisionTests(unittest.TestCase):
    def test_allows_valid_40_char_sha_case(self):
        decision = decide_record_result(_valid_facts())
        self.assertIsInstance(decision, RecordResultDecision)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reasons, [])

    def test_allows_valid_64_char_sha_case(self):
        decision = decide_record_result(
            _valid_facts(base_sha=_SHA64_BASE, new_head_sha=_SHA64_HEAD)
        )
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reasons, [])

    def test_reason_constants_are_upper_case_and_ordered(self):
        self.assertEqual(len(REASON_ORDER), len(set(REASON_ORDER)))
        for reason in REASON_ORDER:
            self.assertEqual(reason, reason.upper())
            self.assertTrue(reason)

    def test_not_descendant_refused(self):
        decision = decide_record_result(_valid_facts(descends_from_base=False))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, [REASON_NOT_DESCENDANT])

    def test_ancestry_unknown_refused(self):
        decision = decide_record_result(_valid_facts(descends_from_base=None))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, [REASON_ANCESTRY_UNKNOWN])

    def test_no_lease_recorded_refused(self):
        for overrides in (
            {"lease_holder_token": None, "lease_generation": None},
            {"lease_holder_token": None},
            {"lease_generation": None},
        ):
            with self.subTest(overrides=overrides):
                decision = decide_record_result(_valid_facts(**overrides))
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reasons, [REASON_NO_LEASE_RECORDED])

    def test_caller_token_mismatch_refused(self):
        decision = decide_record_result(_valid_facts(caller_token="holder-beta"))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, [REASON_LEASE_HOLDER_MISMATCH])

    def test_caller_generation_mismatch_refused(self):
        decision = decide_record_result(_valid_facts(caller_generation=4))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, [REASON_LEASE_GENERATION_MISMATCH])

    def test_invalid_sha_refused(self):
        bad_shas = (
            "",
            "a" * 39,
            "a" * 41,
            "a" * 63,
            "a" * 65,
            "A" * 40,
            "g" * 40,
            "0123456789abcdef" * 3 + "0123456789abcdeG",
        )
        for key in ("base_sha", "new_head_sha"):
            for bad_sha in bad_shas:
                with self.subTest(key=key, bad_sha=bad_sha):
                    decision = decide_record_result(_valid_facts(**{key: bad_sha}))
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.reasons, [REASON_INVALID_SHA])

    def test_all_applicable_reasons_returned_together_in_fixed_order(self):
        decision = decide_record_result(
            _valid_facts(
                base_sha="not-a-sha",
                descends_from_base=False,
                caller_token="holder-beta",
                caller_generation=99,
            )
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            [
                REASON_INVALID_SHA,
                REASON_NOT_DESCENDANT,
                REASON_LEASE_HOLDER_MISMATCH,
                REASON_LEASE_GENERATION_MISMATCH,
            ],
        )

    def test_missing_fact_refused_and_combined_with_other_reasons(self):
        for key in REQUIRED_FACT_KEYS:
            with self.subTest(missing_key=key):
                facts = _valid_facts()
                del facts[key]
                decision = decide_record_result(facts)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reasons, [REASON_MISSING_FACT])

        combined = _valid_facts(new_head_sha="bad", descends_from_base=None)
        del combined["caller_token"]
        decision = decide_record_result(combined)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            [
                REASON_MISSING_FACT,
                REASON_INVALID_SHA,
                REASON_ANCESTRY_UNKNOWN,
            ],
        )

    def test_wrong_fact_types_refused(self):
        for non_mapping in (None, [], "facts", 42):
            with self.subTest(non_mapping=non_mapping):
                decision = decide_record_result(non_mapping)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reasons, [REASON_INVALID_FACT_TYPE])

        bad_typed_values = (
            ("base_sha", 123),
            ("new_head_sha", None),
            ("descends_from_base", "true"),
            ("descends_from_base", 1),
            ("lease_holder_token", 123),
            ("lease_holder_token", ""),
            ("lease_holder_token", "   "),
            ("lease_generation", True),
            ("lease_generation", "3"),
            ("caller_token", None),
            ("caller_token", ""),
            ("caller_token", 999),
            ("caller_generation", False),
            ("caller_generation", "3"),
        )
        for key, bad_val in bad_typed_values:
            with self.subTest(key=key, bad_val=bad_val):
                decision = decide_record_result(_valid_facts(**{key: bad_val}))
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reasons, [REASON_INVALID_FACT_TYPE])


if __name__ == "__main__":
    unittest.main()

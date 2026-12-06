"""R7 - Rebind pure-decision tests (issue #2787 slice).

Found by standard-library ``unittest`` discovery of this directory without
any package marker file.  Uses only the standard library and only synthetic
identity values; the rebind decision is pure, so no screen function is
involved and none is mocked or patched.  No test creates any file or
directory: the module under test has no side effects, so nothing is made in
the source tree or in the home directory.
"""
import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent))

from treeguard.rebind import (  # noqa: E402
    REBIND_FACTS,
    REBIND_REASON_ORDER,
    RebindDecision,
    decide_rebind,
)


def make_identity(**overrides):
    """A synthetic well-formed worktree identity."""
    identity = {
        'real_path': '/home/dev/projects/alpha',
        'device': 517,
        'inode': 42,
        'owner_uid': 1000,
        'mode': 0o755,
        'branch': 'main',
        'HEAD': 'a1b2c3d4e5f6071829304152637485960ab12cd3',
    }
    identity.update(overrides)
    return identity


class RebindPositiveTests(unittest.TestCase):
    def test_rebind_allowed_when_only_device_differs(self):
        recorded = make_identity(device=517)
        observed = make_identity(device=623)
        decision = decide_rebind(recorded, observed)
        self.assertIsInstance(decision, RebindDecision)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(decision.new_identity, observed)
        self.assertNotEqual(decision.new_identity, recorded)
        self.assertEqual(decision.audit['action'], 'rebind')
        self.assertEqual(decision.audit['old_device'], 517)
        self.assertEqual(decision.audit['new_device'], 623)

    def test_rebind_allowed_on_every_fact_shape(self):
        # Real path, inode, owner uid, mode, branch and HEAD all equal,
        # device changed: allowed.  (Positive case.)
        decision = decide_rebind(make_identity(), make_identity(device=623))
        self.assertTrue(decision.allowed)

    def test_new_identity_is_a_copy_not_the_observed_mapping(self):
        observed = make_identity(device=623)
        decision = decide_rebind(make_identity(), observed)
        observed['branch'] = 'rogue'
        self.assertEqual(decision.new_identity['branch'], 'main')


class RebindDeviceUnchangedTests(unittest.TestCase):
    def test_equal_device_is_not_a_rebind(self):
        recorded = make_identity(device=517)
        observed = make_identity(device=517)
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, ('REBIND_DEVICE_UNCHANGED',))
        self.assertIsNone(decision.new_identity)
        self.assertIsNone(decision.audit)

    def test_equal_device_with_other_fact_changes_lists_all(self):
        recorded = make_identity(device=517)
        observed = make_identity(device=517, branch='trunk', inode=43)
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons,
                         ('REBIND_DEVICE_UNCHANGED',
                          'REBIND_INODE_MISMATCH',
                          'REBIND_BRANCH_MISMATCH'))
        self.assertIsNone(decision.new_identity)


class RebindMismatchTests(unittest.TestCase):
    def test_each_differing_fact_produces_its_own_reason(self):
        recorded = make_identity(device=517)
        observed = make_identity(
            real_path='/home/dev/other', device=623, inode=43, owner_uid=1001,
            mode=0o700, branch='trunk', HEAD='deadbeef00000000000000000000000000000000')
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_REAL_PATH_MISMATCH',
             'REBIND_INODE_MISMATCH',
             'REBIND_OWNER_UID_MISMATCH',
             'REBIND_MODE_MISMATCH',
             'REBIND_BRANCH_MISMATCH',
             'REBIND_HEAD_MISMATCH'))
        self.assertIsNone(decision.new_identity)

    def test_all_applicable_reasons_together_not_only_first(self):
        recorded = make_identity()
        observed = make_identity(device=623, inode=43, HEAD='beefcafe')
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons,
                         ('REBIND_INODE_MISMATCH', 'REBIND_HEAD_MISMATCH'))

    def test_reasons_follow_the_documented_fact_order(self):
        recorded = make_identity()
        observed = make_identity(
            device=623, branch='trunk', real_path='/x', owner_uid=1, mode=1,
            inode=1, HEAD='h')
        decision = decide_rebind(recorded, observed)
        for index, reason in enumerate(decision.reasons):
            if index == 0:
                continue  # only mismatches, no device-unchanged here
            self.assertGreater(
                REBIND_REASON_ORDER.index(reason),
                REBIND_REASON_ORDER.index(decision.reasons[index - 1]))


class RebindMissingAndTypeTests(unittest.TestCase):
    def test_missing_recorded_fact_is_a_refusal_with_its_own_reason(self):
        recorded = make_identity()
        del recorded['inode']
        decision = decide_rebind(recorded, make_identity())
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, ('REBIND_RECORDED_MISSING_INODE',))
        self.assertIsNone(decision.new_identity)

    def test_missing_observed_fact_is_a_refusal_with_its_own_reason(self):
        observed = make_identity(device=623)
        del observed['HEAD']
        decision = decide_rebind(make_identity(), observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, ('REBIND_OBSERVED_MISSING_HEAD',))

    def test_missing_facts_on_both_sides_all_reported(self):
        recorded = make_identity()
        observed = make_identity()
        del recorded['mode']
        del observed['branch']
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_RECORDED_MISSING_MODE', 'REBIND_OBSERVED_MISSING_BRANCH'))

    def test_wrong_type_recorded_fact_is_a_refusal_with_its_own_reason(self):
        recorded = make_identity(mode='755')
        decision = decide_rebind(recorded, make_identity())
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons,
                         ('REBIND_RECORDED_WRONG_TYPE_MODE',))

    def test_wrong_type_observed_fact_is_a_refusal_with_its_own_reason(self):
        observed = make_identity(device=623, branch=42)
        decision = decide_rebind(make_identity(), observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons,
                         ('REBIND_OBSERVED_WRONG_TYPE_BRANCH',))

    def test_bool_device_is_a_wrong_type_never_a_pass(self):
        recorded = make_identity(device=True)
        decision = decide_rebind(recorded, make_identity(device=517))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons,
                         ('REBIND_RECORDED_WRONG_TYPE_DEVICE',))

    def test_missing_never_passes_even_if_device_differs(self):
        recorded = make_identity(device=517)
        observed = make_identity(device=623)
        del observed['real_path']
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertNotIn('REBIND_DEVICE_UNCHANGED', decision.reasons)
        self.assertIsNone(decision.new_identity)


class RebindNonMappingTests(unittest.TestCase):
    def test_non_mapping_arguments_are_refused(self):
        for recorded, observed in ((None, make_identity()),
                                   (make_identity(), None),
                                   (object(), object()),
                                   (['a'], {'a': 1})):
            with self.subTest(recorded=recorded, observed=observed):
                decision = decide_rebind(recorded, observed)
                self.assertFalse(decision.allowed)
                expected = []
                if not isinstance(recorded, dict):
                    expected.append('RECORDED_NOT_MAPPING')
                if not isinstance(observed, dict):
                    expected.append('OBSERVED_NOT_MAPPING')
                self.assertEqual(decision.reasons, tuple(expected))
                self.assertIsNone(decision.new_identity)
                self.assertIsNone(decision.audit)

    def test_non_mapping_reasons_are_in_the_documented_order(self):
        decision = decide_rebind(42, ())
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons, ('RECORDED_NOT_MAPPING', 'OBSERVED_NOT_MAPPING'))


class RebindReasonCatalogTests(unittest.TestCase):
    def test_every_reason_is_stable_upper_case(self):
        for reason in REBIND_REASON_ORDER:
            self.assertIsInstance(reason, str)
            self.assertEqual(reason, reason.upper())
        self.assertEqual(len(set(REBIND_REASON_ORDER)), len(REBIND_REASON_ORDER))

    def test_every_fact_has_a_refusal_reason_for_each_side(self):
        for fact in REBIND_FACTS:
            key = fact.upper()
            if fact == 'device':
                # A differing device value is the rebind itself; the
                # device's own refusal reason is the equal-value reason.
                self.assertIn('REBIND_DEVICE_UNCHANGED', REBIND_REASON_ORDER)
            else:
                self.assertIn('REBIND_' + key + '_MISMATCH',
                              REBIND_REASON_ORDER)
            self.assertIn('REBIND_RECORDED_MISSING_' + key,
                          REBIND_REASON_ORDER)
            self.assertIn('REBIND_RECORDED_WRONG_TYPE_' + key,
                          REBIND_REASON_ORDER)
            self.assertIn('REBIND_OBSERVED_MISSING_' + key,
                          REBIND_REASON_ORDER)
            self.assertIn('REBIND_OBSERVED_WRONG_TYPE_' + key,
                          REBIND_REASON_ORDER)

    def test_facts_are_in_the_documented_order(self):
        self.assertEqual(REBIND_FACTS,
                         ('real_path', 'device', 'inode', 'owner_uid',
                          'mode', 'branch', 'HEAD'))


if __name__ == '__main__':
    unittest.main()

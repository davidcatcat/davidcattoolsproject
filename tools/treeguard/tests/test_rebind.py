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
from collections import OrderedDict
from collections.abc import Mapping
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
        decision = decide_rebind(recorded, make_identity(device=623))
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
        observed = make_identity(device=623)
        del recorded['mode']
        del observed['branch']
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_RECORDED_MISSING_MODE', 'REBIND_OBSERVED_MISSING_BRANCH'))

    def test_wrong_type_recorded_fact_is_a_refusal_with_its_own_reason(self):
        recorded = make_identity(mode='755')
        decision = decide_rebind(recorded, make_identity(device=623))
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


class RebindMixedInvalidOrderTests(unittest.TestCase):
    """Mixed missing and wrong-type facts (F1/A1): every applicable reason
    is returned together, always in the documented catalog order."""

    def test_missing_before_wrong_type_when_both_apply(self):
        # recorded: real_path missing AND device wrong-typed.
        recorded = make_identity(device='517')
        del recorded['real_path']
        observed = make_identity(device=623)
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_RECORDED_MISSING_REAL_PATH',
             'REBIND_RECORDED_WRONG_TYPE_DEVICE'))
        self.assertIsNone(decision.new_identity)
        self.assertIsNone(decision.audit)

    def test_wrong_type_and_missing_do_not_swap_positions(self):
        # The mirrored case that must not reverse the documented order:
        # recorded real_path wrong-typed, recorded device missing.
        recorded = make_identity(real_path=12345)
        del recorded['device']
        observed = make_identity()
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_RECORDED_MISSING_DEVICE',
             'REBIND_RECORDED_WRONG_TYPE_REAL_PATH'))

    def test_mixed_invalid_reasons_stay_in_documented_order(self):
        # Broad mix on both sides: recorded missing branch and wrong-typed
        # inode; observed missing HEAD and wrong-typed mode.  All four
        # reasons are returned together, in the documented group order
        # (recorded missing, recorded wrong type, observed missing,
        # observed wrong type), each group in REBIND_FACTS order.
        recorded = make_identity(inode='42', device=517)
        del recorded['branch']
        observed = make_identity(mode='755', device=623)
        del observed['HEAD']
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_RECORDED_MISSING_BRANCH',
             'REBIND_RECORDED_WRONG_TYPE_INODE',
             'REBIND_OBSERVED_MISSING_HEAD',
             'REBIND_OBSERVED_WRONG_TYPE_MODE'))
        # Every reason must appear in strictly increasing catalog position.
        positions = [REBIND_REASON_ORDER.index(r) for r in decision.reasons]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(len(set(positions)), len(positions))

    def test_mixed_invalid_never_passes_even_if_device_differs(self):
        recorded = make_identity(device=517)
        observed = make_identity(device=623, owner_uid='root')
        del observed['real_path']
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_OBSERVED_MISSING_REAL_PATH',
             'REBIND_OBSERVED_WRONG_TYPE_OWNER_UID'))
        self.assertIsNone(decision.new_identity)


class RebindNoSuppressionTests(unittest.TestCase):
    """F2/A2: a missing or wrong-type fact on either side must not hide the
    reasons of the other facts; mismatches between well-formed facts are
    still reported and the result stays a refusal."""

    def test_malformed_fact_does_not_suppress_other_mismatches(self):
        # real_path differs (well-typed on both sides) while observed inode
        # is missing: the real-path mismatch is still reported.
        recorded = make_identity(device=517)
        observed = make_identity(real_path='/elsewhere', device=623)
        del observed['inode']
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_REAL_PATH_MISMATCH',
             'REBIND_OBSERVED_MISSING_INODE'))
        self.assertIsNone(decision.new_identity)

    def test_unchanged_device_still_reported_when_another_fact_malformed(self):
        recorded = make_identity(device=517)
        observed = make_identity(device=517, branch='trunk')
        del observed['HEAD']
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_DEVICE_UNCHANGED',
             'REBIND_BRANCH_MISMATCH',
             'REBIND_OBSERVED_MISSING_HEAD'))

    def test_wrong_type_on_one_side_keeps_other_fact_mismatches(self):
        # observed inode has the wrong type; mode and branch both differ and
        # are well-typed on both sides, so both mismatches are still
        # reported together with the wrong-type reason.
        recorded = make_identity(device=517)
        observed = make_identity(device=623, inode='42',
                                 mode=0o700, branch='trunk')
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_MODE_MISMATCH',
             'REBIND_BRANCH_MISMATCH',
             'REBIND_OBSERVED_WRONG_TYPE_INODE'))

    def test_malformed_and_mismatch_reasons_all_in_documented_order(self):
        # recorded: real_path wrong-typed, inode missing, device
        # wrong-typed (so the device itself is not comparable);
        # observed: mode and HEAD differ.  Every reason that applies is
        # returned, mismatch reasons first, then the malformed-fact
        # groups in the documented order.
        recorded = make_identity(real_path=999)
        recorded['device'] = '517'
        del recorded['inode']
        observed = make_identity(device=623, mode=0o700,
                                 HEAD='beefcafe00000000000000000000000000000000')
        decision = decide_rebind(recorded, observed)
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            ('REBIND_MODE_MISMATCH',
             'REBIND_HEAD_MISMATCH',
             'REBIND_RECORDED_MISSING_INODE',
             'REBIND_RECORDED_WRONG_TYPE_REAL_PATH',
             'REBIND_RECORDED_WRONG_TYPE_DEVICE'))
        self.assertIsNone(decision.new_identity)
        self.assertIsNone(decision.audit)


class _FrozenMapping(Mapping):
    """A minimal, explicit non-dict mapping so the tests never rely on
    ``defaultdict`` construction quirks."""

    def __init__(self, values):
        self._values = dict(values)

    def __getitem__(self, key):
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


class RebindMappingArgumentTests(unittest.TestCase):
    """F3: the accepted arguments are mappings, not only ``dict``: a valid
    non-dict mapping is processed, and a non-mapping argument is still
    refused with its own reason."""

    def test_orderdict_and_frozen_mapping_are_accepted_mappings(self):
        recorded = OrderedDict(make_identity())
        observed = _FrozenMapping(make_identity(device=623))
        decision = decide_rebind(recorded, observed)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(decision.new_identity,
                         dict(make_identity(device=623)))
        self.assertEqual(decision.audit['old_device'], 517)
        self.assertEqual(decision.audit['new_device'], 623)

    def test_non_dict_mapping_refusals_use_per_fact_reasons(self):
        recorded = OrderedDict(make_identity())
        del recorded['HEAD']
        decision = decide_rebind(recorded, make_identity(device=623))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, ('REBIND_RECORDED_MISSING_HEAD',))

    def test_non_mapping_tuple_is_refused_like_the_other_non_mappings(self):
        decision = decide_rebind((1, 2), make_identity())
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, ('RECORDED_NOT_MAPPING',))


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
                if not isinstance(recorded, Mapping):
                    expected.append('RECORDED_NOT_MAPPING')
                if not isinstance(observed, Mapping):
                    expected.append('OBSERVED_NOT_MAPPING')
                self.assertEqual(decision.reasons, tuple(expected))
                self.assertIsNone(decision.new_identity)
                self.assertIsNone(decision.audit)

    def test_non_mapping_reasons_are_in_the_documented_order(self):
        decision = decide_rebind(42, ())
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons, ('RECORDED_NOT_MAPPING', 'OBSERVED_NOT_MAPPING'))


class RebindMovedComputerTests(unittest.TestCase):
    def test_new_device_and_inode_are_allowed_only_when_moved(self):
        observed = make_identity(device=623, inode=43)
        self.assertEqual(decide_rebind(make_identity(), observed).reasons,
                         ('REBIND_INODE_MISMATCH',))
        decision = decide_rebind(make_identity(), observed, moved=True)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.new_identity['inode'], 43)
        self.assertEqual((decision.audit['old_inode'], decision.audit['new_inode']), (42, 43))

    def test_every_other_fact_still_refuses(self):
        same_disk = make_identity(inode=43)
        self.assertEqual(decide_rebind(make_identity(), same_disk, moved=True).reasons,
                         ('REBIND_DEVICE_UNCHANGED',))
        observed = make_identity(device=623, inode=43, real_path='/other', owner_uid=1,
                                 mode=1, branch='other', HEAD='other')
        self.assertEqual(decide_rebind(make_identity(), observed, moved=True).reasons, (
            'REBIND_REAL_PATH_MISMATCH', 'REBIND_OWNER_UID_MISMATCH',
            'REBIND_MODE_MISMATCH', 'REBIND_BRANCH_MISMATCH', 'REBIND_HEAD_MISMATCH'))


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

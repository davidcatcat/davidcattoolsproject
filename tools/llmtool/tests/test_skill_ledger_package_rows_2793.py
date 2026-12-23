"""#2793: skill_ledger reads pins and receipts that name an installed package.

Nothing writes a package row yet, so the rows are put in with the ledger's own
append function. Test data rule (Owner #763 A): every value is a made-up,
non-secret label or a repeated hex digit. The ledger home is a private
temporary directory injected through skill_ledger._path; the main read and the
card build are patched, so no Git, network or provider is used.
"""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import own_repository_cards, skill_ledger, skill_manifest

ROUTE = 'claude-developer'
COMMIT = '1' * 40
VERSION = '1.2.3+build-4'
DIGEST = 'd' * 64
PIN_ID = 'e' * 32
PREFIX = 'fixed role-card prefix used by package row tests\n'
PREFIX_DIGEST = hashlib.sha256(PREFIX.encode('utf-8')).hexdigest()
CARDS = [{'path': 'cards/developer.md', 'sha256': 'a' * 64}]
BINDING = {
    'task_id': 'task-a', 'run_id': 'run-a', 'session_id': 'session-a',
    'agent_id': 'agent-a', 'role': 'developer', 'provider': 'claude',
    'model': 'model-a', 'repo': 'repo-a', 'head': 'head-a',
    'manifest_sha256': PREFIX_DIGEST,
}
COMMIT_FORM = {'base_commit': COMMIT}
PACKAGE_FORM = {'package_version': VERSION, 'package_digest': DIGEST}
BAD_FORMS = {
    'none': {},
    'both': {**COMMIT_FORM, **PACKAGE_FORM},
    'commit and version': {**COMMIT_FORM, 'package_version': VERSION},
    'commit and empty digest': {**COMMIT_FORM, 'package_digest': ''},
    'package and empty commit': {**PACKAGE_FORM, 'base_commit': None},
    'version only': {'package_version': VERSION},
    'digest only': {'package_digest': DIGEST},
    'bad commit': {'base_commit': 'A' * 40},
    'upper-case digest': {**PACKAGE_FORM, 'package_digest': 'D' * 64},
    'short digest': {**PACKAGE_FORM, 'package_digest': 'd' * 63},
    'digest not text': {**PACKAGE_FORM, 'package_digest': 7},
    'empty version': {**PACKAGE_FORM, 'package_version': ''},
    'version not text': {**PACKAGE_FORM, 'package_version': ['1']},
    'version first character': {**PACKAGE_FORM, 'package_version': '.1'},
    'version character': {**PACKAGE_FORM, 'package_version': '1_0'},
    'version line end': {**PACKAGE_FORM, 'package_version': '1.0\n'},
    'version not ASCII': {**PACKAGE_FORM, 'package_version': '1.١'},
    'long version': {**PACKAGE_FORM, 'package_version': '1' * 129},
}


def unverified(reason):
    return {'status': 'UNVERIFIED', 'reason': reason}


class PackageRowsTest(unittest.TestCase):

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.homes = 0
        self.main = mock.Mock(return_value=COMMIT)
        self.build = mock.Mock(side_effect=self._build)
        for target, name, value in (
                (skill_ledger, '_path', lambda: self.path),
                (own_repository_cards, 'read_card_main_sha', self.main),
                (own_repository_cards, 'resolve_card_root', lambda root: root),
                (skill_manifest, 'role_card_routes', lambda: frozenset((ROUTE,))),
                (skill_manifest, 'build_role_cards', self.build),
                (skill_manifest, 'role_card_prefix', lambda built: PREFIX)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.fresh()

    @staticmethod
    def _build(repo_root, base_commit, route, *, main_ref):
        return {'route': route, 'commit': base_commit, 'cards': CARDS,
                'cards_sha256': 'c' * 64, 'prefix_size': len(PREFIX)}

    def fresh(self):
        self.homes += 1
        home = self.root / 'ledger-{}'.format(self.homes)
        home.mkdir()
        os.chmod(home, 0o700)
        self.path = home / 'skill-ledger.jsonl'

    def add_pin(self, form, run_id='run-a'):
        skill_ledger._append_new({
            'schema_version': skill_ledger.SCHEMA_VERSION,
            'entry_type': skill_ledger.DISPATCH_PIN, 'receipt_id': PIN_ID,
            'status': 'PINNED', 'created_at': skill_ledger._now_text(),
            'task_id': 'task-a', 'run_id': run_id, 'route': ROUTE, **form})

    def add_receipt(self, form, **changes):
        value = skill_ledger._stamped(
            {**BINDING, 'evidence_level': skill_ledger.CONTROLLER_DELIVERED}, 86400)
        value.update(route=ROUTE, pin_id=PIN_ID, cards=CARDS,
                     cards_sha256='c' * 64, prefix_size=len(PREFIX), **form)
        value.update(changes)
        return skill_ledger._append_new(value)

    def add_prepared(self, form):
        receipt_id = 'b' * 32
        return self.add_receipt(form, entry_type=skill_ledger.CARD_PREPARED,
                                evidence_level='UNVERIFIED',
                                receipt_id=receipt_id, prepared_id=receipt_id)

    def status(self, run_id='run-a'):
        return skill_ledger.run_delivery_status('task-a', run_id, ROUTE)

    def check(self):
        return skill_ledger.check(*(BINDING[key] for key in skill_ledger._BINDING_FIELDS))

    def assert_refused(self, code, call):
        """The call fails with code, reads no main or card and writes nothing."""
        before = self.path.read_bytes()
        self.main.reset_mock()
        self.build.reset_mock()
        with self.assertRaises(skill_ledger.SkillLedgerError) as caught:
            call()
        self.assertEqual(caught.exception.skill_ledger_code, code)
        self.assertEqual(self.path.read_bytes(), before)
        self.main.assert_not_called()
        self.build.assert_not_called()

    def record(self, **changes):
        return skill_ledger.record_card_delivery(
            {**BINDING, 'route': ROUTE, **changes}, repo_root='repo-root')

    def prepare(self, **changes):
        return skill_ledger.prepare_card_delivery(
            {**BINDING, 'route': ROUTE, **changes}, 'repo-root')

    # --- readers --------------------------------------------------------------

    def test_package_pin_with_its_own_receipt_is_verified(self):
        for version in (VERSION, '1', 'v' * 128):
            with self.subTest(version=version):
                self.fresh()
                form = {**PACKAGE_FORM, 'package_version': version}
                self.add_pin(form)
                self.assertEqual(self.status(),
                                 unverified('SKILL_DELIVERY_RECEIPT_MISSING'))
                receipt_id = self.add_receipt(form)
                self.assertEqual(self.status(), {
                    'status': 'VERIFIED', 'reason': None, 'receipt_id': receipt_id})
                self.assertEqual(self.check()['status'], 'VERIFIED')

    def test_receipt_that_does_not_fit_its_pin_is_refused(self):
        cases = {
            'other version': (PACKAGE_FORM, {**PACKAGE_FORM, 'package_version': '9'}, {}),
            'other digest': (PACKAGE_FORM, {**PACKAGE_FORM, 'package_digest': 'f' * 64}, {}),
            'other pin id': (PACKAGE_FORM, PACKAGE_FORM, {'pin_id': 'f' * 32}),
            'commit receipt': (PACKAGE_FORM, COMMIT_FORM, {}),
            'package receipt': (COMMIT_FORM, PACKAGE_FORM, {}),
        }
        for label, (pin, receipt, changes) in cases.items():
            with self.subTest(case=label):
                self.fresh()
                self.add_pin(pin)
                self.add_receipt(receipt, **changes)
                self.assertEqual(self.status(), unverified('SKILL_DELIVERY_PIN_MISMATCH'))
                self.assertEqual(self.check(), unverified('PIN_MISMATCH'))

    def test_pin_without_a_good_form_is_unreadable_for_that_run_only(self):
        for label, form in BAD_FORMS.items():
            with self.subTest(case=label):
                self.fresh()
                self.add_pin(form)
                self.add_receipt(form)
                self.add_pin(PACKAGE_FORM, run_id='run-b')
                self.assertEqual(self.status(),
                                 unverified('SKILL_DELIVERY_LEDGER_UNREADABLE'))
                self.assertEqual(self.status('run-b'),
                                 unverified('SKILL_DELIVERY_RECEIPT_MISSING'))
                self.assertEqual(self.check(), unverified('PIN_MISMATCH'))
                for call in (lambda: skill_ledger.pin_dispatch('task-a', 'run-a', ROUTE),
                             self.record, self.prepare):
                    self.assert_refused('PIN_INVALID', call)

    def test_receipt_without_a_good_form_is_never_evidence(self):
        for pin in (COMMIT_FORM, PACKAGE_FORM):
            for label, form in BAD_FORMS.items():
                with self.subTest(pin=sorted(pin), case=label):
                    self.fresh()
                    self.add_pin(pin)
                    self.add_receipt(form)
                    self.assertEqual(self.status(),
                                     unverified('SKILL_DELIVERY_PIN_MISMATCH'))
                    self.assertEqual(self.check(), unverified('PIN_MISMATCH'))
                    self.assertEqual(skill_ledger.task_summary('task-a', ['developer']),
                                     {'developer': 'UNVERIFIED'})

    def test_receipt_without_a_route_is_accepted_as_before(self):
        value = skill_ledger._stamped(
            {**BINDING, 'evidence_level': skill_ledger.CONTROLLER_DELIVERED}, 86400)
        skill_ledger._append_new(value)
        self.assertEqual(self.check()['status'], 'VERIFIED')
        self.assertEqual(skill_ledger.task_summary('task-a', ['developer']),
                         {'developer': 'CONTROLLER_DELIVERED'})

    # --- writers --------------------------------------------------------------

    def test_writers_refuse_a_package_pin(self):
        self.add_pin(PACKAGE_FORM)
        self.assert_refused('CARD_SOURCE_CHANGED', lambda: skill_ledger.pin_dispatch(
            'task-a', 'run-a', ROUTE))
        self.assert_refused('CARD_SOURCE_CHANGED', self.record)
        self.assert_refused('CARD_PIN_UNSUPPORTED', self.prepare)

    def test_pin_dispatch_refuses_a_package_pin_that_came_first(self):
        after = []

        def read_main():
            self.add_pin(PACKAGE_FORM)
            after.append(self.path.read_bytes())
            return COMMIT
        self.main.side_effect = read_main
        with self.assertRaises(skill_ledger.SkillLedgerError) as caught:
            skill_ledger.pin_dispatch('task-a', 'run-a', ROUTE)
        self.assertEqual(caught.exception.skill_ledger_code, 'CARD_SOURCE_CHANGED')
        self.assertEqual([self.path.read_bytes()], after)

    def test_confirm_refuses_a_package_pin(self):
        for form in (PACKAGE_FORM, COMMIT_FORM):
            with self.subTest(prepared=sorted(form)):
                self.fresh()
                self.add_pin(PACKAGE_FORM)
                prepared_id = self.add_prepared(form)
                self.assert_refused(
                    'CARD_PIN_UNSUPPORTED', lambda: skill_ledger.confirm_card_delivery(
                        prepared_id, 'task-a', 'run-a', 'session-a', 'repo-root'))

    def test_caller_cannot_supply_a_package_field(self):
        self.add_pin(COMMIT_FORM)
        for key, value in PACKAGE_FORM.items():
            for call in (self.record, self.prepare):
                for supplied in (value, ''):
                    with self.subTest(key=key, call=call.__name__, value=supplied):
                        self.assert_refused('CALLER_BASE_REFUSED',
                                            lambda: call(**{key: supplied}))


if __name__ == '__main__':
    unittest.main()

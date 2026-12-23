"""#2793: the ledger pins and records the cards of a verified package.

Packed trees are built in a temporary folder by the test_card_source_2793
fixture; the ledger path is injected through skill_ledger._path. Git, GitHub,
the fetch and the trust files are mocks that fail when called. Test data rule
(Owner #763 A): every value is a made-up, non-secret label.
"""

import hashlib
import json
import os
import subprocess
import unittest
from unittest import mock

from test_card_source_2793 import CARDS, ROUTE, PackedTreeCase

from llmtool import (card_source, own_repository_cards, own_repository_trust, skill_gate,
                     skill_ledger, skill_manifest, source_freshness, task_completion, trust)

COMMIT = '1' * 40
TASK = {'task_id': 'task-a', 'run_id': 'run-a',
        'developer': {'provider_profile': 'claude'}}


class PackageDeliveryTests(PackedTreeCase):

    def setUp(self):
        super().setUp()
        home = self.base / 'ledger'
        home.mkdir(mode=0o700)
        os.chmod(home, 0o700)
        self.path = home / 'skill-ledger.jsonl'
        self.patch(skill_ledger, '_path', lambda: self.path)
        self.outside = []
        for target, name in (
                (task_completion, 'read_authenticated_main_sha'),
                (task_completion, 'ensure_main_commit'),
                (own_repository_cards, 'read_card_main_sha'),
                (own_repository_cards, 'resolve_card_root'),
                (own_repository_trust, 'load_own_repository_trust'),
                (trust, 'load_trust'),
                (trust, 'verify_repository'),
                (source_freshness, '_fetch_origin_main'),
                (skill_manifest, 'build_role_cards'),
                (subprocess, 'run'), (subprocess, 'Popen')):
            call = mock.Mock(side_effect=AssertionError(name + ' called'))
            self.outside.append(call)
            self.patch(target, name, call)

    def tearDown(self):
        # A refusal code could hide the failing mock, so count the calls too.
        for call in self.outside:
            call.assert_not_called()

    def pin(self):
        return skill_ledger.pin_dispatch('task-a', 'run-a', ROUTE)

    def record(self, text=None, **changes):
        text = self.prefix() if text is None else text
        entry = {
            'task_id': 'task-a', 'run_id': 'run-a', 'session_id': 'session-a',
            'agent_id': 'agent-a', 'role': 'developer', 'provider': 'claude',
            'model': 'model-a', 'repo': 'repo-a', 'head': 'head-a', 'route': ROUTE,
            'manifest_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
            **changes}
        return skill_ledger.record_card_delivery(entry, repo_root='unused-root')

    @staticmethod
    def prefix():
        return ''.join(
            '\nREQUIRED_SKILL_BEGIN path={0}\n{1}\nREQUIRED_SKILL_END path={0}'.format(
                path, content.decode('utf-8')) for path, content in CARDS.items())

    def rows(self):
        return [json.loads(line) for line in self.path.read_bytes().splitlines()]

    def add_commit_pin(self):
        skill_ledger._append_new(skill_ledger._pin_row(
            'task-a', 'run-a', ROUTE, {'base_commit': COMMIT}))

    def assert_refused(self, code, *calls):
        before = self.path.read_bytes() if self.path.exists() else None
        for call in calls:
            with self.assertRaises(skill_ledger.SkillLedgerError) as caught:
                call()
            self.assertEqual(caught.exception.skill_ledger_code, code)
            self.assertEqual(self.path.read_bytes() if self.path.exists() else None, before)

    def test_pin_and_receipt_of_one_package_pass_the_gate(self):
        tree, digest = self.pack('tree')
        self.run_from(tree)
        self.assertEqual(self.pin(), card_source.CardPackage('1.2.3', digest))
        self.assertEqual(
            skill_ledger.run_delivery_status('task-a', 'run-a', ROUTE)['reason'],
            'SKILL_DELIVERY_RECEIPT_MISSING')
        self.record()
        self.assertEqual(skill_gate.check_completion(TASK), 'VERIFIED')
        pin, receipt = self.rows()
        for row in (pin, receipt):
            self.assertEqual((row['package_version'], row['package_digest']),
                             ('1.2.3', digest))
            self.assertNotIn('base_commit', row)
        self.assertEqual(receipt['pin_id'], pin['receipt_id'])
        built = card_source.build_package_cards(card_source.running_source(), ROUTE)
        self.assertEqual([card['path'] for card in receipt['cards']], list(CARDS))
        self.assertEqual(receipt['cards_sha256'], built['cards_sha256'])

    def test_same_package_again_returns_the_first_pin(self):
        tree, _digest = self.pack('tree')
        self.run_from(tree)
        first = self.pin()
        before = self.path.read_bytes()
        self.assertEqual(self.pin(), first)
        self.assertEqual(self.path.read_bytes(), before)

    def test_another_package_is_refused_at_the_pin_and_at_the_receipt(self):
        tree, digest = self.pack('tree')
        self.run_from(tree)
        self.pin()
        for label, version in (('same-version', '1.2.3'), ('new-version', '1.2.4')):
            with self.subTest(version=version):
                other, other_digest = self.pack(label, version=version)
                self.assertNotEqual(other_digest, digest)
                self.run_from(other)
                self.assert_refused('CARD_PACKAGE_CHANGED', self.pin, self.record)

    def test_package_replaced_between_check_and_card_read_is_refused(self):
        tree, _digest = self.pack('tree')
        other, _other_digest = self.pack('other')
        self.run_from(tree)
        pinned = self.pin()
        self.run_from(other)
        with mock.patch.object(card_source, 'running_source', return_value=pinned):
            self.assert_refused('CARD_PACKAGE_CHANGED', self.record)

    def test_commit_pin_is_refused_in_a_package(self):
        self.add_commit_pin()
        tree, _digest = self.pack('tree')
        self.run_from(tree)
        self.assert_refused(
            'CARD_SOURCE_CHANGED', self.pin, self.record,
            # The unused prepare flow has no package form and reads no Git here.
            lambda: skill_ledger.prepare_card_delivery({
                **dict.fromkeys(skill_ledger._BINDING_FIELDS, 'label'),
                'task_id': 'task-a', 'run_id': 'run-a', 'role': 'developer',
                'route': ROUTE}, 'unused-root'))

    def test_package_pin_is_refused_in_a_checkout(self):
        tree, _digest = self.pack('tree')
        self.run_from(tree)
        self.pin()
        self.run_from_checkout()
        self.assert_refused('CARD_SOURCE_CHANGED', self.pin, self.record)

    def test_package_in_doubt_writes_nothing(self):
        tree, _digest = self.pack('tree')
        self.run_from(tree)
        for pinned in (True, False):
            if pinned:
                self.pin()
            else:
                self.path = self.path.with_name('second-ledger.jsonl')
            content = (tree / 'python/llmtool/project_cards/developer.md').read_bytes()
            self.damage(tree)
            state = source_freshness.install_state()
            self.assertTrue(state.startswith('LLMTOOL_ARTIFACT_'))
            with self.subTest(pinned=pinned), mock.patch.dict(
                    os.environ, {'LLMTOOL_ALLOW_STALE_SOURCE': '1'}):
                self.assert_refused(state, self.pin, self.record)
            (tree / 'python/llmtool/project_cards/developer.md').write_bytes(content)

    def test_receipt_needs_the_text_of_the_pinned_cards_and_no_caller_source(self):
        tree, digest = self.pack('tree')
        self.run_from(tree)
        self.assert_refused('DISPATCH_PIN_MISSING', self.record)
        self.pin()
        self.assert_refused('MANIFEST_DIGEST_MISMATCH', lambda: self.record('other text'))
        self.assert_refused('CALLER_BASE_REFUSED',
                            lambda: self.record(package_version='1.2.3'),
                            lambda: self.record(package_digest=digest))

    def test_package_without_its_cards_gets_no_receipt(self):
        tree, _digest = self.pack('tree', cards={})
        self.run_from(tree)
        self.pin()
        self.assert_refused('SKILL_MANIFEST_PATH_MISSING', self.record)


if __name__ == '__main__':
    unittest.main()

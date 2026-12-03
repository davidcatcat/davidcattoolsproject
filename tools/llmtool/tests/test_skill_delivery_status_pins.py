"""Outcomes of skill_ledger.run_delivery_status (#3395, #1502 WP-F minimal gate).

run_delivery_status() is the read-only status behind the minimal gate: task
complete refuses a Claude, AGY or OpenCode Developer result without a
non-revoked CONTROLLER_DELIVERED receipt bound to its dispatch pin. Each test
pins one documented outcome.

Test data rule (Owner #763 A): every value here is a fixed, non-secret test
label (synthetic task, run and route names, repeated hex digits). The ledger
home is a private temporary directory injected through skill_ledger._path, the
same way the other skill_ledger tests do it. The authenticated main read and
the role-card build are patched with unittest.mock, so no Git, network or
provider is used. Records are written with the module's own writers
(pin_dispatch, record_card_delivery, record_not_delivered, revoke,
prepare_card_delivery). Only the rows no writer can produce (a receipt bound
to another pin, an expired receipt, a non-developer receipt, a pin with a bad
commit) are appended through the module's own chain writer
skill_ledger._append_new. No production check is disabled. Stdlib unittest only.
"""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import skill_ledger, skill_manifest, task_completion

ROUTE = 'claude'
OTHER_ROUTE = 'opencode'
PIN = '1' * 40
OTHER_PIN = '2' * 40
REPO_ROOT = 'repo-root-read-only-by-fake-builder'
PREFIX = 'fixed role-card prefix used by delivery status tests\n'
PREFIX_DIGEST = hashlib.sha256(PREFIX.encode('utf-8')).hexdigest()
CARDS = (
    {'path': '.claude/skills/role-cards/common-core.md', 'sha256': 'a' * 64},
    {'path': '.claude/skills/role-cards/developer.md', 'sha256': 'b' * 64},
)
BINDING = {
    'task_id': 'task-a', 'run_id': 'run-a', 'session_id': 'session-a',
    'agent_id': 'agent-a', 'role': 'developer', 'provider': 'claude',
    'model': 'model-a', 'repo': 'repo-a', 'head': 'head-a',
    'manifest_sha256': PREFIX_DIGEST,
}
TTL = 86400
NO_PIN = {'status': 'NO_PIN', 'reason': None}
NOT_DELIVERED = {'status': 'NOT_DELIVERED', 'reason': None}
UNREADABLE = {'status': 'UNVERIFIED', 'reason': 'SKILL_DELIVERY_LEDGER_UNREADABLE'}
RECEIPT_MISSING = {'status': 'UNVERIFIED', 'reason': 'SKILL_DELIVERY_RECEIPT_MISSING'}
REVOKED = {'status': 'UNVERIFIED', 'reason': 'SKILL_DELIVERY_REVOKED'}
PIN_MISMATCH = {'status': 'UNVERIFIED', 'reason': 'SKILL_DELIVERY_PIN_MISMATCH'}


def verified(receipt_id):
    return {'status': 'VERIFIED', 'reason': None, 'receipt_id': receipt_id}


def not_delivered_entry(**changes):
    value = {'task_id': 'task-a', 'run_id': 'run-a', 'role': 'developer',
             'route': 'gw-agent', 'reason_code': 'ROUTE_NOT_SUPPORTED'}
    value.update(changes)
    return value


class Ledger:
    def __init__(self, path):
        self.path = path
        self.anchor = Path(str(path) + '.head')

    def snapshot(self):
        return tuple(p.read_bytes() if p.exists() else None
                     for p in (self.path, self.anchor))

    def rows(self):
        return [json.loads(line) for line in self.path.read_bytes().splitlines()]


class RunDeliveryStatusTest(unittest.TestCase):
    """Each test, and each subTest case, runs on its own private ledger home."""

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self._root = Path(root.name)
        self._homes = 0
        self.ledger = None
        self._patch(skill_ledger, '_path', lambda: self.ledger.path)
        self._patch(task_completion, 'read_authenticated_main_sha', lambda: PIN)
        self._patch(skill_manifest, 'role_card_routes',
                    lambda: frozenset((ROUTE, OTHER_ROUTE)))
        self._patch(skill_manifest, 'build_role_cards', self._build_role_cards)
        self._patch(skill_manifest, 'role_card_prefix', lambda built: PREFIX)
        self.fresh_ledger()

    def _patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _build_role_cards(repo_root, base_commit, route, *, main_ref):
        return {'route': route, 'commit': base_commit,
                'cards': [dict(card) for card in CARDS],
                'cards_sha256': 'c' * 64, 'prefix_size': len(PREFIX)}

    def fresh_ledger(self):
        """Point the injected ledger home at a new, empty private directory."""
        self._homes += 1
        home = self._root / 'ledger-home-{}'.format(self._homes)
        home.mkdir(mode=0o700)
        os.chmod(home, 0o700)
        self.ledger = Ledger(home / 'skill-ledger.jsonl')
        return self.ledger

    # --- writers: the module's own where possible -----------------------------

    def pin(self, task_id='task-a', run_id='run-a', route=ROUTE):
        return skill_ledger.pin_dispatch(task_id, run_id, route)

    def deliver(self, task_id='task-a', run_id='run-a', route=ROUTE, **changes):
        """Pin the run, then write its receipt with record_card_delivery()."""
        self.pin(task_id, run_id, route)
        value = dict(BINDING, task_id=task_id, run_id=run_id, route=route)
        value.update(changes)
        return skill_ledger.record_card_delivery(value, repo_root=REPO_ROOT)

    def pin_row(self, task_id='task-a', run_id='run-a', route=ROUTE):
        return next(row for row in self.ledger.rows()
                    if row.get('entry_type') == skill_ledger.DISPATCH_PIN and
                    (row['task_id'], row['run_id'], row['route']) ==
                    (task_id, run_id, route))

    def forged_receipt(self, **changes):
        """Append a receipt row no writer produces, through the chain writer.

        The default is a well-formed receipt bound to the run's own pin; each
        test changes only the field it is about.
        """
        value = skill_ledger._stamped(skill_ledger._binding_value(
            dict(BINDING, evidence_level=skill_ledger.CONTROLLER_DELIVERED), TTL), TTL)
        value.update(route=ROUTE, base_commit=PIN, pin_id='f' * 32,
                     cards=[dict(card) for card in CARDS],
                     cards_sha256='c' * 64, prefix_size=len(PREFIX))
        value.update(changes)
        return skill_ledger._append_new(value)

    # --- reading --------------------------------------------------------------

    def status(self, task_id='task-a', run_id='run-a', route=ROUTE):
        """Call run_delivery_status() and prove it appended nothing."""
        before = self.ledger.snapshot()
        result = skill_ledger.run_delivery_status(task_id, run_id, route)
        self.assertEqual(self.ledger.snapshot(), before)
        return result

    def tear_tail(self, *, pending_intent):
        """Leave a half-written last line, as an interrupted append would."""
        records = skill_ledger._read(self.ledger.path)
        if pending_intent:
            skill_ledger._write_anchor(self.ledger.path, records, {
                'count': len(records) + 1, 'last_sha256': 'f' * 64})
        with self.ledger.path.open('ab') as stream:
            stream.write(b'{"torn":')

    def break_chain(self):
        """Edit one stored field in place so its entry hash no longer matches."""
        lines = self.ledger.path.read_bytes().splitlines(keepends=True)
        row = json.loads(lines[-1])
        row['agent_id'] = 'agent-edited'
        lines[-1] = json.dumps(row, sort_keys=True).encode('utf-8') + b'\n'
        self.ledger.path.write_bytes(b''.join(lines))

    # --- invalid arguments ----------------------------------------------------

    def test_invalid_arguments_are_unverified_with_unreadable_reason(self):
        self.deliver()
        bad_values = ('', None, 7, b'task-a', ['task-a'])
        for position in range(3):
            for bad in bad_values:
                args = ['task-a', 'run-a', ROUTE]
                args[position] = bad
                with self.subTest(position=position, value=bad):
                    self.assertEqual(self.status(*args), UNREADABLE)

    def test_invalid_arguments_are_refused_before_the_ledger_is_looked_at(self):
        # No ledger file: valid arguments give NO_PIN, invalid ones do not.
        home = self.ledger.path.parent
        self.assertEqual(self.status('', 'run-a', ROUTE), UNREADABLE)
        self.assertEqual(self.status('task-a', None, ROUTE), UNREADABLE)
        self.assertEqual(self.status('task-a', 'run-a', 5), UNREADABLE)
        self.assertEqual(list(home.iterdir()), [])

    # --- no ledger file -------------------------------------------------------

    def test_no_ledger_file_is_no_pin_and_creates_nothing(self):
        home = self.ledger.path.parent
        self.assertEqual(self.status(), NO_PIN)
        self.assertEqual(list(home.iterdir()), [])

    def test_no_ledger_directory_is_no_pin_and_creates_no_directory(self):
        home = self._root / 'ledger-home-absent'
        self.ledger = Ledger(home / 'state' / 'skill-ledger.jsonl')
        self.assertEqual(self.status(), NO_PIN)
        self.assertFalse(home.exists())

    # --- NOT_DELIVERED --------------------------------------------------------

    def test_gw_agent_not_delivered_row_gives_not_delivered(self):
        skill_ledger.record_not_delivered(not_delivered_entry())
        self.assertEqual(self.status(route='gw-agent'), NOT_DELIVERED)

    def test_every_fixed_not_delivered_reason_gives_not_delivered(self):
        for reason in sorted(skill_ledger.NOT_DELIVERED_REASONS):
            with self.subTest(reason=reason):
                self.fresh_ledger()
                skill_ledger.record_not_delivered(
                    not_delivered_entry(reason_code=reason))
                self.assertEqual(self.status(route='gw-agent'), NOT_DELIVERED)

    def test_not_delivered_row_needs_no_pin(self):
        skill_ledger.record_not_delivered(not_delivered_entry())
        self.assertFalse(any(row.get('entry_type') == skill_ledger.DISPATCH_PIN
                             for row in self.ledger.rows()))
        self.assertEqual(self.status(route='gw-agent'), NOT_DELIVERED)

    def test_not_delivered_row_is_never_a_receipt(self):
        skill_ledger.record_not_delivered(not_delivered_entry())
        row = self.ledger.rows()[-1]
        self.assertEqual(row['evidence_level'], 'UNVERIFIED')
        self.assertNotIn('receipt_id', self.status(route='gw-agent'))

    # --- NO_PIN ---------------------------------------------------------------

    def test_ledger_without_a_pin_for_the_run_is_no_pin(self):
        skill_ledger.record_not_delivered(not_delivered_entry(run_id='run-other'))
        self.assertEqual(self.status(route=ROUTE), NO_PIN)

    def test_pin_for_another_run_only_is_no_pin(self):
        self.pin(run_id='run-b')
        self.assertEqual(self.status(), NO_PIN)

    # --- VERIFIED -------------------------------------------------------------

    def test_pin_with_matching_receipt_is_verified(self):
        receipt_id = self.deliver()
        self.assertEqual(self.status(), verified(receipt_id))
        pin, receipt = self.ledger.rows()
        self.assertEqual(pin['entry_type'], skill_ledger.DISPATCH_PIN)
        self.assertEqual(receipt['evidence_level'], 'CONTROLLER_DELIVERED')
        self.assertEqual(receipt['pin_id'], pin['receipt_id'])
        self.assertEqual(receipt['base_commit'], pin['base_commit'])

    def test_verified_for_each_developer_route(self):
        for route in (ROUTE, OTHER_ROUTE):
            with self.subTest(route=route):
                self.fresh_ledger()
                receipt_id = self.deliver(route=route)
                self.assertEqual(self.status(route=route), verified(receipt_id))

    def test_developer_role_is_matched_without_regard_to_case(self):
        receipt_id = self.deliver(role='Developer')
        self.assertEqual(self.status(), verified(receipt_id))
        self.fresh_ledger()
        skill_ledger.record_not_delivered(not_delivered_entry(role='Developer'))
        self.assertEqual(self.status(route='gw-agent'), NOT_DELIVERED)

    # --- SKILL_DELIVERY_* reasons ---------------------------------------------

    def test_pin_without_receipt_is_receipt_missing(self):
        self.pin()
        self.assertEqual(self.status(), RECEIPT_MISSING)

    def test_card_prepared_row_is_never_a_receipt(self):
        self.pin()
        prepared_id = skill_ledger.prepare_card_delivery(
            dict(BINDING, route=ROUTE), REPO_ROOT)
        prepared = self.ledger.rows()[-1]
        self.assertEqual(prepared['entry_type'], skill_ledger.CARD_PREPARED)
        self.assertEqual(prepared['receipt_id'], prepared_id)
        self.assertEqual(self.status(), RECEIPT_MISSING)

    def test_revoked_receipt_is_revoked(self):
        receipt_id = self.deliver()
        self.assertEqual(self.status(), verified(receipt_id))
        skill_ledger.revoke(receipt_id, 'test revocation')
        self.assertEqual(self.status(), REVOKED)

    def test_receipt_bound_to_another_pin_is_pin_mismatch(self):
        cases = {
            'pin_id of another pin': {'pin_id': 'e' * 32},
            'base_commit of another commit': {'base_commit': OTHER_PIN},
        }
        for label, changes in cases.items():
            with self.subTest(case=label):
                self.fresh_ledger()
                self.pin()
                own = self.pin_row()
                self.assertEqual(own['base_commit'], PIN)
                self.forged_receipt(**dict({'pin_id': own['receipt_id']}, **changes))
                self.assertEqual(self.status(), PIN_MISMATCH)

    def test_receipt_without_any_pin_for_the_run_is_pin_mismatch(self):
        self.forged_receipt()
        self.assertEqual(self.status(), PIN_MISMATCH)

    def test_receipt_bound_to_a_pin_of_another_run_is_pin_mismatch(self):
        self.pin(run_id='run-b')
        other = self.pin_row(run_id='run-b')
        self.forged_receipt(pin_id=other['receipt_id'])
        self.assertEqual(self.status(), PIN_MISMATCH)

    def test_malformed_pin_row_is_unreadable(self):
        skill_ledger._append_new({
            'schema_version': skill_ledger.SCHEMA_VERSION,
            'entry_type': skill_ledger.DISPATCH_PIN, 'receipt_id': 'd' * 32,
            'status': 'PINNED', 'task_id': 'task-a', 'run_id': 'run-a',
            'route': ROUTE, 'base_commit': 'not-a-commit'})
        self.assertEqual(self.status(), UNREADABLE)

    def test_broken_chain_is_unreadable_and_left_untouched(self):
        self.deliver()
        self.break_chain()
        self.assertEqual(self.status(), UNREADABLE)

    def test_ledger_with_open_permissions_is_unreadable(self):
        self.deliver()
        os.chmod(self.ledger.path, 0o644)
        self.assertEqual(self.status(), UNREADABLE)

    def test_torn_tail_without_pending_intent_is_unreadable_and_not_repaired(self):
        self.deliver()
        self.tear_tail(pending_intent=False)
        self.assertEqual(self.status(), UNREADABLE)
        self.assertTrue(self.ledger.path.read_bytes().endswith(b'{"torn":'))

    # --- the one documented write: torn-append repair -------------------------

    def test_torn_append_is_repaired_and_nothing_else_is_written(self):
        receipt_id = self.deliver()
        intact = self.ledger.snapshot()
        self.tear_tail(pending_intent=True)
        self.assertNotEqual(self.ledger.snapshot(), intact)

        result = skill_ledger.run_delivery_status('task-a', 'run-a', ROUTE)

        self.assertEqual(result, verified(receipt_id))
        # The repair only cut the torn bytes: the ledger and its anchor are
        # byte-for-byte what they were before the interrupted append.
        self.assertEqual(self.ledger.snapshot(), intact)
        self.assertEqual(len(self.ledger.rows()), 2)
        self.assertEqual(skill_ledger.verify_chain(), (True, None))

    def test_status_after_a_repair_appends_nothing(self):
        self.deliver()
        self.tear_tail(pending_intent=True)
        skill_ledger.run_delivery_status('task-a', 'run-a', ROUTE)
        self.assertEqual(self.status(), verified(self.ledger.rows()[-1]['receipt_id']))

    # --- a status call appends nothing ----------------------------------------

    def test_status_appends_nothing_for_any_outcome(self):
        self.pin(run_id='run-pinned')
        receipt_id = self.deliver(run_id='run-delivered')
        self.deliver(run_id='run-revoked')
        skill_ledger.revoke(self.ledger.rows()[-1]['receipt_id'], 'test revocation')
        skill_ledger.record_not_delivered(not_delivered_entry(run_id='run-gw'))
        self.pin(run_id='run-mismatch')
        self.forged_receipt(run_id='run-mismatch')
        cases = (
            ('run-delivered', ROUTE, verified(receipt_id)),
            ('run-pinned', ROUTE, RECEIPT_MISSING),
            ('run-revoked', ROUTE, REVOKED),
            ('run-gw', 'gw-agent', NOT_DELIVERED),
            ('run-mismatch', ROUTE, PIN_MISMATCH),
            ('run-absent', ROUTE, NO_PIN),
        )
        before = self.ledger.snapshot()
        for run_id, route, expected in cases:
            with self.subTest(run_id=run_id):
                # status() compares the ledger bytes around each call itself.
                self.assertEqual(self.status(run_id=run_id, route=route), expected)
                self.assertEqual(self.status(run_id=run_id, route=route), expected)
        self.assertEqual(self.ledger.snapshot(), before)

    # --- rows for another task, run, route or role are ignored ----------------

    def test_rows_for_another_task_run_route_or_role_are_ignored(self):
        receipt_id = self.deliver()
        # Decoys come after the real receipt, so a status that read them
        # would pick one of them (the latest receipt decides).
        other_task = self.deliver(task_id='task-b')
        self.deliver(run_id='run-b')
        self.deliver(route=OTHER_ROUTE)
        self.forged_receipt(role='reviewer', pin_id=self.pin_row()['receipt_id'])
        skill_ledger.record_not_delivered(not_delivered_entry(task_id='task-b'))
        skill_ledger.record_not_delivered(not_delivered_entry(run_id='run-b'))
        # Same task and run, but the gw-agent route (not ROUTE).
        skill_ledger.record_not_delivered(not_delivered_entry())
        skill_ledger.record_not_delivered(not_delivered_entry(
            route=ROUTE, role='reviewer'))
        # Revoking a decoy changes nothing for the real run either.
        skill_ledger.revoke(other_task, 'test revocation')

        self.assertEqual(self.status(), verified(receipt_id))

    def test_decoy_rows_alone_never_give_a_status_for_the_run(self):
        self.deliver(task_id='task-b')
        self.deliver(run_id='run-b')
        self.deliver(route=OTHER_ROUTE)
        skill_ledger.record_not_delivered(not_delivered_entry(task_id='task-b'))
        skill_ledger.record_not_delivered(not_delivered_entry(run_id='run-b'))
        skill_ledger.record_not_delivered(not_delivered_entry(route=OTHER_ROUTE))
        # Same task and run, but the gw-agent route (not ROUTE).
        skill_ledger.record_not_delivered(not_delivered_entry())
        skill_ledger.record_not_delivered(not_delivered_entry(
            route=ROUTE, role='reviewer'))
        self.assertEqual(self.status(), NO_PIN)

    def test_non_developer_receipt_does_not_satisfy_a_pinned_run(self):
        self.pin()
        self.forged_receipt(role='reviewer', pin_id=self.pin_row()['receipt_id'])
        self.assertEqual(self.status(), RECEIPT_MISSING)

    def test_non_developer_not_delivered_row_gives_nothing(self):
        for role in ('reviewer', 'pm'):
            with self.subTest(role=role):
                self.fresh_ledger()
                skill_ledger.record_not_delivered(not_delivered_entry(
                    role=role, route=ROUTE))
                self.assertEqual(self.status(), NO_PIN)

    # --- receipt expiry is ignored (design Q2) --------------------------------

    def test_expired_receipt_is_still_verified(self):
        self.pin()
        receipt_id = self.forged_receipt(
            pin_id=self.pin_row()['receipt_id'],
            created_at='2000-01-01T00:00:00Z', expires_at='2000-01-02T00:00:00Z')
        self.assertEqual(self.status(), verified(receipt_id))
        # The legacy check() does honour the same expiry.
        legacy = skill_ledger.check(*(BINDING[key] for key in skill_ledger._BINDING_FIELDS))
        self.assertEqual(legacy, {'status': 'UNVERIFIED', 'reason': 'EXPIRED'})

    def test_receipt_with_unparseable_expiry_is_still_verified(self):
        self.pin()
        receipt_id = self.forged_receipt(
            pin_id=self.pin_row()['receipt_id'], expires_at='not-a-time')
        self.assertEqual(self.status(), verified(receipt_id))


if __name__ == '__main__':
    unittest.main()

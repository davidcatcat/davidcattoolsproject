"""#1019: --wake-on-new waits for a genuinely new inbox item, not standing work.

Offline only, on the isolated TaskStore fixtures of test_idle_route_reminder and
test_idle_route_notes. Synthetic test data only; no credential-shaped strings
are used.
"""

import json
import unittest
from argparse import Namespace
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import active_pm_inbox, developer_assignment_inbox
from llmtool import idle_route_reminder
from llmtool import task_submission_cli
from llmtool.errors import LLMToolError
from llmtool.cli import parser_for_cli
import test_idle_route_notes as notes_fixture
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


CODEX = 'codex-developer'
STALE = 'IDLE_ROUTES_STALE_RUN'


class _WakeCase(notes_fixture._NotesCase):
    def _wait(self, *steps, timeout=12):
        """Run a wake-on-new wait on a fake clock, applying one step per sleep."""
        now = [0.0]
        pending = list(steps)
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += 2.0
            if pending:
                pending.pop(0)()

        result = active_pm_inbox.wait_inbox(
            self.store, self.key, wait=True, timeout=timeout, poll=2.0,
            clock=lambda: now[0], sleep=sleep, wake_on_new=True)
        return result, len(sleeps)

    def _event(self, task_id=None, digest_char='b'):
        task_id = self._record_pm() if task_id is None else task_id
        record = self.store.get(task_id)
        receipt = {
            'task_id': task_id,
            'run_id': record['run_id'],
            'pm_session': record['pm_session_id'],
            'executor_task': 'synthetic-d6-task',
            'source_sha': 'a' * 40,
            'modules': ['test_inbox_wake_new_1019'],
            'receipt_digest': digest_char * 64,
        }
        return task_id, active_pm_inbox.record_remote_test_event(
            self.store, task_id, receipt)

    def _assign_to_this_pm(self, worker='claude-developer', now=None):
        registration = SimpleNamespace(root=str(self.base / 'worktree'),
                                       result_sha='1' * 40)
        with patch.object(developer_assignment_inbox, '_registration',
                          return_value=registration):
            return developer_assignment_inbox.assign(
                self.store, worker=worker, d6_task_id='synthetic-d6-wake-new',
                common_dir=str(self.base / 'repo' / '.git'),
                pm_session_key=self.key, expires_in=600, now=now)


class WakeItemTests(_WakeCase):
    def test_only_standing_events_time_out_without_waking(self):
        task_id, event = self._event()
        result, sleeps = self._wait(timeout=6)
        self.assertIs(result['timed_out'], True)
        self.assertEqual(sleeps, 3)
        self.assertEqual(result['wake_reason'], {'kind': 'TIMEOUT'})
        # The standing event is still returned, not hidden.
        self.assertEqual([item['event_id'] for item in result['events']],
                         [event['event_id']])
        self.assertEqual([item['task_id'] for item in result['events']], [task_id])

    def test_new_event_wakes_and_is_reported(self):
        task_id = self._record_pm()
        result, _sleeps = self._wait(lambda: self._event(task_id))
        self.assertIs(result['timed_out'], False)
        self.assertEqual(result['wake_reason']['kind'], 'EVENT')
        self.assertEqual([item['task_id'] for item in result['events']], [task_id])
        self.assertEqual(result['wake_reason']['event_id'],
                         result['events'][0]['event_id'])

    def test_new_blocked_entry_wakes(self):
        task_id = self._record_pm()
        # A standing event keeps the Task in the PM inbox scan; the wake below
        # must come from the blocked entry, not from that event.
        _task_id, standing = self._event(task_id)
        handoff = {'packet': {'synthetic': True}}
        shown = [False]

        def handoff_for(record):
            return handoff if shown[0] and record.get('task_id') == task_id else None

        def record_ready(*_args):
            if shown[0]:
                error = LLMToolError('synthetic completion event limit')
                error.task_store_error_code = 'COMPLETION_EVENT_LIMIT'
                raise error
            return None

        ticks = [0]

        def fingerprint(_store):
            ticks[0] += 1
            return ('synthetic-store', ticks[0])

        with patch.object(task_submission_cli, '_active_pm_handoff',
                          side_effect=handoff_for), \
             patch.object(active_pm_inbox, 'record_ready_event',
                          side_effect=record_ready), \
             patch.object(active_pm_inbox, '_store_fingerprint',
                          side_effect=fingerprint):
            result, _sleeps = self._wait(lambda: shown.__setitem__(0, True))

        self.assertIs(result['timed_out'], False)
        self.assertEqual(result['wake_reason'], {
            'kind': 'BLOCKED', 'task_id': task_id,
            'code': 'COMPLETION_EVENT_LIMIT'})
        self.assertEqual([(item['task_id'], item['code']) for item in result['blocked']],
                         [(task_id, 'COMPLETION_EVENT_LIMIT')])
        self.assertIn(standing['event_id'],
                      [item['event_id'] for item in result['events']])

    def test_new_unclaimed_assignment_wakes(self):
        assigned = {}

        def assign():
            # An assignment that expired without a claim is newly UNCLAIMED.
            assigned.update(self._assign_to_this_pm(
                now=fixture._now() - timedelta(seconds=700)))

        result, _sleeps = self._wait(assign)
        self.assertIs(result['timed_out'], False)
        self.assertEqual(result['wake_reason'], {
            'kind': 'UNCLAIMED_ASSIGNMENT',
            'assignment_id': assigned['assignment_id']})
        self.assertEqual([item['assignment_id']
                          for item in result['unclaimed_assignments']],
                         [assigned['assignment_id']])

    def test_route_becoming_idle_wakes(self):
        self.policy = {CODEX: 'OWNER_PAUSED'}
        result, _sleeps = self._wait(self.policy.clear)
        self.assertIs(result['timed_out'], False)
        self.assertEqual(result['wake_reason'], {'kind': 'ROUTE_IDLE', 'worker': CODEX})
        self.assertIn(CODEX, result['developer_routes']['idle'])

    def test_idle_route_note_becoming_invalid_wakes(self):
        self._note()
        result, _sleeps = self._wait(lambda: self._advance(minutes=30))
        self.assertIs(result['timed_out'], False)
        self.assertEqual(result['wake_reason'], {
            'kind': 'IDLE_ROUTE_NOTE_INVALID', 'worker': CODEX})
        note = next(item for item in result['idle_route_notes']
                    if item['worker'] == CODEX)
        self.assertIs(note['valid'], False)


class StaleRunWakeTests(_WakeCase):
    def setUp(self):
        super().setUp()
        item = patch.object(idle_route_reminder, '_now',
                            side_effect=lambda: self.clock[0])
        item.start()
        self.addCleanup(item.stop)

    def test_new_stale_run_wakes_and_sets_attention(self):
        task_id, developer = self._pending_task('codex')
        developer = dict(developer, created_at=fixture._stamp(self.clock[0]),
                         timeout_seconds=60)
        self._write_developer(task_id, developer)
        result, _sleeps = self._wait(lambda: self._advance(seconds=121))
        self.assertIs(result['timed_out'], False)
        self.assertEqual(result['wake_reason'], {
            'kind': 'STALE_RUN', 'worker': CODEX, 'task_id': task_id})
        stale_runs = [{'worker': CODEX, 'code': STALE, 'task_ids': [task_id]}]
        self.assertEqual(result['developer_routes']['stale_runs'], stale_runs)
        self.assertEqual(result['status'], 'ATTENTION')
        # The ordinary read reports the same list and attention status.
        read = self._read()
        self.assertEqual(read['developer_routes']['stale_runs'], stale_runs)
        self.assertEqual(read['status'], 'ATTENTION')


class CliWiringTests(_WakeCase):
    def test_inbox_parser_accepts_wake_on_new(self):
        parsed = parser_for_cli().parse_args(
            ['task', 'inbox', '--pm-session', self.session,
             '--wait', '--wake-on-new'])
        self.assertIs(parsed.wake_on_new, True)

    def test_run_task_inbox_forwards_wake_on_new(self):
        seen = {}

        def fake_wait(_store, _key, **kwargs):
            seen.update(kwargs)
            return {'events': [], 'timed_out': False}

        with patch.object(active_pm_inbox, 'wait_inbox', side_effect=fake_wait):
            out = StringIO()
            code = task_submission_cli.run_task_inbox(
                Namespace(pm_session=self.session, wait=True, timeout=0,
                          wake_on_new=True),
                store=self.store, stdout=out)
        self.assertEqual(code, 0)
        self.assertIs(seen['wake_on_new'], True)
        self.assertEqual(json.loads(out.getvalue()), {
            'events': [], 'timed_out': False})


if __name__ == '__main__':
    unittest.main()

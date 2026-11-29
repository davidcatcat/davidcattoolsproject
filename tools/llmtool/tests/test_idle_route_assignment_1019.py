"""#1019: only a live Developer assignment keeps a route out of idle.

Offline only, on the isolated TaskStore fixture of test_idle_route_reminder.
The route clock is replaced by a per-test value where an assignment must age.
Synthetic test data only; no credential-shaped strings are used.
"""

import unittest
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import developer_assignment_inbox, idle_route_reminder
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


ROUTES = fixture.ROUTES
CLAUDE = 'claude-developer'
CODEX = 'codex-developer'
AGY = 'agy'


class AssignmentRouteTests(fixture._Case):
    def _assign(self, worker, d6_task_id, *, task_id=None, now=None):
        registration = SimpleNamespace(root=str(self.base / 'worktree'),
                                       result_sha='1' * 40)
        with patch.object(developer_assignment_inbox, '_registration',
                          return_value=registration):
            return developer_assignment_inbox.assign(
                self.store, worker=worker, d6_task_id=d6_task_id,
                common_dir=str(self.base / 'repo' / '.git'),
                pm_session_key='pm-' + self.other_session,
                task_id=task_id, expires_in=600, now=now)

    def _claim(self, assigned, worker, d6_task_id):
        entry = {'decision': 'ALLOWED', 'reason_code': 'OWNER_POLICY_ALLOWED',
                 'policy_sha256': 'a' * 64}
        return self.store.claim_developer_assignment(
            assigned['assignment_id'], worker=worker, d6_task_id=d6_task_id,
            session_id=str(uuid.uuid4()), account_dir_label='0' * 16,
            clock=lambda: fixture._stamp(fixture._now()),
            gate=lambda item: (entry, None))

    def test_an_old_claimed_assignment_with_no_run_is_idle(self):
        assigned = self._assign(CLAUDE, 'synthetic-d6-claimed')
        self._claim(assigned, CLAUDE, 'synthetic-d6-claimed')
        later = fixture._now() + timedelta(hours=1)
        with patch.object(idle_route_reminder, '_now', return_value=later):
            self.assertEqual(self._view(), {
                'idle': ROUTES, 'excused': [], 'unknown': []})

    def test_a_live_assignment_holds_its_route_as_assigned(self):
        task_id = self._record_pm(self.other_session)
        self._assign(CLAUDE, 'synthetic-d6-live', task_id=task_id)
        self.assertEqual(self._view(), {
            'idle': fixture._without(CLAUDE),
            'busy': [{'worker': CLAUDE, 'reason': 'ASSIGNED',
                      'task_ids': [task_id]}],
            'excused': [], 'unknown': []})

    def test_an_expired_unclaimed_assignment_is_idle(self):
        self._assign(CLAUDE, 'synthetic-d6-expired',
                     now=fixture._now() - timedelta(seconds=700))
        self.assertEqual(self._view(), {
            'idle': ROUTES, 'excused': [], 'unknown': []})

    def test_every_allowed_route_is_listed_exactly_once(self):
        assigned_task = self._record_pm(self.other_session)
        self._assign(CLAUDE, 'synthetic-d6-live', task_id=assigned_task)
        running_task, _developer = self._pending_task('codex')
        self._observation(AGY, 'quota', 'FAIL')
        view = self._view()
        listed = (list(view['idle']) +
                  [entry['worker'] for entry in view.get('busy', [])] +
                  [entry['worker'] for entry in view['excused']] +
                  list(view['unknown']))
        self.assertEqual(sorted(listed), ROUTES)
        self.assertEqual(len(listed), len(set(listed)))
        self.assertEqual(view['busy'], [
            {'worker': CLAUDE, 'reason': 'ASSIGNED',
             'task_ids': [assigned_task]},
            {'worker': CODEX, 'reason': 'RUNNING',
             'task_ids': [running_task]}])


if __name__ == '__main__':
    unittest.main()

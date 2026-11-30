"""#1019: an outcome-unknown Developer record is stale past twice its timeout.

The run is live until its cleanup is confirmed, but it must not hold its route
forever. Offline only, on the isolated TaskStore fixtures of
test_idle_route_reminder and test_idle_route_notes. Synthetic test data only;
no credential-shaped strings are used.
"""

import unittest

import test_idle_route_reminder as fixture
import test_idle_route_stale_run_1019 as stale_fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


CODEX = stale_fixture.CODEX
TIMEOUT = stale_fixture.TIMEOUT
LIMIT = stale_fixture.LIMIT
UNKNOWN = 'DEVELOPER_OUTCOME_UNKNOWN'


def _execution(**changes):
    """A stored execution shape for the synthetic outcome-unknown run."""
    execution = {
        'status': 'FAILED', 'native_session_id': None, 'process_exit_code': 1,
        'stdout_sha256': None, 'elapsed_ms': None, 'cleanup_status': 'UNKNOWN',
        'usage_source': 'UNKNOWN', 'source_bytes': None,
        'source_file_count': None, 'source_manifest_sha256': None,
    }
    execution.update(changes)
    return execution


class _UnknownCase(stale_fixture._StaleCase):
    def _unknown(self, profile='codex', *, timeout=TIMEOUT, **changes):
        """An outcome-unknown run created now, with its own recorded timeout."""
        task_id, developer = self._run(profile, timeout=timeout)
        execution = changes.pop('execution', None)
        developer.update(state=UNKNOWN,
                         provider_type=fixture.PROFILES[profile][2],
                         error_code='SYNTHETIC_OUTCOME_UNKNOWN',
                         execution=_execution(**(execution or {})), **changes)
        self._write_developer(task_id, developer)
        return task_id, developer

    def _unknown_raw(self, **changes):
        """An outcome-unknown raw record holding only what the scan reads."""
        developer = {'provider_profile': 'codex', 'state': UNKNOWN,
                     'created_at': fixture._stamp(self.clock[0]),
                     'timeout_seconds': TIMEOUT}
        developer.update(changes)
        return self._raw_record(developer)


class UnknownAgeTests(_UnknownCase):
    def test_within_the_limit_the_route_stays_busy(self):
        task_id, _developer = self._unknown()
        self.assertEqual(self._view(), stale_fixture._busy_view(CODEX, task_id))
        self._advance(seconds=LIMIT)
        self.assertEqual(self._view(), stale_fixture._busy_view(CODEX, task_id))

    def test_past_the_limit_the_route_is_unknown_and_stale(self):
        task_id, _developer = self._unknown()
        self._advance(seconds=LIMIT + 1)
        view = self._view()
        self.assertEqual(view, stale_fixture._stale_view(CODEX, task_id))
        self.assertNotIn('busy', view)
        self.assertNotIn(CODEX, view['idle'])

    def test_confirmed_cleanup_does_not_count(self):
        self._unknown(execution={'cleanup_status': 'CONFIRMED'})
        self._advance(seconds=LIMIT + 1)
        self.assertEqual(self._view(), stale_fixture._plain_view())

    def test_an_abandoned_unknown_run_does_not_count(self):
        task_id, _developer = self._unknown()
        self._advance(seconds=LIMIT + 1)
        self.store.abandon(task_id, pm_session_id=self.key,
                           reason='Synthetic abandonment')
        self.assertEqual(self._view(), stale_fixture._plain_view())

    def test_a_missing_or_invalid_creation_time_or_timeout_is_never_idle(self):
        cases = [('created_at', value) for value in (
            None, 1, '', 'synthetic', '2026-11-01', '2026-11-01T00:00:00',
            '2026-11-1T00:00:00Z')]
        cases += [('timeout_seconds', value) for value in (
            None, 0, -1, True, 1.5, '600', 10 ** 30)]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                path = self._unknown_raw(**{field: value})
                self.assertEqual(self._view(),
                                 stale_fixture._stale_view(CODEX, path.stem))
                path.unlink()
        for field in ('created_at', 'timeout_seconds'):
            with self.subTest(missing=field):
                developer = {'provider_profile': 'codex', 'state': UNKNOWN,
                             'created_at': fixture._stamp(self.clock[0]),
                             'timeout_seconds': TIMEOUT}
                del developer[field]
                path = self._raw_record(developer)
                self.assertEqual(self._view(),
                                 stale_fixture._stale_view(CODEX, path.stem))
                path.unlink()


if __name__ == '__main__':
    unittest.main()

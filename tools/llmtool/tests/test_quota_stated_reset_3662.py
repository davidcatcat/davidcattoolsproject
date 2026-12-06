"""#3662: quota FAIL holds until provider-stated reset, or 30 minutes fallback.

Uses scrubbed synthetic records and worker_policy_fixture; never touches real
worker-dispatch.json and uses no credential-shaped values (Owner #763 A).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool.errors import LLMToolError  # noqa: E402
from llmtool import task_completion  # noqa: E402
from llmtool import task_store  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402
from llmtool import worker_availability_quota as waq  # noqa: E402
from llmtool import worker_dispatch  # noqa: E402
import worker_policy_fixture  # noqa: E402

TASK = '1' * 32
TOKENS = {'prompt_tokens': 120, 'completion_tokens': 30, 'total_tokens': 150}
REPORTED = 'CLI_REPORTED'
QUOTA = {'condition': 'QUOTA_EXHAUSTED'}
CLI_USAGE = {'basis': 'CLI_USAGE', 'accepted': True}
REPO = {'slug': 'davidcatcat/davidcattoolsproject', 'dispatch_issue': 289,
        'dispatch_evidence_pr': 1}
VALID_RELAY_URL = (
    'https://github.com/davidcatcat/davidcattoolsproject/issues/3662#issuecomment-7454959738'
)


def _developer(profile, code=None, evidence=None, usage=None, usage_source='UNKNOWN'):
    execution = {
        'status': 'BLOCKED', 'native_session_id': None, 'process_exit_code': 0,
        'stdout_sha256': 'e' * 64, 'elapsed_ms': 1500,
        'cleanup_status': 'CONFIRMED', 'usage_source': usage_source,
        'source_bytes': None, 'source_file_count': None,
        'source_manifest_sha256': None,
    }
    if evidence is not None:
        execution['provider_evidence'] = dict(evidence)
    return {
        'assignment_id': '2' * 32, 'provider_profile': profile, 'state': 'BLOCKED',
        'error_code': code, 'usage': None if usage is None else dict(usage),
        'artifact': None, 'execution': execution,
    }


def _make_comment(*, worker, created_at):
    return {
        'id': 7454959738,
        'html_url': VALID_RELAY_URL,
        'issue_url': f"https://api.github.com/repos/{REPO['slug']}/issues/3662",
        'created_at': created_at,
        'updated_at': created_at,
        'body': f'{wa._OWNER_RECOVERY_MARKER}\n{worker} recovered',
    }


class StatedResetQuotaTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / 'tasks'
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        self.store = task_store.TaskStore(self.root)
        self.policy_path = worker_policy_fixture.install(self)
        patcher = mock.patch.object(worker_dispatch, 'repository_config', return_value=REPO)
        patcher.start()
        self.addCleanup(patcher.stop)
        slug_patcher = mock.patch.object(
            task_completion, '_trusted_slug', return_value=REPO['slug'])
        slug_patcher.start()
        self.addCleanup(slug_patcher.stop)
        self.now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)

    def _observe(self, profile='claude', code='CLAUDE_QUOTA_EXHAUSTED', evidence=QUOTA,
                 *, now=None, reset_at=None):
        record = {
            'task_id': TASK,
            'state': 'PM_RESPONDED',
            'developer': _developer(profile, code, evidence,
                                    TOKENS if evidence else None,
                                    REPORTED if evidence else 'UNKNOWN'),
        }
        return wa.observe(self.store, record, now=now or self.now, reset_at=reset_at)

    def _quota_entry(self, worker):
        return self.store.get_worker_observations()[worker][wa.QUOTA_LAYER]

    def test_developer_stated_reset_earlier_later_and_exact_thirty_minutes(self):
        cases = (
            ('later than 30m', self.now + timedelta(hours=2)),
            ('earlier than 30m', self.now + timedelta(minutes=10)),
            # #3671 F1: a stated reset equal to observed + 30m must still report stated_reset=True.
            ('exact 30m window', self.now + wa.FRESH_FOR),
        )
        for label, reset_dt in cases:
            with self.subTest(label=label):
                self._observe(reset_at=wa._stamp(reset_dt))
                expected_until = wa._stamp(reset_dt)
                self.assertEqual(self._quota_entry('claude-developer')['fresh_until'],
                                 expected_until)
                self.assertTrue(wa.fresh_quota_fail(self.store, 'claude-developer'))
                self.assertEqual(wa.quota_refusal(self.store, 'claude-developer'),
                                 wa.REFUSAL_CODE)
                self.assertEqual(waq.quota_hold(self.store, 'claude-developer'), {
                    'until': expected_until,
                    'stated_reset': True,
                })

    def test_developer_no_reset_and_invalid_resets_fall_back_to_thirty_minutes(self):
        expected_until = wa._stamp(self.now + wa.FRESH_FOR)
        invalid_resets = (
            None,
            'soon',
            12345,
            '2026-12-06T18:00:00+00:00',
            (self.now + timedelta(minutes=15)).replace(tzinfo=None),
            wa._stamp(self.now),
            wa._stamp(self.now - timedelta(minutes=1)),
            wa._stamp(self.now + wa.MAX_RESET_WINDOW + timedelta(seconds=1)),
        )
        for reset_at in invalid_resets:
            with self.subTest(reset_at=reset_at):
                self._observe(reset_at=reset_at)
                self.assertEqual(self._quota_entry('claude-developer')['fresh_until'],
                                 expected_until)
                self.assertTrue(wa.fresh_quota_fail(self.store, 'claude-developer'))
                self.assertEqual(waq.quota_hold(self.store, 'claude-developer'), {
                    'until': expected_until,
                    'stated_reset': False,
                })

    def test_pass_observation_ignores_reset_and_has_no_hold(self):
        self._observe(code=None, evidence=CLI_USAGE, reset_at=self.now + timedelta(hours=2))
        entry = self._quota_entry('claude-developer')
        self.assertEqual(entry['status'], 'PASS')
        self.assertEqual(entry['fresh_until'], wa._stamp(self.now + wa.FRESH_FOR))
        self.assertFalse(wa.fresh_quota_fail(self.store, 'claude-developer'))
        self.assertIsNone(waq.quota_hold(self.store, 'claude-developer'))

    def test_reviewer_stated_reset_and_fallback(self):
        cases = (
            ('later than 30m', self.now + timedelta(hours=3), True),
            ('earlier than 30m', self.now + timedelta(minutes=12), True),
            ('exact 30m window', self.now + wa.FRESH_FOR, True),
            ('no reset', None, False),
            ('invalid reset', 'not-a-timestamp', False),
            ('past reset', wa._stamp(self.now - timedelta(minutes=5)), False),
            ('beyond max window', wa._stamp(self.now + wa.MAX_RESET_WINDOW + timedelta(seconds=1)),
             False),
        )
        for label, reset_at, expected_stated in cases:
            with self.subTest(label=label):
                result = wa.observe_reviewer(
                    self.store, 'claude-reviewer', task_id=TASK, reviewer_task='rev-1',
                    reason='QUOTA_OR_USAGE_LIMIT', now=self.now, reset_at=reset_at)
                self.assertEqual(result, wa.QUOTA_EXHAUSTED)
                expected_until = wa._stamp(
                    reset_at if expected_stated else self.now + wa.FRESH_FOR)
                self.assertEqual(self._quota_entry('claude-reviewer')['fresh_until'],
                                 expected_until)
                self.assertTrue(wa.fresh_quota_fail(self.store, 'claude-reviewer'))
                self.assertEqual(waq.quota_hold(self.store, 'claude-reviewer'), {
                    'until': expected_until,
                    'stated_reset': expected_stated,
                })

    def test_owner_recovery_ends_stated_and_fallback_holds_and_paused_still_wins(self):
        fail_time = self.now - timedelta(minutes=10)
        comment_time = self.now - timedelta(minutes=2)
        for label, reset_at in (('stated', self.now + timedelta(hours=2)), ('fallback', None)):
            with self.subTest(label=label):
                self._observe(now=fail_time, reset_at=reset_at)
                self.assertTrue(wa.fresh_quota_fail(self.store, 'claude-developer'))
                self.assertIsNotNone(waq.quota_hold(self.store, 'claude-developer'))

                worker_policy_fixture.update(self.policy_path, 'claude-developer', 'PAUSED')
                self.assertIsNone(wa.quota_refusal(self.store, 'claude-developer'))
                worker_policy_fixture.update(self.policy_path, 'claude-developer', 'ALLOWED')
                self.assertEqual(wa.quota_refusal(self.store, 'claude-developer'),
                                 wa.REFUSAL_CODE)

                fake_comment = _make_comment(
                    worker='claude-developer', created_at=wa._stamp(comment_time))
                wa.record_owner_recovery(
                    self.store, 'claude-developer', VALID_RELAY_URL, now=self.now,
                    github_get=mock.Mock(return_value=fake_comment))
                self.assertFalse(wa.fresh_quota_fail(self.store, 'claude-developer'))
                self.assertIsNone(waq.quota_hold(self.store, 'claude-developer'))

    def test_quota_hold_returns_none_for_missing_expired_unreadable_or_no_write(self):
        self.assertIsNone(waq.quota_hold(self.store, 'claude-developer'))
        self.assertIsNone(waq.quota_hold(self.store, 'codex-developer'))
        self.assertIsNone(waq.quota_hold(SimpleNamespace(), 'claude-developer'))
        broken = SimpleNamespace(get_worker_observations=mock.Mock(
            side_effect=LLMToolError('WORKER_AVAILABILITY_INVALID')))
        self.assertIsNone(waq.quota_hold(broken, 'claude-developer'))

        self._observe(now=self.now - timedelta(hours=3),
                      reset_at=self.now - timedelta(hours=1))
        self.assertIsNone(waq.quota_hold(self.store, 'claude-developer'))


if __name__ == '__main__':
    unittest.main()

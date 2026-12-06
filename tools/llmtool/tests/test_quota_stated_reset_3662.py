"""#3662: quota FAIL holds until valid provider-stated reset, else 30 minutes.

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

from llmtool import task_completion  # noqa: E402
from llmtool import task_store  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402
from llmtool import worker_availability_quota as waq  # noqa: E402
from llmtool import worker_dispatch  # noqa: E402
import worker_policy_fixture  # noqa: E402

TASK = '1' * 32
TOKENS = {'prompt_tokens': 120, 'completion_tokens': 30, 'total_tokens': 150}
QUOTA = {'condition': 'QUOTA_EXHAUSTED'}
CLI_USAGE = {'basis': 'CLI_USAGE', 'accepted': True}
REPO = {'slug': 'davidcatcat/davidcattoolsproject', 'dispatch_issue': 289,
        'dispatch_evidence_pr': 1}
RELAY_URL = (
    'https://github.com/davidcatcat/davidcattoolsproject/issues/3662#issuecomment-7454959738'
)


def _developer(profile='claude', code='CLAUDE_QUOTA_EXHAUSTED', evidence=QUOTA,
               usage=None, usage_source='UNKNOWN'):
    execution = {
        'status': 'BLOCKED', 'native_session_id': None, 'process_exit_code': 0,
        'stdout_sha256': 'e' * 64, 'elapsed_ms': 1500,
        'cleanup_status': 'CONFIRMED', 'usage_source': usage_source,
        'source_bytes': None, 'source_file_count': None,
        'source_manifest_sha256': None,
        'provider_evidence': dict(evidence),
    }
    return {
        'assignment_id': '2' * 32, 'provider_profile': profile, 'state': 'BLOCKED',
        'error_code': code, 'usage': None if usage is None else dict(usage),
        'artifact': None, 'execution': execution,
    }


def _record(developer):
    return {'task_id': TASK, 'state': 'PM_RESPONDED', 'developer': developer}


def _relay_comment(worker, created_at):
    stamp = wa._stamp(created_at)
    return {
        'id': 7454959738,
        'html_url': RELAY_URL,
        'issue_url': f"https://api.github.com/repos/{REPO['slug']}/issues/3662",
        'created_at': stamp,
        'updated_at': stamp,
        'body': f"{wa._OWNER_RECOVERY_MARKER}\n{worker}",
    }


class StatedResetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'tasks'
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        self.store = task_store.TaskStore(self.root)
        self.policy_path = worker_policy_fixture.install(self)
        for target, value in (
            ((worker_dispatch, 'repository_config'), REPO),
            ((task_completion, '_trusted_slug'), REPO['slug']),
        ):
            patcher = mock.patch.object(target[0], target[1], return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)

    def quota(self, worker):
        return self.store.get_worker_observations()[worker][wa.QUOTA_LAYER]

    def observe_dev(self, *, now=None, reset_at=None, code='CLAUDE_QUOTA_EXHAUSTED',
                    evidence=QUOTA, usage=None, usage_source='UNKNOWN'):
        record = _record(_developer('claude', code, evidence, usage, usage_source))
        return wa.observe(self.store, record, now=now or self.now, reset_at=reset_at)

    def observe_rev(self, *, now=None, reset_at=None):
        return wa.observe_reviewer(
            self.store, 'claude-reviewer', task_id=TASK, reviewer_task='rev-1',
            reason='QUOTA_OR_USAGE_LIMIT', now=now or self.now, reset_at=reset_at)

    def test_later_stated_reset_holds_past_thirty_minutes_for_dev_and_reviewer(self):
        observed = self.now - timedelta(minutes=40)
        reset_later = self.now + timedelta(minutes=20)  # 60 min after observed
        self.observe_dev(now=observed, reset_at=wa._stamp(reset_later))
        self.observe_rev(now=observed, reset_at=reset_later)

        for worker in ('claude-developer', 'claude-reviewer'):
            with self.subTest(worker=worker):
                entry = self.quota(worker)
                self.assertEqual(entry['status'], 'FAIL')
                self.assertEqual(entry['fresh_until'], wa._stamp(reset_later))
                self.assertTrue(wa.fresh_quota_fail(self.store, worker))
                self.assertEqual(wa.quota_refusal(self.store, worker), wa.REFUSAL_CODE)
                self.assertEqual(
                    waq.quota_hold(self.store, worker),
                    {'fresh_until': wa._stamp(reset_later), 'stated_reset': True},
                )

    def test_later_stated_reset_expires_once_past_reset(self):
        observed = self.now - timedelta(hours=3)
        expired_reset = self.now - timedelta(minutes=1)
        self.observe_dev(now=observed, reset_at=wa._stamp(expired_reset))
        self.observe_rev(now=observed, reset_at=expired_reset)

        for worker in ('claude-developer', 'claude-reviewer'):
            with self.subTest(worker=worker):
                self.assertEqual(self.quota(worker)['status'], 'UNKNOWN')
                self.assertFalse(wa.fresh_quota_fail(self.store, worker))
                self.assertIsNone(wa.quota_refusal(self.store, worker))
                self.assertIsNone(waq.quota_hold(self.store, worker))

    def test_earlier_stated_reset_holds_until_reset_then_expires(self):
        reset_10m = self.now + timedelta(minutes=10)
        self.observe_dev(now=self.now, reset_at=wa._stamp(reset_10m))
        self.observe_rev(now=self.now, reset_at=reset_10m)

        for worker in ('claude-developer', 'claude-reviewer'):
            with self.subTest(phase='fresh', worker=worker):
                entry = self.quota(worker)
                self.assertEqual(entry['status'], 'FAIL')
                self.assertEqual(entry['fresh_until'], wa._stamp(reset_10m))
                self.assertTrue(wa.fresh_quota_fail(self.store, worker))
                self.assertEqual(
                    waq.quota_hold(self.store, worker),
                    {'fresh_until': wa._stamp(reset_10m), 'stated_reset': True},
                )

        # Past the 10m reset (15m ago observed, 5m ago reset), even within 30m: expired.
        observed_old = self.now - timedelta(minutes=15)
        expired_early = self.now - timedelta(minutes=5)
        self.observe_dev(now=observed_old, reset_at=wa._stamp(expired_early))
        self.observe_rev(now=observed_old, reset_at=expired_early)

        for worker in ('claude-developer', 'claude-reviewer'):
            with self.subTest(phase='expired', worker=worker):
                self.assertEqual(self.quota(worker)['status'], 'UNKNOWN')
                self.assertFalse(wa.fresh_quota_fail(self.store, worker))
                self.assertIsNone(waq.quota_hold(self.store, worker))

    def test_no_reset_and_pass_stay_at_thirty_minutes(self):
        expected_fresh = wa._stamp(self.now + wa.FRESH_FOR)
        self.observe_dev(now=self.now, reset_at=None)
        self.observe_rev(now=self.now, reset_at=None)

        for worker in ('claude-developer', 'claude-reviewer'):
            with self.subTest(worker=worker):
                entry = self.quota(worker)
                self.assertEqual(entry['status'], 'FAIL')
                self.assertEqual(entry['fresh_until'], expected_fresh)
                self.assertEqual(
                    waq.quota_hold(self.store, worker),
                    {'fresh_until': expected_fresh, 'stated_reset': False},
                )

        # PASS ignores reset_at and uses 30-minute freshness.
        self.observe_dev(
            now=self.now, reset_at=wa._stamp(self.now + timedelta(hours=2)),
            code=None, evidence=CLI_USAGE, usage=TOKENS, usage_source='CLI_REPORTED',
        )
        entry = self.quota('claude-developer')
        self.assertEqual(entry['status'], 'PASS')
        self.assertEqual(entry['fresh_until'], expected_fresh)
        self.assertIsNone(waq.quota_hold(self.store, 'claude-developer'))

    def test_invalid_reset_forms_fall_back_to_thirty_minutes(self):
        expected_fresh = wa._stamp(self.now + wa.FRESH_FOR)
        invalid_resets = (
            'soon',
            '2026-12-06T18:00:00+00:00',
            123,
            True,
            datetime(2026, 12, 6, 18, 0, 0),  # naive datetime
            self.now,  # equal to observed (not after)
            wa._stamp(self.now - timedelta(seconds=1)),  # before observed
            self.now + wa.MAX_RESET_WINDOW + timedelta(seconds=1),  # beyond max
            self.now + timedelta(days=31),
        )
        for bad_reset in invalid_resets:
            with self.subTest(bad_reset=bad_reset):
                self.observe_dev(now=self.now, reset_at=bad_reset)
                self.observe_rev(now=self.now, reset_at=bad_reset)
                for worker in ('claude-developer', 'claude-reviewer'):
                    entry = self.quota(worker)
                    self.assertEqual(entry['fresh_until'], expected_fresh)
                    self.assertEqual(
                        waq.quota_hold(self.store, worker),
                        {'fresh_until': expected_fresh, 'stated_reset': False},
                    )

        # Exact MAX_RESET_WINDOW boundary is valid.
        boundary = self.now + wa.MAX_RESET_WINDOW
        self.observe_dev(now=self.now, reset_at=wa._stamp(boundary))
        self.assertEqual(self.quota('claude-developer')['fresh_until'], wa._stamp(boundary))
        self.assertEqual(
            waq.quota_hold(self.store, 'claude-developer'),
            {'fresh_until': wa._stamp(boundary), 'stated_reset': True},
        )

    def test_owner_recovery_relay_ends_either_hold_and_paused_still_wins(self):
        cases = (
            ('later_stated_reset', self.now - timedelta(minutes=40), self.now + timedelta(hours=2)),
            ('earlier_stated_reset', self.now - timedelta(minutes=2), self.now + timedelta(minutes=10)),
            ('thirty_min_fallback', self.now - timedelta(minutes=10), None),
        )
        for label, observed, reset_at in cases:
            with self.subTest(label=label):
                self.observe_dev(now=observed, reset_at=reset_at)
                self.assertTrue(wa.fresh_quota_fail(self.store, 'claude-developer'))
                self.assertIsNotNone(waq.quota_hold(self.store, 'claude-developer'))

                comment = _relay_comment('claude-developer', self.now - timedelta(seconds=30))
                wa.record_owner_recovery(
                    self.store, 'claude-developer', RELAY_URL, now=self.now,
                    github_get=mock.Mock(return_value=comment),
                )
                self.assertEqual(self.quota('claude-developer')['status'], 'PASS')
                self.assertFalse(wa.fresh_quota_fail(self.store, 'claude-developer'))
                self.assertIsNone(wa.quota_refusal(self.store, 'claude-developer'))
                self.assertIsNone(waq.quota_hold(self.store, 'claude-developer'))

        # PAUSED dispatch entry still wins over both stated-reset and fallback holds.
        worker_policy_fixture.update(self.policy_path, 'claude-developer', 'PAUSED')
        for reset_at in (self.now + timedelta(hours=2), None):
            self.observe_dev(now=self.now, reset_at=reset_at)
            self.assertIsNone(wa.quota_refusal(self.store, 'claude-developer'))
            decision = worker_dispatch.evaluate('claude-developer')
            self.assertFalse(decision.allowed)
            self.assertEqual(decision.reason_code, 'OWNER_PAUSED')

    def test_quota_hold_returns_none_for_unavailable_or_non_fail_stores(self):
        self.assertIsNone(waq.quota_hold(self.store, 'claude-developer'))
        self.assertIsNone(waq.quota_hold(self.store, 'codex-developer'))
        self.assertIsNone(waq.quota_hold(self.store, None))
        self.assertIsNone(waq.quota_hold(SimpleNamespace(), 'claude-developer'))
        broken = SimpleNamespace(get_worker_observations=mock.Mock(
            side_effect=RuntimeError('unreadable')))
        self.assertIsNone(waq.quota_hold(broken, 'claude-developer'))


if __name__ == '__main__':
    unittest.main()

"""#3662: quota FAIL holds until valid stated reset (earlier or later than 30 min).

Uses scrubbed synthetic records and worker_policy_fixture; never touches real
worker-dispatch.json and uses no credential-shaped values (Owner #763 A).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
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
ASSIGNMENT = '2' * 32
REVIEWER_TASK = '3' * 32
QUOTA = {'condition': 'QUOTA_EXHAUSTED'}
AGY_STATUS = {'basis': 'AGY_STATUS', 'accepted': True}
TOKENS = {'prompt_tokens': 120, 'completion_tokens': 30, 'total_tokens': 150}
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
        'assignment_id': ASSIGNMENT, 'provider_profile': profile, 'state': 'BLOCKED',
        'error_code': code, 'usage': None if usage is None else dict(usage),
        'artifact': None, 'execution': execution,
    }


def _record(developer):
    return {'task_id': TASK, 'state': 'PM_RESPONDED', 'developer': developer}


class _StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / 'tasks'
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        self.store = task_store.TaskStore(self.root)
        self.policy_path = worker_policy_fixture.install(self)
        repo_patcher = mock.patch.object(worker_dispatch, 'repository_config', return_value=REPO)
        repo_patcher.start()
        self.addCleanup(repo_patcher.stop)
        slug_patcher = mock.patch.object(task_completion, '_trusted_slug', return_value=REPO['slug'])
        slug_patcher.start()
        self.addCleanup(slug_patcher.stop)
        self.now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)

    def quota(self, worker):
        return self.store.get_worker_observations()[worker][wa.QUOTA_LAYER]

    def observe(self, profile, code=None, evidence=None, now=None, reset_at=None):
        record = _record(_developer(
            profile, code, evidence,
            TOKENS if evidence is not None else None,
            'CLI_REPORTED' if evidence is not None else 'UNKNOWN',
        ))
        return wa.observe(self.store, record, now=now or self.now, reset_at=reset_at)


class StatedResetTest(_StoreCase):
    def test_developer_later_stated_reset_holds_until_reset(self):
        observed = self.now - timedelta(minutes=45)
        reset_at = self.now + timedelta(minutes=75)
        self.observe('claude', 'CLAUDE_QUOTA_EXHAUSTED', QUOTA, now=observed,
                     reset_at=wa._stamp(reset_at))
        entry = self.quota('claude-developer')
        self.assertEqual(entry['status'], 'FAIL')
        self.assertEqual(entry['fresh_until'], wa._stamp(reset_at))
        self.assertTrue(wa.fresh_quota_fail(self.store, 'claude-developer'))
        self.assertEqual(wa.quota_refusal(self.store, 'claude-developer'), wa.REFUSAL_CODE)

    def test_developer_earlier_stated_reset_holds_until_reset(self):
        reset_10m = self.now + timedelta(minutes=10)
        self.observe('claude', 'CLAUDE_QUOTA_EXHAUSTED', QUOTA, now=self.now,
                     reset_at=wa._stamp(reset_10m))
        entry = self.quota('claude-developer')
        self.assertEqual(entry['status'], 'FAIL')
        self.assertEqual(entry['fresh_until'], wa._stamp(reset_10m))
        self.assertTrue(wa.fresh_quota_fail(self.store, 'claude-developer'))

        # Already expired if observed 20m ago with a +10m reset, even within 30m.
        past_observed = self.now - timedelta(minutes=20)
        past_reset = past_observed + timedelta(minutes=10)
        self.observe('claude', 'CLAUDE_QUOTA_EXHAUSTED', QUOTA, now=past_observed,
                     reset_at=wa._stamp(past_reset))
        self.assertEqual(self.quota('claude-developer')['status'], 'UNKNOWN')
        self.assertFalse(wa.fresh_quota_fail(self.store, 'claude-developer'))

    def test_reviewer_later_and_earlier_stated_reset(self):
        observed = self.now - timedelta(minutes=45)
        later_reset = self.now + timedelta(minutes=75)
        result = wa.observe_reviewer(
            self.store, 'claude-reviewer', task_id=TASK, reviewer_task=REVIEWER_TASK,
            reason='QUOTA_OR_USAGE_LIMIT', now=observed, reset_at=wa._stamp(later_reset),
        )
        self.assertEqual(result, wa.QUOTA_EXHAUSTED)
        entry = self.quota('claude-reviewer')
        self.assertEqual(entry['status'], 'FAIL')
        self.assertEqual(entry['fresh_until'], wa._stamp(later_reset))
        self.assertTrue(wa.fresh_quota_fail(self.store, 'claude-reviewer'))
        self.assertEqual(wa.quota_refusal(self.store, 'claude-reviewer'), wa.REFUSAL_CODE)

        earlier_reset = self.now + timedelta(minutes=10)
        wa.observe_reviewer(
            self.store, 'claude-reviewer', task_id=TASK, reviewer_task=REVIEWER_TASK,
            reason='QUOTA_OR_USAGE_LIMIT', now=self.now, reset_at=wa._stamp(earlier_reset),
        )
        self.assertEqual(self.quota('claude-reviewer')['fresh_until'], wa._stamp(earlier_reset))

    def test_no_reset_and_pass_behave_as_before(self):
        default_fresh = wa._stamp(self.now + wa.FRESH_FOR)
        self.observe('claude', 'CLAUDE_QUOTA_EXHAUSTED', QUOTA, reset_at=None)
        self.assertEqual(self.quota('claude-developer')['fresh_until'], default_fresh)

        wa.observe_reviewer(
            self.store, 'claude-reviewer', task_id=TASK, reviewer_task=REVIEWER_TASK,
            reason='QUOTA_OR_USAGE_LIMIT', now=self.now, reset_at=None,
        )
        self.assertEqual(self.quota('claude-reviewer')['fresh_until'], default_fresh)

        later_reset = self.now + timedelta(hours=2)
        self.observe('agy', None, AGY_STATUS, reset_at=wa._stamp(later_reset))
        self.assertEqual(self.quota('agy')['status'], 'PASS')
        self.assertEqual(self.quota('agy')['fresh_until'], default_fresh)

    def test_invalid_not_after_and_beyond_max_fall_back_to_thirty_minutes(self):
        default_fresh = wa._stamp(self.now + wa.FRESH_FOR)
        naive_dt = datetime(2026, 12, 6, 12, 0, 0)
        bad_resets = (
            'soon',
            '2026-12-06T12:00:00+00:00',
            '2026-12-06T12:00:00.000Z',
            123,
            True,
            naive_dt,
            wa._stamp(self.now),
            self.now,
            wa._stamp(self.now - timedelta(seconds=1)),
            wa._stamp(self.now + wa.MAX_RESET_WINDOW + timedelta(seconds=1)),
            self.now + timedelta(days=31),
        )
        for bad_reset in bad_resets:
            with self.subTest(bad_reset=bad_reset):
                self.observe('claude', 'CLAUDE_QUOTA_EXHAUSTED', QUOTA, reset_at=bad_reset)
                self.assertEqual(self.quota('claude-developer')['fresh_until'], default_fresh)
                wa.observe_reviewer(
                    self.store, 'claude-reviewer', task_id=TASK, reviewer_task=REVIEWER_TASK,
                    reason='QUOTA_OR_USAGE_LIMIT', now=self.now, reset_at=bad_reset,
                )
                self.assertEqual(self.quota('claude-reviewer')['fresh_until'], default_fresh)

    def test_owner_recovery_ends_either_hold_and_paused_still_wins(self):
        for label, reset_at in (
            ('default_30m', None),
            ('later_stated', wa._stamp(self.now + timedelta(hours=3))),
        ):
            with self.subTest(kind=label):
                fail_time = self.now - timedelta(minutes=10)
                comment_time = self.now - timedelta(minutes=2)
                self.observe('opencode', 'OPENCODE_FREE_LIMIT', QUOTA, now=fail_time,
                             reset_at=reset_at)
                self.assertTrue(wa.fresh_quota_fail(self.store, 'opencode-developer'))
                fake_comment = {
                    'id': 7454959738,
                    'html_url': VALID_RELAY_URL,
                    'issue_url': f"https://api.github.com/repos/{REPO['slug']}/issues/3662",
                    'created_at': wa._stamp(comment_time),
                    'updated_at': wa._stamp(comment_time),
                    'body': f"{wa._OWNER_RECOVERY_MARKER}\nopencode-developer\n",
                }
                result = wa.record_owner_recovery(
                    self.store, 'opencode-developer', VALID_RELAY_URL, now=self.now,
                    github_get=mock.Mock(return_value=fake_comment),
                )
                self.assertEqual(result['after']['status'], 'PASS')
                self.assertFalse(wa.fresh_quota_fail(self.store, 'opencode-developer'))
                self.assertIsNone(wa.quota_refusal(self.store, 'opencode-developer'))

        # PAUSED still wins over a fresh FAIL or recovery PASS.
        worker_policy_fixture.update(self.policy_path, 'opencode-developer', 'PAUSED')
        self.observe('opencode', 'OPENCODE_FREE_LIMIT', QUOTA,
                     reset_at=wa._stamp(self.now + timedelta(hours=3)))
        self.assertIsNone(wa.quota_refusal(self.store, 'opencode-developer'))
        decision = worker_dispatch.evaluate('opencode-developer')
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason_code, 'OWNER_PAUSED')

    def test_quota_hold_until_reads_stored_end_without_origin_metadata(self):
        self.assertIsNone(waq.quota_hold_until(self.store, 'claude-developer'))

        # No stated reset: returns observed + 30m timestamp string.
        self.observe('claude', 'CLAUDE_QUOTA_EXHAUSTED', QUOTA, reset_at=None)
        self.assertEqual(
            waq.quota_hold_until(self.store, 'claude-developer'),
            wa._stamp(self.now + wa.FRESH_FOR),
        )
        self.assertEqual(wa.quota_refusal(self.store, 'claude-developer'), wa.REFUSAL_CODE)

        # Stated reset equal to observed + 30m: returns the exact same plain string.
        equal_30m = self.now + wa.FRESH_FOR
        self.observe('claude', 'CLAUDE_QUOTA_EXHAUSTED', QUOTA, reset_at=wa._stamp(equal_30m))
        self.assertEqual(
            waq.quota_hold_until(self.store, 'claude-developer'),
            wa._stamp(equal_30m),
        )
        self.assertIs(type(waq.quota_hold_until(self.store, 'claude-developer')), str)

        # Later stated reset: returns the later timestamp string.
        later_2h = self.now + timedelta(hours=2)
        self.observe('claude', 'CLAUDE_QUOTA_EXHAUSTED', QUOTA, reset_at=wa._stamp(later_2h))
        self.assertEqual(
            waq.quota_hold_until(self.store, 'claude-developer'),
            wa._stamp(later_2h),
        )

        # PASS, expired FAIL, NO_WRITE_WORKERS, invalid worker, unreadable store -> None.
        self.observe('agy', None, AGY_STATUS)
        self.assertIsNone(waq.quota_hold_until(self.store, 'agy'))
        self.observe('opencode', 'OPENCODE_FREE_LIMIT', QUOTA,
                     now=self.now - timedelta(hours=2))
        self.assertIsNone(waq.quota_hold_until(self.store, 'opencode-developer'))
        self.assertIsNone(waq.quota_hold_until(self.store, 'codex-developer'))
        self.assertIsNone(waq.quota_hold_until(self.store, None))
        self.assertIsNone(waq.quota_hold_until(SimpleNamespace(), 'claude-developer'))

    def test_evidence_digest_matches_main_for_developer_and_reviewer(self):
        expected_dev_fail = hashlib.sha256(json.dumps({
            'task_id': TASK,
            'assignment_id': ASSIGNMENT,
            'worker_key': 'claude-developer',
            'result': wa.QUOTA_EXHAUSTED,
        }, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()

        for reset_at in (None, wa._stamp(self.now + timedelta(hours=2))):
            with self.subTest(reset_at=reset_at):
                self.observe('claude', 'CLAUDE_QUOTA_EXHAUSTED', QUOTA, reset_at=reset_at)
                self.assertEqual(self.quota('claude-developer')['evidence_sha256'], expected_dev_fail)

        expected_dev_pass = hashlib.sha256(json.dumps({
            'task_id': TASK,
            'assignment_id': ASSIGNMENT,
            'worker_key': 'agy',
            'result': wa.AVAILABLE,
        }, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
        self.observe('agy', None, AGY_STATUS)
        self.assertEqual(self.quota('agy')['evidence_sha256'], expected_dev_pass)

        expected_rev_fail = hashlib.sha256(json.dumps({
            'task_id': TASK,
            'reviewer_task': REVIEWER_TASK,
            'worker_key': 'claude-reviewer',
            'result': wa.QUOTA_EXHAUSTED,
        }, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
        wa.observe_reviewer(
            self.store, 'claude-reviewer', task_id=TASK, reviewer_task=REVIEWER_TASK,
            reason='QUOTA_OR_USAGE_LIMIT', now=self.now,
            reset_at=wa._stamp(self.now + timedelta(hours=2)),
        )
        self.assertEqual(self.quota('claude-reviewer')['evidence_sha256'], expected_rev_fail)


if __name__ == '__main__':
    unittest.main()

"""#3614: unit tests for UNKNOWN dispute arbiter claim reason and session status."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import (  # noqa: E402
    review_dispatch,
    task_store,
    task_submission_cli,
    worker_availability,
)
from test_claude_reviewer_synchronous_4203 import legacy_bridge_failure
from llmtool.errors import LLMToolError  # noqa: E402

import test_dispute_arbitrate_launch as tdal  # noqa: E402
import test_dispute_store_schema as tdss  # noqa: E402


TASK = tdal.TASK
RUN = tdal.RUN
HEAD = tdal.HEAD
NEW_HEAD = tdal.NEW_HEAD
PR = tdal.PR
FINDING = tdal.FINDING
THREAD_ID = tdal.THREAD_ID


def setUpModule():
    tdal.review_trust_fixture.start_module()


def tearDownModule():
    tdal.review_trust_fixture.stop_module()


def _no_rule_files_github_get(*, pr_number=PR, head=HEAD):
    def _get(path):
        if path == f'pulls/{pr_number}':
            return {'number': pr_number, 'head': {'sha': head}, 'base': {'sha': '0' * 40}}
        if path == f'pulls/{pr_number}/files?per_page=100':
            return [{'filename': 'README.md'}]
        raise AssertionError(f'unexpected github_get path: {path}')
    return _get


class ArbiterUnknownReasonDispatchTests(tdal._ArbitrateLaunchCase):
    def _arbiter_claim_from_store(self):
        stored = self.store.get(TASK)
        claims = [c for c in stored['review_dispatch_claim'] if c.get('purpose') == 'dispute_ruling']
        self.assertEqual(len(claims), 1)
        return claims[0]

    def test_known_failure_reason_after_session_started(self):
        self._seed()
        raw_jsonl = tdal._codex_jsonl('not-json-at-all')
        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(returncode=0, stdout=raw_jsonl, stderr=b'')), \
             patch('llmtool.codex_direct_developer.validate_profile'):
            with self.assertRaises(LLMToolError) as caught:
                task_submission_cli.dispute_arbitrate(
                    self.store, TASK, pr=PR, finding_id=FINDING,
                    current_head=lambda _r, _p: HEAD,
                    github_get=lambda _p: tdal._dispute_comment(),
                    create_d6=self.fake_create_d6,
                    bind_session=self.fake_bind,
                )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        ac = self._arbiter_claim_from_store()
        self.assertEqual(ac['state'], 'UNKNOWN')
        self.assertEqual(ac['failure_reason'], 'VERDICT_NOT_JSON')
        self.assertNotIn('unknown_reason', ac)
        self.assertEqual(ac['native_session_id'], THREAD_ID)
        self.assertNotIn('session_status', ac)

    def test_non_failure_reason_after_session_started_preserves_outcome_unknown(self):
        self._seed()
        raw_jsonl = tdal._codex_jsonl({
            'task_id': TASK, 'run_id': RUN, 'head': HEAD,
            'outcome': 'UPHELD', 'ruling': tdal._ruling_text(actor='Codex'),
        })

        def failing_bind(**_kwargs):
            raise RuntimeError('bind-boom')

        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(returncode=0, stdout=raw_jsonl, stderr=b'')), \
             patch('llmtool.codex_direct_developer.validate_profile'):
            with self.assertRaises(LLMToolError) as caught:
                task_submission_cli.dispute_arbitrate(
                    self.store, TASK, pr=PR, finding_id=FINDING,
                    current_head=lambda _r, _p: HEAD,
                    github_get=lambda _p: tdal._dispute_comment(),
                    create_d6=self.fake_create_d6,
                    bind_session=failing_bind,
                )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
        ac = self._arbiter_claim_from_store()
        self.assertEqual(ac['state'], 'UNKNOWN')
        self.assertEqual(ac['unknown_reason'], 'CAUSE_NOT_ESTABLISHED')
        self.assertNotIn('failure_reason', ac)
        self.assertEqual(ac['native_session_id'], THREAD_ID)
        self.assertNotIn('session_status', ac)

    def test_nonzero_codex_exit_after_session_started_records_session_and_reason(self):
        self._seed()
        raw_jsonl = (json.dumps({'type': 'thread.started', 'thread_id': THREAD_ID}) + '\n').encode('utf-8')
        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(
                              returncode=1, stdout=raw_jsonl, stderr=b'rate limit exceeded')), \
             patch('llmtool.codex_direct_developer.validate_profile'):
            with self.assertRaises(LLMToolError) as caught:
                task_submission_cli.dispute_arbitrate(
                    self.store, TASK, pr=PR, finding_id=FINDING,
                    current_head=lambda _r, _p: HEAD,
                    github_get=lambda _p: tdal._dispute_comment(),
                    create_d6=self.fake_create_d6,
                    bind_session=self.fake_bind,
                )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        ac = self._arbiter_claim_from_store()
        self.assertEqual(ac['state'], 'UNKNOWN')
        self.assertEqual(ac['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
        self.assertEqual(ac['native_session_id'], THREAD_ID)
        self.assertNotIn('session_status', ac)

    def test_known_failure_reason_before_session_started(self):
        self._seed()

        def failing_create_d6(**_kwargs):
            review_dispatch._refuse('REVIEWER_D6_CREATE_FAILED', reason='REVIEWER_D6_CREATE_FAILED')

        with self.assertRaises(LLMToolError) as caught:
            task_submission_cli.dispute_arbitrate(
                self.store, TASK, pr=PR, finding_id=FINDING,
                current_head=lambda _r, _p: HEAD,
                github_get=lambda _p: tdal._dispute_comment(),
                create_d6=failing_create_d6,
                bind_session=self.fake_bind,
            )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEWER_D6_CREATE_FAILED')
        ac = self._arbiter_claim_from_store()
        self.assertEqual(ac['state'], 'UNKNOWN')
        self.assertEqual(ac['failure_reason'], 'REVIEWER_D6_CREATE_FAILED')
        self.assertNotIn('unknown_reason', ac)
        self.assertIsNone(ac['native_session_id'])
        self.assertEqual(ac['session_status'], 'NOT_STARTED')

    def test_non_failure_reason_before_session_started(self):
        self._seed()

        def mismatch_create_d6(**kwargs):
            self.fake_create_d6(**kwargs)
            self.d6_records[kwargs['task_id']].result_sha = NEW_HEAD

        with self.assertRaises(LLMToolError) as caught:
            task_submission_cli.dispute_arbitrate(
                self.store, TASK, pr=PR, finding_id=FINDING,
                current_head=lambda _r, _p: HEAD,
                github_get=lambda _p: tdal._dispute_comment(),
                create_d6=mismatch_create_d6,
                bind_session=self.fake_bind,
            )
        self.assertEqual(caught.exception.dispute_code, 'DISPUTE_ARBITER_UNVERIFIED')
        ac = self._arbiter_claim_from_store()
        self.assertEqual(ac['state'], 'UNKNOWN')
        self.assertEqual(ac['unknown_reason'], 'REVIEWER_NOT_STARTED')
        self.assertNotIn('failure_reason', ac)
        self.assertIsNone(ac['native_session_id'])
        self.assertEqual(ac['session_status'], 'NOT_STARTED')

    def test_failed_claude_dispatch_receipt_preserves_actual_session_id(self):
        self._seed(claims=[tdal._formal_claim(actor='Codex', account_mode='CODEX_CLI')])
        receipt = {
            'result': 'FAILED',
            'actual_session_id': tdal.CLAUDE_SESSION,
            'reason': 'DISPATCH_FAILED',
        }
        with legacy_bridge_failure(self.store, registered=True), patch.object(review_dispatch, '_helper_script',
                          return_value=Path('/tmp/claude_bg_dispatch.py')), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(
                              returncode=1,
                              stdout=json.dumps(receipt).encode('utf-8'),
                              stderr=b'')):
            with self.assertRaises(LLMToolError) as caught:
                task_submission_cli.dispute_arbitrate(
                    self.store, TASK, pr=PR, finding_id=FINDING,
                    current_head=lambda _r, _p: HEAD,
                    github_get=lambda _p: tdal._dispute_comment(),
                    create_d6=self.fake_create_d6,
                    bind_session=self.fake_bind,
                )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
        ac = self._arbiter_claim_from_store()
        self.assertEqual(ac['state'], 'UNKNOWN')
        self.assertEqual(ac['native_session_id'], tdal.CLAUDE_SESSION)
        self.assertNotIn('session_status', ac)
        self.assertEqual(ac['unknown_reason'], 'CAUSE_NOT_ESTABLISHED')

    def test_claude_arbiter_session_with_only_the_limit_message_is_a_quota_stop(self):
        # #4150: the bridge receipt for a started session whose only answer was
        # the limit message (pinned from a recorded transcript in
        # test_reviewer_limit_session_4150). It carries no provider text.
        self._seed(claims=[tdal._formal_claim(actor='Codex', account_mode='CODEX_CLI')])
        reset = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(
            microsecond=0).strftime('%Y-%m-%dT%H:%M:%SZ')
        receipt = {
            'result': 'NOT_DELIVERED',
            'actual_session_id': tdal.CLAUDE_SESSION,
            'reason': 'QUOTA_OR_USAGE_LIMIT',
            'quota_reset_at': reset,
        }
        with legacy_bridge_failure(self.store, registered=True), patch.object(review_dispatch, '_helper_script',
                          return_value=Path('/tmp/claude_bg_dispatch.py')), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(
                              returncode=1,
                              stdout=json.dumps(receipt).encode('utf-8'),
                              stderr=b'')):
            with self.assertRaises(LLMToolError) as caught:
                task_submission_cli.dispute_arbitrate(
                    self.store, TASK, pr=PR, finding_id=FINDING,
                    current_head=lambda _r, _p: HEAD,
                    github_get=lambda _p: tdal._dispute_comment(),
                    create_d6=self.fake_create_d6,
                    bind_session=self.fake_bind,
                )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
        ac = self._arbiter_claim_from_store()
        self.assertEqual(ac['state'], 'UNKNOWN')
        self.assertEqual(ac['unknown_reason'], 'QUOTA_OR_USAGE_LIMIT')
        self.assertEqual(ac['native_session_id'], tdal.CLAUDE_SESSION)
        self.assertNotIn('quota_reset_at', ac)
        quota = self.store.get_worker_observations()['claude-reviewer']['quota']
        self.assertEqual(quota['status'], 'FAIL')
        self.assertEqual(quota['fresh_until'], reset)
        # The next dispatch to that Reviewer is refused by the selection gate
        # every arbiter and review dispatch passes before any run.
        with self.assertRaises(LLMToolError) as refused:
            review_dispatch._select_reviewer(
                self.store.get(TASK), 'claude-reviewer', store=self.store)
        self.assertEqual(refused.exception.review_dispatch_code,
                         worker_availability.REFUSAL_CODE)

    def test_codex_timeout_preserves_thread_id_from_stdout(self):
        self._seed()
        raw_jsonl = (json.dumps({'type': 'thread.started', 'thread_id': THREAD_ID}) + '\n').encode('utf-8')
        timeout_exc = subprocess.TimeoutExpired(cmd=['codex'], timeout=10, output=raw_jsonl)
        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run', side_effect=timeout_exc), \
             patch('llmtool.codex_direct_developer.validate_profile'):
            with self.assertRaises(LLMToolError) as caught:
                task_submission_cli.dispute_arbitrate(
                    self.store, TASK, pr=PR, finding_id=FINDING,
                    current_head=lambda _r, _p: HEAD,
                    github_get=lambda _p: tdal._dispute_comment(),
                    create_d6=self.fake_create_d6,
                    bind_session=self.fake_bind,
                )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEWER_TIMEOUT')
        ac = self._arbiter_claim_from_store()
        self.assertEqual(ac['state'], 'UNKNOWN')
        self.assertEqual(ac['native_session_id'], THREAD_ID)
        self.assertNotIn('session_status', ac)
        self.assertEqual(ac['unknown_reason'], 'CAUSE_NOT_ESTABLISHED')

    def test_codex_timeout_without_stdout_records_unobserved_session_status(self):
        self._seed()
        timeout_exc = subprocess.TimeoutExpired(cmd=['codex'], timeout=10, output=b'')
        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run', side_effect=timeout_exc), \
             patch('llmtool.codex_direct_developer.validate_profile'):
            with self.assertRaises(LLMToolError) as caught:
                task_submission_cli.dispute_arbitrate(
                    self.store, TASK, pr=PR, finding_id=FINDING,
                    current_head=lambda _r, _p: HEAD,
                    github_get=lambda _p: tdal._dispute_comment(),
                    create_d6=self.fake_create_d6,
                    bind_session=self.fake_bind,
                )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEWER_TIMEOUT')
        ac = self._arbiter_claim_from_store()
        self.assertEqual(ac['state'], 'UNKNOWN')
        self.assertIsNone(ac['native_session_id'])
        self.assertEqual(ac['session_status'], 'UNOBSERVED')
        self.assertEqual(ac['unknown_reason'], 'CAUSE_NOT_ESTABLISHED')

    def test_nonzero_codex_exit_with_thread_started_after_nonzero_scan_bytes(self):
        self._seed()
        filler = json.dumps({
            'type': 'item.completed',
            'item': {'type': 'reasoning', 'text': 'x' * (review_dispatch._NONZERO_SCAN_BYTES + 1024)},
        })
        thread_line = json.dumps({'type': 'thread.started', 'thread_id': THREAD_ID})
        raw_jsonl = (filler + '\n' + thread_line + '\n').encode('utf-8')
        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(returncode=1, stdout=raw_jsonl, stderr=b'')), \
             patch('llmtool.codex_direct_developer.validate_profile'):
            with self.assertRaises(LLMToolError) as caught:
                task_submission_cli.dispute_arbitrate(
                    self.store, TASK, pr=PR, finding_id=FINDING,
                    current_head=lambda _r, _p: HEAD,
                    github_get=lambda _p: tdal._dispute_comment(),
                    create_d6=self.fake_create_d6,
                    bind_session=self.fake_bind,
                )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        ac = self._arbiter_claim_from_store()
        self.assertEqual(ac['state'], 'UNKNOWN')
        self.assertEqual(ac['native_session_id'], THREAD_ID)
        self.assertNotIn('session_status', ac)
        self.assertEqual(ac['unknown_reason'], 'CAUSE_NOT_ESTABLISHED')

    def test_formal_review_codex_timeout_does_not_propagate_session_id(self):
        self._seed(claims=[], disputes=[])
        raw_jsonl = (json.dumps({'type': 'thread.started', 'thread_id': THREAD_ID}) + '\n').encode('utf-8')
        timeout_exc = subprocess.TimeoutExpired(cmd=['codex'], timeout=10, output=raw_jsonl)
        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run', side_effect=timeout_exc), \
             patch('llmtool.codex_direct_developer.validate_profile'):
            with self.assertRaises(LLMToolError) as caught:
                review_dispatch.dispatch_review(
                    store=self.store, task_id=TASK, executor_task=tdal.EXECUTOR,
                    pr_number=PR, version=1, github_get=_no_rule_files_github_get(),
                    create_d6=self.fake_create_d6,
                    bind_session=self.fake_bind, prompt_renderer=lambda *_args: 'PROMPT',
                    reviewer='codex-reviewer',
                )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEWER_TIMEOUT')
        claims = self.store.get(TASK)['review_dispatch_claim']
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]['state'], 'UNKNOWN')
        self.assertIsNone(claims[0]['native_session_id'])
        self.assertNotIn('session_status', claims[0])

    def test_formal_review_failed_claude_receipt_does_not_propagate_session_id(self):
        self._seed(claims=[], disputes=[])
        receipt = {
            'result': 'FAILED',
            'actual_session_id': tdal.CLAUDE_SESSION,
            'reason': 'DISPATCH_FAILED',
        }
        with legacy_bridge_failure(self.store, registered=True), patch.object(review_dispatch, '_helper_script',
                          return_value=Path('/tmp/claude_bg_dispatch.py')), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(
                              returncode=1,
                              stdout=json.dumps(receipt).encode('utf-8'),
                              stderr=b'')):
            with self.assertRaises(LLMToolError) as caught:
                review_dispatch.dispatch_review(
                    store=self.store, task_id=TASK, executor_task=tdal.EXECUTOR,
                    pr_number=PR, version=1, github_get=_no_rule_files_github_get(),
                    create_d6=self.fake_create_d6,
                    bind_session=self.fake_bind, prompt_renderer=lambda *_args: 'PROMPT',
                    reviewer='claude-reviewer',
                )
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_DISPATCH_OUTCOME_UNKNOWN')
        claims = self.store.get(TASK)['review_dispatch_claim']
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]['state'], 'UNKNOWN')
        self.assertIsNone(claims[0]['native_session_id'])
        self.assertNotIn('session_status', claims[0])


class ArbiterUnknownStoreSchemaTests(tdss.DisputeStoreSchemaTests):
    def test_store_accepts_unknown_reason_and_session_status_on_unknown_ruling_claim(self):
        for extra in (
            {'unknown_reason': 'REVIEWER_NOT_STARTED', 'session_status': 'NOT_STARTED'},
            {'unknown_reason': 'CAUSE_NOT_ESTABLISHED', 'session_status': 'UNOBSERVED'},
            {'unknown_reason': 'CAUSE_NOT_ESTABLISHED', 'native_session_id': tdss.CODEX_THREAD},
            {'failure_reason': 'REVIEWER_D6_CREATE_FAILED', 'session_status': 'NOT_STARTED'},
        ):
            with self.subTest(extra=extra):
                store, _ = self._new_store(with_history=True)
                rec = self._claim_arbiter(store, reviewer='codex-reviewer', with_history=True)
                unknown = dict(
                    rec['review_dispatch_claim'][1],
                    state='UNKNOWN',
                    updated_at=tdss.STAMP_3,
                    **extra,
                )
                entry = dict(rec['review_disputes'][0])
                entry['history'] = list(entry['history']) + [
                    tdss._history_event('ARBITER_UNKNOWN', at=tdss.STAMP_3, refs={
                        'reviewer_task': tdss.ARBITER_REVIEWER, 'version': 2,
                    }),
                ]
                saved = store.compare_and_update(
                    tdss.TASK,
                    expected={'record_sha256': rec['record_sha256']},
                    review_dispatch_claim=[rec['review_dispatch_claim'][0], unknown],
                    review_disputes=[entry],
                )
                self.assertEqual(store.get(tdss.TASK), saved)

    def test_store_refuses_invalid_unknown_reason_and_session_status(self):
        store, path = self._new_store(with_history=True)
        rec = self._claim_arbiter(store, reviewer='codex-reviewer', with_history=True)
        base_unknown = dict(
            rec['review_dispatch_claim'][1],
            state='UNKNOWN',
            updated_at=tdss.STAMP_3,
        )
        bad_claims = (
            dict(base_unknown, unknown_reason='NOT_A_REASON', session_status='NOT_STARTED'),
            dict(base_unknown, unknown_reason=123, session_status='NOT_STARTED'),
            dict(base_unknown, unknown_reason='REVIEWER_NOT_STARTED', session_status='STARTED'),
            dict(base_unknown, unknown_reason='REVIEWER_NOT_STARTED', session_status=None),
            dict(base_unknown, unknown_reason='CAUSE_NOT_ESTABLISHED',
                 native_session_id=tdss.CODEX_THREAD, session_status='NOT_STARTED'),
            dict(rec['review_dispatch_claim'][1], state='DISPATCHED',
                 native_session_id=tdss.CODEX_THREAD, updated_at=tdss.STAMP_3,
                 session_status='NOT_STARTED'),
        )
        for bad_claim in bad_claims:
            with self.subTest(bad_claim=bad_claim):
                before = path.read_bytes()
                with self.assertRaises(LLMToolError) as caught:
                    store.compare_and_update(
                        tdss.TASK,
                        expected={'record_sha256': rec['record_sha256']},
                        review_dispatch_claim=[rec['review_dispatch_claim'][0], bad_claim],
                    )
                self.assertEqual(caught.exception.task_store_error_code,
                                 'REVIEW_DISPATCH_CLAIM_INVALID')
                self.assertEqual(path.read_bytes(), before)

    def test_store_refuses_session_status_on_non_ruling_claim(self):
        store, path = self._new_store(with_dispute=False)
        rec = store.get(tdss.TASK)
        formal_claimed = {
            'executor_task': tdss.EXECUTOR,
            'pr': tdss.PR,
            'head_sha': tdss.HEAD,
            'version': 2,
            'state': 'CLAIMED',
            'reviewer_task': tdss.FORMAL_REVIEWER,
            'native_session_id': None,
            'account_mode': 'ROLES',
            'claimed_at': tdss.STAMP_2,
            'updated_at': tdss.STAMP_2,
        }
        rec = store.compare_and_update(
            tdss.TASK,
            expected={'record_sha256': rec['record_sha256']},
            review_dispatch_claim=rec['review_dispatch_claim'] + [formal_claimed],
        )
        formal_unknown = dict(
            formal_claimed,
            state='UNKNOWN',
            updated_at=tdss.STAMP_3,
            unknown_reason='REVIEWER_NOT_STARTED',
            session_status='NOT_STARTED',
        )
        before = path.read_bytes()
        with self.assertRaises(LLMToolError) as caught:
            store.compare_and_update(
                tdss.TASK,
                expected={'record_sha256': rec['record_sha256']},
                review_dispatch_claim=[rec['review_dispatch_claim'][0], formal_unknown],
            )
        self.assertEqual(caught.exception.task_store_error_code,
                         'REVIEW_DISPATCH_CLAIM_INVALID')
        self.assertEqual(path.read_bytes(), before)

    def test_legacy_unknown_arbiter_claim_without_reason_still_loads(self):
        store, path = self._new_store(with_history=True)
        rec = self._claim_arbiter(store, reviewer='codex-reviewer', with_history=True)
        legacy_unknown = dict(
            rec['review_dispatch_claim'][1],
            state='UNKNOWN',
            updated_at=tdss.STAMP_3,
        )
        raw = json.loads(path.read_bytes().decode('utf-8'))
        raw['review_dispatch_claim'] = [raw['review_dispatch_claim'][0], legacy_unknown]
        raw['record_sha256'] = task_store._digest(raw)
        path.write_bytes(task_store._json_bytes(raw))
        loaded = store.get(tdss.TASK)
        self.assertEqual(loaded['review_dispatch_claim'][1]['state'], 'UNKNOWN')
        self.assertNotIn('unknown_reason', loaded['review_dispatch_claim'][1])
        self.assertNotIn('session_status', loaded['review_dispatch_claim'][1])
        task_store._validate(loaded)


if __name__ == '__main__':
    unittest.main()

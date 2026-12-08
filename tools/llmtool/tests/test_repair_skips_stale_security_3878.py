"""#3878: review repair skips a stale security FAIL once a later head passed security.

When an earlier head's pending security FAIL was already resolved by a
COMPLETED security PASS at a later head of the same PR, task repair skips that
stale security FAIL and reaches the formal FAIL at the current D6 head without
acknowledging or altering the skipped event.
"""

import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from llmtool import review_repair, review_result, task_store
from llmtool.errors import LLMToolError

try:
    from tests.test_security_review_bound_dispatch_3628 import (  # noqa: F401
        EXECUTOR, HEAD, NEW_HEAD, PR, RUN, STAMP, TASK, _make_task_record,
        _verdict_text, setUpModule, tearDownModule)
except ImportError:
    from test_security_review_bound_dispatch_3628 import (  # noqa: F401
        EXECUTOR, HEAD, NEW_HEAD, PR, RUN, STAMP, TASK, _make_task_record,
        _verdict_text, setUpModule, tearDownModule)


EARLY_HEAD = HEAD
PASS_HEAD = 'd' * 40
CURR_HEAD = NEW_HEAD
COMMENT_ID = 42


def _security_claim(digest, *, head, version, verdict='FIX', state='COMPLETED'):
    claim = {
        'executor_task': EXECUTOR, 'pr': PR, 'head_sha': head,
        'version': version, 'state': state,
        'reviewer_task': 'reviewer-' + '1' * 20,
        'native_session_id': 'thread-sec' if state == 'COMPLETED' else None,
        'account_mode': 'ROLES', 'claimed_at': STAMP, 'updated_at': STAMP,
        'review_kind': 'security',
    }
    if state == 'COMPLETED':
        text = _verdict_text(
            task_id=TASK, digest=digest,
            verdict='PASS' if verdict == 'PASS' else 'FAIL',
            version=version, head=head, kind='security')
        claim['review_result'] = {
            'task_id': TASK, 'run_id': RUN, 'contract_digest': digest,
            'head': head, 'verdict': verdict, 'review_text': text,
        }
    return claim


def _formal_claim(*, head=CURR_HEAD, version=1):
    return {
        'executor_task': EXECUTOR, 'pr': PR, 'head_sha': head,
        'version': version, 'state': 'DISPATCHED',
        'reviewer_task': 'reviewer-' + '2' * 20,
        'native_session_id': 'thread-formal',
        'account_mode': 'CODEX_CLI', 'claimed_at': STAMP, 'updated_at': STAMP,
        'review_kind': 'formal',
    }


def _security_fail_event(head, *, version, received_at):
    event_id = review_result.verdict_event_id(
        TASK, RUN, head, version, 'REVIEW_FAIL', 0, kind='security')
    return {
        'event_id': event_id, 'run_id': RUN,
        'session_id': 'secreview-' + event_id,
        'source': 'REVIEWER', 'source_sha': head,
        'sequence': 0, 'state': 'PENDING',
        'received_at': received_at, 'review_kind': 'security',
    }


def _formal_fail_event(head=CURR_HEAD, *, version=1, received_at='2026-12-08T02:00:00Z'):
    event_id = review_result.verdict_event_id(
        TASK, RUN, head, version, 'REVIEW_FAIL', COMMENT_ID)
    return {
        'event_id': event_id, 'run_id': RUN,
        'session_id': 'review-' + event_id,
        'source': 'REVIEWER', 'source_sha': head,
        'sequence': 0, 'state': 'PENDING',
        'received_at': received_at, 'review_kind': 'formal',
    }


class RepairSkipsStaleSecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = task_store.TaskStore(Path(self.temp.name).resolve() / 'tasks')

    def _seed_task(self, *, claims, events):
        record = self.store.create(_make_task_record(profile='agy'))
        digest = record['task_binding']['contract_digest']
        built_claims = claims(digest)
        written_claims = []
        for claim in built_claims:
            claimed = dict(claim, state='CLAIMED', native_session_id=None)
            claimed.pop('review_result', None)
            written_claims.append(claimed)
            record = self.store.compare_and_update(
                TASK, expected={'record_sha256': record['record_sha256']},
                review_dispatch_claim=list(written_claims))
            if claim['state'] != 'CLAIMED':
                written_claims[-1] = claim
                record = self.store.compare_and_update(
                    TASK, expected={'record_sha256': record['record_sha256']},
                    review_dispatch_claim=list(written_claims))
        for event in events:
            self.store.record_completion_event(
                TASK,
                event_id=event['event_id'],
                run_id=event['run_id'],
                session_id=event['session_id'],
                source=event['source'],
                source_sha=event['source_sha'],
                sequence=event['sequence'],
                payload_sha256='0' * 64,
                review_kind=event.get('review_kind'),
            )
        record = self.store.get(TASK)
        return record, digest

    def _run_repair(self, digest, *, current_head=CURR_HEAD, formal_head=CURR_HEAD):
        packets = []
        comment_body = _verdict_text(
            task_id=TASK, digest=digest, verdict='FAIL',
            version=1, head=formal_head, kind='formal')

        def github_get(path):
            if path == f'issues/{PR}/comments?per_page=100':
                return [{'id': COMMENT_ID, 'body': comment_body,
                         'created_at': STAMP, 'updated_at': STAMP}]
            raise AssertionError(f'unexpected github_get: {path}')

        def recorder(*, task, developer, packet, attempt, store, repair_task_id):
            packets.append(packet)
            return {'task_id': repair_task_id}

        with mock.patch.object(review_repair.worker_dispatch, 'evaluate',
                               return_value=SimpleNamespace(allowed=True,
                                                            reason_code='ALLOWED')), \
                mock.patch.object(review_repair, '_current_d6_head',
                                  return_value=current_head):
            result = review_repair.repair_review(
                store=self.store, task_id=TASK, executor_task=EXECUTOR,
                pr_number=PR, github_get=github_get, auto_review=False,
                repair_task_recorder=recorder,
                dispatch_adapter=lambda **_kw: {'state': 'DISPATCHED'})
        return result, packets

    def test_skips_stale_security_fail_with_later_pass_and_takes_formal_fail(self):
        events = [
            _security_fail_event(EARLY_HEAD, version=91,
                                 received_at='2026-12-08T00:00:00Z'),
            _formal_fail_event(CURR_HEAD, version=1,
                               received_at='2026-12-08T02:00:00Z'),
        ]
        _, digest = self._seed_task(
            claims=lambda d: [
                _security_claim(d, head=EARLY_HEAD, version=91, verdict='FIX'),
                _security_claim(d, head=PASS_HEAD, version=92, verdict='PASS'),
                _formal_claim(head=CURR_HEAD, version=1),
            ],
            events=events,
        )
        events_before = copy.deepcopy(self.store.get(TASK)['completion_events'])

        result, packets = self._run_repair(digest, current_head=CURR_HEAD)

        self.assertEqual(len(packets), 1)
        self.assertEqual(packets[0]['version'], 1)
        self.assertEqual(packets[0]['failed_head'], CURR_HEAD)
        self.assertEqual(packets[0]['verdict_comment_id'], COMMENT_ID)
        self.assertEqual(result['claim']['version'], 1)
        self.assertEqual(result['claim']['head_sha'], CURR_HEAD)
        # Skipped security event is neither acknowledged nor modified.
        self.assertEqual(self.store.get(TASK)['completion_events'], events_before)
        self.assertEqual(self.store.get(TASK)['completion_events'][0]['state'], 'PENDING')

    def test_current_head_security_fail_still_chosen_before_formal_fail(self):
        events = [
            _security_fail_event(EARLY_HEAD, version=91,
                                 received_at='2026-12-08T00:00:00Z'),
            _formal_fail_event(CURR_HEAD, version=1,
                               received_at='2026-12-08T02:00:00Z'),
            _security_fail_event(CURR_HEAD, version=93,
                                 received_at='2026-12-08T03:00:00Z'),
        ]
        _, digest = self._seed_task(
            claims=lambda d: [
                _security_claim(d, head=EARLY_HEAD, version=91, verdict='FIX'),
                _security_claim(d, head=PASS_HEAD, version=92, verdict='PASS'),
                _formal_claim(head=CURR_HEAD, version=1),
                _security_claim(d, head=CURR_HEAD, version=93, verdict='FIX'),
            ],
            events=events,
        )

        result, packets = self._run_repair(digest, current_head=CURR_HEAD)

        self.assertEqual(len(packets), 1)
        self.assertEqual(packets[0]['version'], 93)
        self.assertEqual(packets[0]['failed_head'], CURR_HEAD)
        self.assertEqual(packets[0]['verdict_comment_id'], 0)
        self.assertEqual(result['claim']['version'], 93)

    def test_earlier_security_fail_without_later_pass_refuses_head_moved(self):
        cases = (
            ('no security pass', lambda d: [
                _security_claim(d, head=EARLY_HEAD, version=92, verdict='FIX'),
                _formal_claim(head=CURR_HEAD, version=1),
            ]),
            ('earlier security pass only', lambda d: [
                _security_claim(d, head='a' * 40, version=91, verdict='PASS'),
                _security_claim(d, head=EARLY_HEAD, version=92, verdict='FIX'),
                _formal_claim(head=CURR_HEAD, version=1),
            ]),
            ('uncompleted security claim at later head', lambda d: [
                _security_claim(d, head=EARLY_HEAD, version=92, verdict='FIX'),
                _security_claim(d, head=PASS_HEAD, version=93, state='CLAIMED'),
                _formal_claim(head=CURR_HEAD, version=1),
            ]),
            ('mismatched result head on later security pass', lambda d: [
                _security_claim(d, head=EARLY_HEAD, version=92, verdict='FIX'),
                dict(_security_claim(d, head=PASS_HEAD, version=93, verdict='PASS'),
                     review_result=dict(
                         _security_claim(d, head=PASS_HEAD, version=93,
                                         verdict='PASS')['review_result'],
                         head=EARLY_HEAD)),
                _formal_claim(head=CURR_HEAD, version=1),
            ]),
            ('missing SECURITY ACCEPT in later security pass text', lambda d: [
                _security_claim(d, head=EARLY_HEAD, version=92, verdict='FIX'),
                dict(_security_claim(d, head=PASS_HEAD, version=93, verdict='PASS'),
                     review_result=dict(
                         _security_claim(d, head=PASS_HEAD, version=93,
                                         verdict='PASS')['review_result'],
                         review_text=_security_claim(
                             d, head=PASS_HEAD, version=93,
                             verdict='PASS')['review_result']['review_text'].replace(
                             'SECURITY ACCEPT', 'No accept line'))),
                _formal_claim(head=CURR_HEAD, version=1),
            ]),
            ('mismatched contract_digest on later security pass', lambda d: [
                _security_claim(d, head=EARLY_HEAD, version=92, verdict='FIX'),
                dict(_security_claim(d, head=PASS_HEAD, version=93, verdict='PASS'),
                     review_result=dict(
                         _security_claim(d, head=PASS_HEAD, version=93,
                                         verdict='PASS')['review_result'],
                         contract_digest='0' * 64)),
                _formal_claim(head=CURR_HEAD, version=1),
            ]),
        )
        for label, claims_fn in cases:
            with self.subTest(case=label):
                self.setUp()
                events = [
                    _security_fail_event(EARLY_HEAD, version=92,
                                         received_at='2026-12-08T00:00:00Z'),
                    _formal_fail_event(CURR_HEAD, version=1,
                                       received_at='2026-12-08T02:00:00Z'),
                ]
                _, digest = self._seed_task(claims=claims_fn, events=events)
                with self.assertRaises(LLMToolError) as ctx:
                    self._run_repair(digest, current_head=CURR_HEAD)
                self.assertEqual(
                    getattr(ctx.exception, 'review_repair_code', None),
                    'REPAIR_HEAD_MOVED',
                )

    def test_malformed_later_security_pass_followed_by_valid_pass_still_skips(self):
        events = [
            _security_fail_event(EARLY_HEAD, version=91,
                                 received_at='2026-12-08T00:00:00Z'),
            _formal_fail_event(CURR_HEAD, version=1,
                               received_at='2026-12-08T02:00:00Z'),
        ]
        _, digest = self._seed_task(
            claims=lambda d: [
                _security_claim(d, head=EARLY_HEAD, version=91, verdict='FIX'),
                dict(_security_claim(d, head='a' * 40, version=92, verdict='PASS'),
                     review_result=dict(
                         _security_claim(d, head='a' * 40, version=92,
                                         verdict='PASS')['review_result'],
                         head=EARLY_HEAD)),
                _security_claim(d, head=PASS_HEAD, version=93, verdict='PASS'),
                _formal_claim(head=CURR_HEAD, version=1),
            ],
            events=events,
        )
        events_before = copy.deepcopy(self.store.get(TASK)['completion_events'])

        result, packets = self._run_repair(digest, current_head=CURR_HEAD)

        self.assertEqual(len(packets), 1)
        self.assertEqual(packets[0]['version'], 1)
        self.assertEqual(packets[0]['failed_head'], CURR_HEAD)
        self.assertEqual(result['claim']['version'], 1)
        self.assertEqual(self.store.get(TASK)['completion_events'], events_before)


if __name__ == '__main__':
    unittest.main()

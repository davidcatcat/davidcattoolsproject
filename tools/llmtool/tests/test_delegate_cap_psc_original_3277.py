import json
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import repair_policy, task_submission_cli
from llmtool.task_store import LLMToolError
from test_task_delegate_repair_cap import _Store, _chain_store


def _make_run(task_id, *, executor_task='ex1', continues=None, created_at='2026-12-01T00:00:00Z',
              response=None, review_repair_claims=None, repair_packet=None):
    record = {
        'task_id': task_id,
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'claude',
            'created_at': created_at,
            'source_sha': 'a' * 40,
            'write_paths': ['tools/llmtool/llmtool/task_submission_cli.py'],
            'artifact': None,
            'artifact_sha256': None,
            'execution': {'cleanup_status': 'CONFIRMED'},
        },
        'completion': {'executor_task_id': executor_task},
    }
    if continues is not None:
        record['continues'] = continues
    if response is not None:
        record['response'] = response
    if review_repair_claims is not None:
        record['review_repair_claims'] = review_repair_claims
    if repair_packet is not None:
        record['repair_packet'] = repair_packet
    return record


def _chain_view(records):
    members = {r['task_id']: r for r in records}
    return {'keys': ['chain-1'], 'members': members}


def _make_store(records):
    store = _Store(count=0)
    store.records = {r['task_id']: r for r in records}
    return store


class DelegateCapPscOriginalTests(unittest.TestCase):
    def _args(self, task_id, executor_task='ex1'):
        return SimpleNamespace(task_id=task_id, executor_task=executor_task)

    def test_root_psc_and_four_repairs_admits_fifth_refuses_sixth(self):
        claims = [
            {'repair_task_id': 'r1', 'pr': 3250, 'comment_id': 1},
            {'repair_task_id': 'r2', 'pr': 3250, 'comment_id': 2},
            {'repair_task_id': 'r3', 'pr': 3250, 'comment_id': 3},
            {'repair_task_id': 'r4', 'pr': 3250, 'comment_id': 4},
        ]
        records = [
            _make_run('root', created_at='2026-12-01T00:00:00Z', review_repair_claims=claims),
            _make_run(
                'psc1',
                continues='root',
                created_at='2026-12-01T01:00:00Z',
                response=json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
            ),
            _make_run('r1', created_at='2026-12-01T02:00:00Z'),
            _make_run('r2', created_at='2026-12-01T03:00:00Z'),
            _make_run('r3', created_at='2026-12-01T04:00:00Z'),
            _make_run('r4', created_at='2026-12-01T05:00:00Z'),
        ]
        policy = {'repair_max': 5, 'test_fail_max': 5}
        store = _make_store(records)

        with mock.patch.object(task_submission_cli, '_check_repair_rca'):
            # 5th review repair (r5) must be admitted.
            task_submission_cli._check_chain_repair_count(
                self._args('r5'), store, None, policy, _chain_view(records),
            )
            task_submission_cli._check_delegate_repair_cap(self._args('r5'), store)

            # After r5 runs, 6th review repair (r6) must be refused.
            records_with_r5 = records + [_make_run('r5', created_at='2026-12-01T06:00:00Z')]
            store_with_r5 = _make_store(records_with_r5)
            with self.assertRaises(LLMToolError) as ctx:
                task_submission_cli._check_chain_repair_count(
                    self._args('r6'), store_with_r5, None, policy, _chain_view(records_with_r5),
                )
            self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

            with self.assertRaises(LLMToolError) as cap_ctx:
                task_submission_cli._check_delegate_repair_cap(self._args('r6'), store_with_r5)
            self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(cap_ctx.exception))

    def test_two_psc_originals_chain(self):
        records = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run(
                'psc1',
                continues='root',
                created_at='2026-12-01T01:00:00Z',
                response=json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
            ),
            _make_run(
                'psc2',
                continues='psc1',
                created_at='2026-12-01T02:00:00Z',
                response=json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
            ),
            _make_run('r1', continues='psc2', created_at='2026-12-01T03:00:00Z'),
            _make_run('r2', continues='r1', created_at='2026-12-01T04:00:00Z'),
            _make_run('r3', continues='r2', created_at='2026-12-01T05:00:00Z'),
            _make_run('r4', continues='r3', created_at='2026-12-01T06:00:00Z'),
        ]
        policy = {'repair_max': 5, 'test_fail_max': 5}
        store = _make_store(records)

        with mock.patch.object(task_submission_cli, '_check_repair_rca'):
            task_submission_cli._check_chain_repair_count(
                self._args('r5'), store, None, policy, _chain_view(records),
            )
            records_with_r5 = records + [_make_run('r5', continues='r4', created_at='2026-12-01T07:00:00Z')]
            store_with_r5 = _make_store(records_with_r5)
            with self.assertRaises(LLMToolError) as ctx:
                task_submission_cli._check_chain_repair_count(
                    self._args('r6'), store_with_r5, None, policy, _chain_view(records_with_r5),
                )
            self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

    def test_no_psc_chain_behaves_as_before(self):
        store = _chain_store('ex1', 'ex1', 'ex1', 'ex1', 'ex1', 'ex1')
        policy = {'repair_max': 5, 'test_fail_max': 5}
        records = [store.get(tid) for tid in store.task_ids()]
        with mock.patch.object(task_submission_cli, '_check_repair_rca'):
            with self.assertRaises(LLMToolError) as ctx:
                task_submission_cli._check_chain_repair_count(
                    self._args('0x106'), store, None, policy, _chain_view(records),
                )
            self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

    def test_ambiguous_or_contradictory_member_fails_closed(self):
        policy = {'repair_max': 1, 'test_fail_max': 5}

        # Plain-text response (not structured JSON decision) counts as a repair.
        plain = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run('c1', continues='root', created_at='2026-12-01T01:00:00Z', response='PM_SPEC_CORRECTION'),
        ]
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(plain), None, policy, _chain_view(plain),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

        # Contradictory: PSC response AND named in review_repair_claims -> counts as repair.
        claimed = [
            _make_run(
                'root',
                created_at='2026-12-01T00:00:00Z',
                review_repair_claims=[{'repair_task_id': 'c1', 'pr': 1, 'comment_id': 1}],
            ),
            _make_run(
                'c1',
                continues='root',
                created_at='2026-12-01T01:00:00Z',
                response=json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
            ),
        ]
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(claimed), None, policy, _chain_view(claimed),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

        # Contradictory: PSC response AND carries repair_packet -> counts as repair.
        packet = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run(
                'c1',
                continues='root',
                created_at='2026-12-01T01:00:00Z',
                response=json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
                repair_packet={'task': 'root'},
            ),
        ]
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(packet), None, policy, _chain_view(packet),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

        # Malformed review_repair_claims -> fails closed (psc_originals = 0).
        malformed = [
            _make_run('root', created_at='2026-12-01T00:00:00Z', review_repair_claims='bad'),
            _make_run(
                'c1',
                continues='root',
                created_at='2026-12-01T01:00:00Z',
                response=json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
            ),
        ]
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(malformed), None, policy, _chain_view(malformed),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

    def test_ec2_repair_counting_unchanged(self):
        ec2_claim = {'repair_task_id': 'ec2_1', 'family': 'pr-3250-ec2', 'comment_id': None}
        records = [
            _make_run('root', created_at='2026-12-01T00:00:00Z', review_repair_claims=[ec2_claim]),
            _make_run(
                'psc1',
                continues='root',
                created_at='2026-12-01T01:00:00Z',
                response=json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
            ),
            _make_run('ec2_1', created_at='2026-12-01T02:00:00Z'),
        ]
        policy = {'repair_max': 5, 'test_fail_max': 1}
        store = _make_store(records)

        # ec2_2 is named by an EC2 claim and hits test_fail_max=1.
        records_with_ec2_claim = list(records)
        records_with_ec2_claim[0] = _make_run(
            'root',
            created_at='2026-12-01T00:00:00Z',
            review_repair_claims=[
                ec2_claim,
                {'repair_task_id': 'ec2_2', 'family': 'pr-3250-ec2', 'comment_id': None},
            ],
        )
        store_ec2 = _make_store(records_with_ec2_claim)
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('ec2_2'), store_ec2, None, policy, _chain_view(records_with_ec2_claim),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

    def test_rca_threshold_unchanged_with_psc(self):
        records = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run(
                'psc1',
                continues='root',
                created_at='2026-12-01T01:00:00Z',
                response=json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
            ),
            _make_run('r1', continues='psc1', created_at='2026-12-01T02:00:00Z'),
            _make_run('r2', continues='r1', created_at='2026-12-01T03:00:00Z'),
        ]
        policy = {'repair_max': 5, 'test_fail_max': 5}
        store = _make_store(records)
        with mock.patch.object(task_submission_cli, '_check_repair_rca') as rca_mock:
            task_submission_cli._check_chain_repair_count(
                self._args('r3'), store, None, policy, _chain_view(records),
            )
            self.assertEqual(rca_mock.call_count, 1)

    def test_below_limit_does_not_read_current_task(self):
        store = _make_store([])
        gets = []
        orig_get = store.get

        def tracking_get(task_id):
            gets.append(task_id)
            return orig_get(task_id)

        store.get = tracking_get
        task_submission_cli._check_delegate_repair_cap(self._args('current-task'), store)
        self.assertEqual(gets, [])


if __name__ == '__main__':
    unittest.main()

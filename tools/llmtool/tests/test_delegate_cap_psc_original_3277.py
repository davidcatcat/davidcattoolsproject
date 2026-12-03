import json
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import repair_policy, task_submission_cli
from llmtool.task_store import LLMToolError
from test_task_delegate_repair_cap import _Store, _chain_store


def _psc_response(summary='Spec corrected by the PM.'):
    """A response exactly like the one ``record-pm`` stores: the three schema keys only."""
    return json.dumps({
        'schema_version': 1,
        'summary': summary,
        'developer_assignment': {
            'route': 'claude',
            'risk': 'LOW',
            'goal': 'Fix the corrected spec.',
            'acceptance': ['The corrected item holds.'],
        },
    })


def _make_run(task_id, *, executor_task='ex1', continues=None, created_at='2026-12-01T00:00:00Z',
              response=None, review_repair_claims=None, repair_packet=None, developer_state=None):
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
    if developer_state is not None:
        record['developer']['state'] = developer_state
    if continues is not None:
        record['continues'] = continues
    if response is not None:
        record['response'] = response
    if review_repair_claims is not None:
        record['review_repair_claims'] = review_repair_claims
    if repair_packet is not None:
        record['repair_packet'] = repair_packet
    return record


def _psc_run(task_id, continues, created_at):
    return _make_run(task_id, continues=continues, created_at=created_at,
                     response=_psc_response())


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

    def _policy_patch(self, policy):
        """The per-D6 cap loads policy.json itself; give it the policy under test."""
        return mock.patch.object(
            repair_policy, 'load_policy',
            return_value=dict(repair_policy.load_policy(), **policy))

    def _admits(self, records, task_id, policy):
        store = _make_store(records)
        with mock.patch.object(task_submission_cli, '_check_repair_rca'), \
                self._policy_patch(policy):
            task_submission_cli._check_chain_repair_count(
                self._args(task_id), store, None, policy, _chain_view(records),
            )
            task_submission_cli._check_delegate_repair_cap(self._args(task_id), store)

    def _refuses(self, records, task_id, policy):
        store = _make_store(records)
        with mock.patch.object(task_submission_cli, '_check_repair_rca'), \
                self._policy_patch(policy):
            with self.assertRaises(LLMToolError) as ctx:
                task_submission_cli._check_chain_repair_count(
                    self._args(task_id), store, None, policy, _chain_view(records),
                )
            self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))
            with self.assertRaises(LLMToolError) as cap_ctx:
                task_submission_cli._check_delegate_repair_cap(self._args(task_id), store)
            self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(cap_ctx.exception))

    def test_root_psc_and_four_repairs_admits_fifth_refuses_sixth(self):
        claims = [
            {'repair_task_id': 'r1', 'pr': 3250, 'comment_id': 1},
            {'repair_task_id': 'r2', 'pr': 3250, 'comment_id': 2},
            {'repair_task_id': 'r3', 'pr': 3250, 'comment_id': 3},
            {'repair_task_id': 'r4', 'pr': 3250, 'comment_id': 4},
        ]
        records = [
            _make_run('root', created_at='2026-12-01T00:00:00Z', review_repair_claims=claims),
            _psc_run('psc1', 'root', '2026-12-01T01:00:00Z'),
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
            _psc_run('psc1', 'root', '2026-12-01T01:00:00Z'),
            _psc_run('psc2', 'psc1', '2026-12-01T02:00:00Z'),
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

        # Plain-text response (not the structured record-pm JSON) counts as a repair.
        plain = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run('c1', continues='root', created_at='2026-12-01T01:00:00Z', response='PM_SPEC_CORRECTION'),
        ]
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(plain), None, policy, _chain_view(plain),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

        # Contradictory: PSC-shaped response AND named in review_repair_claims -> counts as repair.
        claimed = [
            _make_run(
                'root',
                created_at='2026-12-01T00:00:00Z',
                review_repair_claims=[{'repair_task_id': 'c1', 'pr': 1, 'comment_id': 1}],
            ),
            _psc_run('c1', 'root', '2026-12-01T01:00:00Z'),
        ]
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(claimed), None, policy, _chain_view(claimed),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

        # Contradictory: PSC-shaped response AND carries repair_packet -> counts as repair.
        packet = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run(
                'c1',
                continues='root',
                created_at='2026-12-01T01:00:00Z',
                response=_psc_response(),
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
            _psc_run('c1', 'root', '2026-12-01T01:00:00Z'),
        ]
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(malformed), None, policy, _chain_view(malformed),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

    def test_doubtful_records_count_as_repairs(self):
        policy = {'repair_max': 1, 'test_fail_max': 5}
        extra_key = json.loads(_psc_response())
        extra_key['decision'] = 'PM_SPEC_CORRECTION'
        missing_key = json.loads(_psc_response())
        del missing_key['summary']
        bad_version = json.loads(_psc_response())
        bad_version['schema_version'] = 2
        bad_summary = json.loads(_psc_response())
        bad_summary['summary'] = 7
        doubtful = {
            'decision-only response': json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
            'extra key': json.dumps(extra_key),
            'missing key': json.dumps(missing_key),
            'schema version': json.dumps(bad_version),
            'summary type': json.dumps(bad_summary),
            'duplicate key': ('{"schema_version": 1, "schema_version": 1, "summary": "s", '
                              '"developer_assignment": null}'),
            'not json': '{',
            'json list': '[]',
        }
        for label, response in doubtful.items():
            with self.subTest(label):
                records = [
                    _make_run('root', created_at='2026-12-01T00:00:00Z'),
                    _make_run('c1', continues='root', created_at='2026-12-01T01:00:00Z',
                              response=response),
                ]
                self._refuses(records, 'c2', policy)

        # No continues link: a PSC-shaped record without it is not a continuation.
        no_link = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run('c1', created_at='2026-12-01T01:00:00Z', response=_psc_response()),
        ]
        self._refuses(no_link, 'c2', policy)

        # An unreadable (non-dict) continues link is doubt, not a continuation.
        bad_link = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run('c1', continues='root', created_at='2026-12-01T01:00:00Z',
                      response=_psc_response()),
        ]
        bad_link[1]['continues'] = 5
        self._refuses(bad_link, 'c2', policy)

    def test_ec2_repair_counting_unchanged(self):
        ec2_claim = {'repair_task_id': 'ec2_1', 'family': 'pr-3250-ec2', 'comment_id': None}
        records = [
            _make_run('root', created_at='2026-12-01T00:00:00Z', review_repair_claims=[ec2_claim]),
            _psc_run('psc1', 'root', '2026-12-01T01:00:00Z'),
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

    def test_ec2_named_run_with_psc_shape_is_not_a_psc_original(self):
        # A run a legacy EC2 claim names counts on the review bucket and is an
        # EC2 repair, never a PSC original, even with the record-pm shape.
        legacy_claim = {'repair_task_id': 'c1', 'family': 'pr-3250', 'comment_id': None}
        records = [
            _make_run('root', created_at='2026-12-01T00:00:00Z',
                      review_repair_claims=[legacy_claim]),
            _psc_run('c1', 'root', '2026-12-01T01:00:00Z'),
        ]
        self._refuses(records, 'next', {'repair_max': 1, 'test_fail_max': 5})

    def test_rca_threshold_unchanged_with_psc(self):
        records = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _psc_run('psc1', 'root', '2026-12-01T01:00:00Z'),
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

    def _chain_3319(self, extra_review_repairs=0):
        """The #3319 shape: an UNAVAILABLE root, one continuation, 2 EC2 repairs,
        4 PSC originals, then a CLAIMED review repair (``cur``)."""
        claims = [
            {'repair_task_id': 'ec2_1', 'family': 'pr-3378-ec2', 'comment_id': None},
            {'repair_task_id': 'ec2_2', 'family': 'pr-3378-ec2', 'comment_id': None},
            {'repair_task_id': 'cur', 'pr': 3378, 'comment_id': 77, 'state': 'CLAIMED'},
        ]
        for number in range(1, extra_review_repairs + 1):
            claims.append({'repair_task_id': f'rv{number}', 'pr': 3378,
                           'comment_id': 100 + number, 'state': 'COMPLETED'})
        records = [
            _make_run('root', created_at='2026-12-01T00:00:00Z',
                      developer_state='DEVELOPER_UNAVAILABLE',
                      review_repair_claims=claims),
            _make_run('cont1', continues='root', created_at='2026-12-01T01:00:00Z'),
            _make_run('ec2_1', created_at='2026-12-01T02:00:00Z'),
            _make_run('ec2_2', created_at='2026-12-01T03:00:00Z'),
            _psc_run('psc1', 'cont1', '2026-12-01T04:00:00Z'),
            _psc_run('psc2', 'psc1', '2026-12-01T05:00:00Z'),
            _psc_run('psc3', 'psc2', '2026-12-01T06:00:00Z'),
            _psc_run('psc4', 'psc3', '2026-12-01T07:00:00Z'),
        ]
        for number in range(1, extra_review_repairs + 1):
            records.append(_make_run(f'rv{number}',
                                     created_at=f'2026-12-02T0{number}:00:00Z'))
        return records

    def test_3319_chain_admits_claimed_review_repair(self):
        policy = {'repair_max': 5, 'test_fail_max': 5}
        records = self._chain_3319()
        # The repair itself is a claimed review repair, not a PSC original.
        self.assertNotIn('cur', {r['task_id'] for r in records})
        self._admits(records, 'cur', policy)

    def test_3319_chain_with_five_real_review_repairs_is_refused(self):
        policy = {'repair_max': 5, 'test_fail_max': 5}
        records = self._chain_3319(extra_review_repairs=5)
        self._refuses(records, 'cur', policy)

    def test_3319_chain_counts_real_repairs_up_to_the_cap(self):
        # The ROOT and the plain continuation are two runs that are not PSC
        # originals, so 1 + repair_max = 6 non-PSC runs are reached at 4 real
        # review repairs; the 4 PSC originals never count.
        policy = {'repair_max': 5, 'test_fail_max': 5}
        self._admits(self._chain_3319(extra_review_repairs=3), 'cur', policy)
        self._refuses(self._chain_3319(extra_review_repairs=4), 'cur', policy)

    def test_cross_d6_continuation_is_a_psc_original_in_both_caps(self):
        # A record-pm --continues link may cross D6s: a continuation in the real
        # record shape that continues a Task on another D6, named by no repair
        # claim and with no repair packet, is a PSC original on any D6.
        policy = {'repair_max': 1, 'test_fail_max': 5}
        root = _make_run('root', executor_task='ex0', created_at='2026-12-01T00:00:00Z')
        cross = _make_run('c1', executor_task='ex1', continues='root',
                          created_at='2026-12-01T01:00:00Z', response=_psc_response())

        # Chain-wide cap: ROOT + PSC = 2 runs, below 1 + 1 PSC + repair_max.
        chain = [root, cross]
        with mock.patch.object(task_submission_cli, '_check_repair_rca'):
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(chain), None, policy, _chain_view(chain),
            )
            # One real repair more reaches the cap: the PSC does not count.
            chain_full = chain + [_make_run('r1', executor_task='ex0', continues='root',
                                            created_at='2026-12-01T02:00:00Z')]
            with self.assertRaises(LLMToolError) as ctx:
                task_submission_cli._check_chain_repair_count(
                    self._args('c2'), _make_store(chain_full), None, policy,
                    _chain_view(chain_full),
                )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

        # Per-D6 cap on ex1: the cross-D6 PSC and one real run are 2 runs; the
        # PSC original does not count, so one more repair is still admitted.
        on_ex1 = [root, cross, _make_run('r1', executor_task='ex1',
                                         created_at='2026-12-01T02:00:00Z')]
        store = _make_store(on_ex1)
        with mock.patch.object(task_submission_cli, '_check_repair_rca'), \
                self._policy_patch(policy):
            task_submission_cli._check_delegate_repair_cap(self._args('next'), store)
            # With a second real run the cap is reached again.
            on_ex1_full = on_ex1 + [_make_run('r2', executor_task='ex1',
                                              created_at='2026-12-01T03:00:00Z')]
            with self.assertRaises(LLMToolError) as cap_ctx:
                task_submission_cli._check_delegate_repair_cap(
                    self._args('next'), _make_store(on_ex1_full))
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(cap_ctx.exception))

        # The same cross-D6 shape with a repair claim or a repair packet is a repair.
        claimed = [
            _make_run('root', executor_task='ex0', created_at='2026-12-01T00:00:00Z',
                      review_repair_claims=[{'repair_task_id': 'c1', 'pr': 1, 'comment_id': 1}]),
            cross,
        ]
        packeted = _make_run('c1', executor_task='ex1', continues='root',
                             created_at='2026-12-01T01:00:00Z', response=_psc_response(),
                             repair_packet={'task': 'root'})
        for label, records in (('repair claim', claimed), ('repair packet', [root, packeted])):
            with self.subTest(label), \
                    mock.patch.object(task_submission_cli, '_check_repair_rca'):
                with self.assertRaises(LLMToolError) as ctx:
                    task_submission_cli._check_chain_repair_count(
                        self._args('next'), _make_store(records), None, policy,
                        _chain_view(records),
                    )
                self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

    def test_claim_stored_on_another_d6_makes_the_run_a_repair_in_both_caps(self):
        # A repair claim is stored on the reviewed Task, which may sit on another
        # D6 than the repair it names. A PSC-shaped continuation that such a claim
        # names is a repair, so the per-D6 cap must see that claim too.
        policy = {'repair_max': 1, 'test_fail_max': 1}
        for label, claim in (
                ('review claim', {'repair_task_id': 'c1', 'pr': 1, 'comment_id': 1}),
                ('ec2 claim', {'repair_task_id': 'c1', 'family': 'pr-1-ec2',
                               'comment_id': None})):
            root = _make_run('root', executor_task='ex0', created_at='2026-12-01T00:00:00Z',
                             review_repair_claims=[claim])
            cross = _psc_run('c1', 'root', '2026-12-01T01:00:00Z')
            cross['completion'] = {'executor_task_id': 'ex1'}
            r1 = _make_run('r1', executor_task='ex1', created_at='2026-12-01T02:00:00Z')
            records = [root, cross, r1]
            with self.subTest(label):
                # Per-D6 cap on ex1: c1 (named by the claim, stored on ex0, so
                # it stays on this D6's review count and is no PSC original)
                # and r1 are two repair runs, which reaches 1 + repair_max.
                self._refuses_per_d6(records, 'next', policy)
                # Chain-wide cap: ROOT, c1 and r1 are three runs, one the ROOT.
                with mock.patch.object(task_submission_cli, '_check_repair_rca'):
                    with self.assertRaises(LLMToolError) as ctx:
                        task_submission_cli._check_chain_repair_count(
                            self._args('next'), _make_store(records), None, policy,
                            _chain_view(records))
                self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))
                # Without the claim c1 is a PSC original and one more is admitted.
                unclaimed = [_make_run('root', executor_task='ex0',
                                       created_at='2026-12-01T00:00:00Z'), cross, r1]
                with mock.patch.object(task_submission_cli, '_check_repair_rca'), \
                        self._policy_patch(policy):
                    task_submission_cli._check_delegate_repair_cap(
                        self._args('next'), _make_store(unclaimed))

    def _refuses_per_d6(self, records, task_id, policy):
        store = _make_store(records)
        with mock.patch.object(task_submission_cli, '_check_repair_rca'), \
                self._policy_patch(policy):
            with self.assertRaises(LLMToolError) as ctx:
                task_submission_cli._check_delegate_repair_cap(self._args(task_id), store)
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

    def test_ec2_bucket_per_d6_is_judged_from_its_own_records_unchanged(self):
        # A root on ex0 names two new EC2 repair Tasks that run on ex1. The EC2
        # bucket is unchanged from main: the per-D6 cap on ex1 does not see the
        # claims stored on ex0, so ec2_b is checked against repair_max; the
        # chain-wide cap sees both claims and applies test_fail_max=1.
        claims = [
            {'repair_task_id': 'ec2_a', 'family': 'pr-1-ec2', 'comment_id': None},
            {'repair_task_id': 'ec2_b', 'family': 'pr-1-ec2', 'comment_id': None},
        ]
        records = [
            _make_run('root', executor_task='ex0', created_at='2026-12-01T00:00:00Z',
                      review_repair_claims=claims),
            _make_run('ec2_a', executor_task='ex1', created_at='2026-12-01T01:00:00Z'),
        ]
        policy = {'repair_max': 5, 'test_fail_max': 1}
        with mock.patch.object(task_submission_cli, '_check_repair_rca'), \
                self._policy_patch(policy):
            task_submission_cli._check_delegate_repair_cap(
                self._args('ec2_b'), _make_store(records))
            with self.assertRaises(LLMToolError) as ctx:
                task_submission_cli._check_chain_repair_count(
                    self._args('ec2_b'), _make_store(records), None, policy,
                    _chain_view(records))
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))
        # Claim evidence from another D6 still keeps a claimed run from being
        # a PSC original: ex1 holds c1 (claimed on ex0) and r1, two repair runs.
        review_claim = {'repair_task_id': 'c1', 'pr': 1, 'comment_id': 1}
        claimed = [
            _make_run('root', executor_task='ex0', created_at='2026-12-01T00:00:00Z',
                      review_repair_claims=[review_claim]),
            _psc_run('c1', 'root', '2026-12-01T01:00:00Z'),
            _make_run('r1', executor_task='ex1', created_at='2026-12-01T02:00:00Z'),
        ]
        claimed[1]['completion'] = {'executor_task_id': 'ex1'}
        self._refuses_per_d6(claimed, 'next', {'repair_max': 1, 'test_fail_max': 5})

    def test_malformed_claim_entry_leaves_a_psc_shaped_run_counted_in_both_caps(self):
        # A claim without a valid repair_task_id is malformed claim evidence:
        # any doubt counts, so a PSC-shaped continuation is not exempted.
        policy = {'repair_max': 1, 'test_fail_max': 5}
        malformed_claims = {
            'empty object': {},
            'no repair task': {'pr': 1, 'comment_id': 1},
            'empty id': {'repair_task_id': '', 'pr': 1, 'comment_id': 1},
            'non-string id': {'repair_task_id': 7, 'pr': 1, 'comment_id': 1},
            'null id': {'repair_task_id': None, 'pr': 1, 'comment_id': 1},
        }
        for label, claim in malformed_claims.items():
            records = [
                _make_run('root', created_at='2026-12-01T00:00:00Z',
                          review_repair_claims=[claim]),
                _psc_run('c1', 'root', '2026-12-01T01:00:00Z'),
            ]
            with self.subTest(label):
                # ROOT and c1 are two counted runs: 1 + repair_max is reached.
                self._refuses(records, 'c2', policy)
            # The same shape with a well-formed claim list admits the next run.
            well_formed = [
                _make_run('root', created_at='2026-12-01T00:00:00Z',
                          review_repair_claims=[{'repair_task_id': 'other', 'pr': 1,
                                                 'comment_id': 1}]),
                _psc_run('c1', 'root', '2026-12-01T01:00:00Z'),
            ]
            with self.subTest(label + ' control'):
                self._admits(well_formed, 'c2', policy)

        # The current Task is judged by the same rule: a PSC-shaped current Task
        # is not exempted while a claim in the store is malformed.
        base = [
            _make_run('root', created_at='2026-12-01T00:00:00Z',
                      review_repair_claims=[{'repair_task_id': 'r1', 'pr': 1, 'comment_id': 1},
                                            {}]),
            _make_run('r1', created_at='2026-12-01T01:00:00Z'),
        ]
        current = _psc_run('p2', 'r1', '2026-12-01T02:00:00Z')
        self._refuses(base + [current], 'p2', policy)

    def test_current_cross_d6_continuation_is_judged_by_the_same_rule(self):
        policy = {'repair_max': 1, 'test_fail_max': 5}
        other_d6 = _make_run('other', executor_task='ex0', created_at='2026-12-01T00:00:00Z')
        base = [
            _make_run('root', created_at='2026-12-01T00:00:00Z',
                      review_repair_claims=[{'repair_task_id': 'r1', 'pr': 1, 'comment_id': 1}]),
            _make_run('r1', created_at='2026-12-01T01:00:00Z'),
        ]
        # The cap is reached for an ordinary Task on either view.
        self._refuses(base + [other_d6], 'next', policy)
        # A current Task that continues a Task on another D6 is a PSC original.
        current = _psc_run('c2', 'other', '2026-12-01T02:00:00Z')
        self._admits(base + [other_d6, current], 'c2', policy)

    def test_current_psc_original_is_judged_by_the_same_rule(self):
        policy = {'repair_max': 1, 'test_fail_max': 5}
        base = [
            _make_run('root', created_at='2026-12-01T00:00:00Z',
                      review_repair_claims=[{'repair_task_id': 'r1', 'pr': 1, 'comment_id': 1}]),
            _make_run('r1', created_at='2026-12-01T01:00:00Z'),
        ]
        # The cap is reached for an ordinary Task ...
        self._refuses(base, 'next', policy)
        # ... but not for a current Task that is a real PSC original ...
        current = _psc_run('p2', 'r1', '2026-12-01T02:00:00Z')
        self._admits(base + [current], 'p2', policy)
        # ... and a current Task of doubtful shape is still refused.
        doubtful = _make_run('p2', continues='r1', created_at='2026-12-01T02:00:00Z',
                             response=json.dumps({'decision': 'PM_SPEC_CORRECTION'}))
        self._refuses(base + [doubtful], 'p2', policy)
        with_packet = _make_run('p2', continues='r1', created_at='2026-12-01T02:00:00Z',
                                response=_psc_response(), repair_packet={'task': 'root'})
        self._refuses(base + [with_packet], 'p2', policy)
        # A repair packet is written with the first Developer claim, so a
        # current Task launched with one is a repair even before it is stored.
        store = _make_store(base + [current])
        args = SimpleNamespace(task_id='p2', executor_task='ex1',
                               repair_packet={'task': 'root'})
        with mock.patch.object(task_submission_cli, '_check_repair_rca'):
            with self.assertRaises(LLMToolError) as ctx:
                task_submission_cli._check_chain_repair_count(
                    args, store, None, policy, _chain_view(base + [current]))
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()

"""#3277: PM_SPEC_CORRECTION (PSC) originals are excluded from both delegate repair caps.

A PSC original is judged from the fields a real ``task record-pm --continues``
record carries: ``continues`` set, a ``response`` with exactly the three schema
keys and a valid assignment, no review or EC2 repair claim naming the Task and
no ``repair_packet``. The record-pm response schema has no decision field.
All data is synthetic.
"""
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import task_submission_cli
from llmtool.task_store import LLMToolError
from test_task_delegate_repair_cap import _Store, _chain_store

_ASSIGNMENT = {'route': 'claude', 'risk': 'LOW', 'goal': 'Synthetic goal.',
               'acceptance': ['Synthetic acceptance item.']}


def _pm_response(**overrides):
    """A response exactly as record-pm stores it: schema_version, summary, developer_assignment."""
    value = {'schema_version': 1, 'summary': 'Synthetic summary.',
             'developer_assignment': dict(_ASSIGNMENT)}
    value.update(overrides)
    return json.dumps(value)


def _make_run(task_id, *, executor_task='ex1', continues=None, created_at='2026-12-01T00:00:00Z',
              response=None, review_repair_claims=None, repair_packet=None, developer=True):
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
    if not developer:
        # An UNAVAILABLE ROOT never launched a Developer: it is not a counted run.
        record['developer'] = None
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


_REAL_STORE_BINDING_PROJECT = task_submission_cli._store_binding_project


class _OwnTaskRead:
    """A Task read that yields a readable own Task record (no project) for any id."""

    def get(self, task_id):
        return {'task_id': task_id}


def _own_task_binding_project(args, store):
    """The real _store_binding_project, reading the current id as an own Task (#4478 v92).

    These fixtures are own-mode Tasks whose store does not hold the current
    id. The binding's Task read yields an own Task record, so the path is the
    call of main; the test's store is not read, and the fail-closed branch for
    an unreadable Task is left as it is.
    """
    return _REAL_STORE_BINDING_PROJECT(args, _OwnTaskRead())


def patch_own_task_binding(case):
    """Patch the binding's Task read for ``case`` (a TestCase) for its whole run."""
    patcher = mock.patch.object(task_submission_cli, '_store_binding_project',
                                side_effect=_own_task_binding_project)
    patcher.start()
    case.addCleanup(patcher.stop)


class DelegateCapPscOriginalTests(unittest.TestCase):
    def setUp(self):
        patch_own_task_binding(self)

    def _args(self, task_id, executor_task='ex1'):
        return SimpleNamespace(task_id=task_id, executor_task=executor_task)

    def _caps(self, records, task_id, repair_max=5):
        """(chain cap refused, per-D6 cap refused) for the Task, over the same records."""
        policy = {'repair_max': repair_max, 'test_fail_max': 5}
        store = _make_store(records)
        args = self._args(task_id)
        outcomes = []
        checks = (
            lambda: task_submission_cli._check_chain_repair_count(
                args, store, None, policy, _chain_view(records)),
            lambda: task_submission_cli._check_delegate_repair_cap(args, store),
        )
        with mock.patch.object(task_submission_cli, '_check_repair_rca'), \
                mock.patch.object(task_submission_cli.repair_policy, 'load_policy',
                                  return_value=policy):
            for check in checks:
                try:
                    check()
                except LLMToolError as error:
                    self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(error))
                    outcomes.append(True)
                else:
                    outcomes.append(False)
        return tuple(outcomes)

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
                response=_pm_response(),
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
                response=_pm_response(),
            ),
            _make_run(
                'psc2',
                continues='psc1',
                created_at='2026-12-01T02:00:00Z',
                response=_pm_response(),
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

        # Plain-text response (not the record-pm response shape) counts as a repair.
        plain = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run('c1', continues='root', created_at='2026-12-01T01:00:00Z', response='PM_SPEC_CORRECTION'),
        ]
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(plain), None, policy, _chain_view(plain),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

        # A decision-only response is not a record-pm response (it carries no
        # schema keys), so it counts as a repair.
        decision_only = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run(
                'c1',
                continues='root',
                created_at='2026-12-01T01:00:00Z',
                response=json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
            ),
        ]
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(decision_only), None, policy,
                _chain_view(decision_only),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

        # Contradictory: real-shape response AND named in review_repair_claims -> counts as repair.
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
                response=_pm_response(),
            ),
        ]
        with self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._check_chain_repair_count(
                self._args('c2'), _make_store(claimed), None, policy, _chain_view(claimed),
            )
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

        # Contradictory: real-shape response AND carries repair_packet -> counts as repair.
        packet = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run(
                'c1',
                continues='root',
                created_at='2026-12-01T01:00:00Z',
                response=_pm_response(),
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
                response=_pm_response(),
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
                response=_pm_response(),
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
        # #3471: a PSC original does not count toward the Debug threshold; the
        # threshold is reached by real repairs alone, at the same number as
        # without a PSC original (the original and three repairs).
        def records(repair_count):
            runs = [
                _make_run('root', created_at='2026-12-01T00:00:00Z'),
                _make_run(
                    'psc1',
                    continues='root',
                    created_at='2026-12-01T01:00:00Z',
                    response=_pm_response(),
                ),
            ]
            previous = 'psc1'
            for number in range(repair_count):
                name = f'r{number + 1}'
                runs.append(_make_run(name, continues=previous,
                                      created_at=f'2026-12-01T02:{number:02d}:00Z'))
                previous = name
            return runs

        policy = {'repair_max': 5, 'test_fail_max': 5}
        for repair_count, expected_calls in ((2, 0), (3, 1)):
            run_records = records(repair_count)
            with mock.patch.object(task_submission_cli, '_check_repair_rca') as rca_mock:
                task_submission_cli._check_chain_repair_count(
                    self._args('cur'), _make_store(run_records), None, policy,
                    _chain_view(run_records),
                )
                self.assertEqual(rca_mock.call_count, expected_calls)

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

    def test_real_record_pm_continuation_is_a_psc_original_in_both_caps(self):
        # repair_max=1: root and one real repair fill the cap, a continuation does not.
        original = [
            _make_run('root', created_at='2026-12-01T00:00:00Z'),
            _make_run('c1', continues='root', created_at='2026-12-01T01:00:00Z',
                      response=_pm_response()),
        ]
        self.assertEqual(self._caps(original, 'q2', repair_max=1), (False, False))

        with_repair = [
            _make_run('root', created_at='2026-12-01T00:00:00Z',
                      review_repair_claims=[{'repair_task_id': 'q1', 'pr': 3277, 'comment_id': 1}]),
            _make_run('c1', continues='root', created_at='2026-12-01T01:00:00Z',
                      response=_pm_response()),
            _make_run('q1', created_at='2026-12-01T02:00:00Z'),
        ]
        self.assertEqual(self._caps(with_repair, 'q2', repair_max=1), (True, True))

    def test_continuation_from_another_d6_is_a_psc_original_in_both_caps(self):
        # The record-pm --continues link may cross D6s: the predecessor is on ex0.
        root = _make_run('root', executor_task='ex0', created_at='2026-12-01T00:00:00Z')
        psc = _make_run('psc1', continues='root', created_at='2026-12-01T01:00:00Z',
                        response=_pm_response())
        q1 = _make_run('q1', created_at='2026-12-01T02:00:00Z')
        q2 = _make_run('q2', created_at='2026-12-01T03:00:00Z')

        # Per-D6 cap (ex1 holds psc1 and the repairs): psc1 is the first run on
        # this D6 and holds the original slot, so it gets no second generic slot.
        # With repair_max 1 one repair is admitted and the next is refused.
        self.assertEqual(self._caps([psc], 'q1', repair_max=1)[1], False)
        self.assertEqual(self._caps([psc, q1], 'q2', repair_max=1)[1], True)
        self.assertEqual(self._caps([psc, q1, q2], 'q3', repair_max=1)[1], True)
        # Chain-wide cap (the view also holds the ex0 root): root, psc1 and the repairs.
        self.assertEqual(self._caps([root, psc], 'q1', repair_max=1)[0], False)
        self.assertEqual(self._caps([root, psc, q1], 'q2', repair_max=1)[0], True)
        # The same continuation named by a repair claim is a repair and counts.
        claimed_root = _make_run(
            'root', executor_task='ex0', created_at='2026-12-01T00:00:00Z',
            review_repair_claims=[{'repair_task_id': 'psc1', 'pr': 3277, 'comment_id': 1}])
        self.assertEqual(self._caps([claimed_root, psc], 'q1', repair_max=1)[0], True)

    def test_claim_stored_on_another_d6_makes_the_named_continuation_a_repair(self):
        # The claim naming q1 is stored on the ex0 root; psc1 and q1 run on ex1.
        # The per-D6 cap reads only ex1 records, so it must still see that claim.
        def runs(claims):
            root = _make_run('root', executor_task='ex0', created_at='2026-12-01T00:00:00Z',
                             review_repair_claims=claims)
            psc = _make_run('psc1', continues='root', created_at='2026-12-01T01:00:00Z',
                            response=_pm_response())
            q1 = _make_run('q1', continues='psc1', created_at='2026-12-01T02:00:00Z',
                           response=_pm_response())
            return [root, psc, q1]

        claimed = runs([{'repair_task_id': 'q1', 'pr': 3277, 'comment_id': 1}])
        # psc1 holds the original slot; q1 is a claimed repair and spends the
        # one repair of repair_max 1, so another repair is refused in both caps.
        self.assertEqual(self._caps(claimed, 'q2', repair_max=1), (True, True))
        # Without the claim q1 is a second PSC original and a repair is admitted.
        self.assertEqual(self._caps(runs(None), 'q2', repair_max=1), (False, False))
        # A claim on ex0 naming an unrelated Task changes nothing.
        other = runs([{'repair_task_id': 'elsewhere', 'pr': 3277, 'comment_id': 1}])
        self.assertEqual(self._caps(other, 'q2', repair_max=1), (False, False))
        # The current Task is judged with the same cross-D6 claim.
        def with_current(claims):
            return [
                _make_run('root', executor_task='ex0', created_at='2026-12-01T00:00:00Z',
                          review_repair_claims=claims),
                _make_run('psc1', continues='root', created_at='2026-12-01T01:00:00Z',
                          response=_pm_response()),
                _make_run('q1', created_at='2026-12-01T02:00:00Z'),
                _make_run('cur', continues='q1', created_at='2026-12-01T03:00:00Z',
                          response=_pm_response()),
            ]

        self.assertEqual(self._caps(with_current(
            [{'repair_task_id': 'cur', 'pr': 3277, 'comment_id': 1}]), 'cur', repair_max=1),
            (True, True))
        self.assertEqual(self._caps(with_current(None), 'cur', repair_max=1), (False, False))

    def test_unreadable_store_scan_counts_a_continuation_as_a_repair(self):
        root = _make_run('root', created_at='2026-12-01T00:00:00Z')
        records = [root, _make_run('c1', continues='root', created_at='2026-12-01T01:00:00Z',
                                   response=_pm_response())]
        store = _make_store(records)
        store.task_ids = mock.Mock(side_effect=OSError('scan failed'))
        policy = {'repair_max': 1, 'test_fail_max': 5}
        with mock.patch.object(task_submission_cli.repair_policy, 'load_policy',
                               return_value=policy):
            with self.assertRaises(LLMToolError) as ctx:
                task_submission_cli._check_delegate_repair_cap(self._args('c2'), store)
        self.assertIn('DELEGATE_REPAIR_LIMIT_REACHED', str(ctx.exception))

    def _chain_3319(self, real_review_repairs, unavailable_root=False):
        """The #3319 chain: root, one continuation, 4 PSCs, 2 EC2 repairs, a CLAIMED repair.

        With ``unavailable_root`` the ROOT never launched a Developer, so the
        first counted run is the continuation.
        """
        minutes = iter(range(60))

        def at():
            return f'2026-12-01T00:{next(minutes):02d}:00Z'

        claims = [
            {'repair_task_id': 'ec2_1', 'family': 'pr-3319-ec2', 'comment_id': None},
            {'repair_task_id': 'ec2_2', 'family': 'pr-3319-ec2', 'comment_id': None},
            {'repair_task_id': 'cur', 'pr': 3319, 'comment_id': 99},
        ] + [{'repair_task_id': f'q{index}', 'pr': 3319, 'comment_id': index}
             for index in range(real_review_repairs)]
        records = [_make_run('root', created_at=at(), review_repair_claims=claims,
                             developer=not unavailable_root)]
        previous = 'root'
        for name in ('cont', 'psc1', 'psc2', 'psc3', 'psc4'):
            records.append(_make_run(name, continues=previous, created_at=at(),
                                     response=_pm_response()))
            previous = name
        records += [_make_run('ec2_1', created_at=at()), _make_run('ec2_2', created_at=at())]
        records += [_make_run(f'q{index}', created_at=at())
                    for index in range(real_review_repairs)]
        records.append(_make_run('cur', created_at=at(), repair_packet={'task': 'root'}))
        return records

    def test_3319_chain_is_admitted_and_five_real_repairs_are_still_refused(self):
        self.assertEqual(self._caps(self._chain_3319(0), 'cur'), (False, False))
        self.assertEqual(self._caps(self._chain_3319(5), 'cur'), (True, True))

    def test_3319_chain_with_an_unavailable_root_is_admitted_and_still_capped(self):
        # The first counted run is a PSC original: it holds the original slot
        # and is not given a second one, so five real repairs are refused.
        self.assertEqual(
            self._caps(self._chain_3319(0, unavailable_root=True), 'cur'), (False, False))
        self.assertEqual(
            self._caps(self._chain_3319(4, unavailable_root=True), 'cur'), (False, False))
        self.assertEqual(
            self._caps(self._chain_3319(5, unavailable_root=True), 'cur'), (True, True))

    def test_continuation_with_a_malformed_assignment_counts_as_a_repair(self):
        root = _make_run('root', created_at='2026-12-01T00:00:00Z')
        good = dict(_ASSIGNMENT)
        variants = {
            'non-object assignment': _pm_response(developer_assignment=42),
            'null assignment': _pm_response(developer_assignment=None),
            'list assignment': _pm_response(developer_assignment=[good]),
            'string assignment': _pm_response(developer_assignment='claude'),
            'missing risk': _pm_response(developer_assignment={
                key: value for key, value in good.items() if key != 'risk'}),
            'extra assignment key': _pm_response(developer_assignment=dict(good, extra=1)),
            'unknown route': _pm_response(developer_assignment=dict(good, route='nowhere')),
            'unknown risk': _pm_response(developer_assignment=dict(good, risk='HIGH')),
            # Parsed by _pm_assignment but refused by record-pm itself.
            'route none': _pm_response(developer_assignment=dict(good, route='none')),
            'risk OTHER': _pm_response(developer_assignment=dict(good, risk='OTHER')),
            'route none and risk OTHER': _pm_response(
                developer_assignment=dict(good, route='none', risk='OTHER')),
            'non-string goal': _pm_response(developer_assignment=dict(good, goal=5)),
            'empty acceptance': _pm_response(developer_assignment=dict(good, acceptance=[])),
            'non-list acceptance': _pm_response(
                developer_assignment=dict(good, acceptance='item')),
            'wrong schema_version': _pm_response(schema_version=2),
            'non-string summary': _pm_response(summary=5),
            'extra response key': _pm_response(decision='PM_SPEC_CORRECTION'),
            'decision only': json.dumps({'decision': 'PM_SPEC_CORRECTION'}),
            'not an object': json.dumps([1, 2]),
            'not JSON': 'not json',
            'duplicate key': ('{"schema_version": 1, "summary": "a", "summary": "b", '
                              '"developer_assignment": ' + json.dumps(good) + '}'),
        }
        for name, response in variants.items():
            with self.subTest(name):
                records = [root, _make_run('c1', continues='root',
                                           created_at='2026-12-01T01:00:00Z',
                                           response=response)]
                self.assertEqual(self._caps(records, 'c2', repair_max=1), (True, True))
        # The same harness admits a well-formed continuation, on every route
        # record-pm accepts.
        for route in ('gw-agent', 'opencode', 'codex', 'agy', 'claude'):
            with self.subTest(route=route):
                records = [root, _make_run(
                    'c1', continues='root', created_at='2026-12-01T01:00:00Z',
                    response=_pm_response(developer_assignment=dict(good, route=route)))]
                self.assertEqual(self._caps(records, 'c2', repair_max=1), (False, False))

    def test_record_pm_and_the_cap_share_one_assignment_rule(self):
        good = dict(_ASSIGNMENT)
        for route, risk in (('none', 'LOW'), ('claude', 'OTHER'), ('none', 'OTHER')):
            with self.subTest(route=route, risk=risk):
                response = _pm_response(developer_assignment=dict(good, route=route, risk=risk))
                self.assertIsNotNone(task_submission_cli._pm_assignment(response))
                self.assertIsNone(task_submission_cli._record_pm_assignment(response))
        self.assertIsNotNone(task_submission_cli._record_pm_assignment(_pm_response()))

    def test_current_task_is_judged_by_the_same_rule(self):
        base = [
            _make_run('root', created_at='2026-12-01T00:00:00Z', review_repair_claims=[
                {'repair_task_id': 'r1', 'pr': 3277, 'comment_id': 1},
                {'repair_task_id': 'named', 'pr': 3277, 'comment_id': 2}]),
            _make_run('r1', created_at='2026-12-01T01:00:00Z'),
        ]
        # root and one repair fill repair_max 1: only a PSC original is admitted.
        psc = _make_run('cur', continues='r1', created_at='2026-12-01T02:00:00Z',
                        response=_pm_response())
        self.assertEqual(self._caps(base + [psc], 'cur', repair_max=1), (False, False))

        bad = _make_run('cur', continues='r1', created_at='2026-12-01T02:00:00Z',
                        response=_pm_response(developer_assignment=42))
        self.assertEqual(self._caps(base + [bad], 'cur', repair_max=1), (True, True))

        named = _make_run('named', continues='r1', created_at='2026-12-01T02:00:00Z',
                          response=_pm_response())
        self.assertEqual(self._caps(base + [named], 'named', repair_max=1), (True, True))

        packet = _make_run('cur', continues='r1', created_at='2026-12-01T02:00:00Z',
                           response=_pm_response(), repair_packet={'task': 'root'})
        self.assertEqual(self._caps(base + [packet], 'cur', repair_max=1), (True, True))

        no_continues = _make_run('cur', created_at='2026-12-01T02:00:00Z',
                                 response=_pm_response())
        self.assertEqual(self._caps(base + [no_continues], 'cur', repair_max=1), (True, True))


if __name__ == '__main__':
    unittest.main()

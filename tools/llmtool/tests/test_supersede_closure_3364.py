"""#3364 package B: ``llmtool task supersede-closure``.

What runs for real: run_task_supersede_closure, its selection rules, derive_state,
pm_caller's session resolution and the CLI parser and dispatch table. What is
injected: the Task store (an in-memory fake that records every write), the ``gh``
runner (a stub that serves fixed PR and Issue states and records every call), the
environment mapping, the repository slug and the post-abandon sweep. No network,
no real ``gh``, no real Task store.

Test data (Owner #763 A): synthetic Task IDs, PR and Issue numbers, plain prose
session names and SHA digests of fixed prose only. No credential-shaped strings.
"""

import copy
import hashlib
import io
import json
import subprocess
import unittest
from argparse import Namespace
from unittest.mock import patch

from llmtool import cli
from llmtool import supersede_closure
from llmtool import task_status
from llmtool import task_submission_cli
from llmtool.errors import LLMToolError

REPO = 'example-owner/example-repo'
SESSION = 'pm-supersede-fixture'
OTHER_SESSION = 'pm-other-supersede-fixture'
HEAD = hashlib.sha1(b'supersede closure fixture head').hexdigest()
STAMP = '2026-01-02T03:04:05Z'
ISSUE = 3364
CLOSED_PR = 101
SUCCESSOR_PR = 102
OPEN_PR = 103
TASK_A, TASK_B, TASK_C, TASK_D, TASK_E = ('a' * 32, 'b' * 32, 'c' * 32, 'd' * 32, 'e' * 32)
TASK_F = 'f' * 32


def task(task_id, *, pr=CLOSED_PR, issue=ISSUE, owner=SESSION, **extra):
    """A running Task of one PM session, bound to ``pr`` through its published PR."""
    record = {'task_id': task_id, 'pm_session_id': owner, 'state': 'PM_PENDING',
              'record_sha256': hashlib.sha256(task_id.encode()).hexdigest()}
    if pr is not None:
        record['published_pr'] = {'pr': pr, 'head_sha': HEAD, 'recorded_at': STAMP}
    if issue is not None:
        record['issue'] = issue
    record.update(extra)
    return record


def lineage(state, *, kind='child', replaces=(), lineage_id=TASK_F):
    return {'lineage_id': lineage_id, 'kind': kind, 'parent': lineage_id,
            'replaces': list(replaces), 'state': state, 'reason': None,
            'base_sha': None, 'recorded_at': STAMP}


def replacer(task_id, pr, replaced):
    """A finished Task of the same Issue whose ended lineage replaces ``replaced``.

    It is terminal (abandoned): only a terminal replacer stops being an open Task that
    names the replaced one, whatever its lineage state.
    """
    return task(task_id, pr=pr, lineage=lineage('CLOSED', kind='replan', replaces=[replaced]),
                abandonment={'reason': 'earlier', 'abandoned_at': STAMP,
                             'pm_session_id': SESSION})


def repair_claim(repair_task_id, pr=CLOSED_PR):
    return {'executor_task': 'repair-d6-one', 'pr': pr, 'head_sha': HEAD, 'version': 1,
            'attempt': 1, 'state': 'DISPATCHED', 'comment_id': None,
            'packet_sha256': 'b' * 64, 'claimed_at': STAMP, 'family': f'pr-{pr}',
            'repair_task_id': repair_task_id}


class FakeStore:
    """In-memory store; abandon is the only write and every write is recorded."""

    def __init__(self, records, unreadable=(), changed_after_scan=(), late_records=None):
        self.records = copy.deepcopy(records)
        self.unreadable = set(unreadable)
        self.changed_after_scan = set(changed_after_scan)
        # Records another writer creates after the first full scan (#3364 F2).
        self.late_records = copy.deepcopy(late_records or {})
        self.scans = 0
        self.reads = {}
        self.calls = []
        self.abandon_error = None
        # Tasks whose record another writer changes after the fresh scan, just before
        # the abandonment writes (the window the writer's version check closes).
        self.changed_at_write = set()

    def task_ids(self):
        self.scans += 1
        if self.scans > 1:
            self.records.update(self.late_records)
            self.late_records = {}
        return sorted(set(self.records) | self.unreadable)

    def get(self, task_id):
        self.calls.append(('get', task_id))
        if task_id in self.unreadable:
            raise LLMToolError('record unreadable')
        self.reads[task_id] = self.reads.get(task_id, 0) + 1
        record = copy.deepcopy(self.records[task_id])
        if task_id in self.changed_after_scan and self.reads[task_id] > 1:
            record['record_sha256'] = 'f' * 64
        return record

    def abandon(self, task_id, *, pm_session_id, reason, expected_record_sha256=None):
        self.calls.append(('abandon', task_id, pm_session_id, reason, expected_record_sha256))
        if self.abandon_error is not None:
            raise self.abandon_error
        record = self.records[task_id]
        if record.get('pm_session_id') != pm_session_id:
            raise AssertionError('abandon of a foreign Task')
        if task_id in self.changed_at_write:
            record['record_sha256'] = 'e' * 64   # another writer got in first
        if (expected_record_sha256 is not None and
                record.get('record_sha256') != expected_record_sha256):
            error = LLMToolError('TASK_RECORD_CHANGED')
            error.task_store_error_code = 'TASK_RECORD_CHANGED'
            raise error
        record['abandonment'] = {'reason': reason, 'abandoned_at': STAMP,
                                 'pm_session_id': pm_session_id}
        return copy.deepcopy(record)

    def writes(self):
        return [call for call in self.calls if call[0] != 'get']

    def abandoned(self):
        return sorted(call[1] for call in self.calls if call[0] == 'abandon')


class FakeGh:
    """Serves fixed PR and Issue states; records every call; refuses unknown reads."""

    def __init__(self, prs=None, issues=None, failing=(), garbage=()):
        self.prs = {CLOSED_PR: ('CLOSED', None),
                    SUCCESSOR_PR: ('MERGED', STAMP),
                    OPEN_PR: ('OPEN', None)}
        self.prs.update(prs or {})
        self.issues = {ISSUE: 'OPEN'}
        self.issues.update(issues or {})
        self.failing = set(failing)
        self.garbage = set(garbage)
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ['pr', 'view']:
            key = ('pr', int(args[2]))
            if key in self.failing or int(args[2]) not in self.prs:
                return subprocess.CompletedProcess(['gh', *args], 1, stdout=b'', stderr=b'')
            state, merged_at = self.prs[int(args[2])]
            body = {'state': state, 'mergedAt': merged_at}
        elif args[:2] == ['issue', 'view']:
            key = ('issue', int(args[2]))
            if key in self.failing or int(args[2]) not in self.issues:
                return subprocess.CompletedProcess(['gh', *args], 1, stdout=b'', stderr=b'')
            body = {'state': self.issues[int(args[2])]}
        else:
            raise AssertionError('unexpected gh call: ' + ' '.join(args))
        text = 'not json' if key in self.garbage else json.dumps(body)
        return subprocess.CompletedProcess(['gh', *args], 0, stdout=text.encode(), stderr=b'')

    def read_only(self):
        return all(call[:2] in (['pr', 'view'], ['issue', 'view']) for call in self.calls)


def run(store, gh, *, execute=False, max_tasks=20, pm_session=SESSION, environ=None,
        repo_slug=REPO):
    out = io.StringIO()
    args = Namespace(pm_session=pm_session, execute=execute, max_tasks=max_tasks)
    with patch('llmtool.gw_agent_sessions.sweep_quietly') as sweep:
        status = supersede_closure.run_task_supersede_closure(
            args, store=store, gh_runner=gh, stdout=out,
            environ={} if environ is None else environ, repo_slug=repo_slug)
    lines = out.getvalue().splitlines()
    assert len(lines) == 1, lines
    return status, json.loads(lines[0]), sweep


class SupersedeBase(unittest.TestCase):
    def execute(self, records, gh=None, **kwargs):
        store = FakeStore(records, **{key: kwargs.pop(key) for key in
                                      ('unreadable', 'changed_after_scan', 'late_records')
                                      if key in kwargs})
        gh = FakeGh() if gh is None else gh
        status, report, sweep = run(store, gh, execute=True, **kwargs)
        self.assertEqual(status, 0, report)
        self.assertTrue(gh.read_only(), gh.calls)
        return store, report, gh

    def assertNotEnded(self, records, gh=None, **kwargs):
        store, report, gh = self.execute(records, gh, **kwargs)
        self.assertEqual(store.abandoned(), [], report)
        self.assertEqual(report['ended'], 0)
        return store, report, gh

    def assertEnded(self, records, expected, gh=None, **kwargs):
        store, report, gh = self.execute(records, gh, **kwargs)
        self.assertEqual(store.abandoned(), sorted(expected), report)
        self.assertEqual(report['ended'], len(expected))
        return store, report, gh


class DryRunAndRerunTests(SupersedeBase):
    def test_dry_run_writes_nothing(self):
        store = FakeStore({TASK_A: task(TASK_A)})
        gh = FakeGh(issues={ISSUE: 'CLOSED'})
        status, report, sweep = run(store, gh)
        self.assertEqual(status, 0)
        self.assertEqual(report['mode'], 'DRY_RUN')
        self.assertEqual((report['ended'], report['would_end']), (0, 1))
        self.assertEqual(report['task_ids'], [TASK_A])
        self.assertEqual(store.writes(), [])
        self.assertNotIn('abandonment', store.records[TASK_A])
        sweep.assert_not_called()
        self.assertTrue(gh.read_only())

    def test_execute_ends_the_task_with_one_fixed_reason(self):
        store = FakeStore({TASK_A: task(TASK_A), TASK_B: task(TASK_B)})
        gh = FakeGh(issues={ISSUE: 'CLOSED'})
        status, report, sweep = run(store, gh, execute=True)
        self.assertEqual(status, 0)
        self.assertEqual(report['mode'], 'EXECUTE')
        self.assertEqual((report['visited'], report['ended'], report['unchanged']), (2, 2, 0))
        self.assertEqual(report['task_ids'], [TASK_A, TASK_B])
        reasons = {call[3] for call in store.calls if call[0] == 'abandon'}
        self.assertEqual(reasons, {supersede_closure.REASON_TEMPLATE.format(pr=CLOSED_PR)})
        reason = reasons.pop()
        self.assertTrue(reason.isprintable() and 'supersede closure' in reason)
        self.assertIn(f'#{CLOSED_PR}', reason)
        for task_id in (TASK_A, TASK_B):
            self.assertEqual(task_status.derive_state(store.records[task_id]), 'ABANDONED')
        sweep.assert_called_once()

    def test_second_execute_run_ends_zero_tasks(self):
        store = FakeStore({TASK_A: task(TASK_A)})
        gh = FakeGh(issues={ISSUE: 'CLOSED'})
        run(store, gh, execute=True)
        before = copy.deepcopy(store.records)
        status, report, sweep = run(store, gh, execute=True)
        self.assertEqual(status, 0)
        self.assertEqual((report['ended'], report['unchanged']), (0, 1))
        self.assertEqual(len(store.abandoned()), 1)
        self.assertEqual(store.records, before)
        sweep.assert_not_called()


class SelectionRuleTests(SupersedeBase):
    """One test per rule: a Task failing that rule alone is never ended."""

    def test_baseline_issue_closed_is_ended(self):
        self.assertEnded({TASK_A: task(TASK_A)}, [TASK_A], FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_baseline_successor_pr_merged_is_ended(self):
        records = {TASK_A: task(TASK_A), TASK_B: replacer(TASK_B, SUCCESSOR_PR, TASK_A)}
        self.assertEnded(records, [TASK_A])

    def test_successor_without_a_replaces_link_is_never_proof(self):
        # An earlier merged PR of the same open Issue does not replace a later closed PR.
        records = {TASK_A: task(TASK_A, pr=104), TASK_B: task(TASK_B, pr=SUCCESSOR_PR)}
        gh = FakeGh(prs={104: ('CLOSED', None)})
        _store, report, _gh = self.assertNotEnded(records, gh)
        self.assertEqual(report['unchanged'], 2)
        self.assertEqual(report['refusals'], {})

    def test_replacer_naming_another_task_is_never_proof(self):
        records = {TASK_A: task(TASK_A), TASK_B: task(TASK_B, pr=None),
                   TASK_C: replacer(TASK_C, SUCCESSOR_PR, TASK_B)}
        self.assertNotEnded(records)

    def test_replacer_of_a_continued_task_is_proof_for_the_continuer(self):
        records = {TASK_A: task(TASK_A, abandonment={
                       'reason': 'earlier', 'abandoned_at': STAMP, 'pm_session_id': SESSION}),
                   TASK_B: task(TASK_B, pr=None, issue=None, continues=TASK_A),
                   TASK_C: replacer(TASK_C, SUCCESSOR_PR, TASK_A)}
        self.assertEnded(records, [TASK_B])

    def test_closed_pr_whose_successor_is_still_open_is_never_ended(self):
        records = {TASK_A: task(TASK_A), TASK_B: replacer(TASK_B, OPEN_PR, TASK_A)}
        _store, report, _gh = self.assertNotEnded(records)
        self.assertEqual(report['unchanged'], 2)
        self.assertEqual(report['refusals'], {})

    def test_closed_pr_with_no_successor_and_open_issue_is_never_ended(self):
        self.assertNotEnded({TASK_A: task(TASK_A)})

    def test_task_without_issue_and_without_a_replacer_is_never_ended(self):
        records = {TASK_A: task(TASK_A, issue=None), TASK_B: task(TASK_B, pr=SUCCESSOR_PR)}
        self.assertNotEnded(records)

    def test_task_without_issue_is_ended_through_its_replacer(self):
        records = {TASK_A: task(TASK_A, issue=None),
                   TASK_B: replacer(TASK_B, SUCCESSOR_PR, TASK_A)}
        self.assertEnded(records, [TASK_A])

    def test_foreign_session_task_is_left_alone_and_reported(self):
        records = {TASK_A: task(TASK_A, owner=OTHER_SESSION)}
        gh = FakeGh(issues={ISSUE: 'CLOSED'})
        store, report, gh = self.assertNotEnded(records, gh)
        self.assertEqual(report['visited'], 0)
        self.assertEqual(report['foreign'], {'count': 1, 'task_ids': [TASK_A]})
        self.assertEqual(store.writes(), [])
        self.assertEqual(gh.calls, [])

    def test_foreign_session_task_without_bound_pr_is_reported(self):
        records = {TASK_A: task(TASK_A, pr=None, owner=OTHER_SESSION)}
        gh = FakeGh(issues={ISSUE: 'CLOSED'})
        store, report, gh = self.assertNotEnded(records, gh)
        self.assertEqual(report['visited'], 0)
        self.assertEqual(report['foreign'], {'count': 1, 'task_ids': [TASK_A]})
        self.assertEqual(store.writes(), [])
        self.assertEqual(gh.calls, [])

    def test_terminal_foreign_session_task_is_reported(self):
        records = {TASK_A: task(TASK_A, owner=OTHER_SESSION,
                                abandonment={'reason': 'earlier', 'abandoned_at': STAMP,
                                             'pm_session_id': OTHER_SESSION})}
        gh = FakeGh(issues={ISSUE: 'CLOSED'})
        store, report, gh = self.assertNotEnded(records, gh)
        self.assertEqual(report['visited'], 0)
        self.assertEqual(report['foreign'], {'count': 1, 'task_ids': [TASK_A]})
        self.assertEqual(store.writes(), [])
        self.assertEqual(gh.calls, [])

    def test_task_without_session_is_foreign(self):
        record = task(TASK_A)
        del record['pm_session_id']
        _store, report, _gh = self.assertNotEnded(
            {TASK_A: record}, FakeGh(issues={ISSUE: 'CLOSED'}))
        self.assertEqual(report['foreign']['count'], 1)

    def test_bound_pr_open_is_never_ended(self):
        self.assertNotEnded({TASK_A: task(TASK_A, pr=OPEN_PR)}, FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_bound_pr_merged_is_never_ended(self):
        self.assertNotEnded({TASK_A: task(TASK_A, pr=SUCCESSOR_PR)},
                            FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_task_without_a_bound_pr_is_never_ended(self):
        self.assertNotEnded({TASK_A: task(TASK_A, pr=None)}, FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_task_continued_by_another_task_is_never_ended(self):
        records = {TASK_A: task(TASK_A),
                   TASK_B: task(TASK_B, pr=None, continues=TASK_A, issue=None)}
        gh = FakeGh(issues={ISSUE: 'CLOSED'})
        # Task B is bound to the closed PR through its link and is not continued, so
        # it is ended; Task A is continued by B and stays, although every other rule holds.
        store, report, _gh = self.assertEnded(records, [TASK_B], gh)
        self.assertNotIn('abandonment', store.records[TASK_A])
        self.assertEqual(report['unchanged'], 1)

    def test_continued_task_is_never_ended_even_when_the_continuer_is_ended(self):
        records = {TASK_A: task(TASK_A),
                   TASK_B: task(TASK_B, pr=None, continues=TASK_A, issue=None,
                                abandonment={'reason': 'earlier', 'abandoned_at': STAMP,
                                             'pm_session_id': SESSION})}
        self.assertNotEnded(records, FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_open_lineage_member_is_never_ended(self):
        for state in ('OPEN', 'PARKED', 'PENDING'):
            with self.subTest(state=state):
                records = {TASK_A: task(TASK_A, lineage=lineage(state))}
                self.assertNotEnded(records, FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_ended_lineage_member_is_ended(self):
        for state in ('CLOSED', 'DROPPED', 'STOPPED', 'FAILED_FINAL'):
            with self.subTest(state=state):
                records = {TASK_A: task(TASK_A, lineage=lineage(state))}
                self.assertEnded(records, [TASK_A], FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_task_an_open_task_replaces_is_never_ended(self):
        replacer = task(TASK_B, pr=None, issue=None,
                        lineage=lineage('OPEN', kind='replan', replaces=[TASK_A]))
        self.assertNotEnded({TASK_A: task(TASK_A), TASK_B: replacer},
                            FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_nonterminal_replacer_blocks_whatever_its_lineage_state(self):
        # An ended lineage does not make the replacer's Task terminal (#3364 F1).
        for state in ('OPEN', 'PARKED', 'PENDING', 'CLOSED', 'DROPPED', 'STOPPED',
                      'FAILED_FINAL'):
            with self.subTest(state=state):
                replacer = task(TASK_B, pr=None, issue=None,
                                lineage=lineage(state, kind='replan', replaces=[TASK_A]))
                store, report, _gh = self.assertNotEnded(
                    {TASK_A: task(TASK_A), TASK_B: replacer},
                    FakeGh(issues={ISSUE: 'CLOSED'}))
                self.assertNotIn('abandonment', store.records[TASK_A])

    def test_replaces_by_a_terminal_task_does_not_block(self):
        for state in ('OPEN', 'DROPPED'):
            with self.subTest(state=state):
                replacer = task(TASK_B, pr=None, issue=None,
                                lineage=lineage(state, kind='replan', replaces=[TASK_A]),
                                abandonment={'reason': 'earlier', 'abandoned_at': STAMP,
                                             'pm_session_id': SESSION})
                self.assertEnded({TASK_A: task(TASK_A), TASK_B: replacer}, [TASK_A],
                                 FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_already_terminal_task_is_never_ended_again(self):
        abandoned = task(TASK_A, abandonment={'reason': 'earlier', 'abandoned_at': STAMP,
                                              'pm_session_id': SESSION})
        completed = task(TASK_B, merge_attempt={'pr': CLOSED_PR, 'head_sha': HEAD,
                                                'state': 'MERGED', 'claimed_at': STAMP})
        marked = task(TASK_C, merged_into={'task_id': TASK_D, 'pr': SUCCESSOR_PR})
        store, report, _gh = self.assertNotEnded(
            {TASK_A: abandoned, TASK_B: completed, TASK_C: marked},
            FakeGh(issues={ISSUE: 'CLOSED'}))
        self.assertEqual(report['unchanged'], 3)
        self.assertEqual(store.records[TASK_A]['abandonment']['reason'], 'earlier')


class BoundPrResolutionTests(SupersedeBase):
    def test_repair_task_is_bound_through_the_claim(self):
        owner = task(TASK_A, pr=CLOSED_PR, review_repair_claims=[repair_claim(TASK_B)])
        repair = task(TASK_B, pr=None, issue=None)
        gh = FakeGh(issues={ISSUE: 'CLOSED'})
        # The repair Task has no Issue; it takes the claim's PR and the claim owner's
        # Issue, which is closed, so both Tasks are selected.
        store, _report, gh = self.assertEnded(
            {TASK_A: owner, TASK_B: repair}, [TASK_A, TASK_B], gh)
        self.assertIn(['pr', 'view', str(CLOSED_PR), '--repo', REPO, '--json',
                       'state,mergedAt'], gh.calls)

    def test_repair_task_with_an_open_owner_issue_is_never_ended(self):
        owner = task(TASK_A, pr=OPEN_PR, review_repair_claims=[repair_claim(TASK_B)])
        repair = task(TASK_B, pr=None, issue=None)
        self.assertNotEnded({TASK_A: owner, TASK_B: repair})

    def test_repair_task_is_ended_through_a_replacer_of_its_claim_owner(self):
        owner = task(TASK_A, pr=OPEN_PR, review_repair_claims=[repair_claim(TASK_B)])
        repair = task(TASK_B, pr=None, issue=None)
        records = {TASK_A: owner, TASK_B: repair,
                   TASK_C: replacer(TASK_C, SUCCESSOR_PR, TASK_A)}
        self.assertEnded(records, [TASK_B])

    def test_repair_task_claimed_by_two_owners_is_a_counted_refusal(self):
        records = {TASK_A: task(TASK_A, pr=OPEN_PR, review_repair_claims=[repair_claim(TASK_C)]),
                   TASK_B: task(TASK_B, pr=OPEN_PR, review_repair_claims=[repair_claim(TASK_C)]),
                   TASK_C: task(TASK_C, pr=None, issue=None)}
        _store, report, _gh = self.assertNotEnded(records, FakeGh(issues={ISSUE: 'CLOSED'}))
        self.assertEqual(report['refusals'], {supersede_closure.PR_AMBIGUOUS: 1})

    def chain(self, length):
        """Task 1 published the closed PR; each later Task continues the one before."""
        ids = [format(index, '032x') for index in range(1, length + 1)]
        records = {ids[0]: task(ids[0])}
        for index in range(1, length):
            records[ids[index]] = task(ids[index], pr=None, issue=None,
                                       continues=ids[index - 1])
        return ids, records

    def test_chain_of_the_continuation_bound_is_ended_at_its_last_task(self):
        ids, records = self.chain(supersede_closure.MAX_CHAIN)
        self.assertEqual(supersede_closure.MAX_CHAIN, 16)
        self.assertEnded(records, [ids[-1]], FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_chain_over_the_continuation_bound_is_a_counted_refusal(self):
        ids, records = self.chain(supersede_closure.MAX_CHAIN + 1)
        _store, report, _gh = self.assertNotEnded(records, FakeGh(issues={ISSUE: 'CLOSED'}))
        self.assertEqual(report['refusals'], {supersede_closure.CHAIN_UNREADABLE: 1})

    def test_repair_task_with_its_own_issue_is_ended_through_the_claim(self):
        owner = task(TASK_A, pr=OPEN_PR, review_repair_claims=[repair_claim(TASK_B)])
        repair = task(TASK_B, pr=None)
        # The claim names the closed PR; the owner published an open one and stays.
        store, report, _gh = self.assertEnded(
            {TASK_A: owner, TASK_B: repair}, [TASK_B], FakeGh(issues={ISSUE: 'CLOSED'}))
        self.assertNotIn('abandonment', store.records[TASK_A])
        self.assertEqual(report['unchanged'], 1)

    def test_claim_only_repair_task_is_ended(self):
        owner = task(TASK_A, pr=None, issue=None, review_repair_claims=[repair_claim(TASK_B)],
                     abandonment={'reason': 'earlier', 'abandoned_at': STAMP,
                                  'pm_session_id': SESSION})
        repair = task(TASK_B, pr=None)
        self.assertEnded({TASK_A: owner, TASK_B: repair}, [TASK_B],
                         FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_continuing_task_is_bound_through_the_continues_link(self):
        records = {
            TASK_A: task(TASK_A, pr=CLOSED_PR, abandonment={
                'reason': 'earlier', 'abandoned_at': STAMP, 'pm_session_id': SESSION}),
            TASK_B: task(TASK_B, pr=None, issue=None, continues=TASK_A),
        }
        # Task B inherits PR and Issue from the Task it continues.
        self.assertEnded(records, [TASK_B], FakeGh(issues={ISSUE: 'CLOSED'}))

    def test_branch_name_never_binds_a_pr(self):
        record = task(TASK_A, pr=None, branch=f'task/{CLOSED_PR}', head_ref=f'pr-{CLOSED_PR}')
        _store, _report, gh = self.assertNotEnded({TASK_A: record},
                                                  FakeGh(issues={ISSUE: 'CLOSED'}))
        self.assertEqual(gh.calls, [])

    def test_conflicting_claim_and_published_pr_is_a_counted_refusal(self):
        # Task B published one PR while a claim of Task A names another for it.
        records = {TASK_A: task(TASK_A, pr=CLOSED_PR, review_repair_claims=[
                       repair_claim(TASK_B, pr=CLOSED_PR)],
                       abandonment={'reason': 'earlier', 'abandoned_at': STAMP,
                                    'pm_session_id': SESSION}),
                   TASK_B: task(TASK_B, pr=OPEN_PR)}
        _store, report, _gh = self.assertNotEnded(records, FakeGh(issues={ISSUE: 'CLOSED'}))
        self.assertEqual(report['refusals'], {supersede_closure.PR_AMBIGUOUS: 1})

    def test_continues_to_a_missing_task_is_a_counted_refusal(self):
        records = {TASK_B: task(TASK_B, pr=None, issue=None, continues=TASK_A)}
        _store, report, _gh = self.assertNotEnded(records, FakeGh(issues={ISSUE: 'CLOSED'}))
        self.assertEqual(report['refusals'], {supersede_closure.CHAIN_UNREADABLE: 1})


class ReadDoubtTests(SupersedeBase):
    def test_pr_read_failure_skips_the_task_and_is_counted(self):
        gh = FakeGh(issues={ISSUE: 'CLOSED'}, failing={('pr', CLOSED_PR)})
        _store, report, _gh = self.assertNotEnded({TASK_A: task(TASK_A)}, gh)
        self.assertEqual(report['refusals'], {supersede_closure.GH_UNREADABLE: 1})
        self.assertEqual(report['unchanged'], 0)

    def test_issue_read_failure_skips_the_task_and_is_counted(self):
        gh = FakeGh(failing={('issue', ISSUE)})
        _store, report, _gh = self.assertNotEnded(
            {TASK_A: task(TASK_A), TASK_B: task(TASK_B, pr=SUCCESSOR_PR)}, gh)
        self.assertEqual(report['refusals'], {supersede_closure.GH_UNREADABLE: 1})

    def test_successor_read_failure_skips_the_task_and_is_counted(self):
        gh = FakeGh(failing={('pr', SUCCESSOR_PR)})
        records = {TASK_A: task(TASK_A), TASK_B: replacer(TASK_B, SUCCESSOR_PR, TASK_A)}
        _store, report, _gh = self.assertNotEnded(records, gh)
        # Task A cannot read its successor and is skipped and counted. Task B is
        # terminal (abandoned), so it is unchanged and its own PR is never read.
        self.assertEqual(report['refusals'], {supersede_closure.GH_UNREADABLE: 1})
        self.assertEqual(report['unchanged'], 1)

    def test_unreadable_output_is_a_doubt(self):
        gh = FakeGh(issues={ISSUE: 'CLOSED'}, garbage={('pr', CLOSED_PR)})
        _store, report, _gh = self.assertNotEnded({TASK_A: task(TASK_A)}, gh)
        self.assertEqual(report['refusals'], {supersede_closure.GH_UNREADABLE: 1})

    def test_contradictory_pr_read_is_a_doubt(self):
        for prs in ({CLOSED_PR: ('CLOSED', STAMP)}, {CLOSED_PR: ('MERGED', None)},
                    {CLOSED_PR: ('DRAFT', None)}):
            with self.subTest(prs=prs):
                gh = FakeGh(prs=prs, issues={ISSUE: 'CLOSED'})
                _store, report, _gh = self.assertNotEnded({TASK_A: task(TASK_A)}, gh)
                self.assertEqual(report['refusals'], {supersede_closure.GH_UNREADABLE: 1})

    def test_runner_exception_is_a_doubt(self):
        def boom(args):
            raise OSError('gh missing')
        store = FakeStore({TASK_A: task(TASK_A)})
        status, report, _sweep = run(store, boom, execute=True)
        self.assertEqual(status, 0)
        self.assertEqual(report['refusals'], {supersede_closure.GH_UNREADABLE: 1})
        self.assertEqual(store.writes(), [])

    def test_unreadable_store_record_skips_every_candidate(self):
        records = {TASK_A: task(TASK_A)}
        _store, report, _gh = self.assertNotEnded(
            records, FakeGh(issues={ISSUE: 'CLOSED'}), unreadable={TASK_B})
        self.assertEqual(report['refusals'], {supersede_closure.STORE_DOUBT: 1})

    def test_task_changed_after_the_scan_is_not_ended(self):
        _store, report, _gh = self.assertNotEnded(
            {TASK_A: task(TASK_A)}, FakeGh(issues={ISSUE: 'CLOSED'}),
            changed_after_scan={TASK_A})
        self.assertEqual(report['refusals'], {supersede_closure.TASK_CHANGED: 1})

    def test_abandonment_is_bound_to_the_exact_scanned_record_version(self):
        store = FakeStore({TASK_A: task(TASK_A)})
        status, report, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}), execute=True)
        self.assertEqual((status, report['ended']), (0, 1))
        calls = [call for call in store.calls if call[0] == 'abandon']
        self.assertEqual([call[4] for call in calls],
                         [hashlib.sha256(TASK_A.encode()).hexdigest()])

    def test_record_changed_between_the_fresh_scan_and_the_write_is_not_ended(self):
        store = FakeStore({TASK_A: task(TASK_A), TASK_B: task(TASK_B)})
        store.changed_at_write = {TASK_A}
        status, report, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}), execute=True)
        self.assertEqual(status, 0)
        # Only the unchanged Task is ended; the changed one is counted by the store's code.
        self.assertEqual(report['ended'], 1)
        self.assertEqual(report['task_ids'], [TASK_B])
        self.assertEqual(report['refusals'], {'TASK_RECORD_CHANGED': 1})
        self.assertNotIn('abandonment', store.records[TASK_A])
        self.assertIn('abandonment', store.records[TASK_B])

    def test_continuer_created_after_the_scan_stops_the_abandonment(self):
        late = {TASK_B: task(TASK_B, pr=None, issue=None, continues=TASK_A)}
        store, report, _gh = self.assertNotEnded(
            {TASK_A: task(TASK_A)}, FakeGh(issues={ISSUE: 'CLOSED'}), late_records=late)
        self.assertNotIn('abandonment', store.records[TASK_A])
        self.assertEqual(report['refusals'], {supersede_closure.TASK_CHANGED: 1})

    def test_open_replacer_created_after_the_scan_stops_the_abandonment(self):
        late = {TASK_B: task(TASK_B, pr=None, issue=None,
                             lineage=lineage('DROPPED', kind='replan', replaces=[TASK_A]))}
        store, report, _gh = self.assertNotEnded(
            {TASK_A: task(TASK_A)}, FakeGh(issues={ISSUE: 'CLOSED'}), late_records=late)
        self.assertNotIn('abandonment', store.records[TASK_A])
        self.assertEqual(report['refusals'], {supersede_closure.TASK_CHANGED: 1})

    def test_unreadable_record_created_after_the_scan_stops_the_abandonment(self):
        store = FakeStore({TASK_A: task(TASK_A)})
        real = store.task_ids

        def task_ids():
            ids = real()
            return ids + [TASK_B] if store.scans > 1 else ids
        store.task_ids = task_ids
        store.unreadable = set()
        original_get = store.get

        def get(task_id):
            if task_id == TASK_B:
                raise LLMToolError('record unreadable')
            return original_get(task_id)
        store.get = get
        status, report, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}), execute=True)
        self.assertEqual(status, 0)
        self.assertEqual(store.abandoned(), [])
        self.assertEqual(report['refusals'], {supersede_closure.STORE_DOUBT: 1})

    def test_abandonment_runs_under_the_continues_lock_after_a_fresh_scan(self):
        events = []
        store = FakeStore({TASK_A: task(TASK_A)})
        real_task_ids, real_abandon = store.task_ids, store.abandon

        class Lock:
            def __enter__(self):
                events.append('lock')

            def __exit__(self, *exc):
                events.append('unlock')

        def task_ids():
            events.append('scan')
            return real_task_ids()

        def abandon(task_id, **kwargs):
            events.append('abandon')
            return real_abandon(task_id, **kwargs)
        store.task_ids, store.abandon = task_ids, abandon
        with patch('llmtool.lineage_counts.continues_lock', return_value=Lock()):
            status, report, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}), execute=True)
        self.assertEqual(status, 0)
        self.assertEqual(report['ended'], 1)
        self.assertEqual(events, ['scan', 'lock', 'scan', 'abandon', 'unlock'])

    def test_dry_run_takes_no_lock(self):
        store = FakeStore({TASK_A: task(TASK_A)})
        with patch('llmtool.lineage_counts.continues_lock') as lock:
            status, report, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}))
        self.assertEqual(status, 0)
        self.assertEqual(report['would_end'], 1)
        lock.assert_not_called()

    def test_lock_that_cannot_be_taken_ends_nothing_and_is_counted(self):
        store = FakeStore({TASK_A: task(TASK_A)})
        error = LLMToolError('CONTINUES_LOCK_UNAVAILABLE')
        error.continues_code = 'CONTINUES_LOCK_UNAVAILABLE'
        with patch('llmtool.lineage_counts.continues_lock', side_effect=error):
            status, report, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}), execute=True)
        self.assertEqual(status, 0)
        self.assertEqual(store.abandoned(), [])
        self.assertEqual(report['ended'], 0)
        self.assertEqual(report['refusals'], {'CONTINUES_LOCK_UNAVAILABLE': 1})

    def test_abandon_refusal_is_counted_by_its_code_and_does_not_stop_the_rest(self):
        store = FakeStore({TASK_A: task(TASK_A), TASK_B: task(TASK_B)})
        error = LLMToolError('TASK_ABANDONMENT_CONFLICT')
        error.task_store_error_code = 'TASK_ABANDONMENT_CONFLICT'
        failures = [error]
        real = store.abandon

        def abandon(task_id, **kwargs):
            if failures:
                raise failures.pop()
            return real(task_id, **kwargs)
        store.abandon = abandon
        status, report, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}), execute=True)
        self.assertEqual(status, 0)
        self.assertEqual(report['ended'], 1)
        self.assertEqual(report['refusals'], {'TASK_ABANDONMENT_CONFLICT': 1})

    def test_unknown_abandon_failure_gets_a_fixed_code(self):
        store = FakeStore({TASK_A: task(TASK_A)})
        store.abandon_error = RuntimeError('free text that must not be printed')
        status, report, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}), execute=True)
        self.assertEqual(report['refusals'], {supersede_closure.ABANDON_FAILED: 1})
        self.assertNotIn('free text', json.dumps(report))


class CapTests(SupersedeBase):
    def records(self, count):
        ids = [TASK_A, TASK_B, TASK_C, TASK_D, TASK_E][:count]
        return {task_id: task(task_id) for task_id in ids}

    def test_cap_is_honoured_and_reported_in_execute(self):
        store, report, _gh = self.assertEnded(
            self.records(3), [TASK_A, TASK_B], FakeGh(issues={ISSUE: 'CLOSED'}), max_tasks=2)
        self.assertEqual((report['cap'], report['deferred'], report['visited']), (2, 1, 3))
        self.assertNotIn('abandonment', store.records[TASK_C])
        # A rerun finishes the deferred Task.
        status, again, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}),
                                    execute=True, max_tasks=2)
        self.assertEqual((again['ended'], again['deferred']), (1, 0))
        self.assertEqual(store.abandoned(), [TASK_A, TASK_B, TASK_C])

    def test_cap_is_honoured_and_reported_in_dry_run(self):
        store = FakeStore(self.records(3))
        status, report, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}), max_tasks=2)
        self.assertEqual((report['would_end'], report['deferred'], report['cap']), (2, 1, 2))
        self.assertEqual(store.writes(), [])

    def test_default_cap_is_the_hard_cap(self):
        self.assertEqual(supersede_closure.DEFAULT_CAP, supersede_closure.MAX_CAP)
        records = {format(index, '032x'): task(format(index, '032x'))
                   for index in range(1, supersede_closure.MAX_CAP + 4)}
        store, report, _gh = self.assertEnded(
            records, sorted(records)[:supersede_closure.MAX_CAP],
            FakeGh(issues={ISSUE: 'CLOSED'}))
        self.assertEqual(report['deferred'], 3)

    def test_invalid_cap_is_refused_before_any_read(self):
        for value in (0, -1, supersede_closure.MAX_CAP + 1, True, None, '3'):
            with self.subTest(value=value):
                store = FakeStore({TASK_A: task(TASK_A)})
                gh = FakeGh()
                status, report, _sweep = run(store, gh, execute=True, max_tasks=value)
                self.assertEqual(status, 1)
                self.assertEqual(report['code'], supersede_closure.LIMIT_INVALID)
                self.assertEqual(store.calls, [])
                self.assertEqual(gh.calls, [])


class CallerAndRepositoryTests(SupersedeBase):
    def test_missing_caller_session_is_refused_without_reads(self):
        store, gh = FakeStore({TASK_A: task(TASK_A)}), FakeGh()
        status, report, _sweep = run(store, gh, execute=True, pm_session=None)
        self.assertEqual(status, 1)
        self.assertEqual(report['codes'], ['PM_CALLER_SESSION_MISSING'])
        self.assertEqual((store.calls, gh.calls), ([], []))

    def test_session_from_the_environment_selects_its_own_tasks(self):
        environ = {'CLAUDE_CODE_SESSION_ID': SESSION}
        store = FakeStore({TASK_A: task(TASK_A), TASK_B: task(TASK_B, owner=OTHER_SESSION)})
        status, report, _sweep = run(store, FakeGh(issues={ISSUE: 'CLOSED'}), execute=True,
                                     pm_session=None, environ=environ)
        self.assertEqual(status, 0)
        self.assertEqual(store.abandoned(), [TASK_A])
        self.assertEqual(report['foreign']['task_ids'], [TASK_B])

    def test_explicit_session_that_conflicts_with_the_environment_is_refused(self):
        store, gh = FakeStore({TASK_A: task(TASK_A)}), FakeGh()
        status, report, _sweep = run(store, gh, execute=True, pm_session=OTHER_SESSION,
                                     environ={'CLAUDE_CODE_SESSION_ID': SESSION})
        self.assertEqual(status, 1)
        self.assertEqual(report['codes'], ['PM_CALLER_SESSION_CONFLICT'])
        self.assertEqual((store.calls, gh.calls), ([], []))

    def test_unknown_repository_is_refused_without_reads(self):
        for slug in (None, 'not a slug'):
            with self.subTest(slug=slug), patch.object(
                    supersede_closure, '_trusted_repo_slug', return_value=None):
                store, gh = FakeStore({TASK_A: task(TASK_A)}), FakeGh()
                status, report, _sweep = run(store, gh, execute=True, repo_slug=slug)
                self.assertEqual(status, 1)
                self.assertEqual(report['code'], supersede_closure.REPO_UNKNOWN)
                self.assertEqual((store.calls, gh.calls), ([], []))

    def test_unreadable_store_index_is_refused(self):
        store = FakeStore({})

        def boom():
            raise LLMToolError('store unavailable')
        store.task_ids = boom
        status, report, _sweep = run(store, FakeGh(), execute=True)
        self.assertEqual(status, 1)
        self.assertEqual(report['code'], supersede_closure.STORE_UNREADABLE)


class CliWiringTests(unittest.TestCase):
    def parse(self, *argv):
        return cli.parser_for_cli().parse_args(['task', 'supersede-closure', *argv])

    def test_parser_defaults_to_a_dry_run_with_the_default_cap(self):
        args = self.parse('--pm-session', SESSION)
        self.assertFalse(args.execute)
        self.assertEqual(args.max_tasks, supersede_closure.DEFAULT_CAP)
        self.assertEqual(args.pm_session, SESSION)

    def test_parser_takes_execute_and_a_lower_cap(self):
        args = self.parse('--execute', '--max-tasks', '3')
        self.assertTrue(args.execute)
        self.assertEqual(args.max_tasks, 3)

    def test_action_is_registered_without_a_fresh_source(self):
        self.assertEqual(cli.TASK_ACTIONS['supersede-closure'],
                         ('run_task_supersede_closure', False))
        self.assertIs(task_submission_cli.run_task_supersede_closure,
                      supersede_closure.run_task_supersede_closure)

    def test_main_dispatches_to_the_handler(self):
        called = []
        with patch.object(task_submission_cli, 'run_task_supersede_closure',
                          side_effect=lambda args: called.append(args) or 0):
            status = cli.main(['task', 'supersede-closure', '--pm-session', SESSION,
                               '--max-tasks', '2'])
        self.assertEqual(status, 0)
        self.assertEqual(len(called), 1)
        self.assertEqual(called[0].action, 'supersede-closure')
        self.assertEqual(called[0].max_tasks, 2)
        self.assertFalse(called[0].execute)


if __name__ == '__main__':
    unittest.main()

"""#1019: task advance acknowledges remote-test events only on durable proof.

All records, commits and identifiers here are synthetic.
"""
import copy
import hashlib
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from llmtool import active_pm_inbox, task_advance, task_completion, worker_dispatch
from llmtool.errors import LLMToolError
from llmtool.task_store import _json_bytes
from test_task_advance import HEAD, PR, base_record, d6, green_linux_ci

TASK = '1' * 32
RUN = '2' * 32
REPAIR = '3' * 32
SESSION = 'pm-session-1'
EXECUTOR = 'executor-1'
MODULE = 'test_synthetic'
OTHER_HEAD = 'b' * 40


class Store:
    """In-memory Task records with the completion event writes the inbox uses."""

    def __init__(self, record):
        self.records = {record['task_id']: record}

    @property
    def record(self):
        return self.records[TASK]

    def get(self, task_id):
        return copy.deepcopy(self.records[task_id])

    def record_completion_event(self, task_id, **fields):
        record = self.records[task_id]
        event = dict(fields, task_id=task_id, pm_session_id=record['pm_session_id'],
                     state='PENDING', pm_decision_sha256=None)
        record['completion_events'].append(event)
        return {'event': dict(event), 'created': True}

    def _event(self, task_id, event_id, pm_session_id):
        record = self.records[task_id]
        if record['pm_session_id'] != pm_session_id:
            raise LLMToolError('binding mismatch')
        return next(event for event in record['completion_events']
                    if event['event_id'] == event_id)

    def consume_completion_event(self, task_id, event_id, *, pm_session_id,
                                 pm_decision_sha256):
        event = self._event(task_id, event_id, pm_session_id)
        event.update(state='PM_CONSUMED', pm_decision_sha256=pm_decision_sha256)
        return {'event': dict(event), 'created': True}

    def ack_completion_event(self, task_id, event_id, *, pm_session_id,
                             pm_decision_sha256):
        event = self._event(task_id, event_id, pm_session_id)
        created = event['state'] != 'ACKED'
        event['state'] = 'ACKED'
        return {'event': dict(event), 'created': created}


def task_record(**changes):
    record = {
        'task_id': TASK, 'run_id': RUN, 'pm_session_id': SESSION,
        'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
        'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {'executor_task_id': EXECUTOR},
        'review_dispatch_claim': [], 'review_repair_claims': [],
        'completion_events': [], 'remote_test_receipts': [],
        'remote_test_outcomes': [],
    }
    record.update(changes)
    return record


def add_receipt(store, source_sha, result='PASS', **changes):
    """Store one receipt and deliver its event through the real inbox writer."""
    record = store.record
    receipt = {'task_id': TASK, 'run_id': record['run_id'], 'executor_task': EXECUTOR,
               'pm_session': record['pm_session_id'], 'source_sha': source_sha,
               'result': result, 'modules': [MODULE],
               'elapsed_s': 0.5 + len(record['remote_test_receipts'])}
    receipt.update(changes)
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    record['remote_test_receipts'].append(receipt)
    return active_pm_inbox.record_remote_test_event(store, TASK, receipt)['event_id']


def add_outcome(store, sha, code='REMOTE_BUSY', result='UNAVAILABLE'):
    """Store one no-receipt outcome and deliver its event through the inbox writer."""
    outcomes = store.record['remote_test_outcomes']
    # Every outcome carries the same time: ordering must not depend on it.
    outcome = {'result': result, 'code': code, 'executor_task': EXECUTOR, 'sha': sha,
               'modules': [MODULE], 'at': '2026-01-01T00:00:00Z'}
    if outcome in outcomes:
        outcome['modules'] = [MODULE, f'{MODULE}_{len(outcomes)}']
    outcomes.append(outcome)
    return active_pm_inbox.record_remote_test_outcome_event(
        store, TASK, outcome, len(outcomes) - 1)['event_id']


def acknowledge(store, *, step='WAITING_CI', result_head=OTHER_HEAD, d6_value=None,
                record=None):
    record = store.get(TASK) if record is None else record
    return task_advance._ack_consumed_events(
        {'step': step, 'codes': []}, record, store, result_head, d6=d6_value)


def claim(head, state='DISPATCHED', **changes):
    value = {'pr': 17, 'head_sha': head, 'version': 1, 'state': state}
    value.update(changes)
    return value


class PassingReceiptTests(unittest.TestCase):
    def test_pending_until_a_formal_claim_on_the_same_head(self):
        store = Store(task_record())
        event_id = add_receipt(store, HEAD)
        # A moved head or a closed Task alone proves nothing.
        self.assertEqual(acknowledge(store)['acked'], [])
        self.assertEqual(acknowledge(store, step='CLOSED')['acked'], [])
        store.record['review_dispatch_claim'] = [claim(HEAD)]
        self.assertEqual(acknowledge(store, result_head=HEAD)['acked'], [event_id])
        self.assertEqual(store.record['completion_events'][0]['state'], 'ACKED')

    def test_claim_recorded_before_the_receipt_also_handles_it(self):
        for state in ('DISPATCHED', 'COMPLETED'):
            with self.subTest(state=state):
                store = Store(task_record(review_dispatch_claim=claim(HEAD, state)))
                event_id = add_receipt(store, HEAD)
                self.assertEqual(acknowledge(store)['acked'], [event_id])

    def test_other_claims_do_not_handle_it(self):
        cases = {
            'claimed': claim(HEAD, 'CLAIMED'),
            'unknown': claim(HEAD, 'UNKNOWN'),
            'other head': claim(OTHER_HEAD),
            'security version': claim(HEAD, version=91),
            'security kind': claim(HEAD, review_kind='security'),
            'ruling': claim(HEAD, purpose='dispute'),
        }
        for name, value in cases.items():
            with self.subTest(name=name):
                store = Store(task_record(review_dispatch_claim=[value]))
                add_receipt(store, HEAD)
                self.assertEqual(acknowledge(store)['acked'], [])

    def test_hosted_receipt_follows_the_same_rule(self):
        store = Store(task_record(review_dispatch_claim=[claim(HEAD)]))
        event_id = add_receipt(store, HEAD, actions={'synthetic': True})
        self.assertEqual(store.record['completion_events'][0]['source'],
                         'GITHUB_REMOTE_TEST')
        self.assertEqual(acknowledge(store)['acked'], [event_id])


class BoundaryTests(unittest.TestCase):
    def ready(self):
        store = Store(task_record(review_dispatch_claim=[claim(HEAD)]))
        return store, add_receipt(store, HEAD)

    def test_repeat_is_idempotent_and_the_event_content_is_unchanged(self):
        store, event_id = self.ready()
        before = copy.deepcopy(store.record['completion_events'][0])
        self.assertEqual(acknowledge(store)['acked'], [event_id])
        self.assertEqual(acknowledge(store)['acked'], [])
        after = store.record['completion_events'][0]
        changed = {key for key in set(before) | set(after)
                   if before.get(key) != after.get(key)}
        self.assertEqual(changed, {'state', 'pm_decision_sha256'})

    def test_doubt_about_an_identity_or_a_record_leaves_it_pending(self):
        changes = {
            'pm session': ('pm_session_id', 'pm-session-other'),
            'run': ('run_id', '9' * 32),
            'task': ('task_id', '9' * 32),
            'payload': ('payload_sha256', '9' * 64),
            'executor stream': ('session_id', 'remote-test-executor-other'),
            'source': ('source', 'GITHUB_REMOTE_TEST'),
            'head': ('source_sha', OTHER_HEAD),
        }
        for name, (key, value) in changes.items():
            with self.subTest(name=name):
                store, _ = self.ready()
                store.record['completion_events'][0][key] = value
                self.assertEqual(acknowledge(store, step='CLOSED')['acked'], [])

    def test_a_receipt_that_fails_its_digest_leaves_the_event_pending(self):
        store, _ = self.ready()
        store.record['remote_test_receipts'][0]['receipt_digest'] = '9' * 64
        self.assertEqual(acknowledge(store)['acked'], [])

    def test_a_session_that_moved_during_the_step_is_not_touched(self):
        store, _ = self.ready()
        stale = store.get(TASK)
        store.record['pm_session_id'] = 'pm-session-other'
        store.record['completion_events'][0]['pm_session_id'] = 'pm-session-other'
        self.assertEqual(acknowledge(store, record=stale)['acked'], [])

    def test_an_unreadable_fresh_record_leaves_it_pending(self):
        store, _ = self.ready()
        stale = store.get(TASK)
        with patch.object(store, 'get', side_effect=LLMToolError('unreadable')):
            self.assertEqual(acknowledge(store, record=stale)['acked'], [])


class RepositoryCase(unittest.TestCase):
    """Supersession is checked against real commits in a temporary repository."""

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = os.path.realpath(temporary.name)
        cls._git('init', '-q')
        cls._git('symbolic-ref', 'HEAD', 'refs/heads/main')
        cls.base = cls._commit('base.txt')
        cls._git('checkout', '-q', '-b', 'work')
        cls.failed = cls._commit('work.txt')
        cls.developed = cls._commit('repair.txt')
        cls._git('checkout', '-q', 'main')
        cls.main = cls._commit('main.txt')
        cls._git('checkout', '-q', '-b', 'merge-only', cls.failed)
        cls._git('merge', '-q', '--no-ff', '-m', 'merge main', cls.main)
        cls.merged = cls._git('rev-parse', 'HEAD')
        cls.merged_then_developed = cls._commit('after-merge.txt')
        cls._git('checkout', '-q', '-b', 'unrelated', cls.base)
        cls.unrelated = cls._commit('unrelated.txt')

    @classmethod
    def _git(cls, *args):
        env = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1',
               'GIT_CONFIG_GLOBAL': '/dev/null',
               'GIT_AUTHOR_NAME': 'Synthetic', 'GIT_COMMITTER_NAME': 'Synthetic',
               'GIT_AUTHOR_EMAIL': 'synthetic@example.invalid',
               'GIT_COMMITTER_EMAIL': 'synthetic@example.invalid'}
        done = subprocess.run(['/usr/bin/git', *args], cwd=cls.root, env=env, check=True,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30)
        return done.stdout.decode('ascii').strip()

    @classmethod
    def _commit(cls, name):
        with open(os.path.join(cls.root, name), 'w', encoding='ascii') as stream:
            stream.write('synthetic\n')
        cls._git('add', name)
        cls._git('commit', '-q', '-m', name)
        return cls._git('rev-parse', 'HEAD')

    def setUp(self):
        main = patch.object(task_completion, 'read_authenticated_main_sha',
                            return_value=self.main)
        self.main_read = main.start()
        self.addCleanup(main.stop)

    def acked(self, store, **changes):
        changes.setdefault('d6_value', {'root': self.root})
        return acknowledge(store, **changes)['acked']


class FailingReceiptTests(RepositoryCase):
    def case(self, published, *, repair=None, claim_head=None, claim_state='DISPATCHED'):
        """A Task whose head failed, with one repair claim, publishing one head."""
        claim_head = self.failed if claim_head is None else claim_head
        developer = {'state': 'DEVELOPER_RESPONDED', 'source_sha': claim_head}
        developer.update(repair or {})
        record = task_record(
            developer={'state': 'DEVELOPER_RESPONDED', 'source_sha': self.base},
            review_repair_claims=[{'head_sha': claim_head, 'state': claim_state,
                                   'repair_task_id': REPAIR}])
        if published is not None:
            record['published_pr'] = {'pr': 17, 'head_sha': published}
        store = Store(record)
        store.records[REPAIR] = {'task_id': REPAIR, 'state': 'PM_RESPONDED',
                                 'developer': developer}
        return store, add_receipt(store, self.failed, 'FAIL')

    def test_a_published_repair_result_supersedes_the_failure(self):
        for name in ('developed', 'merged_then_developed'):
            with self.subTest(head=name):
                store, event_id = self.case(getattr(self, name))
                self.assertEqual(self.acked(store), [event_id])
                self.assertEqual(self.acked(store), [])

    def test_timeout_and_mismatch_receipts_also_need_supersession(self):
        for result in ('TIMEOUT', 'SHA_MISMATCH'):
            with self.subTest(result=result):
                store, first = self.case(self.developed)
                second = add_receipt(store, self.failed, result)
                store.record['published_pr']['head_sha'] = self.failed
                self.assertEqual(self.acked(store), [])
                store.record['published_pr']['head_sha'] = self.developed
                self.assertEqual(self.acked(store), [first, second])

    def test_head_that_does_not_supersede_stays_pending(self):
        cases = {
            'nothing published': None,
            'same head': self.failed,
            'merge of main only': self.merged,
            'failed head not in history': self.unrelated,
            'older head': self.base,
            'unknown commit': 'f' * 40,
        }
        for name, published in cases.items():
            with self.subTest(name=name):
                store, _ = self.case(published)
                self.assertEqual(self.acked(store), [])
                # Neither a moved D6 head nor a closed Task is proof.
                self.assertEqual(self.acked(store, step='CLOSED'), [])

    def test_a_repair_without_a_change_stays_pending(self):
        cases = {
            'blocked': {'state': 'BLOCKED', 'error_code': 'CLAUDE_NO_CHANGES'},
            'empty diff': {'artifact_format': 'unified_diff', 'artifact': ''},
            'claude same head': {'claude_result': {'head_sha': self.failed}},
            'claude merge only': {'claude_result': {'head_sha': self.merged}},
            'other start': {'source_sha': self.base},
        }
        for name, repair in cases.items():
            with self.subTest(name=name):
                store, _ = self.case(self.developed, repair=repair)
                self.assertEqual(self.acked(store), [])

    def test_a_recorded_claude_result_in_the_published_head_supersedes(self):
        store, event_id = self.case(
            self.developed, repair={'claude_result': {'head_sha': self.developed}})
        self.assertEqual(self.acked(store), [event_id])

    def test_work_that_started_before_the_failed_head_is_not_proof(self):
        store, _ = self.case(self.developed, claim_head=self.base)
        self.assertEqual(self.acked(store), [])

    def test_unproven_repair_records_stay_pending(self):
        store, _ = self.case(self.developed, claim_state='UNKNOWN')
        self.assertEqual(self.acked(store), [])
        store, _ = self.case(self.developed)
        del store.records[REPAIR]
        self.assertEqual(self.acked(store), [])
        store, _ = self.case(self.developed)
        store.records[REPAIR]['task_id'] = '9' * 32
        self.assertEqual(self.acked(store), [])
        store, _ = self.case(self.developed)
        store.record['review_repair_claims'] = []
        self.assertEqual(self.acked(store), [])

    def test_unreadable_main_or_git_leaves_it_pending(self):
        store, _ = self.case(self.developed)
        self.main_read.side_effect = LLMToolError('unreadable')
        self.assertEqual(self.acked(store), [])
        self.main_read.side_effect = None
        with patch.object(task_completion, '_developer_tip',
                          side_effect=LLMToolError('git')):
            self.assertEqual(self.acked(store), [])
        with patch.object(task_advance, '_d6_snapshot',
                          return_value={'state': 'D6_BINDING_UNAVAILABLE'}):
            self.assertEqual(self.acked(store, d6_value=None), [])

    def test_the_d6_root_is_read_when_the_step_has_none(self):
        store, event_id = self.case(self.developed)
        with patch.object(task_advance, '_d6_snapshot',
                          return_value={'root': self.root}):
            self.assertEqual(self.acked(store, d6_value=None), [event_id])


class ScanStore(Store):
    """A store that also offers the D6 scan used to find continuation repairs."""

    def completion_d6_task_ids(self, executor_task_id):
        return sorted(
            task_id for task_id, record in self.records.items()
            if (record.get('completion') or {}).get('executor_task_id') == executor_task_id)


class ContinuationRepairTests(RepositoryCase):
    """A PM continuation repair (``continues``, no repair claim) also supersedes."""

    def continuation(self, published=None, *, profile='codex', start=None, result_head=None,
                     **developer_changes):
        start = self.failed if start is None else start
        developer = {'state': 'DEVELOPER_RESPONDED', 'source_sha': start,
                     'provider_profile': profile, 'assignment_id': 'assignment-synthetic'}
        if profile == 'claude':
            developer.update(
                backend_session_semantics='NO_NATIVE_SESSION_ID_EXPOSED',
                executor_task_id=EXECUTOR, artifact=None,
                claude_result={'executor_task_id': EXECUTOR,
                               'head_sha': result_head or self.developed})
        developer.update(developer_changes)
        contract = '4' * 64
        member = {
            'task_id': REPAIR, 'run_id': '5' * 32, 'state': 'PM_RESPONDED',
            'continues': TASK, 'completion': {'executor_task_id': EXECUTOR},
            'developer': developer,
            'task_binding': {'task_id': REPAIR, 'run_id': '5' * 32,
                             'contract_digest': contract},
            'dispatch_audit': [{
                'action': 'DISPATCH', 'decision': 'ALLOWED',
                'worker_key': worker_dispatch.worker_key_for(profile),
                'assignment_id': 'assignment-synthetic', 'source_sha': start,
                'contract_digest': contract, 'attempt_id': '6' * 32}],
        }
        store = ScanStore(task_record(
            developer={'state': 'DEVELOPER_RESPONDED', 'source_sha': self.base},
            published_pr={'pr': 17, 'head_sha': published or self.developed}))
        store.records[REPAIR] = member
        return store, add_receipt(store, self.failed, 'FAIL')

    def test_a_published_continuation_result_supersedes_the_failure(self):
        for profile in ('codex', 'claude'):
            with self.subTest(profile=profile):
                store, event_id = self.continuation(profile=profile)
                self.assertEqual(self.acked(store), [event_id])
                self.assertEqual(self.acked(store), [])

    def test_a_continuation_that_does_not_supersede_stays_pending(self):
        cases = {
            'same head': {'published': self.failed},
            'merge of main only': {'published': self.merged},
            'failed head not in history': {'published': self.unrelated},
            'started before the failed head': {'start': self.base},
            'blocked': {'state': 'BLOCKED', 'error_code': 'CLAUDE_NO_CHANGES'},
            'empty diff': {'artifact_format': 'unified_diff', 'artifact': ''},
            'claude without a result': {'profile': 'claude', 'claude_result': None},
            'claude same head': {'profile': 'claude', 'result_head': self.failed},
        }
        for name, changes in cases.items():
            with self.subTest(name=name):
                store, _ = self.continuation(**changes)
                self.assertEqual(self.acked(store), [])
                self.assertEqual(self.acked(store, step='CLOSED'), [])

    def test_an_unverified_continuation_stays_pending(self):
        changes = {
            'no authorization': lambda member: member.update(dispatch_audit=[]),
            'other worker': lambda member: member['dispatch_audit'][0].update(
                worker_key='agy'),
            'other run binding': lambda member: member['task_binding'].update(
                run_id='9' * 32),
            'other lineage': lambda member: member.pop('continues'),
            'other D6': lambda member: member['completion'].update(
                executor_task_id='executor-other'),
        }
        for name, change in changes.items():
            with self.subTest(name=name):
                store, _ = self.continuation()
                change(store.records[REPAIR])
                self.assertEqual(self.acked(store), [])


class OutcomeTests(unittest.TestCase):
    def test_an_outcome_stays_pending_until_a_newer_record(self):
        for sha, code, result in ((HEAD, 'REMOTE_BUSY', 'UNAVAILABLE'),
                                  (None, 'SSH_TIMEOUT', 'TIMEOUT')):
            with self.subTest(code=code):
                store = Store(task_record())
                first = add_outcome(store, sha, code, result)
                self.assertEqual(acknowledge(store)['acked'], [])
                self.assertEqual(acknowledge(store, step='CLOSED')['acked'], [])
                second = add_outcome(store, sha, code, result)
                self.assertEqual(acknowledge(store)['acked'], [first])
                add_receipt(store, HEAD, 'FAIL')
                # The newer receipt handles the outcome; its own FAIL stays.
                self.assertEqual(acknowledge(store)['acked'], [second])

    def test_an_older_receipt_does_not_handle_an_outcome(self):
        store = Store(task_record(review_dispatch_claim=[claim(HEAD)]))
        receipt = add_receipt(store, HEAD)
        add_outcome(store, HEAD)
        self.assertEqual(acknowledge(store)['acked'], [receipt])
        self.assertEqual(acknowledge(store)['acked'], [])

    def test_a_receipt_of_another_run_does_not_handle_an_outcome(self):
        store = Store(task_record())
        add_outcome(store, HEAD)
        add_receipt(store, HEAD, 'FAIL')
        store.record['remote_test_receipts'][0]['run_id'] = '9' * 32
        self.assertEqual(acknowledge(store)['acked'], [])

    def test_an_outcome_missing_from_the_record_stays_pending(self):
        store = Store(task_record())
        add_outcome(store, HEAD)
        add_outcome(store, HEAD)
        del store.record['remote_test_outcomes'][0]
        self.assertEqual(acknowledge(store)['acked'], [])


class AdvanceTests(unittest.TestCase):
    def test_a_review_dispatched_in_this_step_handles_the_passing_receipt(self):
        store = Store(base_record(
            pm_session_id=SESSION, pm_provenance=task_record()['pm_provenance'],
            backend_session_semantics='ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
            remote_test_receipts=[]))
        event_id = add_receipt(store, HEAD)

        def dispatch(**_kwargs):
            store.record['review_dispatch_claim'] = [claim(HEAD)]
            return {'state': 'DISPATCHED'}

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=TASK, store=store, pr_number=17,
                dispatch_review_call=dispatch, github_get=green_linux_ci)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['acked'], [event_id])


if __name__ == '__main__':
    unittest.main()

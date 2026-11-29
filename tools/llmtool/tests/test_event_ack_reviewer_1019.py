"""#1019: task advance ACKs a REVIEWER event only once its verdict's action is recorded.

Events are ACKed through the real active_pm_inbox.ack over an in-memory store.
The git and D6 reads of the repair-chain check are patched; the chain and head
decisions run unchanged. Synthetic values only.
"""

import copy
import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import review_result, task_advance, task_completion
from llmtool.errors import LLMToolError
from test_task_advance import HEAD, PR, base_record, d6


SESSION = 'pm-session'
TASK = '1' * 32
RUN = '2' * 32
REPAIR = '3' * 32
SECOND_REPAIR = '4' * 32
BASE = '0' * 40
OTHER = 'b' * 40
NEW = 'c' * 40
MERGE_ONLY = 'f' * 40
MAIN = 'e' * 40
COMMENT = 9
PATH = 'src/module.py'


def artifact(label):
    text = f'diff --git a/{PATH} b/{PATH}\n+synthetic {label}\n'
    return {'artifact': text,
            'artifact_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest()}


def claim(version=1, state='DISPATCHED', head=HEAD, pr=17, **changes):
    value = {'executor_task': 'executor-1', 'pr': pr, 'head_sha': head,
             'version': version, 'state': state,
             'reviewer_task': f'reviewer-{version}'}
    value.update(changes)
    return value


def event(outcome, version=1, head=HEAD, comment_id=COMMENT, state='PENDING', **changes):
    event_id = review_result.verdict_event_id(
        TASK, RUN, head, version, outcome, comment_id)
    value = {'event_id': event_id, 'task_id': TASK, 'run_id': RUN,
             'pm_session_id': SESSION, 'session_id': 'review-' + event_id,
             'source': 'REVIEWER', 'source_sha': head, 'review_kind': 'formal',
             'state': state}
    value.update(changes)
    return value


def record(**changes):
    value = base_record(pm_session_id=SESSION, review_dispatch_claim=[claim()])
    value.update(changes)
    return value


class Store:
    """Copies on read, so a read never sees a later write."""

    def __init__(self, value, *others):
        self.value = value
        self.others = {item['task_id']: item for item in others}

    def get(self, task_id):
        return copy.deepcopy(self.others.get(task_id, self.value))

    def record_published_pr(self, _task_id, pr, head_sha):
        self.value['published_pr'] = {'pr': pr, 'head_sha': head_sha}

    def _event(self, event_id):
        return next(item for item in self.value['completion_events']
                    if item['event_id'] == event_id)

    def consume_completion_event(self, _task_id, event_id, **_kwargs):
        self._event(event_id)['state'] = 'PM_CONSUMED'

    def ack_completion_event(self, _task_id, event_id, **_kwargs):
        item = self._event(event_id)
        created = item['state'] != 'ACKED'
        item['state'] = 'ACKED'
        return {'event': dict(item), 'created': created}


class Comments:
    def __init__(self, ids=(COMMENT,), fail=False):
        self.ids, self.fail, self.paths = ids, fail, []

    def __call__(self, path):
        self.paths.append(path)
        if self.fail:
            raise LLMToolError('synthetic read failure')
        return [{'id': value} for value in self.ids]


def judge(store, comments=None):
    """Run the REVIEWER ACK rules over every stored REVIEWER event."""
    context = {
        'review_events': frozenset(item['event_id']
                                   for item in store.value['completion_events']),
        'github_get': Comments() if comments is None else comments,
    }
    return task_advance._ack_reviewer_events(
        {'step': 'WAITING_REPAIR', 'codes': [], 'acked': []}, store, TASK, context)


def ready(version=1, **review_changes):
    review = {'formal_review_state': 'ACCEPTED', 'pr_number': 17, 'head_sha': HEAD,
              'reviewer_task_id': f'reviewer-{version}', 'review_task_id': TASK,
              'review_run_id': RUN}
    review.update(review_changes)
    return {'executor_task_id': 'executor-1', 'state': 'PM_EVIDENCE_READY',
            'evidence': {'result': {'result_head': HEAD}, 'review_pr_ci': review}}


class Case(unittest.TestCase):
    def assert_acked(self, store, item, comments=None):
        self.assertEqual(judge(store, comments)['acked'], [item['event_id']])
        self.assertEqual(store._event(item['event_id'])['state'], 'ACKED')

    def assert_pending(self, store, item, comments=None):
        result = judge(store, comments)
        self.assertEqual(result['acked'], [])
        self.assertEqual(result['codes'], [])
        self.assertEqual(store._event(item['event_id'])['state'], 'PENDING')


class IdentityTests(Case):
    def store(self, item, **changes):
        changes.setdefault('completion', ready())
        return Store(record(completion_events=[item], **changes))

    def test_ack_changes_only_the_state_and_is_idempotent(self):
        item = event('REVIEW_PASS')
        store = self.store(dict(item))
        self.assert_acked(store, item)
        self.assertEqual(store.value['completion_events'], [dict(item, state='ACKED')])
        self.assertEqual(judge(store)['acked'], [])

    def test_unmapped_event_stays_pending(self):
        event_id = '5' * 32
        item = event('REVIEW_PASS', event_id=event_id, session_id='review-' + event_id)
        self.assert_pending(self.store(item), item)

    def test_event_of_another_shape_reads_nothing(self):
        for changes in ({'session_id': 'developer-session'}, {'review_kind': 'security'}):
            with self.subTest(changes=changes):
                item = event('REVIEW_PASS', **changes)
                comments = Comments()
                self.assert_pending(self.store(item), item, comments)
                self.assertEqual(comments.paths, [])

    def test_unreadable_comments_leave_the_event_pending(self):
        item = event('REVIEW_PASS')
        self.assert_pending(self.store(item), item, Comments(fail=True))

    def test_one_version_on_two_prs_is_doubt(self):
        for comment_id in (None, COMMENT):
            with self.subTest(comment_id=comment_id):
                item = event('REVIEW_BLOCKED', comment_id=comment_id)
                store = self.store(item, review_dispatch_claim=[
                    claim(), claim(pr=18), claim(2)])
                self.assert_pending(store, item)

    def test_stored_comment_identity_needs_no_read(self):
        item = event('REVIEW_PASS', comment_id=0)
        comments = Comments(fail=True)
        self.assert_acked(self.store(item), item, comments)
        self.assertEqual(comments.paths, [])

    def test_other_session_task_or_run_is_untouched(self):
        for key in ('pm_session_id', 'task_id', 'run_id'):
            with self.subTest(key=key):
                item = event('REVIEW_PASS', **{key: '6' * 32})
                self.assert_pending(self.store(item), item)

    def test_ack_failure_adds_a_code(self):
        item = event('REVIEW_PASS')
        store = self.store(item)
        with patch.object(task_advance.active_pm_inbox, 'ack',
                          side_effect=LLMToolError('synthetic')):
            result = judge(store)
        self.assertEqual((result['acked'], result['codes']), ([], ['ACK_SKIPPED']))


class PassTests(Case):
    def test_bound_formal_pass_of_this_claim_acks(self):
        item = event('REVIEW_PASS')
        self.assert_acked(Store(record(completion=ready(), completion_events=[item])), item)

    def test_other_bound_pass_stays_pending(self):
        waiting = dict(ready(), state='WAITING_REVIEW')
        for completion in (
                waiting, ready(version=2), ready(pr_number=18), ready(head_sha=OTHER),
                ready(formal_review_state='UNVERIFIED'),
                ready(review_task_id='6' * 32)):
            with self.subTest(completion=completion):
                item = event('REVIEW_PASS')
                store = Store(record(
                    completion=completion, completion_events=[item],
                    review_dispatch_claim=[claim(), claim(2)]))
                self.assert_pending(store, item)

    def test_reviewer_task_naming_two_claims_is_doubt(self):
        item = event('REVIEW_PASS')
        store = Store(record(
            completion=ready(), completion_events=[item],
            review_dispatch_claim=[claim(), claim(2, reviewer_task='reviewer-1')]))
        self.assert_pending(store, item)


class BlockedTests(Case):
    def store(self, item, *later):
        return Store(record(completion_events=[item],
                            review_dispatch_claim=[claim(2), *later]))

    def test_higher_dispatched_or_completed_claim_acks(self):
        for state in ('DISPATCHED', 'COMPLETED'):
            with self.subTest(state=state):
                item = event('REVIEW_BLOCKED', version=2, comment_id=None)
                comments = Comments(fail=True)
                self.assert_acked(self.store(item, claim(3, state)), item, comments)
                self.assertEqual(comments.paths, [])

    def test_no_replacing_claim_stays_pending(self):
        for later in (claim(1), claim(3, 'CLAIMED'), claim(3, 'UNKNOWN'),
                      claim(3, pr=18), claim(3, head=OTHER)):
            with self.subTest(later=later):
                item = event('REVIEW_BLOCKED', version=2, comment_id=None)
                self.assert_pending(self.store(item, later), item)


def repair_claim(version=1, attempt=1, task_id=REPAIR, **changes):
    value = {'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD,
             'version': version, 'attempt': attempt, 'family': 'pr-17',
             'state': 'DISPATCHED', 'repair_task_id': task_id, 'comment_id': COMMENT}
    value.update(changes)
    return value


def repair_task(task_id=REPAIR, label='repair', **changes):
    developer = {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'agy',
                 'source_sha': HEAD, **artifact(label)}
    developer.update(changes)
    return {'task_id': task_id, 'developer': developer}


def failed_record(item, **changes):
    value = record(
        completion_events=[item], review_repair_claims=[repair_claim()],
        published_pr={'pr': 17, 'head_sha': NEW},
        task_binding={'contract_digest': 'd' * 64},
        developer={'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'agy',
                   'source_sha': BASE, 'write_paths': [PATH], **artifact('original')},
        completion={'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                    'evidence': {'common_dir': '/repo/.git', 'root': '/repo/task',
                                 'branch': 'task-branch',
                                 'result': {'result_head': HEAD}}})
    value.update(changes)
    return value


class GitCase(Case):
    """The D6 result head is self.result; only MERGE_ONLY adds no Developer commit."""

    def setUp(self):
        self.result = NEW
        self.collected = None

        def registration(*_args, **_kwargs):
            return SimpleNamespace(root='/repo/task', branch='task-branch',
                                   source_sha=BASE, result_sha=self.result)

        def tip(_root, start, end, _main):
            return start if end == MERGE_ONLY else end

        def collect(**_kwargs):
            if self.collected is not None:
                raise self.collected
            return {'result_head': self.result}

        for name, replacement in (
                ('read_authenticated_main_sha', lambda: MAIN),
                ('ensure_main_commit', lambda *_args: True),
                ('_reject_legacy_grafts', lambda *_args: None),
                ('_is_ancestor', lambda *_args: True),
                ('_developer_tip', tip),
                ('read_d6_registration', registration),
                ('collect_executor_result', collect)):
            patcher = patch.object(task_completion, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)


class FailTests(GitCase):
    def case(self, repair=None, **changes):
        item = event('REVIEW_FAIL')
        store = Store(failed_record(item, **changes),
                      repair_task() if repair is None else repair)
        return store, item

    def test_published_repair_result_acks(self):
        self.assert_acked(*self.case())

    def test_published_claude_record_only_repair_acks(self):
        repair = repair_task(
            provider_profile='claude', artifact=None, artifact_sha256=None,
            backend_session_semantics='NO_NATIVE_SESSION_ID_EXPOSED',
            executor_task_id='executor-1',
            claude_result={'executor_task_id': 'executor-1', 'head_sha': NEW})
        self.assert_acked(*self.case(repair))

    def test_unpublished_head_stays_pending(self):
        for published in (None, {'pr': 17, 'head_sha': HEAD},
                          {'pr': 18, 'head_sha': NEW}):
            with self.subTest(published=published):
                self.assert_pending(*self.case(published_pr=published))

    def test_head_moved_only_by_a_main_merge_stays_pending(self):
        self.result = MERGE_ONLY
        self.assert_pending(*self.case(
            published_pr={'pr': 17, 'head_sha': MERGE_ONLY}))

    def test_published_head_behind_the_chain_stays_pending(self):
        self.result = OTHER
        self.assert_pending(*self.case())

    def test_refused_chain_stays_pending(self):
        self.collected = LLMToolError('synthetic chain refusal')
        self.assert_pending(*self.case())

    def test_repair_without_a_developer_result_stays_pending(self):
        for state in ('DEVELOPER_PENDING', 'DEVELOPER_UNAVAILABLE',
                      'DEVELOPER_OUTCOME_UNKNOWN'):
            with self.subTest(state=state):
                self.assert_pending(*self.case(repair_task(state=state)))

    def test_claim_not_answering_this_verdict_stays_pending(self):
        for changes in ({'version': 2}, {'pr': 18}, {'head_sha': OTHER},
                        {'state': 'UNKNOWN'}, {'state': 'FAILED'},
                        {'comment_id': None, 'family': 'pr-17-ec2'}):
            with self.subTest(changes=changes):
                self.assert_pending(*self.case(
                    review_repair_claims=[repair_claim(**changes)]))

    def test_repair_answers_only_its_own_fail_comment(self):
        other_comment = COMMENT + 1
        for answered in (COMMENT, other_comment):
            with self.subTest(answered=answered):
                events = {value: event('REVIEW_FAIL', comment_id=value)
                          for value in (COMMENT, other_comment)}
                value = failed_record(
                    events[COMMENT],
                    review_repair_claims=[repair_claim(comment_id=answered)])
                value['completion_events'].append(events[other_comment])
                store = Store(value, repair_task())
                result = judge(store, Comments(ids=(COMMENT, other_comment)))
                self.assertEqual(result['acked'], [events[answered]['event_id']])
                for number, item in events.items():
                    self.assertEqual(
                        store._event(item['event_id'])['state'],
                        'ACKED' if number == answered else 'PENDING')

    def test_stored_verdict_identity_is_not_the_repaired_comment(self):
        item = event('REVIEW_FAIL', comment_id=0)
        self.assert_pending(Store(failed_record(item), repair_task()), item)

    def assert_only_second_repair_counts(self, first_repair, second_repair):
        first, second = event('REVIEW_FAIL'), event('REVIEW_FAIL', version=2)
        value = failed_record(
            first, review_dispatch_claim=[claim(), claim(2)],
            review_repair_claims=[
                repair_claim(), repair_claim(2, 2, SECOND_REPAIR)])
        value['completion_events'].append(second)
        store = Store(value, first_repair, second_repair)
        self.assertEqual(judge(store)['acked'], [second['event_id']])
        self.assertEqual(store._event(first['event_id'])['state'], 'PENDING')

    def test_head_produced_by_another_repair_does_not_count(self):
        # Equal artifacts must not let the first repair claim the second's head.
        for label in ('second repair', 'repair'):
            with self.subTest(label=label):
                self.assert_only_second_repair_counts(
                    repair_task(), repair_task(SECOND_REPAIR, label))

    def test_equal_claude_result_of_another_repair_does_not_count(self):
        first, second = (repair_task(
            task_id, provider_profile='claude', artifact=None, artifact_sha256=None,
            backend_session_semantics='NO_NATIVE_SESSION_ID_EXPOSED',
            executor_task_id='executor-1',
            claude_result={'executor_task_id': 'executor-1', 'head_sha': NEW})
            for task_id in (REPAIR, SECOND_REPAIR))
        self.assert_only_second_repair_counts(first, second)

    def test_later_unanswered_claim_at_the_head_leaves_the_event_pending(self):
        for state in ('DISPATCHED', 'UNKNOWN'):
            with self.subTest(state=state):
                item = event('REVIEW_FAIL')
                value = failed_record(item, review_repair_claims=[
                    repair_claim(),
                    repair_claim(2, 2, SECOND_REPAIR, state=state)])
                store = Store(value, repair_task(), repair_task(
                    SECOND_REPAIR, state='DEVELOPER_OUTCOME_UNKNOWN'))
                self.assert_pending(store, item)

    def test_stored_claude_fail_comment_maps_without_a_read(self):
        item = event('REVIEW_FAIL')
        held = claim(comment_result={'comment_id': COMMENT})
        store = Store(failed_record(item, review_dispatch_claim=[held]), repair_task())
        comments = Comments(fail=True)
        self.assert_acked(store, item, comments)
        self.assertEqual(comments.paths, [])


class AdvanceTests(GitCase):
    def advance(self, store, step, during=None):
        def decide(*_args, **_kwargs):
            if during is not None:
                during()
            return step

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_publish_task',
                          return_value={'pr': 17, 'head': NEW}), \
             patch.object(task_advance, 'decide', side_effect=decide):
            return task_advance.advance(
                task_id=TASK, store=store, pr_number=17, github_get=Comments())

    def test_the_publishing_call_acks_the_fail_event(self):
        item = event('REVIEW_FAIL')
        value = failed_record(item)
        del value['published_pr']
        store = Store(value, repair_task())
        first = self.advance(store, 'WAITING_REPAIR')
        self.assertEqual(first['acked'], [])
        published = self.advance(store, 'PUBLISH')
        self.assertEqual(published['acked'], [item['event_id']])

    def test_a_newer_head_alone_never_acks(self):
        item = event('REVIEW_FAIL', head=OTHER)
        store = Store(record(completion_events=[item],
                             review_dispatch_claim=[claim(head=OTHER)]))
        self.assertEqual(self.advance(store, 'WAITING_REPAIR')['acked'], [])
        self.assertEqual(store._event(item['event_id'])['state'], 'PENDING')

    def test_event_recorded_during_a_call_waits_for_the_next(self):
        item = event('REVIEW_BLOCKED', comment_id=None)
        store = Store(record(review_dispatch_claim=[claim(), claim(2)]))

        def write():
            store.value['completion_events'].append(dict(item))

        self.assertEqual(self.advance(store, 'WAITING_REPAIR', write)['acked'], [])
        self.assertEqual(self.advance(store, 'WAITING_REPAIR')['acked'],
                         [item['event_id']])


if __name__ == '__main__':
    unittest.main()

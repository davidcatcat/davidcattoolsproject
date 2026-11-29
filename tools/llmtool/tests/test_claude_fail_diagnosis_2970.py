"""#2970: a recorded formal Claude FAIL reaches High Debug and review repair.

review-result keeps the bound comment text on the DISPATCHED Claude claim, and
diagnosis_review_body returns it only while its recorded Reviewer event holds
the digest of exactly that text.
"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import (high_debug, review_dispatch, review_repair, review_result,
                     task_store, task_submission_cli)
from llmtool.errors import LLMToolError
import test_review_result as rr


FINDING = 'Finding: F1 [High] tools/a.py:3 the guard is missing\n'
EXPECTED = ('High tools/a.py:3 the guard is missing',)
BOUND_AT = '2026-10-27T02:00:00Z'
LATER = '2026-10-27T03:00:00Z'


class _Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.store = rr.FamilyStore(rr._store(self.root), 'codex')
        self.digest = self.store.get(rr.TASK)['task_binding']['contract_digest']
        clock = patch.object(review_dispatch, '_now', return_value=BOUND_AT)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def comment(self, status='FIX', **kwargs):
        # 'FIX' builds the formal non-PASS header: status=FIX with "Verdict: FAIL".
        kwargs.setdefault('extra', FINDING)
        comment = rr._comment(status, **kwargs)
        comment['body'] = comment['body'].replace(rr.CONTRACT, self.digest)
        return comment

    def record(self, comments, **kwargs):
        return review_result.record_review_result(
            store=self.store, task_id=rr.TASK, executor_task=rr.EXECUTOR,
            pr_number=rr.PR, github_get=lambda _path: comments,
            config_dir=self.root, **kwargs)

    def claim(self):
        return self.store.get(rr.TASK)['review_dispatch_claim'][0]

    def body(self, task=None, **kwargs):
        kwargs.setdefault('pr', rr.PR)
        kwargs.setdefault('version', 1)
        return review_result.diagnosis_review_body(
            self.store.get(rr.TASK) if task is None else task,
            rr.HEAD, rr.EXECUTOR, **kwargs)

    def assert_nothing_held(self):
        self.assertNotIn('comment_result', self.claim())
        self.assertIsNone(self.body())
        self.assertFalse(high_debug._review_fail_at_head(
            self.store.get(rr.TASK), rr.HEAD, rr.EXECUTOR, rr.PR))


class ClaudeFailAcceptedTests(_Base):
    def test_recorded_fail_is_returned_and_high_debug_accepts_it(self):
        comment = self.comment()
        self.assertEqual(comment['body'].splitlines()[:2], [
            '<!-- activity: type=review_verdict actor=Claude target=PM status=FIX -->',
            f'Verdict: FAIL | Version: v1 | HEAD: {rr.HEAD}'])
        self.assertEqual(self.record([comment])['state'], 'REVIEW_FAIL')
        task = self.store.get(rr.TASK)
        self.assertEqual(self.claim()['state'], 'DISPATCHED')
        self.assertEqual(self.body(), comment['body'])
        self.assertEqual(review_result.diagnosis_findings(
            task, rr.HEAD, rr.EXECUTOR, pr=rr.PR, version=1), EXPECTED)
        high_debug._require_head_fail(
            task, rr.HEAD, rr.EXECUTOR, rr.PR, f'pr-{rr.PR}')

    def test_repair_packet_excerpt_binds_the_same_text(self):
        comment = self.comment()
        self.record([comment])
        task = self.store.get(rr.TASK)
        packet, _event = review_repair._failed_event(
            task, executor_task=rr.EXECUTOR, pr_number=rr.PR,
            github_get=lambda _path: [comment])
        excerpt = packet['reviewer_text_excerpt_untrusted_data']
        self.assertEqual(review_result.diagnosis_findings(
            task, packet['failed_head'], rr.EXECUTOR, pr=rr.PR,
            version=packet['version'], excerpt=excerpt), EXPECTED)
        self.assertIsNone(self.body(excerpt=excerpt + 'changed'))

    def test_text_survives_restart_and_replay_changes_nothing(self):
        comment = self.comment()
        self.record([comment])
        first = self.claim()
        self.clock.return_value = LATER
        self.assertFalse(self.record([comment])['created'])
        self.assertEqual(self.claim(), first)
        restarted = task_store.TaskStore(Path(self.root).resolve()).get(rr.TASK)
        self.assertEqual(restarted['review_dispatch_claim'][0], first)

    def test_before_bounds_the_time_the_text_was_bound(self):
        comment = self.comment()
        self.record([comment])
        # The claim itself is older than both limits.
        self.assertIsNone(self.body(before='2026-10-27T01:59:59Z'))
        self.assertEqual(self.body(before=BOUND_AT), comment['body'])

    def test_newer_fail_replaces_the_held_text(self):
        first = self.comment()
        self.record([first])
        second = self.comment(comment_id=8, created=BOUND_AT,
                              extra='Finding: F1 [High] tools/b.py:9 another gap\n')
        self.record([first, second])
        self.assertEqual(self.body(), second['body'])
        self.assertEqual(self.claim()['comment_result']['comment_id'], 8)

    def test_write_ignores_other_claim_fields_in_the_callers_view(self):
        class ViewStore(rr.FamilyStore):
            def get(self, task_id):
                record = super().get(task_id)
                record['review_dispatch_claim'][0]['native_session_id'] = 'view-session'
                return record

        persisted = self.store.store
        self.store = ViewStore(persisted, 'codex')
        comment = self.comment()
        self.assertEqual(self.record([comment])['state'], 'REVIEW_FAIL')
        claim = persisted.get(rr.TASK)['review_dispatch_claim'][0]
        self.assertEqual(claim['native_session_id'], 'review-session')
        self.assertEqual(claim['comment_result']['review_text'], comment['body'])

    def _compact_review_event(self):
        """Ack the Reviewer event, then fill the list until it is compacted."""
        store = self.store.store
        event_id = store.get(rr.TASK)['completion_events'][0]['event_id']
        for change in (store.consume_completion_event, store.ack_completion_event):
            change(rr.TASK, event_id, pm_session_id='pm-test',
                   pm_decision_sha256='a' * 64)
        for index in range(task_store.MAX_COMPLETION_EVENTS):
            store.record_completion_event(
                rr.TASK, event_id=f'{index:032x}', run_id=rr.RUN,
                session_id=f'worker-{index}', source='HOST_WORKER',
                source_sha=rr.HEAD, sequence=0, payload_sha256='b' * 64)
        (tombstone,) = store.get(rr.TASK)['completion_event_tombstones']
        self.assertEqual(tombstone['event_id'], event_id)
        return tombstone

    def test_compacted_event_still_proves_the_text(self):
        comment = self.comment()
        self.record([comment])
        tombstone = self._compact_review_event()
        self.assertEqual(tombstone['review_text_sha256'],
                         review_result.review_text_digest(comment['body']))
        self.assertEqual(self.body(), comment['body'])
        self.assertFalse(self.record([comment])['created'])
        self.assertEqual(self.body(), comment['body'])
        task = self.store.get(rr.TASK)
        claim = task['review_dispatch_claim'][0]
        held = dict(claim['comment_result'], review_text=comment['body'] + 'changed')
        self.assertIsNone(self.body(dict(task, review_dispatch_claim=[
            dict(claim, comment_result=held)])))
        bare = {key: value for key, value in tombstone.items()
                if key != 'review_text_sha256'}
        self.assertIsNone(self.body(dict(task, completion_event_tombstones=[bare])))

    def _record_without_digest(self, comment):
        """Record the event the way it was stored before the text digest existed."""
        with patch.object(review_result, '_claude_fail_result', return_value=None):
            self.assertTrue(self.record([comment])['created'])
        self.assertNotIn('review_text_sha256',
                         self.store.get(rr.TASK)['completion_events'][0])
        self.assert_nothing_held()

    def test_replay_adds_the_digest_to_an_earlier_event(self):
        comment = self.comment()
        self._record_without_digest(comment)
        self.assertFalse(self.record([comment])['created'])
        (event,) = self.store.get(rr.TASK)['completion_events']
        self.assertEqual(event['review_text_sha256'],
                         review_result.review_text_digest(comment['body']))
        self.assertEqual(self.body(), comment['body'])

    def test_replay_adds_the_digest_to_an_earlier_compacted_event(self):
        comment = self.comment()
        self._record_without_digest(comment)
        self.assertNotIn('review_text_sha256', self._compact_review_event())
        self.assertFalse(self.record([comment])['created'])
        (tombstone,) = self.store.get(rr.TASK)['completion_event_tombstones']
        self.assertEqual(tombstone['review_text_sha256'],
                         review_result.review_text_digest(comment['body']))
        self.assertEqual(self.body(), comment['body'])


class ClaudeFailRefusedTests(_Base):
    def test_pass_holds_nothing(self):
        passed = self.comment('PASS', extra='')
        self.assertEqual(self.record([passed])['state'], 'REVIEW_PASS')
        self.assert_nothing_held()

    def test_later_pass_or_blocked_drops_the_held_fail(self):
        for state, comments, options in (
                ('REVIEW_PASS', lambda: [self.comment(),
                                         self.comment('PASS', comment_id=8, created=BOUND_AT,
                                                      extra='')], {}),
                ('REVIEW_BLOCKED', lambda: [], {'reviewer_session_done': True})):
            with self.subTest(state=state):
                self.setUp()
                self.record([self.comment()])
                self.assertIsNotNone(self.body())
                self.assertEqual(self.record(comments(), **options)['state'], state)
                self.assert_nothing_held()

    def test_mismatched_target_returns_nothing(self):
        self.record([self.comment()])
        task = self.store.get(rr.TASK)
        read = review_result.diagnosis_review_body
        self.assertIsNone(read(task, 'e' * 40, rr.EXECUTOR))
        self.assertIsNone(read(task, rr.HEAD, 'other-d6'))
        self.assertIsNone(read(task, rr.HEAD, rr.EXECUTOR, pr=rr.PR + 1))
        self.assertIsNone(read(task, rr.HEAD, rr.EXECUTOR, version=2))
        self.assertIsNone(read(dict(task, task_id='e' * 32), rr.HEAD, rr.EXECUTOR))
        self.assertIsNone(read(dict(task, run_id='e' * 32), rr.HEAD, rr.EXECUTOR))

    def test_comment_for_another_head_or_version_is_not_recorded(self):
        result = self.record([self.comment(head='e' * 40), self.comment(version=2)])
        self.assertEqual(result['state'], 'NOT_READY')
        self.assert_nothing_held()

    def test_changed_held_fields_or_missing_event_return_nothing(self):
        self.record([self.comment()])
        task = self.store.get(rr.TASK)
        claim = task['review_dispatch_claim'][0]
        for key, value in (('head', 'e' * 40), ('verdict', 'PASS'),
                           ('contract_digest', 'e' * 64), ('comment_id', 99),
                           ('event_id', 'e' * 32),
                           ('review_text', claim['comment_result']['review_text'] + 'changed')):
            with self.subTest(key=key):
                held = dict(claim['comment_result'], **{key: value})
                changed = dict(task, review_dispatch_claim=[
                    dict(claim, comment_result=held)])
                self.assertIsNone(self.body(changed))
        self.assertIsNone(self.body(dict(task, completion_events=[])))
        self.assertIsNone(self.body(dict(task, review_dispatch_claim=[
            dict(claim, state='UNKNOWN')])))

    def _unqualified(self):
        unbound = self.comment(comment_id=8, created=BOUND_AT)
        unbound['body'] = '\n'.join(
            line for line in unbound['body'].splitlines()
            if not line.startswith('LLMTOOL-REVIEW-BINDING'))
        other_contract = self.comment(comment_id=8, created=BOUND_AT)
        other_contract['body'] = other_contract['body'].replace(self.digest, 'e' * 64)
        conflicting = self.comment(comment_id=8, created=BOUND_AT)
        conflicting['body'] += (f'LLMTOOL-REVIEW-BINDING v1 task={rr.TASK} run={rr.RUN} '
                                f'contract={"e" * 64} head={rr.HEAD}\n')
        edited = dict(self.comment(comment_id=8, created=BOUND_AT), updated_at=LATER)
        # An edited PASS is classified REVIEW_FAIL but is no formal FAIL.
        edited_pass = dict(self.comment('PASS', comment_id=8, created=BOUND_AT),
                           updated_at=LATER)
        # A PASS without its accept line is classified REVIEW_FAIL as well.
        malformed_pass = self.comment('PASS', comment_id=8, created=BOUND_AT)
        malformed_pass['body'] = malformed_pass['body'].replace(
            'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n', '')
        return (('unbound', unbound), ('other_contract', other_contract),
                ('conflicting', conflicting), ('edited', edited),
                ('edited_pass', edited_pass), ('malformed_pass', malformed_pass))

    def test_unqualified_latest_comment_holds_nothing_and_drops_older_text(self):
        for index in range(6):
            for held_before in (False, True):
                with self.subTest(index=index, held_before=held_before):
                    self.setUp()
                    name, comment = self._unqualified()[index]
                    comments = [comment]
                    if held_before:
                        older = self.comment()
                        self.record([older])
                        self.assertIsNotNone(self.body(), name)
                        comments = [older, comment]
                    self.assertEqual(self.record(comments)['state'], 'REVIEW_FAIL', name)
                    self.assert_nothing_held()

    def test_other_non_pass_headers_hold_nothing_and_drop_older_text(self):
        for marker, verdict in (('FAIL', 'FAIL'), ('FIX', 'FIX'), ('FAIL', 'FIX'),
                                ('PASS', 'FAIL')):
            for held_before in (False, True):
                with self.subTest(marker=marker, verdict=verdict, held_before=held_before):
                    self.setUp()
                    comment = self.comment(comment_id=8, created=BOUND_AT)
                    comment['body'] = comment['body'].replace(
                        'status=FIX', f'status={marker}').replace(
                        'Verdict: FAIL', f'Verdict: {verdict}')
                    comments = [comment]
                    if held_before:
                        older = self.comment()
                        self.record([older])
                        self.assertIsNotNone(self.body())
                        comments = [older, comment]
                    self.assertEqual(self.record(comments)['state'], 'REVIEW_FAIL')
                    self.assert_nothing_held()

    def test_unknown_developer_family_holds_nothing(self):
        self.store = self.store.store
        self.assertEqual(self.record([self.comment()])['state'], 'REVIEW_FAIL')
        self.assert_nothing_held()

    def test_claude_developer_task_never_records_a_claude_fail(self):
        self.store.family = 'claude'
        self.assertEqual(self.record([self.comment()])['state'], 'NOT_READY')
        self.assert_nothing_held()

    def _record_screen_refused(self, comments):
        """Record with a refusing screen; return the store writes and screen calls in order."""
        calls = []
        persisted = self.store.store

        def refuse(*_args):
            calls.append('screen')
            raise LLMToolError('synthetic screen refusal')

        def spy(name):
            write = getattr(persisted, name)

            def run(*args, **kwargs):
                calls.append(name)
                return write(*args, **kwargs)
            return patch.object(persisted, name, side_effect=run)

        with patch.object(task_submission_cli, '_screen_text', side_effect=refuse), \
                spy('compare_and_update'), spy('record_completion_event'):
            with self.assertRaises(LLMToolError) as caught:
                self.record(comments)
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_TEXT_REFUSED')
        return calls

    def test_screen_refusal_stops_before_any_event_or_text(self):
        self.assertEqual(self._record_screen_refused([self.comment()]), ['screen'])
        self.assertFalse(self.store.get(rr.TASK).get('completion_events'))
        self.assertNotIn('usage', self.claim())
        self.assertNotIn('usage_unknown', self.claim())
        self.assert_nothing_held()

    def test_superseded_text_is_dropped_before_the_screen_and_nothing_after(self):
        older = self.comment()
        self.record([older])
        self.assertIsNotNone(self.body())
        events = self.store.get(rr.TASK)['completion_events']
        newer = self.comment(comment_id=8, created=BOUND_AT)
        self.assertEqual(self._record_screen_refused([older, newer]),
                         ['compare_and_update', 'screen'])
        self.assertEqual(self.store.get(rr.TASK)['completion_events'], events)
        self.assert_nothing_held()

    def test_exhausted_conflicts_refuse_and_a_rerun_stores_the_text(self):
        comment = self.comment()
        with patch.object(self.store.store, 'compare_and_update',
                          side_effect=task_store.TaskStoreConflict()) as update:
            with self.assertRaises(LLMToolError) as caught:
                self.record([comment])
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_CLAIM_RECONCILE_FAILED')
        self.assertEqual(update.call_count, 3)
        self.assertEqual(len(self.store.get(rr.TASK)['completion_events']), 1)
        self.assert_nothing_held()
        self.assertFalse(self.record([comment])['created'])
        self.assertEqual(self.body(), comment['body'])

    def test_superseded_text_that_cannot_be_dropped_refuses(self):
        self.record([self.comment()])
        passed = self.comment('PASS', comment_id=8, created=BOUND_AT, extra='')
        with patch.object(self.store.store, 'compare_and_update', side_effect=RuntimeError):
            with self.assertRaises(LLMToolError) as caught:
                self.record([passed])
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_CLAIM_RECONCILE_FAILED')


class StoreTransitionTests(_Base):
    def _held(self):
        """A well-shaped held result whose event the store has not recorded."""
        return {'task_id': rr.TASK, 'run_id': rr.RUN, 'contract_digest': self.digest,
                'head': rr.HEAD, 'verdict': 'FAIL', 'review_text': FINDING,
                'comment_id': 7,
                'event_id': review_result.verdict_event_id(
                    rr.TASK, rr.RUN, rr.HEAD, 1, 'REVIEW_FAIL', 7),
                'recorded_at': BOUND_AT}

    def _write(self, store, **change):
        claims = store.get(rr.TASK)['review_dispatch_claim']
        store.compare_and_update(
            rr.TASK, expected={'review_dispatch_claim': claims},
            review_dispatch_claim=[dict(claims[0], **change)])

    def test_text_without_its_recorded_event_is_refused(self):
        with self.assertRaises(LLMToolError):
            self._write(self.store.store, comment_result=self._held())
        self.assertNotIn('comment_result', self.claim())

    def test_wrong_shape_or_another_changed_field_is_refused(self):
        self.record([self.comment()])
        held = self.claim()['comment_result']
        for change in ({'comment_result': dict(held, verdict='PASS')},
                       {'comment_result': dict(held, head='e' * 40)},
                       {'comment_result': dict(held, comment_id=99)},
                       {'comment_result': dict(held, extra='x')},
                       {'comment_result': dict(held, review_text='changed'),
                        'updated_at': LATER}):
            with self.subTest(change=change):
                with self.assertRaises(LLMToolError):
                    self._write(self.store.store, **change)
                self.assertEqual(self.claim()['comment_result'], held)

    def _targeted(self, result):
        record = self.store.store.get(rr.TASK)
        self.store.store.compare_and_update(
            rr.TASK, expected={'record_sha256': record['record_sha256']},
            review_comment_result={
                'executor_task': rr.EXECUTOR, 'pr': rr.PR, 'version': 1,
                'head_sha': rr.HEAD, 'result': result})

    def test_replacing_only_the_text_is_refused(self):
        comment = self.comment()
        self.record([comment])
        held = self.claim()['comment_result']
        replaced = dict(held, review_text=held['review_text'] + 'changed')
        with self.assertRaises(LLMToolError):
            self._write(self.store.store, comment_result=replaced)
        with self.assertRaises(LLMToolError):
            self._targeted(replaced)
        self.assertEqual(self.claim()['comment_result'], held)
        self.assertEqual(self.body(), comment['body'])
        # Dropping the text first does not open a way to set a different one.
        self._targeted(None)
        with self.assertRaises(LLMToolError):
            self._targeted(replaced)
        self.assert_nothing_held()
        self._targeted(held)
        self.assertEqual(self.body(), comment['body'])

    def test_recorded_text_digest_is_never_replaced(self):
        comment = self.comment()
        self.record([comment])
        held = self.claim()['comment_result']
        events = self.store.get(rr.TASK)['completion_events']
        changed = dict(comment, body=comment['body'] + 'changed\n')
        with self.assertRaises(LLMToolError):
            self.record([changed])
        self.assertEqual(self.store.get(rr.TASK)['completion_events'], events)
        self.assertEqual(self.claim()['comment_result'], held)

    def test_only_a_reviewer_event_takes_a_text_digest(self):
        for source, digest in (('HOST_WORKER', 'b' * 64), ('REVIEWER', 'short')):
            with self.subTest(source=source):
                with self.assertRaises(LLMToolError):
                    self.store.store.record_completion_event(
                        rr.TASK, event_id='e' * 32, run_id=rr.RUN,
                        session_id='session-e', source=source, source_sha=rr.HEAD,
                        sequence=0, payload_sha256='b' * 64,
                        review_text_sha256=digest)
                self.assertFalse(self.store.get(rr.TASK).get('completion_events'))

    def test_targeted_write_refuses_a_wrong_target_or_a_second_change(self):
        self.record([self.comment()])
        claim = self.claim()
        held = claim['comment_result']
        drop = {'executor_task': rr.EXECUTOR, 'pr': rr.PR, 'version': 1,
                'head_sha': rr.HEAD, 'result': None}
        for changes in (
                {'review_comment_result': dict(drop, executor_task='other-d6')},
                {'review_comment_result': dict(drop, version=2)},
                {'review_comment_result': dict(drop, head_sha='e' * 40)},
                {'review_comment_result': dict(drop, extra='x')},
                {'review_comment_result': dict(drop, result=dict(held, comment_id=99))},
                {'review_comment_result': drop, 'review_dispatch_claim': [claim]}):
            with self.subTest(changes=changes):
                record = self.store.store.get(rr.TASK)
                with self.assertRaises(LLMToolError):
                    self.store.store.compare_and_update(
                        rr.TASK, expected={'record_sha256': record['record_sha256']},
                        **changes)
                self.assertEqual(self.claim(), claim)

    def test_claimed_to_dispatched_cannot_bring_text(self):
        root = Path(self.root, 'claimed')
        root.mkdir(mode=0o700)
        store = rr._store(root, claim_state='CLAIMED')
        held = dict(self._held(), contract_digest=store.get(rr.TASK)
                    ['task_binding']['contract_digest'])
        with self.assertRaises(LLMToolError):
            self._write(store, state='DISPATCHED', native_session_id='review-session',
                        comment_result=held)
        self.assertEqual(store.get(rr.TASK)['review_dispatch_claim'][0]['state'], 'CLAIMED')


class CodexUnchangedTests(_Base):
    def test_completed_codex_claim_keeps_its_stored_result(self):
        for verdict, returned in (('FIX', True), ('FAIL', True),
                                  ('PASS', False), ('BLOCKED', False)):
            with self.subTest(verdict=verdict):
                root = Path(self.root, verdict.lower())
                root.mkdir(mode=0o700)
                store = rr._store(root, claim_state='CLAIMED', account_mode='CODEX_CLI')
                record = store.get(rr.TASK)
                digest = record['task_binding']['contract_digest']
                text = rr._comment('PASS' if verdict == 'PASS' else 'FIX', actor='Codex',
                                   extra=FINDING)['body'].replace(rr.CONTRACT, digest)
                completed = dict(record['review_dispatch_claim'][0], state='COMPLETED',
                                 native_session_id='review-session')
                completed['review_result'] = {
                    'task_id': rr.TASK, 'run_id': rr.RUN, 'contract_digest': digest,
                    'head': rr.HEAD, 'verdict': verdict, 'review_text': text}
                store.compare_and_update(
                    rr.TASK, expected={'record_sha256': record['record_sha256']},
                    review_dispatch_claim=[completed])
                self.assertEqual(self.body(store.get(rr.TASK)),
                                 text if returned else None)
                if verdict != 'BLOCKED':
                    self.store = rr.FamilyStore(store, 'claude')
                    self.record([])
                    self.assertEqual(self.claim(), completed)


if __name__ == '__main__':
    unittest.main()

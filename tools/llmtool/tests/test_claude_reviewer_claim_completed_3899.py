"""#3899: a claude-reviewer formal claim ends COMPLETED with its stored verdict.

A DISPATCHED ordinary formal claim made to the Claude Reviewer completes once
its verdict is posted, recorded as a REVIEWER event, held by the claim's own
session transcript and bound to the claim's Reviewer D6 session. The stored
result carries that verdict, the posted comment id and a Claude transcript
source. Anything that cannot be bound leaves the claim unchanged. The store
accepts only that one DISPATCHED to COMPLETED step and only the added result.

No credential-shaped string is used. The text screen is injected only in the
withheld test; the Reviewer session stop is injected so no CLI runs.
"""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, review_result, task_store, task_submission_cli
from llmtool.errors import LLMToolError

try:
    from .test_review_result import FamilyStore, _bind_reviewer
except ImportError:
    from test_review_result import FamilyStore, _bind_reviewer


TASK, RUN, HEAD = 'a' * 32, 'b' * 32, 'c' * 40
OTHER_HEAD = 'e' * 40
EXECUTOR, PR = 'executor-d6', 42
REVIEWER = 'reviewer-' + '1' * 20
SESSION = '12345678-1234-1234-1234-123456789abc'
OTHER_SESSION = '87654321-4321-4321-4321-cba987654321'
CLAIMED_AT = '2026-10-27T00:00:00Z'
POSTED_AT = '2026-10-27T01:00:00Z'
COMMENT_ID = 7
TRANSITION_INVALID = 'REVIEW_DISPATCH_CLAIM_TRANSITION_INVALID'
CLAIM_INVALID = 'REVIEW_DISPATCH_CLAIM_INVALID'
USAGE = {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15,
         'cached_prompt_tokens': 0}


def _make_store(root, *, state='DISPATCHED', route='claude-reviewer', **claim_changes):
    contract = {
        'schema_version': 1, 'contract_version': 1, 'task_id': TASK,
        'goal': 'test claude reviewer claim completion', 'authorized_scope': ['pm-planning'],
        'criteria': [{'criterion_id': 'pm_response', 'description': 'Record result.',
                      'kind': 'ARTIFACT'}], 'forbidden_scope': [], 'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    claim = {'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD, 'version': 1,
             'state': state, 'reviewer_task': REVIEWER, 'native_session_id': SESSION,
             'account_mode': 'ROLES', 'claimed_at': CLAIMED_AT, 'updated_at': CLAIMED_AT,
             'review_kind': 'formal'}
    if route is not None:
        # Review dispatch records the Claude Reviewer route on the claims it makes.
        claim['reviewer_route'] = route
    claim.update(claim_changes)
    record = {
        'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
        'pm_session_id': 'pm-test', 'pm_provider_profile': 'test',
        'pm_provider_type': 'test', 'pm_model': None,
        'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
        'backend_session_semantics': 'NOT_STARTED', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': CLAIMED_AT, 'updated_at': CLAIMED_AT,
        'task_contract': contract, 'task_binding': vars(parsed.binding(RUN)),
        'request': 'test claude reviewer claim completion',
        'request_sha256': hashlib.sha256(b'test claude reviewer claim completion').hexdigest(),
        'response': None, 'usage': None, 'error_code': None,
        'developer': None, 'pm_assignment': None, 'completion': None,
        'review_dispatch_claim': [claim],
    }
    Path(root).mkdir(mode=0o700, parents=True, exist_ok=True)
    store = task_store.TaskStore(Path(root).resolve())
    store.create(record)
    return store


def _digest(store):
    return store.get(TASK)['task_binding']['contract_digest']


def _verdict(digest, status='PASS', *, head=HEAD, version=1, accept=True):
    """A Claude verdict body bound to this Task, run and contract."""
    lines = [f'<!-- activity: type=review_verdict actor=Claude target=PM status={status} -->',
             f'Verdict: {"FAIL" if status == "FIX" else status} | Version: v{version} | HEAD: {head}',
             f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} contract={digest} head={head}']
    if status == 'PASS':
        if accept:
            lines.append('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT')
    else:
        lines.append('Finding: F1 [High] tools/llmtool/llmtool/example.py:1 a bound defect')
    return '\n'.join(lines) + '\n'


def _comment(body, *, comment_id=COMMENT_ID, created=POSTED_AT, updated=None):
    return {'id': comment_id, 'body': body, 'created_at': created,
            'updated_at': created if updated is None else updated,
            'user': {'login': 'shared-agent'}}


def _write_transcript(config_dir, text, *, session=SESSION, reviewer=REVIEWER,
                      finished=True):
    """The Reviewer session transcript: one assistant turn holding text."""
    directory = Path(config_dir) / 'projects' / ('-tmp-d6-' + reviewer)
    directory.mkdir(parents=True, exist_ok=True)
    entries = [
        {'type': 'user', 'message': {'content': [{'type': 'text', 'text': 'review'}]}},
        {'type': 'assistant', 'message': {
            'id': 'message-1', 'stop_reason': 'end_turn' if finished else None,
            'content': [{'type': 'text', 'text': text}],
            'usage': {'input_tokens': 10, 'output_tokens': 5}}},
    ]
    (directory / (session + '.jsonl')).write_text(
        ''.join(json.dumps(entry) + '\n' for entry in entries), encoding='utf-8')


def _claim(store):
    return store.get(TASK)['review_dispatch_claim'][0]


def _event_id(outcome='REVIEW_PASS', *, comment_id=COMMENT_ID, version=1):
    return review_result.verdict_event_id(TASK, RUN, HEAD, version, outcome, comment_id)


class ClaudeClaimCompletionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(os.path.realpath(self.temp.name))
        self.config = self.base / 'reviewer-account'
        self.config.mkdir()
        self.raw = _make_store(self.base / 'store')
        self.store = FamilyStore(self.raw, 'codex')
        self.common = _bind_reviewer(str(self.base), reviewer_task=REVIEWER,
                                     native_session_id=SESSION)
        stop = patch.object(review_result.review_session_stop, 'stop_reviewer_session',
                            return_value=None)
        stop.start()
        self.addCleanup(stop.stop)
        self.digest = _digest(self.raw)

    def run_result(self, comments, *, reviewer_session_done=False):
        return review_result.record_review_result(
            store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
            github_get=lambda _path: comments, common_dir=self.common,
            config_dir=str(self.config), reviewer_session_done=reviewer_session_done)

    def assert_not_completed(self, before=None):
        claim = _claim(self.raw)
        self.assertEqual(claim['state'], 'DISPATCHED')
        self.assertNotIn('review_result', claim)
        if before is not None:
            changed = {key for key in set(before) | set(claim)
                       if before.get(key) != claim.get(key)}
            # Only the usage recording that main already makes may differ.
            self.assertLessEqual(changed, {'usage', 'usage_unknown'})

    def test_bound_pass_completes_with_its_stored_result(self):
        body = _verdict(self.digest)
        _write_transcript(self.config, body)
        before = _claim(self.raw)
        result = self.run_result([_comment(body)])
        self.assertEqual(result['state'], 'REVIEW_PASS')
        self.assertTrue(result['created'])
        self.assertEqual(result['event_id'], _event_id())
        claim = _claim(self.raw)
        self.assertEqual(claim['state'], 'COMPLETED')
        self.assertEqual(claim['review_result'], {
            'task_id': TASK, 'run_id': RUN, 'contract_digest': self.digest, 'head': HEAD,
            'verdict': 'PASS', 'review_text': body.rstrip(), 'comment_id': COMMENT_ID,
            'source': {'kind': 'CLAUDE_TRANSCRIPT',
                       'output_sha256': review_result.review_text_digest(body.rstrip())},
        })
        # Usage was attached while DISPATCHED; nothing else changed.
        self.assertEqual(claim['usage'], USAGE)
        self.assertEqual({key: value for key, value in claim.items()
                          if key not in ('state', 'review_result', 'usage')},
                         {key: value for key, value in before.items() if key != 'state'})
        # The stored result reads back as the recorded event.
        task = self.store.get(TASK)
        latest, event_id = review_result._completed_claim_result(task, claim, version=1)
        self.assertEqual(event_id, _event_id())
        self.assertEqual(latest[1:3], (COMMENT_ID, 'REVIEW_PASS'))

    def test_bound_fail_completes_with_its_stored_result(self):
        body = _verdict(self.digest, 'FAIL')
        _write_transcript(self.config, body)
        result = self.run_result([_comment(body)])
        self.assertEqual(result['state'], 'REVIEW_FAIL')
        claim = _claim(self.raw)
        self.assertEqual(claim['state'], 'COMPLETED')
        self.assertEqual(claim['review_result']['verdict'], 'FAIL')
        self.assertEqual(claim['review_result']['review_text'], body.rstrip())
        self.assertEqual(claim['review_result']['comment_id'], COMMENT_ID)
        self.assertNotIn('comment_result', claim)
        self.assertEqual(result['event_id'], _event_id('REVIEW_FAIL'))

    # PR 3941 v94 F1: a FAIL held (#2970) before its evidence bound completes
    # on a later run once the transcript and the Reviewer D6 bind.

    def assert_fail_held(self, body):
        claim = _claim(self.raw)
        self.assertEqual(claim['state'], 'DISPATCHED')
        self.assertNotIn('review_result', claim)
        self.assertEqual(claim['comment_result']['event_id'], _event_id('REVIEW_FAIL'))
        self.assertEqual(claim['comment_result']['review_text'].rstrip(), body.rstrip())

    def assert_fail_completed(self, body, result):
        self.assertEqual(result['state'], 'REVIEW_FAIL')
        self.assertEqual(result['event_id'], _event_id('REVIEW_FAIL'))
        claim = _claim(self.raw)
        self.assertEqual(claim['state'], 'COMPLETED')
        self.assertNotIn('comment_result', claim)
        self.assertEqual(claim['review_result']['verdict'], 'FAIL')
        self.assertEqual(claim['review_result']['review_text'], body.rstrip())
        self.assertEqual(claim['review_result']['comment_id'], COMMENT_ID)
        self.assertEqual(claim['review_result']['source']['kind'], 'CLAUDE_TRANSCRIPT')

    def test_fail_held_before_the_transcript_bound_completes_on_retry(self):
        # The formal non-PASS header (status=FIX, "Verdict: FAIL") is held.
        body = _verdict(self.digest, 'FIX')
        _write_transcript(self.config, body, finished=False)
        first = self.run_result([_comment(body)])
        self.assertEqual(first['state'], 'REVIEW_FAIL')
        self.assert_fail_held(body)
        # The Reviewer's turn has now finished: the retry completes the claim.
        _write_transcript(self.config, body)
        second = self.run_result([_comment(body)])
        self.assertFalse(second['created'])
        self.assert_fail_completed(body, second)
        # A third run changes nothing.
        record = self.raw.get(TASK)
        self.assertFalse(self.run_result([_comment(body)])['created'])
        self.assertEqual(self.raw.get(TASK)['record_sha256'], record['record_sha256'])

    def test_fail_held_before_the_reviewer_d6_bound_completes_on_retry(self):
        body = _verdict(self.digest, 'FIX')
        _write_transcript(self.config, body)
        _bind_reviewer(str(self.base), reviewer_task=REVIEWER, native_session_id=OTHER_SESSION)
        self.assertEqual(self.run_result([_comment(body)])['state'], 'REVIEW_FAIL')
        self.assert_fail_held(body)
        # The Reviewer D6 now binds the claim's own session.
        _bind_reviewer(str(self.base), reviewer_task=REVIEWER, native_session_id=SESSION)
        self.assert_fail_completed(body, self.run_result([_comment(body)]))

    def test_previously_held_fail_completes(self):
        # A FAIL held on an earlier run, as main holds it: the event and the
        # held text exist and no completion was tried (no transcript then).
        body = _verdict(self.digest, 'FIX')
        with patch.object(review_result, '_complete_claude_claim', return_value=False):
            _write_transcript(self.config, body)
            self.assertEqual(self.run_result([_comment(body)])['state'], 'REVIEW_FAIL')
        self.assert_fail_held(body)
        self.assertIn('usage', _claim(self.raw))
        self.assert_fail_completed(body, self.run_result([_comment(body)]))

    def test_held_fail_of_another_event_is_not_completed(self):
        body = _verdict(self.digest, 'FIX')
        _write_transcript(self.config, body, finished=False)
        self.run_result([_comment(body)])
        self.assert_fail_held(body)
        _write_transcript(self.config, body)
        record = self.raw.get(TASK)
        # A completion naming another comment's event never replaces the hold.
        other_event = _event_id('REVIEW_FAIL', comment_id=COMMENT_ID + 1)
        self.assertFalse(review_result._complete_claude_claim(
            self.store, TASK, executor_task=EXECUTOR, pr_number=PR, version=1,
            kind='formal', comment=_comment(body, comment_id=COMMENT_ID + 1),
            event_id=other_event, common_dir=self.common, config_dir=str(self.config)))
        self.assertEqual(self.raw.get(TASK)['record_sha256'], record['record_sha256'])

    def test_held_fail_stays_when_the_evidence_still_does_not_bind(self):
        body = _verdict(self.digest, 'FIX')
        _write_transcript(self.config, body, session=OTHER_SESSION)
        self.run_result([_comment(body)])
        self.assert_fail_held(body)
        held = _claim(self.raw)['comment_result']
        self.run_result([_comment(body)])
        self.assert_fail_held(body)
        self.assertEqual(_claim(self.raw)['comment_result'], held)

    def test_store_refuses_completing_a_claim_that_still_holds_its_fail(self):
        body = _verdict(self.digest, 'FIX')
        _write_transcript(self.config, body, finished=False)
        self.run_result([_comment(body)])
        record = self.raw.get(TASK)
        claim = record['review_dispatch_claim'][0]
        text = body.rstrip()
        completed = dict(claim, state='COMPLETED', review_result={
            'task_id': TASK, 'run_id': RUN, 'contract_digest': self.digest, 'head': HEAD,
            'verdict': 'FAIL', 'review_text': text, 'comment_id': COMMENT_ID,
            'source': {'kind': 'CLAUDE_TRANSCRIPT',
                       'output_sha256': review_result.review_text_digest(text)}})
        with self.assertRaises(LLMToolError):
            self.raw.compare_and_update(
                TASK, expected={'record_sha256': record['record_sha256']},
                review_dispatch_claim=[completed])
        self.assertEqual(self.raw.get(TASK)['record_sha256'], record['record_sha256'])

    def test_second_run_changes_nothing(self):
        body = _verdict(self.digest)
        _write_transcript(self.config, body)
        first = self.run_result([_comment(body)])
        record = self.raw.get(TASK)
        second = self.run_result([_comment(body)])
        self.assertTrue(first['created'])
        self.assertFalse(second['created'])
        self.assertEqual(second['event_id'], first['event_id'])
        after = self.raw.get(TASK)
        self.assertEqual(after['review_dispatch_claim'], record['review_dispatch_claim'])
        self.assertEqual(after['completion_events'], record['completion_events'])
        self.assertEqual(after['record_sha256'], record['record_sha256'])

    def test_claim_without_the_claude_route_is_not_completed(self):
        # security v91 F1: a ROLES claim not recorded as dispatched to
        # claude-reviewer (as a Codex or AGY claim is) stays DISPATCHED, even with
        # a bound Claude verdict and transcript; the event is still recorded.
        raw = _make_store(self.base / 'no-route', route=None)
        store = FamilyStore(raw, 'codex')
        body = _verdict(_digest(raw))
        _write_transcript(self.config, body)
        result = review_result.record_review_result(
            store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
            github_get=lambda _path: [_comment(body)], common_dir=self.common,
            config_dir=str(self.config))
        self.assertEqual(result['state'], 'REVIEW_PASS')
        claim = _claim(raw)
        self.assertEqual(claim['state'], 'DISPATCHED')
        self.assertNotIn('review_result', claim)
        self.assertNotIn('reviewer_route', claim)

    def test_transcript_of_another_session_leaves_the_claim(self):
        body = _verdict(self.digest)
        _write_transcript(self.config, body, session=OTHER_SESSION)
        before = _claim(self.raw)
        self.assertEqual(self.run_result([_comment(body)])['state'], 'REVIEW_PASS')
        self.assert_not_completed(before)

    def test_reviewer_d6_bound_to_another_session_leaves_the_claim(self):
        body = _verdict(self.digest)
        _write_transcript(self.config, body)
        _bind_reviewer(str(self.base), reviewer_task=REVIEWER, native_session_id=OTHER_SESSION)
        before = _claim(self.raw)
        self.assertEqual(self.run_result([_comment(body)])['state'], 'REVIEW_PASS')
        self.assert_not_completed(before)

    def test_transcript_verdict_of_another_head_leaves_the_claim(self):
        body = _verdict(self.digest)
        _write_transcript(self.config, _verdict(self.digest, head=OTHER_HEAD))
        before = _claim(self.raw)
        self.assertEqual(self.run_result([_comment(body)])['state'], 'REVIEW_PASS')
        self.assert_not_completed(before)

    def test_transcript_verdict_of_another_version_leaves_the_claim(self):
        body = _verdict(self.digest)
        _write_transcript(self.config, _verdict(self.digest, version=2))
        before = _claim(self.raw)
        self.assertEqual(self.run_result([_comment(body)])['state'], 'REVIEW_PASS')
        self.assert_not_completed(before)

    def test_unclassifiable_text_leaves_the_claim(self):
        # A PASS status without the accept line is not a formal PASS: the event is
        # a FAIL, the words disagree, and the claim is not completed.
        malformed = _verdict(self.digest, accept=False)
        _write_transcript(self.config, malformed)
        before = _claim(self.raw)
        self.assertEqual(self.run_result([_comment(malformed)])['state'], 'REVIEW_FAIL')
        self.assert_not_completed(before)
        # A verdict whose status line cannot be read is not a verdict at all.
        garbled = _verdict(self.digest).replace('Verdict: PASS', 'Verdict: MAYBE')
        _write_transcript(self.config, garbled)
        self.assertEqual(self.run_result([_comment(garbled, comment_id=8)])['state'],
                         'NOT_READY')
        self.assert_not_completed(before)

    def test_unfinished_reviewer_turn_leaves_the_claim(self):
        # No usage can be recorded yet, so the claim is not completed without it.
        body = _verdict(self.digest)
        _write_transcript(self.config, body, finished=False)
        before = _claim(self.raw)
        self.assertEqual(self.run_result([_comment(body)])['state'], 'REVIEW_PASS')
        self.assert_not_completed(before)
        self.assertEqual(_claim(self.raw), before)

    def test_unfinished_turn_with_session_done_leaves_the_claim(self):
        # security v92 F1: with reviewer_session_done=True the usage step records
        # usage for an unfinished turn, and the posted comment matches the
        # transcript verdict; the claim still never completes while the turn is
        # unfinished. The REVIEWER event is still recorded as on main.
        body = _verdict(self.digest)
        _write_transcript(self.config, body, finished=False)
        before = _claim(self.raw)
        result = self.run_result([_comment(body)], reviewer_session_done=True)
        self.assertEqual(result['state'], 'REVIEW_PASS')
        self.assertTrue(result['created'])
        claim = _claim(self.raw)
        self.assertTrue('usage' in claim or 'usage_unknown' in claim)
        self.assert_not_completed(before)
        # A direct completion attempt on that claim is refused too.
        record = self.raw.get(TASK)
        self.assertFalse(review_result._complete_claude_claim(
            self.store, TASK, executor_task=EXECUTOR, pr_number=PR, version=1,
            kind='formal', comment=_comment(body), event_id=_event_id(),
            common_dir=self.common, config_dir=str(self.config)))
        self.assertEqual(self.raw.get(TASK)['record_sha256'], record['record_sha256'])

    def test_turn_with_a_pending_tool_use_leaves_the_claim(self):
        # security v92 F1: a turn that ended with end_turn text but still has a
        # tool_use without its tool_result has not finished.
        body = _verdict(self.digest)
        _write_transcript(self.config, body)
        path = (self.config / 'projects' / ('-tmp-d6-' + REVIEWER) / (SESSION + '.jsonl'))
        pending = {'type': 'assistant', 'message': {
            'id': 'message-2', 'stop_reason': 'end_turn',
            'content': [{'type': 'tool_use', 'id': 'tool-1', 'name': 'Read', 'input': {}}],
            'usage': {'input_tokens': 1, 'output_tokens': 1}}}
        with path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(pending) + '\n')
        before = _claim(self.raw)
        result = self.run_result([_comment(body)], reviewer_session_done=True)
        self.assertEqual(result['state'], 'REVIEW_PASS')
        self.assert_not_completed(before)

    def test_edited_comment_leaves_the_claim(self):
        body = _verdict(self.digest)
        _write_transcript(self.config, body)
        before = _claim(self.raw)
        edited = _comment(body, updated='2026-10-27T02:00:00Z')
        self.assertEqual(self.run_result([edited])['state'], 'REVIEW_FAIL')
        self.assert_not_completed(before)

    def test_withheld_verdict_keeps_the_claim(self):
        body = _verdict(self.digest)
        _write_transcript(self.config, body)
        before = _claim(self.raw)

        def refused(_value, _limit):
            raise LLMToolError('synthetic screen refusal')

        with patch.object(task_submission_cli, '_screen_text', side_effect=refused) as screen:
            self.assertEqual(self.run_result([_comment(body)])['state'], 'REVIEW_PASS')
        screen.assert_called()
        self.assert_not_completed(before)

    def test_unknown_claim_is_never_rewritten(self):
        raw = _make_store(self.base / 'unknown', state='UNKNOWN',
                          unknown_reason='CAUSE_NOT_ESTABLISHED')
        store = FamilyStore(raw, 'codex')
        body = _verdict(_digest(raw))
        _write_transcript(self.config, body)
        record = raw.get(TASK)
        completed = review_result._complete_claude_claim(
            store, TASK, executor_task=EXECUTOR, pr_number=PR, version=1, kind='formal',
            comment=_comment(body), event_id=_event_id(), common_dir=self.common,
            config_dir=str(self.config))
        self.assertFalse(completed)
        self.assertEqual(raw.get(TASK)['record_sha256'], record['record_sha256'])

    def test_completed_claim_is_never_rewritten(self):
        body = _verdict(self.digest)
        _write_transcript(self.config, body)
        self.run_result([_comment(body)])
        record = self.raw.get(TASK)
        self.assertEqual(record['review_dispatch_claim'][0]['state'], 'COMPLETED')
        completed = review_result._complete_claude_claim(
            self.store, TASK, executor_task=EXECUTOR, pr_number=PR, version=1,
            kind='formal', comment=_comment(body), event_id=_event_id(),
            common_dir=self.common, config_dir=str(self.config))
        self.assertFalse(completed)
        self.assertEqual(self.raw.get(TASK)['record_sha256'], record['record_sha256'])

    def test_replayed_dispatch_returns_the_claim_without_posting(self):
        body = _verdict(self.digest)
        _write_transcript(self.config, body)
        self.run_result([_comment(body)])
        claim = _claim(self.raw)
        self.assertTrue(review_result.is_claude_transcript_result(claim))
        # A Codex-shaped stored result is not a Claude transcript result.
        codex_like = dict(claim, review_result={
            key: value for key, value in claim['review_result'].items()
            if key not in ('source', 'comment_id')})
        self.assertFalse(review_result.is_claude_transcript_result(codex_like))
        record = self.raw.get(TASK)

        def no_github(*_args, **_kwargs):
            self.fail('a replay of a completed Claude claim reads or posts nothing')

        # Only the PR, policy and quota lookups before the replay are injected.
        with patch.object(review_dispatch, '_preflight',
                          return_value=(None, object(), HEAD, None, 'claude-reviewer')), \
                patch.object(review_dispatch, '_policy',
                             return_value=types.SimpleNamespace(allowed=True)), \
                patch.object(review_dispatch.worker_availability, 'fresh_quota_fail',
                             return_value=False):
            output = review_dispatch.dispatch_review(
                store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                version=1, comment_lister=no_github, comment_poster=no_github)
        self.assertEqual(output['state'], 'COMPLETED')
        self.assertNotIn('review_result', output)
        self.assertNotIn('review_text', output)
        self.assertNotIn('verdict_post', output)
        self.assertEqual(self.raw.get(TASK)['record_sha256'], record['record_sha256'])


class ClaudeClaimStoreTransitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(os.path.realpath(self.temp.name))

    def store_with_event(self, name, *, record_event=True, outcome='REVIEW_PASS',
                         version=1, **claim_changes):
        store = _make_store(self.base / name, version=version, **claim_changes)
        if record_event:
            event_id = _event_id(outcome, version=version)
            store.record_completion_event(
                TASK, event_id=event_id, run_id=RUN, session_id='review-' + event_id,
                source='REVIEWER', source_sha=HEAD, sequence=0,
                payload_sha256='e' * 64,
                review_kind='formal')
        return store

    def claude_result(self, store, *, version=1, status='PASS', **changes):
        digest = _digest(store)
        text = _verdict(digest, status, version=version).rstrip()
        result = {'task_id': TASK, 'run_id': RUN, 'contract_digest': digest, 'head': HEAD,
                  'verdict': 'FAIL' if status == 'FIX' else status, 'review_text': text,
                  'comment_id': COMMENT_ID,
                  'source': {'kind': 'CLAUDE_TRANSCRIPT',
                             'output_sha256': review_result.review_text_digest(text)}}
        result.update(changes)
        return result

    def complete(self, store, claim_change=None, **result_changes):
        record = store.get(TASK)
        claim = record['review_dispatch_claim'][0]
        completed = dict(claim, state='COMPLETED',
                         review_result=self.claude_result(
                             store, version=claim['version'], **result_changes))
        if claim_change:
            completed.update(claim_change)
        return store.compare_and_update(
            TASK, expected={'record_sha256': record['record_sha256']},
            review_dispatch_claim=[completed])

    def assert_refused(self, store, claim_change=None, **result_changes):
        before = store.get(TASK)
        with self.assertRaises(LLMToolError) as raised:
            self.complete(store, claim_change, **result_changes)
        self.assertEqual(raised.exception.task_store_error_code, TRANSITION_INVALID)
        self.assertEqual(store.get(TASK)['record_sha256'], before['record_sha256'])

    def test_store_accepts_the_bound_claude_completion(self):
        store = self.store_with_event('accepted', usage=dict(USAGE))
        self.complete(store)
        claim = _claim(store)
        self.assertEqual(claim['state'], 'COMPLETED')
        self.assertEqual(claim['usage'], USAGE)
        self.assertEqual(claim['updated_at'], CLAIMED_AT)
        self.assertEqual(claim['reviewer_route'], 'claude-reviewer')
        self.assertEqual(claim['review_result']['source']['kind'], 'CLAUDE_TRANSCRIPT')

    def test_store_accepts_a_bound_fail_completion(self):
        store = self.store_with_event('fail', outcome='REVIEW_FAIL')
        self.complete(store, status='FAIL')
        self.assertEqual(_claim(store)['review_result']['verdict'], 'FAIL')

    def test_store_refuses_another_route(self):
        self.assert_refused(self.store_with_event('codex', route=None,
                                                  account_mode='CODEX_CLI'))

    def test_store_refuses_a_shared_account_mode_claim_not_dispatched_to_claude(self):
        # security v91 F1: ROLES and EXPLICIT are also the account modes of Codex
        # and AGY claims. Without the recorded Claude route such a claim never
        # completes from a Claude transcript result, however well bound.
        self.assert_refused(self.store_with_event('roles', route=None, account_mode='ROLES'))
        self.assert_refused(self.store_with_event('explicit', route=None,
                                                  account_mode='EXPLICIT'))

    def test_store_refuses_dropping_or_changing_the_route(self):
        store = self.store_with_event('route-change')
        before = store.get(TASK)
        claim = before['review_dispatch_claim'][0]
        dropped = {key: value for key, value in claim.items() if key != 'reviewer_route'}
        dropped.update(state='COMPLETED', review_result=self.claude_result(store))
        with self.assertRaises(LLMToolError) as raised:
            store.compare_and_update(
                TASK, expected={'record_sha256': before['record_sha256']},
                review_dispatch_claim=[dropped])
        self.assertEqual(raised.exception.task_store_error_code, TRANSITION_INVALID)
        self.assertEqual(store.get(TASK)['record_sha256'], before['record_sha256'])

    def test_store_refuses_a_route_on_a_codex_claim(self):
        with self.assertRaises(LLMToolError):
            _make_store(self.base / 'codex-route', account_mode='CODEX_CLI')
        with self.assertRaises(LLMToolError):
            _make_store(self.base / 'other-route', route='agy-reviewer')

    def test_store_refuses_a_security_claim(self):
        # A new Task never carries a security claim; one is appended CLAIMED to an
        # existing Task, as dispatch does.
        with self.assertRaises(LLMToolError):
            _make_store(self.base / 'security-create', version=91, review_kind='security')
        store = self.store_with_event('security')
        record = store.get(TASK)
        security = dict(record['review_dispatch_claim'][0], version=91, state='CLAIMED',
                        native_session_id=None, review_kind='security')
        # security v93 F2: dispatch records the Claude route on formal claims
        # only, and the store refuses it on a security claim.
        with self.assertRaises(LLMToolError):
            store.compare_and_update(
                TASK, expected={'record_sha256': record['record_sha256']},
                review_dispatch_claim=record['review_dispatch_claim'] + [security])
        self.assertEqual(store.get(TASK)['record_sha256'], record['record_sha256'])
        security.pop('reviewer_route')
        store.compare_and_update(
            TASK, expected={'record_sha256': record['record_sha256']},
            review_dispatch_claim=record['review_dispatch_claim'] + [security])
        event_id = _event_id(version=91)
        store.record_completion_event(
            TASK, event_id=event_id, run_id=RUN, session_id='review-' + event_id,
            source='REVIEWER', source_sha=HEAD, sequence=0, payload_sha256='e' * 64,
            review_kind='security')
        before = store.get(TASK)
        claims = before['review_dispatch_claim']
        self.assertEqual(claims[1]['review_kind'], 'security')
        completed = dict(claims[1], state='COMPLETED', native_session_id=SESSION,
                         review_result=self.claude_result(store, version=91))
        with self.assertRaises(LLMToolError) as raised:
            store.compare_and_update(
                TASK, expected={'record_sha256': before['record_sha256']},
                review_dispatch_claim=[claims[0], completed])
        self.assertEqual(raised.exception.task_store_error_code, TRANSITION_INVALID)
        self.assertEqual(store.get(TASK)['record_sha256'], before['record_sha256'])
        # A formal claim is never relabelled security in its completion step.
        self.assert_refused(self.store_with_event('relabel'), {'review_kind': 'security'})

    def test_store_refuses_another_result_shape(self):
        store = self.store_with_event('shape')
        # The plain stored-result shape, without a Claude transcript source.
        record = store.get(TASK)
        claim = record['review_dispatch_claim'][0]
        plain = {key: value for key, value in self.claude_result(store).items()
                 if key not in ('source', 'comment_id')}
        with self.assertRaises(LLMToolError) as raised:
            store.compare_and_update(
                TASK, expected={'record_sha256': record['record_sha256']},
                review_dispatch_claim=[dict(claim, state='COMPLETED', review_result=plain)])
        self.assertEqual(raised.exception.task_store_error_code, TRANSITION_INVALID)
        # Another source kind.
        self.assert_refused(store, source={'kind': 'CODEX_JSONL',
                                           'output_sha256': 'f' * 64})

    def test_store_refuses_a_result_of_another_head_or_comment(self):
        store = self.store_with_event('binding')
        self.assert_refused(store, head=OTHER_HEAD)
        self.assert_refused(store, comment_id=COMMENT_ID + 1)

    def test_store_refuses_without_a_recorded_event(self):
        self.assert_refused(self.store_with_event('no-event', record_event=False))

    def test_store_refuses_any_extra_change(self):
        store = self.store_with_event('extra')
        self.assert_refused(store, {'updated_at': POSTED_AT})
        self.assert_refused(store, {'usage': dict(USAGE)})

    def test_store_refuses_completion_from_another_state(self):
        self.assert_refused(self.store_with_event(
            'unknown', state='UNKNOWN', unknown_reason='CAUSE_NOT_ESTABLISHED'))

    # security v93 F1: the stored text itself must match the claim and result.

    def text_result(self, store, text, verdict, **changes):
        result = {'task_id': TASK, 'run_id': RUN, 'contract_digest': _digest(store),
                  'head': HEAD, 'verdict': verdict, 'review_text': text,
                  'comment_id': COMMENT_ID,
                  'source': {'kind': 'CLAUDE_TRANSCRIPT',
                             'output_sha256': review_result.review_text_digest(text)}}
        result.update(changes)
        return result

    def assert_result_refused(self, store, result):
        before = store.get(TASK)
        claim = before['review_dispatch_claim'][0]
        with self.assertRaises(LLMToolError) as raised:
            store.compare_and_update(
                TASK, expected={'record_sha256': before['record_sha256']},
                review_dispatch_claim=[dict(claim, state='COMPLETED', review_result=result)])
        self.assertIn(getattr(raised.exception, 'task_store_error_code', None),
                      (TRANSITION_INVALID, CLAIM_INVALID))
        self.assertEqual(store.get(TASK)['record_sha256'], before['record_sha256'])
        self.assertEqual(_claim(store)['state'], 'DISPATCHED')

    def test_store_refuses_a_text_of_another_version(self):
        store = self.store_with_event('text-version')
        text = _verdict(_digest(store), version=2).rstrip()
        self.assert_result_refused(store, self.text_result(store, text, 'PASS'))

    def test_store_refuses_a_text_of_another_head(self):
        store = self.store_with_event('text-head')
        text = _verdict(_digest(store), head=OTHER_HEAD).rstrip()
        self.assert_result_refused(store, self.text_result(store, text, 'PASS'))

    def test_store_refuses_a_fail_text_stored_as_pass(self):
        # The REVIEW_PASS event the stored verdict word would name exists ...
        store = self.store_with_event('text-word-pass')
        text = _verdict(_digest(store), 'FAIL').rstrip()
        self.assert_result_refused(store, self.text_result(store, text, 'PASS'))
        # ... and so does the REVIEW_FAIL event the text names: still refused.
        store = self.store_with_event('text-word-fail', outcome='REVIEW_FAIL')
        text = _verdict(_digest(store), 'FAIL').rstrip()
        self.assert_result_refused(store, self.text_result(store, text, 'PASS'))

    def test_store_refuses_a_fail_text_without_its_own_event(self):
        # Only the REVIEW_PASS event is recorded; the FAIL text names REVIEW_FAIL.
        store = self.store_with_event('text-event')
        text = _verdict(_digest(store), 'FAIL').rstrip()
        self.assert_result_refused(store, self.text_result(store, text, 'FAIL'))

    def test_store_refuses_a_malformed_pass_text(self):
        store = self.store_with_event('text-malformed')
        text = _verdict(_digest(store), accept=False).rstrip()
        self.assert_result_refused(store, self.text_result(store, text, 'PASS'))

    def test_store_refuses_a_text_bound_to_another_run(self):
        store = self.store_with_event('text-run')
        text = _verdict(_digest(store)).rstrip().replace(f'run={RUN}', 'run=' + 'd' * 32)
        self.assert_result_refused(store, self.text_result(store, text, 'PASS'))

    def test_store_refuses_a_source_digest_of_another_text(self):
        store = self.store_with_event('text-digest')
        text = _verdict(_digest(store)).rstrip()
        other = review_result.review_text_digest(text + ' changed')
        self.assert_result_refused(store, self.text_result(
            store, text, 'PASS', source={'kind': 'CLAUDE_TRANSCRIPT', 'output_sha256': other}))

    def test_store_accepts_a_fix_marker_fail_text(self):
        store = self.store_with_event('text-fix', outcome='REVIEW_FAIL')
        self.complete(store, status='FIX')
        claim = _claim(store)
        self.assertEqual(claim['state'], 'COMPLETED')
        self.assertEqual(claim['review_result']['verdict'], 'FAIL')

    # PR 3941 security v91 F1: a FAIL (or FIX) text needs exactly one binding
    # line naming this Task, run, contract and head, as a PASS does. The
    # REVIEW_FAIL event exists and each source digest is recomputed for the
    # replacement text, so only the missing or wrong binding is refused.

    def test_store_refuses_a_fail_text_without_exactly_one_matching_binding(self):
        for status in ('FAIL', 'FIX'):
            store = self.store_with_event('text-binding-' + status.lower(),
                                          outcome='REVIEW_FAIL')
            good = _verdict(_digest(store), status).rstrip()
            for name, text in _binding_variants(good, _digest(store)).items():
                with self.subTest(status=status, variant=name):
                    self.assert_result_refused(store, self.text_result(store, text, 'FAIL'))
            # The one well-bound text still completes the same claim.
            self.complete(store, status=status)
            self.assertEqual(_claim(store)['state'], 'COMPLETED')

    def test_store_refuses_a_pass_text_with_a_duplicate_binding(self):
        store = self.store_with_event('text-binding-pass')
        good = _verdict(_digest(store)).rstrip()
        text = _binding_variants(good, _digest(store))['duplicate']
        self.assert_result_refused(store, self.text_result(store, text, 'PASS'))


def _binding_variants(text, digest):
    """Copies of a bound verdict text whose binding is absent, malformed, doubled or another's."""
    lines = text.split('\n')
    index = next(i for i, line in enumerate(lines) if line.startswith('LLMTOOL-REVIEW-BINDING'))
    binding = lines[index]

    def with_binding(*replacement):
        return '\n'.join(lines[:index] + list(replacement) + lines[index + 1:])

    return {
        'missing': with_binding(),
        'malformed_only': with_binding(f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN}'),
        'malformed_and_matching': with_binding(
            binding, f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN}'),
        'duplicate': with_binding(binding, binding),
        'indented_duplicate': with_binding(binding, '  ' + binding),
        'other_contract': with_binding(binding.replace(f'contract={digest}',
                                                       'contract=' + '0' * 64)),
        'other_task': with_binding(binding.replace(f'task={TASK}', 'task=' + 'd' * 32)),
    }


class ClaudeResultOutcomeTests(unittest.TestCase):
    """security v93 F1/F3: the store's own reading of a stored Claude result."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = _make_store(Path(os.path.realpath(self.temp.name)) / 'store')
        self.record = self.store.get(TASK)
        self.digest = _digest(self.store)

    def outcome(self, text, verdict, **claim_changes):
        claim = dict(self.record['review_dispatch_claim'][0], state='COMPLETED',
                     review_result={
                         'task_id': TASK, 'run_id': RUN, 'contract_digest': self.digest,
                         'head': HEAD, 'verdict': verdict, 'review_text': text,
                         'comment_id': COMMENT_ID,
                         'source': {'kind': 'CLAUDE_TRANSCRIPT',
                                    'output_sha256': review_result.review_text_digest(text)}})
        claim.update(claim_changes)
        return task_store._claude_reviewer_result_outcome(self.record, claim)

    def test_bound_texts_give_their_own_event_outcome(self):
        self.assertEqual(self.outcome(_verdict(self.digest).rstrip(), 'PASS'), 'REVIEW_PASS')
        self.assertEqual(self.outcome(_verdict(self.digest, 'FAIL').rstrip(), 'FAIL'),
                         'REVIEW_FAIL')
        self.assertEqual(self.outcome(_verdict(self.digest, 'FIX').rstrip(), 'FAIL'),
                         'REVIEW_FAIL')

    def test_mismatched_texts_give_none(self):
        self.assertIsNone(self.outcome(_verdict(self.digest, version=2).rstrip(), 'PASS'))
        self.assertIsNone(self.outcome(_verdict(self.digest, head=OTHER_HEAD).rstrip(), 'PASS'))
        self.assertIsNone(self.outcome(_verdict(self.digest, 'FAIL').rstrip(), 'PASS'))
        self.assertIsNone(self.outcome(_verdict(self.digest).rstrip(), 'FAIL'))
        self.assertIsNone(self.outcome(_verdict(self.digest, accept=False).rstrip(), 'PASS'))
        self.assertIsNone(self.outcome('no verdict here', 'PASS'))

    def test_texts_without_exactly_one_matching_binding_give_none(self):
        # PR 3941 security v91 F1: for every verdict word.
        for status, verdict in (('PASS', 'PASS'), ('FAIL', 'FAIL'), ('FIX', 'FAIL')):
            good = _verdict(self.digest, status).rstrip()
            for name, text in _binding_variants(good, self.digest).items():
                with self.subTest(status=status, variant=name):
                    self.assertIsNone(self.outcome(text, verdict))

    def test_security_and_unrouted_claims_give_none(self):
        text = _verdict(self.digest, version=91).rstrip()
        self.assertIsNone(self.outcome(text, 'PASS', version=91, review_kind='security'))
        unrouted = {key: value for key, value in self.record['review_dispatch_claim'][0].items()
                    if key != 'reviewer_route'}
        self.record = dict(self.record, review_dispatch_claim=[unrouted])
        self.assertIsNone(self.outcome(_verdict(self.digest).rstrip(), 'PASS'))


if __name__ == '__main__':
    unittest.main()

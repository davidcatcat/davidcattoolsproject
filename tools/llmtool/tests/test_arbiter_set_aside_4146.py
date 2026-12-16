"""#4146: set aside an UNKNOWN arbiter claim whose started run is proved ended.

The step keeps the claim as it was, removes only the dispute's pointer and
records the step with its evidence. The next arbitrate starts a new run; the
old run is never replayed and nothing it wrote becomes the ruling.
"""

import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import dispute_arbiter, review_dispatch, task_store, task_submission_cli  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402

import test_dispute_arbitrate_launch as tdal  # noqa: E402
from test_dispute_arbitrate_launch import (  # noqa: E402
    CONTRACT, EVIDENCE_REF, FINDING, HEAD, PM_SESSION, PR, REPOSITORY, REVIEW_LOGIN,
    TASK, _ArbitrateLaunchCase, _codex_jsonl, _dispute_comment, _formal_claim,
    _ruling_text,
)
import test_dispute_ruling_claim_readers as tdrcr  # noqa: E402


setUpModule = tdal.setUpModule
tearDownModule = tdal.tearDownModule

NOT_ENDED = 'ARBITER_RUN_NOT_PROVEN_ENDED'
# The set-aside evidence is a PM investigation comment other than the dispute's own.
SET_ASIDE_REF = f'https://github.com/{REPOSITORY}/pull/{PR}#issuecomment-3003'
SECOND_THREAD = 'fedcba9876543210fedcba9876543210'


class ArbiterSetAsideTests(_ArbitrateLaunchCase):
    def _seed_arbiter(self, *, reviewer='claude-reviewer', state='UNKNOWN', **extra):
        claim = tdrcr._arbiter_claim(CONTRACT, state=state, reviewer=reviewer)
        claim.update(extra)
        self._seed(claims=[_formal_claim(), claim], disputes=[dict(
            tdrcr._dispute_entry(), evidence_ref=EVIDENCE_REF,
            arbiter_claim={'reviewer_task': claim['reviewer_task'], 'version': claim['version']},
            history=[{'event': 'ARBITER_CLAIMED', 'at': tdrcr.STAMP_2,
                      'actor': f'pm:{PM_SESSION}', 'head_sha': HEAD,
                      'refs': {'reviewer_task': claim['reviewer_task'],
                               'version': claim['version']}}])])
        return claim

    def _claude_role(self):
        return {'source': 'roles', 'provider': 'claude', 'account': 'reviewer-b',
                'config_dir': str(self.repo_root / 'claude-home')}

    def _recover(self, claim, *, state='ENDED', role=None):
        with patch('llmtool.role_config.resolve_role',
                   return_value=self._claude_role() if role is None else role), \
             patch('llmtool.review_transcript.session_state', return_value=state) as seen:
            result = task_submission_cli.dispute_arbitrate(
                self.store, TASK, pr=PR, finding_id=FINDING, current_head=lambda *_: HEAD,
                recover_claim=claim['reviewer_task'], recovery_evidence_ref=SET_ASIDE_REF)
        return result, seen

    def test_ended_claude_run_is_set_aside_and_kept_with_evidence(self):
        claim = self._seed_arbiter(unknown_reason='CAUSE_NOT_ESTABLISHED')
        before = self.store.get(TASK)
        result, seen = self._recover(claim)
        self.assertEqual(result['code'], 'ARBITER_SET_ASIDE')
        self.assertEqual(result['proof'], 'CLAUDE_SESSION_ENDED')
        self.assertEqual(seen.call_args.args[0], claim['native_session_id'])
        after = self.store.get(TASK)
        self.assertEqual(after['review_dispatch_claim'], before['review_dispatch_claim'])
        entry = after['review_disputes'][0]
        self.assertEqual(entry['state'], 'OPEN')
        self.assertNotIn('arbiter_claim', entry)
        event = entry['history'][-1]
        self.assertEqual(event['event'], 'ARBITER_SET_ASIDE')
        self.assertEqual(event['actor'], f'pm:{PM_SESSION}')
        self.assertEqual(event['refs']['reviewer_task'], claim['reviewer_task'])
        self.assertEqual(event['refs']['version'], claim['version'])
        self.assertEqual(event['refs']['comment_id'], 3003)
        self.assertEqual(event['refs']['claim_sha256'],
                         task_store._canonical_claim_sha256(claim))
        self.assertRegex(event['refs']['output_sha256'], r'\A[0-9a-f]{64}\Z')

    def test_run_not_proved_ended_is_refused_and_nothing_changes(self):
        cases = (
            ('claude-reviewer', {}, 'RUNNING', None),
            ('claude-reviewer', {}, 'BLOCKED', None),
            ('claude-reviewer', {}, 'UNKNOWN', None),
            # The account changed: its session list cannot speak for the run.
            ('claude-reviewer', {}, 'ENDED', dict(self._claude_role(), account='other')),
            # A Codex run with no output check recorded may not have returned.
            ('codex-reviewer', {'unknown_reason': 'CAUSE_NOT_ESTABLISHED'}, 'ENDED', None),
        )
        for reviewer, extra, state, role in cases:
            with self.subTest(reviewer=reviewer, state=state, role=role):
                claim = self._seed_arbiter(reviewer=reviewer, **extra)
                before = self._record_bytes()
                with self.assertRaises(LLMToolError) as caught:
                    self._recover(claim, state=state, role=role)
                self.assertEqual(caught.exception.dispute_code, NOT_ENDED)
                self.assertEqual(self._record_bytes(), before)

    def test_started_claims_not_unknown_are_refused_as_on_main(self):
        for reviewer, state in (('claude-reviewer', 'DISPATCHED'),
                                ('codex-reviewer', 'COMPLETED'),
                                ('codex-reviewer', 'CLAIMED')):
            with self.subTest(state=state):
                claim = self._seed_arbiter(reviewer=reviewer, state=state)
                before = self._record_bytes()
                with self.assertRaises(LLMToolError) as caught:
                    self._recover(claim)
                self.assertEqual(caught.exception.dispute_code,
                                 'ARBITER_RECOVERY_CLAIM_INVALID')
                self.assertEqual(self._record_bytes(), before)

    def _write_transcript(self, claim, text):
        folder = (self.repo_root / 'claude-home' / 'projects' /
                  f"proj-{claim['reviewer_task']}")
        folder.mkdir(parents=True, exist_ok=True)
        entry = {'type': 'assistant', 'message': {
            'role': 'assistant', 'stop_reason': 'end_turn',
            'content': [{'type': 'text', 'text': text}]}}
        (folder / f"{claim['native_session_id']}.jsonl").write_text(
            json.dumps(entry) + '\n', encoding='utf-8')

    def test_dispatched_claude_run_with_unreadable_ruling_is_set_aside(self):
        # The ended session repeats its ruling line: arbitrate can never collect it.
        claim = self._seed_arbiter(state='DISPATCHED')
        self._write_transcript(claim, _ruling_text(
            actor='Claude', extra='\nRuling: the finding stands as written.'))
        before = self.store.get(TASK)
        result, _ = self._recover(claim)
        self.assertEqual(result['code'], 'ARBITER_SET_ASIDE')
        self.assertEqual(result['proof'],
                         'CLAUDE_RULING_UNREADABLE:DISPUTE_RULING_OUTPUT_INVALID')
        after = self.store.get(TASK)
        self.assertEqual(after['review_dispatch_claim'], before['review_dispatch_claim'])
        entry = after['review_disputes'][0]
        self.assertEqual(entry['state'], 'OPEN')
        self.assertNotIn('arbiter_claim', entry)
        self.assertEqual(entry['history'][-1]['event'], 'ARBITER_SET_ASIDE')
        self.assertEqual(entry['history'][-1]['refs']['claim_sha256'],
                         task_store._canonical_claim_sha256(claim))

    def test_dispatched_claude_run_with_readable_ruling_is_not_set_aside(self):
        # A ruling that can be read is collected by arbitrate, never dropped here.
        claim = self._seed_arbiter(state='DISPATCHED')
        self._write_transcript(claim, _ruling_text(actor='Claude'))
        before = self._record_bytes()
        with self.assertRaises(LLMToolError) as caught:
            self._recover(claim)
        self.assertEqual(caught.exception.dispute_code, 'ARBITER_RECOVERY_CLAIM_INVALID')
        self.assertEqual(self._record_bytes(), before)

    def test_dispatched_claude_run_still_live_is_not_set_aside(self):
        claim = self._seed_arbiter(state='DISPATCHED')
        self._write_transcript(claim, _ruling_text(
            actor='Claude', extra='\nRuling: the finding stands as written.'))
        before = self._record_bytes()
        with self.assertRaises(LLMToolError) as caught:
            self._recover(claim, state='RUNNING')
        self.assertEqual(caught.exception.dispute_code, NOT_ENDED)
        self.assertEqual(self._record_bytes(), before)

    def test_direct_set_aside_write_is_refused(self):
        claim = self._seed_arbiter()
        before = self.store.get(TASK)
        before_bytes = self._record_bytes()
        edited = dict(before['review_disputes'][0])
        del edited['arbiter_claim']
        edited['history'] = list(edited['history']) + [{
            'event': 'ARBITER_SET_ASIDE', 'at': tdrcr.STAMP_3,
            'actor': f'pm:{PM_SESSION}', 'head_sha': HEAD,
            'refs': {'reviewer_task': claim['reviewer_task'], 'version': claim['version'],
                     'comment_id': 3003, 'output_sha256': '4' * 64,
                     'claim_sha256': task_store._canonical_claim_sha256(claim)}}]
        with self.assertRaises(LLMToolError):
            self.store.compare_and_update(
                TASK, expected={'record_sha256': before['record_sha256']},
                review_disputes=[edited])
        self.assertEqual(self._record_bytes(), before_bytes)

    def test_set_aside_claim_never_completes_the_dispute(self):
        claim = self._seed_arbiter()
        self._recover(claim)
        record = self.store.get(TASK)
        entry = record['review_disputes'][0]
        settled_bytes = self._record_bytes()
        # The collector of a Claude ruling no longer finds the old run's claim.
        stale = dict(claim, state='DISPATCHED')
        with patch.object(dispute_arbiter, 'ruling_blocks',
                          side_effect=AssertionError('old session read')):
            self.assertEqual(dispute_arbiter.collect_claude_ruling(
                self.store, record, entry, stale), 'DISPUTE_RULING_CLAIM_INVALID')
        # Nor can a write complete it with the old session's ruling text.
        text = _ruling_text(actor='Claude')
        completed = dict(claim, state='COMPLETED', review_result={
            'task_id': TASK, 'run_id': tdrcr.RUN, 'contract_digest': CONTRACT,
            'head': HEAD, 'verdict': 'RULING', 'outcome': 'UPHELD', 'review_text': text,
            'source': {'kind': 'CLAUDE_TRANSCRIPT', 'output_sha256': '5' * 64}})
        claims = [completed if c == claim else c for c in record['review_dispatch_claim']]
        restored = dict(entry, arbiter_claim={'reviewer_task': claim['reviewer_task'],
                                              'version': claim['version']})
        restored['history'] = list(entry['history']) + [{
            'event': 'ARBITER_COMPLETED', 'at': tdrcr.STAMP_3, 'actor': 'llmtool',
            'head_sha': HEAD, 'refs': {
                'reviewer_task': claim['reviewer_task'], 'version': claim['version'],
                'output_sha256': '5' * 64,
                'review_text_sha256': hashlib.sha256(text.encode()).hexdigest()}}]
        for changes in ({'review_dispatch_claim': claims, 'review_disputes': [restored]},
                        {'review_dispatch_claim': claims}):
            with self.subTest(keys=sorted(changes)):
                with self.assertRaises(LLMToolError):
                    self.store.compare_and_update(
                        TASK, expected={'record_sha256': record['record_sha256']},
                        **changes)
                self.assertEqual(self._record_bytes(), settled_bytes)

    def test_next_arbitrate_starts_a_new_run_whose_ruling_settles(self):
        # The default seed has llmtool choose the Codex arbiter.
        self._seed()
        no_ruling = _codex_jsonl({'task_id': TASK, 'run_id': tdrcr.RUN, 'head': HEAD,
                                  'outcome': 'UPHELD'})
        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(returncode=0, stdout=no_ruling,
                                                       stderr=b'')), \
             patch('llmtool.codex_direct_developer.validate_profile'):
            with self.assertRaises(LLMToolError):
                task_submission_cli.dispute_arbitrate(
                    self.store, TASK, pr=PR, finding_id=FINDING,
                    current_head=lambda _r, _p: HEAD,
                    github_get=lambda _p: _dispute_comment(),
                    create_d6=self.fake_create_d6, bind_session=self.fake_bind)
        old = [c for c in self.store.get(TASK)['review_dispatch_claim']
               if c.get('purpose') == 'dispute_ruling'][0]
        self.assertEqual(old['state'], 'UNKNOWN')
        self.assertEqual(old['native_session_id'], tdal.THREAD_ID)

        result, _ = self._recover(old)
        self.assertEqual(result['proof'], 'CODEX_RUN_RETURNED')

        ruling = _ruling_text(actor='Codex', marker_status='WITHDRAWN',
                              header_outcome='WITHDRAWN')
        good = _codex_jsonl({'task_id': TASK, 'run_id': tdrcr.RUN, 'head': HEAD,
                             'outcome': 'WITHDRAWN', 'ruling': ruling},
                            thread_id=SECOND_THREAD)
        posted = []

        def comment_get(path):
            if path == f'issues/comments/{tdal.DISPUTE_COMMENT_ID}':
                return _dispute_comment()
            if path == 'issues/comments/2002':
                return {'id': 2002, 'body': posted[0]['body'],
                        'issue_url': f'https://api.github.com/repos/{REPOSITORY}/issues/{PR}',
                        'created_at': '2026-11-23T00:05:00Z',
                        'updated_at': '2026-11-23T00:05:00Z'}
            raise AssertionError(f'unexpected github_get: {path}')

        def poster(_root, pr_num, body):
            posted.append({'id': 2002, 'user': {'login': REVIEW_LOGIN},
                           'body': body, 'pr': pr_num})
            return posted[-1]

        with patch.object(review_dispatch.shutil, 'which', return_value='/usr/bin/codex'), \
             patch.object(review_dispatch.subprocess, 'run',
                          return_value=SimpleNamespace(returncode=0, stdout=good,
                                                       stderr=b'')), \
             patch('llmtool.codex_direct_developer.validate_profile'):
            res = task_submission_cli.dispute_arbitrate(
                self.store, TASK, pr=PR, finding_id=FINDING,
                current_head=lambda _r, _p: HEAD, github_get=comment_get,
                create_d6=self.fake_create_d6, bind_session=self.fake_bind,
                comment_lister=lambda _pr: [dict(c) for c in posted],
                comment_poster=poster, login_resolver=lambda: REVIEW_LOGIN)

        self.assertEqual(res['state'], 'RULED')
        self.assertEqual(res['outcome'], 'WITHDRAWN')
        self.assertEqual(res['reviewer_session'], SECOND_THREAD)
        self.assertEqual(len(self.created_d6), 2)
        stored = self.store.get(TASK)
        rulings = [c for c in stored['review_dispatch_claim']
                   if c.get('purpose') == 'dispute_ruling']
        self.assertEqual(rulings[0], old)
        new = rulings[1]
        self.assertNotEqual(new['reviewer_task'], old['reviewer_task'])
        self.assertGreater(new['version'], old['version'])
        self.assertEqual(new['state'], 'COMPLETED')
        entry = stored['review_disputes'][0]
        self.assertEqual(entry['state'], 'RULED')
        self.assertEqual(entry['arbiter_claim'],
                         {'reviewer_task': new['reviewer_task'], 'version': new['version']})
        self.assertEqual(entry['ruling']['reviewer_task'], new['reviewer_task'])
        self.assertEqual([e['event'] for e in entry['history']], [
            'ARBITER_CLAIMED', 'ARBITER_UNKNOWN', 'ARBITER_SET_ASIDE',
            'ARBITER_CLAIMED', 'ARBITER_COMPLETED', 'RULED'])


if __name__ == '__main__':
    unittest.main()

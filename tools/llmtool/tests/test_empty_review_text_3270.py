"""#3270 part 1: empty or whitespace-only formal review text is VERDICT_TEXT_INVALID.

All Codex and AGY reviewer outputs here are synthetic: fixed placeholder ids
and digests, no secrets or credential-shaped strings.
"""

import json
import unittest

from llmtool import review_dispatch
from llmtool.errors import LLMToolError


TASK = '1' * 32
RUN = '2' * 32
CONTRACT = 'd' * 64
HEAD = 'a' * 40
THREAD_ID = '01234567-89ab-cdef-0123-456789abcdef'
CONVERSATION = 'b1a52cb7-9a55-4525-98f2-951ac2eacd4e'


def _verdict_text(*, actor, verdict='PASS'):
    status = 'PASS' if verdict == 'PASS' else 'FAIL'
    marker_status = 'PASS' if verdict == 'PASS' else 'FIX'
    lines = [
        f'<!-- activity: type=review_verdict actor={actor} target=PM status={marker_status} -->',
        f'Verdict: {status} | Version: v1 | HEAD: {HEAD}',
    ]
    if verdict == 'PASS':
        lines.append('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT')
    lines.append(
        f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} '
        f'contract={CONTRACT} head={HEAD}')
    if verdict != 'PASS':
        lines.append('Finding: F1 [Medium] src/example.py:1 Synthetic finding.')
    return '\n'.join(lines) + '\n'


def _codex_jsonl(*, review_text, verdict='PASS'):
    payload = json.dumps({
        'task_id': TASK,
        'run_id': RUN,
        'head': HEAD,
        'verdict': verdict,
        'review': review_text,
    })
    events = (
        {'type': 'thread.started', 'thread_id': THREAD_ID},
        {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': payload}},
    )
    return ('\n'.join(json.dumps(event) for event in events) + '\n').encode('utf-8')


def _agy_envelope(*, review_text, verdict='PASS'):
    response = json.dumps({
        'task_id': TASK,
        'run_id': RUN,
        'head': HEAD,
        'verdict': verdict,
        'review': review_text,
    })
    return json.dumps({
        'conversation_id': CONVERSATION,
        'status': 'SUCCESS',
        'response': response,
        'usage': {
            'input_tokens': 100,
            'output_tokens': 20,
            'total_tokens': 120,
            'thinking_tokens': 0,
            'cache_read_tokens': 0,
        },
    }).encode('utf-8')


class EmptyReviewTextTests(unittest.TestCase):
    def _agy_task(self):
        return {
            'task_id': TASK,
            'run_id': RUN,
            'task_binding': {'contract_digest': CONTRACT},
            'developer': {'provider_profile': 'codex'},
        }

    def _codex_reason(self, *, review_text, verdict='PASS'):
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                _codex_jsonl(review_text=review_text, verdict=verdict),
                task_id=TASK,
                run_id=RUN,
                contract_digest=CONTRACT,
                head=HEAD,
                version=1,
            )
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        return getattr(raised.exception, 'review_failure_reason', None)

    def _agy_reason(self, *, review_text, verdict='PASS'):
        with self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_agy_review(
                _agy_envelope(review_text=review_text, verdict=verdict),
                task=self._agy_task(),
                head=HEAD,
                version=1,
            )
        self.assertEqual(raised.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        return getattr(raised.exception, 'review_failure_reason', None)

    def test_codex_empty_and_whitespace_only_review_text_are_refused(self):
        for verdict in ('PASS', 'BLOCKED'):
            for review_text in ('', ' ', '\n\t  \n'):
                with self.subTest(verdict=verdict, review_text=review_text):
                    self.assertEqual(
                        self._codex_reason(review_text=review_text, verdict=verdict),
                        'VERDICT_TEXT_INVALID',
                    )

    def test_agy_empty_and_whitespace_only_review_text_are_refused(self):
        for verdict in ('PASS', 'BLOCKED'):
            for review_text in ('', ' ', '\n\t  \n'):
                with self.subTest(verdict=verdict, review_text=review_text):
                    self.assertEqual(
                        self._agy_reason(review_text=review_text, verdict=verdict),
                        'VERDICT_TEXT_INVALID',
                    )

    def test_codex_normal_review_text_is_unchanged(self):
        for verdict in ('PASS', 'FIX'):
            text = _verdict_text(actor='Codex', verdict=verdict)
            parsed = review_dispatch._parse_codex_review(
                _codex_jsonl(review_text=text, verdict=verdict),
                task_id=TASK,
                run_id=RUN,
                contract_digest=CONTRACT,
                head=HEAD,
                version=1,
            )
            self.assertEqual(parsed['thread_id'], THREAD_ID)
            self.assertEqual(parsed['verdict'], verdict)
            self.assertEqual(parsed['review_text'], text)

    def test_agy_normal_review_text_is_unchanged(self):
        for verdict in ('PASS', 'FIX'):
            text = _verdict_text(actor='AGY', verdict=verdict)
            parsed = review_dispatch._parse_agy_review(
                _agy_envelope(review_text=text, verdict=verdict),
                task=self._agy_task(),
                head=HEAD,
                version=1,
            )
            self.assertEqual(parsed['thread_id'], CONVERSATION)
            self.assertEqual(parsed['verdict'], verdict)
            self.assertEqual(parsed['review_text'], text)


if __name__ == '__main__':
    unittest.main()

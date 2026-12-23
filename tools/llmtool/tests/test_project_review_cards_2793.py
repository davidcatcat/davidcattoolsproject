"""Contract tests for the project-neutral Reviewer and Debug cards (#2793)."""

import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import test_owner_literal_guard

from llmtool import high_debug, review_dispatch, review_result, task_completion


_CARDS_DIR = Path(__file__).resolve().parent.parent / 'llmtool' / 'project_cards'
_REVIEWER_FILES = ('reviewer.md', 'formal-verdict.md')
_DEBUG_FILES = ('debug.md', 'debug-report.md')
_ALL_FILES = _REVIEWER_FILES + _DEBUG_FILES

_TASK_ID = 'a1' * 16
_RUN_ID = 'b2' * 16
_CONTRACT_DIGEST = 'c3' * 32
_HEAD_SHA = 'd4' * 20
_OUTCOME_WORDS = ('RCA_CONFIRMED', 'RCA_UNCONFIRMED', 'BLOCKED')


def _read_card(name):
    return (_CARDS_DIR / name).read_text(encoding='utf-8')


def _extract_example(card_text, heading):
    route, outcome = heading.split(' ', 1)
    pattern = re.compile(
        rf'^### `{re.escape(route)}` {re.escape(outcome)}[^\n]*\n+```(?:text|json)\n(.*?)\n```',
        re.M | re.S,
    )
    match = pattern.search(card_text)
    if match is None:
        raise AssertionError(f'Missing example block for {heading!r}')
    raw = match.group(1)
    raw = raw.replace('task=<32-hex>', f'task={_TASK_ID}')
    raw = raw.replace('run=<32-hex>', f'run={_RUN_ID}')
    raw = raw.replace('"task_id":"<32-hex>"', f'"task_id":"{_TASK_ID}"')
    raw = raw.replace('"run_id":"<32-hex>"', f'"run_id":"{_RUN_ID}"')
    raw = raw.replace('<64-hex>', _CONTRACT_DIGEST)
    raw = raw.replace('<40-hex>', _HEAD_SHA)
    return raw


def _task_record(author_profile):
    return {
        'task_id': _TASK_ID,
        'run_id': _RUN_ID,
        'task_binding': {'contract_digest': _CONTRACT_DIGEST},
        'developer': {'provider_profile': author_profile},
    }


class ProjectReviewCardsTest(unittest.TestCase):
    def setUp(self):
        self._temp_home = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp_home.cleanup)
        env_patch = patch.dict(os.environ, {'HOME': self._temp_home.name})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)

    def test_cards_exist_and_stay_within_size_limits(self):
        reviewer_bytes = sum(len(_read_card(name).encode('utf-8')) for name in _REVIEWER_FILES)
        debug_bytes = sum(len(_read_card(name).encode('utf-8')) for name in _DEBUG_FILES)
        for name in _ALL_FILES:
            self.assertGreater(len(_read_card(name).strip()), 0, name)
        self.assertLessEqual(reviewer_bytes, 14 * 1024)
        self.assertLessEqual(debug_bytes, 8 * 1024)

    def test_cards_contain_no_owner_literals(self):
        fingerprints = test_owner_literal_guard._LOGIN_FINGERPRINTS
        for name in _ALL_FILES:
            with self.subTest(name=name):
                hits = test_owner_literal_guard.find_hits(_read_card(name), fingerprints)
                self.assertEqual(hits, [], name)

    def test_formal_verdict_examples_accepted_for_claude_reviewer(self):
        card = _read_card('formal-verdict.md')
        task = _task_record('codex')

        pass_body = _extract_example(card, 'claude-reviewer PASS')
        self.assertTrue(task_completion.is_formal_claude_pass(
            pass_body, task_id=_TASK_ID, run_id=_RUN_ID,
            contract_digest=_CONTRACT_DIGEST, result_sha=_HEAD_SHA))
        pass_classified = review_result._comment_verdict(
            {'id': 1, 'body': pass_body,
             'created_at': '2026-01-01T00:00:00Z',
             'updated_at': '2026-01-01T00:00:00Z'},
            head=_HEAD_SHA, version=1, task=task)
        self.assertIsNotNone(pass_classified)
        self.assertEqual(pass_classified[2], 'REVIEW_PASS')

        fail_body = _extract_example(card, 'claude-reviewer FAIL')
        self.assertFalse(task_completion.is_formal_claude_pass(
            fail_body, task_id=_TASK_ID, run_id=_RUN_ID,
            contract_digest=_CONTRACT_DIGEST, result_sha=_HEAD_SHA))
        fail_classified = review_result._comment_verdict(
            {'id': 2, 'body': fail_body,
             'created_at': '2026-01-01T00:00:00Z',
             'updated_at': '2026-01-01T00:00:00Z'},
            head=_HEAD_SHA, version=1, task=task)
        self.assertIsNotNone(fail_classified)
        self.assertEqual(fail_classified[2], 'REVIEW_FAIL')

    def test_formal_verdict_examples_accepted_for_codex_reviewer(self):
        card = _read_card('formal-verdict.md')
        for heading, expected_verdict in (('codex-reviewer PASS', 'PASS'),
                                          ('codex-reviewer FAIL', 'FIX')):
            with self.subTest(heading=heading):
                reply = _extract_example(card, heading)
                stream = '\n'.join((
                    json.dumps({'type': 'thread.started',
                                'thread_id': '0123456789abcdef0123456789abcdef'}),
                    json.dumps({'type': 'item.completed',
                                'item': {'type': 'agent_message', 'text': reply}}),
                    '',
                )).encode('utf-8')
                parsed = review_dispatch._parse_codex_review(
                    stream, task_id=_TASK_ID, run_id=_RUN_ID,
                    contract_digest=_CONTRACT_DIGEST, head=_HEAD_SHA, version=1)
                self.assertEqual(parsed['verdict'], expected_verdict)

    def test_formal_verdict_examples_accepted_for_agy_reviewer(self):
        card = _read_card('formal-verdict.md')
        task = _task_record('codex')
        for heading, expected_verdict in (('agy-reviewer PASS', 'PASS'),
                                          ('agy-reviewer FAIL', 'FIX')):
            with self.subTest(heading=heading):
                reply = _extract_example(card, heading)
                envelope = json.dumps({
                    'status': 'SUCCESS',
                    'conversation_id': 'conv-0123456789abcdef',
                    'response': reply,
                }).encode('utf-8')
                parsed = review_dispatch._parse_agy_review(
                    envelope, task=task, head=_HEAD_SHA, version=1)
                self.assertEqual(parsed['verdict'], expected_verdict)

    def test_debug_cards_match_high_debug_sections_and_outcomes(self):
        debug_card = _read_card('debug.md')
        report_card = _read_card('debug-report.md')
        for word in _OUTCOME_WORDS:
            self.assertIn(word, debug_card)
            self.assertIn(word, report_card)
        for section in high_debug.REPORT_SECTIONS:
            self.assertIn(f'## {section}', report_card)
        for word in _OUTCOME_WORDS:
            with self.subTest(word=word):
                report = '\n\n'.join(
                    f'## {section}\n{word if section == "Outcome/cost" else "details"}'
                    for section in high_debug.REPORT_SECTIONS
                )
                self.assertEqual(high_debug._outcome_status(report), word)


if __name__ == '__main__':
    unittest.main()

"""#3227: a binding diagnosis records facts about a full JSON reply envelope.

The facts are fixed booleans and counts only: whether the full reply is one
JSON object or array, and how many binding-prefix and well-formed binding
lines its strings hold. No reply text, JSON key name or binding value is kept.
"""
import json
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, task_submission_cli
from llmtool.errors import LLMToolError

TASK = 'a' * 32
RUN = 'c' * 32
CONTRACT = 'd' * 64
HEAD = 'b' * 40
# Words of the reply that must never reach a diagnosis or a receipt.
NOTE = 'synthetic-envelope-note-xyz'


def _binding_line(*, task=TASK, run=RUN, contract=CONTRACT, head=HEAD):
    return (f'LLMTOOL-REVIEW-BINDING v1 task={task} run={run} '
            f'contract={contract} head={head}')


def _diagnose(reply, review='plain review text without a binding line'):
    return review_dispatch._binding_diagnostic(
        review, task_id=TASK, run_id=RUN, contract_digest=CONTRACT, head=HEAD,
        reply=reply)


def _unbound_review():
    return '\n'.join((
        '<!-- activity: type=review_verdict actor=Codex target=PM status=PASS -->',
        f'Verdict: PASS | Version: v1 | HEAD: {HEAD}',
        'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT'))


def _codex_raw(text):
    events = [
        {'type': 'thread.started', 'thread_id': '0123456789abcdef'},
        {'type': 'item.completed',
         'item': {'type': 'agent_message', 'text': text}},
    ]
    return '\n'.join(json.dumps(event) for event in events).encode('utf-8')


def _assert_no_reply_content(test, diagnostic):
    text = json.dumps(diagnostic)
    test.assertNotIn(NOTE, text)
    for value in (TASK, RUN, CONTRACT, HEAD, 'LLMTOOL'):
        test.assertNotIn(value, text)
    test.assertEqual(set(diagnostic), {
        'binding_line_present', 'prefix_lines', 'well_formed_lines', 'differs',
        'reply_is_json_envelope', 'reply_envelope_prefix_lines',
        'reply_envelope_well_formed_lines'})


class EnvelopeFactTests(unittest.TestCase):
    def test_an_envelope_with_a_well_formed_binding_line_inside(self):
        envelope = json.dumps({'note': 'intro\n' + _binding_line() + '\n' + NOTE})
        diagnostic = _diagnose(envelope)
        self.assertIs(diagnostic['reply_is_json_envelope'], True)
        self.assertEqual(diagnostic['reply_envelope_prefix_lines'], 1)
        self.assertEqual(diagnostic['reply_envelope_well_formed_lines'], 1)
        # The review-field scan is unchanged and still finds no prefix line.
        self.assertIs(diagnostic['binding_line_present'], False)
        _assert_no_reply_content(self, diagnostic)

    def test_an_array_envelope_is_inspected_too(self):
        envelope = json.dumps([{'note': NOTE}, _binding_line()])
        diagnostic = _diagnose(envelope)
        self.assertIs(diagnostic['reply_is_json_envelope'], True)
        self.assertEqual(diagnostic['reply_envelope_prefix_lines'], 1)
        self.assertEqual(diagnostic['reply_envelope_well_formed_lines'], 1)
        _assert_no_reply_content(self, diagnostic)

    def test_an_envelope_without_a_binding_line(self):
        diagnostic = _diagnose(json.dumps({'note': NOTE, 'nested': [NOTE]}))
        self.assertIs(diagnostic['reply_is_json_envelope'], True)
        self.assertEqual(diagnostic['reply_envelope_prefix_lines'], 0)
        self.assertEqual(diagnostic['reply_envelope_well_formed_lines'], 0)
        _assert_no_reply_content(self, diagnostic)

    def test_a_malformed_binding_line_inside_an_envelope_is_only_a_prefix(self):
        envelope = json.dumps({'note': _binding_line()[:-1]})
        diagnostic = _diagnose(envelope)
        self.assertIs(diagnostic['reply_is_json_envelope'], True)
        self.assertEqual(diagnostic['reply_envelope_prefix_lines'], 1)
        self.assertEqual(diagnostic['reply_envelope_well_formed_lines'], 0)

    def test_plain_verdict_text_is_not_an_envelope(self):
        diagnostic = _diagnose(_unbound_review())
        self.assertIs(diagnostic['reply_is_json_envelope'], False)
        self.assertEqual(diagnostic['reply_envelope_prefix_lines'], 0)
        self.assertEqual(diagnostic['reply_envelope_well_formed_lines'], 0)
        _assert_no_reply_content(self, diagnostic)

    def test_invalid_json_is_not_an_envelope(self):
        diagnostic = _diagnose('{"note": ' + NOTE)
        self.assertIs(diagnostic['reply_is_json_envelope'], False)
        self.assertEqual(diagnostic['reply_envelope_prefix_lines'], 0)
        self.assertEqual(diagnostic['reply_envelope_well_formed_lines'], 0)

    def test_a_json_scalar_is_not_an_envelope(self):
        diagnostic = _diagnose(json.dumps(NOTE))
        self.assertIs(diagnostic['reply_is_json_envelope'], False)

    def test_a_too_deep_value_gives_not_an_envelope_facts(self):
        deep = '[' * 2000 + '0' + ']' * 2000
        diagnostic = _diagnose(deep)
        self.assertIs(diagnostic['reply_is_json_envelope'], False)
        self.assertEqual(diagnostic['reply_envelope_prefix_lines'], 0)
        self.assertEqual(diagnostic['reply_envelope_well_formed_lines'], 0)

    def test_a_value_deeper_than_the_walk_bound_gives_not_an_envelope(self):
        deep = '[' * 40 + '0' + ']' * 40
        diagnostic = _diagnose(deep)
        self.assertIs(diagnostic['reply_is_json_envelope'], False)

    def test_a_huge_value_gives_not_an_envelope_facts(self):
        huge = json.dumps('x' * (review_dispatch._CODEX_REVIEW_MAX_OUTPUT + 1))
        diagnostic = _diagnose(huge)
        self.assertIs(diagnostic['reply_is_json_envelope'], False)

    def test_no_reply_keeps_the_not_an_envelope_facts(self):
        diagnostic = _diagnose(None)
        self.assertIs(diagnostic['reply_is_json_envelope'], False)


class ParserEnvelopeFactTests(unittest.TestCase):
    def test_codex_binding_refusal_records_an_unwrapped_envelope(self):
        # The envelope carries a well-formed binding line in a string the
        # parser does not read as the review text.
        verdict = {'task_id': TASK, 'run_id': RUN, 'head': HEAD,
                   'verdict': 'PASS', 'review': _unbound_review(),
                   'contract_digest': _binding_line()}
        raw = _codex_raw(json.dumps(verdict))
        with patch.object(task_submission_cli, '_screen_text',
                          return_value='screened excerpt'), \
                self.assertRaises(LLMToolError) as raised:
            review_dispatch._parse_codex_review(
                raw, task_id=TASK, run_id=RUN, contract_digest=CONTRACT, head=HEAD)
        exc = raised.exception
        self.assertEqual(exc.review_failure_reason, 'REVIEW_BINDING_LINE_MISSING')
        diagnostic = exc.review_binding_diagnostic
        self.assertIs(diagnostic['reply_is_json_envelope'], True)
        self.assertEqual(diagnostic['reply_envelope_prefix_lines'], 1)
        self.assertEqual(diagnostic['reply_envelope_well_formed_lines'], 1)
        self.assertNotIn(NOTE, str(exc))
        _assert_no_reply_content(self, diagnostic)


if __name__ == '__main__':
    unittest.main()

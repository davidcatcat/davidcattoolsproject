"""#3240: the AGY Reviewer reply parser extracts one verdict object from extra text.

All AGY CLI output here is synthetic: fixed placeholder ids and digests, no secrets.
"""
import json
import unittest

from llmtool import review_dispatch
from llmtool.errors import LLMToolError

from test_review_dispatch import (  # noqa: F401
    HEAD, TASK, _agy_verdict_text, setUpModule, tearDownModule)

CONVERSATION = 'b1a52cb7-9a55-4525-98f2-951ac2eacd4e'
RUN = 'c' * 32


def _verdict_json(review_text=None, *, head=HEAD, verdict='PASS'):
    return json.dumps({
        'task_id': TASK, 'run_id': RUN, 'head': head, 'verdict': verdict,
        'review': review_text if review_text is not None else _agy_verdict_text()})


def _cli(response):
    return json.dumps({
        'conversation_id': CONVERSATION, 'status': 'SUCCESS', 'response': response,
        'usage': {'input_tokens': 100, 'output_tokens': 20, 'total_tokens': 120,
                  'thinking_tokens': 0, 'cache_read_tokens': 0}}).encode('utf-8')


class AgyVerdictExtractionTests(unittest.TestCase):
    def _task(self):
        return {'task_id': TASK, 'run_id': RUN,
                'task_binding': {'contract_digest': 'd' * 64},
                'developer': {'provider_profile': 'codex'}}

    def _parse(self, response):
        return review_dispatch._parse_agy_review(
            _cli(response), task=self._task(), head=HEAD, version=1)

    def _reason(self, response):
        with self.assertRaises(LLMToolError) as raised:
            self._parse(response)
        return getattr(raised.exception, 'review_failure_reason', None)

    def test_bare_verdict_object_still_accepted(self):
        self.assertEqual(self._parse(_verdict_json())['verdict'], 'PASS')

    def test_verdict_wrapped_in_extra_text_is_accepted(self):
        response = 'Here is my formal review:\n' + _verdict_json() + '\nEnd of review.'
        parsed = self._parse(response)
        self.assertEqual(parsed['verdict'], 'PASS')
        self.assertEqual(parsed['thread_id'], CONVERSATION)

    def test_verdict_in_a_fenced_block_is_accepted(self):
        response = 'Result:\n```json\n' + _verdict_json() + '\n```\n'
        self.assertEqual(self._parse(response)['verdict'], 'PASS')

    def test_non_json_answer_is_refused_as_not_json(self):
        self.assertEqual(self._reason('I reviewed the change and it looks fine.'),
                         'VERDICT_NOT_JSON')

    def test_object_without_binding_keys_is_not_a_candidate(self):
        self.assertEqual(self._reason('Notes: {"note": "synthetic"} done'),
                         'VERDICT_NOT_JSON')

    def test_empty_answer_is_refused_as_no_final_message(self):
        self.assertEqual(self._reason(''), 'NO_FINAL_MESSAGE')
        self.assertEqual(self._reason('  \n '), 'NO_FINAL_MESSAGE')

    def test_two_candidate_objects_are_refused_as_ambiguous(self):
        response = ('First:\n' + _verdict_json() + '\nSecond:\n'
                    + _verdict_json(verdict='FAIL'))
        self.assertEqual(self._reason(response), 'VERDICT_AMBIGUOUS')

    def test_json_array_with_two_candidate_objects_is_ambiguous(self):
        response = '[' + _verdict_json() + ', ' + _verdict_json(verdict='FAIL') + ']'
        self.assertEqual(self._reason(response), 'VERDICT_AMBIGUOUS')

    def test_json_array_with_one_candidate_object_keeps_wrong_fields_refusal(self):
        self.assertEqual(self._reason('[' + _verdict_json() + ']'),
                         'VERDICT_WRONG_FIELDS')

    def test_reasons_are_distinct_and_recorded_as_claim_reasons(self):
        reasons = {self._reason(''), self._reason('plain words'),
                   self._reason(_verdict_json() + ' ' + _verdict_json())}
        self.assertEqual(reasons, {'NO_FINAL_MESSAGE', 'VERDICT_NOT_JSON',
                                   'VERDICT_AMBIGUOUS'})
        for reason in reasons:
            self.assertIn(reason, review_dispatch.REVIEW_FAILURE_REASONS)

    def test_extracted_object_with_wrong_binding_is_still_refused(self):
        response = 'Review:\n' + _verdict_json(head='e' * 40) + '\nThanks.'
        with self.assertRaises(LLMToolError) as raised:
            self._parse(response)
        self.assertEqual(raised.exception.review_failure_reason,
                         'VERDICT_BINDING_MISMATCH')
        self.assertEqual(raised.exception.review_binding_mismatch_keys, ('head',))

    def test_extracted_object_with_wrong_actor_marker_is_still_refused(self):
        response = 'Review:\n' + _verdict_json(_agy_verdict_text(actor='Claude'))
        self.assertEqual(self._reason(response), 'REVIEW_HEADER_MISMATCH')

    def test_extracted_object_with_extra_key_is_still_refused(self):
        obj = json.loads(_verdict_json())
        obj['extra'] = 'synthetic'
        self.assertEqual(self._reason('Review: ' + json.dumps(obj)),
                         'VERDICT_WRONG_FIELDS')

    def test_extracted_object_with_invalid_status_is_still_refused(self):
        self.assertEqual(self._reason('Review: ' + _verdict_json(verdict='MAYBE')),
                         'VERDICT_STATUS_INVALID')

    def test_extracted_object_with_duplicate_key_is_not_accepted(self):
        text = _verdict_json()
        duplicated = text[:-1] + ', "head": "' + HEAD + '"}'
        self.assertEqual(self._reason('Review: ' + duplicated), 'VERDICT_NOT_JSON')

    def test_bare_object_with_missing_keys_keeps_wrong_fields_refusal(self):
        self.assertEqual(self._reason('{"task_id": "x"}'), 'VERDICT_WRONG_FIELDS')


if __name__ == '__main__':
    unittest.main()

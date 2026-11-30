"""Tests for the interactive external-write consent prompt.

All values are synthetic: a made-up project key, a made-up repository slug
and a synthetic trust digest. No credential is used. The input function is
injected, so the tests never read a real terminal.
"""

import unittest
from unittest.mock import patch

from llmtool.consent_prompt import (
    REFUSE_INVALID_OPERATIONS,
    REFUSE_INVALID_REQUEST,
    REFUSE_NON_TERMINAL,
    REFUSE_OPERATION_NOT_ALLOWED,
    ConsentPromptError,
    prompt_external_write_consent,
)
from llmtool.external_write_authorization import (
    ALLOWED_OPERATIONS,
    REQUIRED_KEYS,
    RESULT_ALLOWED,
    check_external_write,
)


SYNTHETIC_PROJECT = 'example-project'
SYNTHETIC_SLUG = 'example-org/example-repo'
# A synthetic 64-character digest, not a credential.
SYNTHETIC_TRUST = 'a' * 64
SYNTHETIC_OPERATIONS = ['branch_push', 'pull_request_write']


class Recorder:
    """Injected input function that records prompts and raises injected errors."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = 0
        self.prompts = []

    def __call__(self, prompt):
        self.calls += 1
        self.prompts.append(prompt)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def consent(input_fn, operations=SYNTHETIC_OPERATIONS, terminal=True):
    return prompt_external_write_consent(
        SYNTHETIC_PROJECT, SYNTHETIC_SLUG, operations, SYNTHETIC_TRUST,
        input_fn, terminal)


class ConfirmationTests(unittest.TestCase):
    def test_exact_answer_returns_only_the_authorization_record(self):
        recorder = Recorder('yes ' + SYNTHETIC_PROJECT)
        record = consent(recorder)
        self.assertEqual(record, {
            'project_id': SYNTHETIC_PROJECT,
            'trust_sha256': SYNTHETIC_TRUST,
            'operations': list(SYNTHETIC_OPERATIONS),
            'confirmed': True,
        })
        self.assertEqual(tuple(record), REQUIRED_KEYS)
        self.assertIs(record['confirmed'], True)
        self.assertEqual(
            check_external_write(record, SYNTHETIC_PROJECT, SYNTHETIC_TRUST,
                                 SYNTHETIC_OPERATIONS[0]),
            RESULT_ALLOWED)
        self.assertEqual(recorder.calls, 1)

    def test_confirmation_text_names_project_slug_and_each_operation(self):
        recorder = Recorder('yes ' + SYNTHETIC_PROJECT)
        consent(recorder)
        prompt = recorder.prompts[0]
        self.assertIn(SYNTHETIC_PROJECT, prompt)
        self.assertIn(SYNTHETIC_SLUG, prompt)
        for operation in SYNTHETIC_OPERATIONS:
            self.assertIn(operation.replace('_', ' '), prompt)
        self.assertIn('yes ' + SYNTHETIC_PROJECT, prompt)

    def test_exact_answer_returns_a_record_without_saving(self):
        with patch('builtins.open',
                   side_effect=AssertionError('consent prompt must not save')):
            record = consent(Recorder('yes ' + SYNTHETIC_PROJECT))
        self.assertIs(record['confirmed'], True)

    def test_each_allowed_operation_is_accepted_in_words(self):
        for operation in sorted(ALLOWED_OPERATIONS):
            with self.subTest(operation=operation):
                recorder = Recorder('yes ' + SYNTHETIC_PROJECT)
                record = consent(recorder, operations=[operation])
                self.assertEqual(record['operations'], [operation])
                self.assertIn(operation.replace('_', ' '), recorder.prompts[0])


class DeclineTests(unittest.TestCase):
    def test_any_other_answer_declines_and_builds_no_record(self):
        for answer in ('', 'yes', 'no', SYNTHETIC_PROJECT,
                       'yes' + SYNTHETIC_PROJECT, 'yes  ' + SYNTHETIC_PROJECT,
                       'Yes ' + SYNTHETIC_PROJECT,
                       'yes ' + SYNTHETIC_PROJECT + ' extra',
                       ' yes ' + SYNTHETIC_PROJECT,
                       'yes ' + SYNTHETIC_PROJECT + ' ',
                       'yes ' + SYNTHETIC_PROJECT.upper(), None):
            with self.subTest(answer=answer):
                self.assertIsNone(consent(Recorder(answer)))

    def test_end_of_input_and_interrupt_decline(self):
        for error in (EOFError(), KeyboardInterrupt(), OSError(), RuntimeError(),
                      ValueError()):
            with self.subTest(error=type(error).__name__):
                self.assertIsNone(consent(Recorder(error)))


class RefusalTests(unittest.TestCase):
    def assertRefusal(self, input_fn, code, operations=SYNTHETIC_OPERATIONS,
                      terminal=True):
        with self.assertRaises(ConsentPromptError) as caught:
            consent(input_fn, operations=operations, terminal=terminal)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)
        return caught.exception

    def test_non_terminal_input_refuses_without_prompting(self):
        recorder = Recorder('yes ' + SYNTHETIC_PROJECT)
        self.assertRefusal(recorder, REFUSE_NON_TERMINAL, terminal=False)
        self.assertEqual(recorder.calls, 0)

    def test_operation_outside_the_allowed_set_refuses_without_prompting(self):
        recorder = Recorder('yes ' + SYNTHETIC_PROJECT)
        self.assertRefusal(
            recorder, REFUSE_OPERATION_NOT_ALLOWED,
            operations=['branch_push', 'delete_repository'])
        self.assertEqual(recorder.calls, 0)

    def test_malformed_operation_sets_refuse_without_prompting(self):
        for operations in ('branch_push', [], (), None, 7):
            with self.subTest(operations=operations):
                recorder = Recorder('yes ' + SYNTHETIC_PROJECT)
                self.assertRefusal(recorder, REFUSE_INVALID_OPERATIONS,
                                   operations=operations)
                self.assertEqual(recorder.calls, 0)

    def test_non_string_project_or_slug_refuses(self):
        recorder = Recorder('yes ' + SYNTHETIC_PROJECT)
        for project_key, repository_slug in (
                ('', SYNTHETIC_SLUG), (None, SYNTHETIC_SLUG), (7, SYNTHETIC_SLUG),
                (SYNTHETIC_PROJECT, ''), (SYNTHETIC_PROJECT, None),
                (13, SYNTHETIC_SLUG)):
            with self.subTest(project_key=project_key, repository_slug=repository_slug):
                with self.assertRaises(ConsentPromptError) as caught:
                    prompt_external_write_consent(
                        project_key, repository_slug, SYNTHETIC_OPERATIONS,
                        SYNTHETIC_TRUST, recorder, True)
                self.assertEqual(caught.exception.code, REFUSE_INVALID_REQUEST)
        self.assertEqual(recorder.calls, 0)

    def test_refusals_do_not_echo_any_input_value(self):
        recorder = Recorder('yes ' + SYNTHETIC_PROJECT)
        error = self.assertRefusal(
            recorder, REFUSE_OPERATION_NOT_ALLOWED,
            operations=['delete_repository'])
        text = str(error)
        for value in (SYNTHETIC_PROJECT, SYNTHETIC_SLUG, SYNTHETIC_TRUST,
                      'delete_repository'):
            self.assertNotIn(value, text)


if __name__ == '__main__':
    unittest.main()

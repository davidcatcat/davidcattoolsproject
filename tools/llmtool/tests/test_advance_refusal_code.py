"""#1019: task advance reports the code that leads a refusal message.

A valid code attribute wins. Otherwise a leading code-shaped token, followed by
a colon or the end of the message, is the reason; no other message text is ever
returned. Without such a token the exception type name is kept.
"""

import unittest

from llmtool import task_advance
from llmtool.errors import LLMToolError


def _reason(error):
    return task_advance._refusal(error, 'completion_code')


class AdvanceRefusalCodeTests(unittest.TestCase):
    def test_a_valid_code_attribute_wins_over_the_message(self):
        for attribute in ('completion_code', 'code'):
            with self.subTest(attribute=attribute):
                error = LLMToolError('MESSAGE_CODE: synthetic detail')
                setattr(error, attribute, 'ATTRIBUTE_CODE')
                self.assertEqual(_reason(error), 'ATTRIBUTE_CODE')

    def test_the_requested_attribute_still_wins_over_the_code_attribute(self):
        error = LLMToolError('MESSAGE_CODE')
        error.completion_code = 'REQUESTED_CODE'
        error.code = 'GENERIC_CODE'
        self.assertEqual(_reason(error), 'REQUESTED_CODE')

    def test_invalid_attributes_fall_through_to_the_message_code(self):
        for bad in (None, '', 'lowercase', 'BAD CODE', 7, 'A' * 65, ['X']):
            with self.subTest(bad=bad):
                error = LLMToolError('MESSAGE_CODE: synthetic detail')
                error.completion_code = bad
                error.code = bad
                self.assertEqual(_reason(error), 'MESSAGE_CODE')

    def test_a_leading_code_followed_by_a_colon_is_the_reason(self):
        for message, expected in (
                ('MESSAGE_CODE: synthetic detail', 'MESSAGE_CODE'),
                ('MESSAGE_CODE:synthetic detail', 'MESSAGE_CODE'),
                ('MESSAGE_CODE:', 'MESSAGE_CODE'),
                ('OUTER_CODE: INNER_CODE: synthetic detail', 'OUTER_CODE'),
                ('MESSAGE_CODE: first line\nsecond line', 'MESSAGE_CODE')):
            with self.subTest(message=message):
                self.assertEqual(_reason(LLMToolError(message)), expected)

    def test_a_message_that_is_exactly_a_code_is_the_reason(self):
        for code in ('ABC', 'A12', 'A__', 'MESSAGE_CODE_2', 'A' * 64):
            with self.subTest(code=code):
                self.assertEqual(_reason(LLMToolError(code)), code)

    def test_any_exception_type_may_lead_with_a_code(self):
        self.assertEqual(_reason(RuntimeError('MESSAGE_CODE')), 'MESSAGE_CODE')
        self.assertEqual(_reason(ValueError('MESSAGE_CODE: synthetic detail')),
                         'MESSAGE_CODE')

    def test_other_leading_text_keeps_the_type_name(self):
        for message in (
                '',
                'lower_case: synthetic detail',
                'Mixed_Case: synthetic detail',
                'MESSAGE_Code: synthetic detail',
                'AB',
                'AB: synthetic detail',
                'A' * 65,
                'A' * 65 + ': synthetic detail',
                '1CODE: synthetic detail',
                '_CODE: synthetic detail',
                'MESSAGE-CODE: synthetic detail',
                'MESSAGE_CODE synthetic detail',
                'MESSAGE_CODE : synthetic detail',
                'MESSAGE_CODE.',
                'MESSAGE_CODE\n',
                'MESSAGE_CODE\nsynthetic detail',
                ' MESSAGE_CODE: synthetic detail',
                '\nMESSAGE_CODE',
                'synthetic detail MESSAGE_CODE',
                'synthetic detail: MESSAGE_CODE: more'):
            with self.subTest(message=message):
                self.assertEqual(_reason(LLMToolError(message)), 'LLMTOOLERROR')

    def test_an_exception_without_a_message_keeps_the_type_name(self):
        self.assertEqual(_reason(LLMToolError()), 'LLMTOOLERROR')

    def test_an_unreadable_message_keeps_the_type_name(self):
        class UnreadableError(Exception):
            def __str__(self):
                raise RuntimeError('synthetic unreadable message')

        self.assertEqual(_reason(UnreadableError()), 'UNREADABLEERROR')

    def test_no_other_part_of_the_message_is_returned(self):
        message = 'MESSAGE_CODE: SYNTHETIC_TAIL at synthetic/user/content.txt'
        self.assertEqual(_reason(LLMToolError(message)), 'MESSAGE_CODE')


if __name__ == '__main__':
    unittest.main()

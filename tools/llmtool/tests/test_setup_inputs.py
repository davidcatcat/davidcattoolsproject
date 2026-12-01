"""Tests for ``llmtool.setup_inputs.collect_setup_inputs``.

The setup wizard must work for a human at a terminal and for a
non-interactive AI agent (wizard v2 rules). Every case in the contract is
covered with synthetic values: the complete case, the terminal case where
a missing field is reported, the non-terminal case where input is refused
with the fixed code ``SETUP_INPUT_REQUIRED`` listing only field names and
never a value, and the invalid argument-type cases refused with the fixed
code ``SETUP_INVALID_TYPE``. The function under test performs no I/O and
never prompts.
"""

import unittest

from llmtool import setup_inputs


class CompleteCaseTest(unittest.TestCase):

    def test_all_fields_provided_is_complete(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name'],
            {'region': 'us-east-1', 'bucket_name': 'demo-bucket'},
            True)
        self.assertEqual(result['status'], setup_inputs.STATUS_COMPLETE)
        self.assertNotIn('code', result)

    def test_all_fields_provided_is_complete_also_without_terminal(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name'],
            {'region': 'us-east-1', 'bucket_name': 'demo-bucket'},
            False)
        self.assertEqual(result['status'], setup_inputs.STATUS_COMPLETE)

    def test_blank_string_and_none_are_not_provided(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name', 'zone'],
            {'region': '   ', 'bucket_name': None, 'zone': 'z-9'},
            True)
        self.assertEqual(result['status'], setup_inputs.STATUS_MISSING)
        self.assertEqual(result['missing'], ['region', 'bucket_name'])

    def test_empty_list_is_not_a_provided_value(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name'],
            {'region': [], 'bucket_name': 'demo-bucket'},
            True)
        self.assertEqual(result['status'], setup_inputs.STATUS_MISSING)
        self.assertEqual(result['missing'], ['region'])

    def test_empty_dict_is_not_a_provided_value(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name'],
            {'region': {}, 'bucket_name': 'demo-bucket'},
            True)
        self.assertEqual(result['status'], setup_inputs.STATUS_MISSING)
        self.assertEqual(result['missing'], ['region'])

    def test_empty_containers_in_non_terminal_are_refused(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name'],
            {'region': [], 'bucket_name': {}},
            False)
        self.assertEqual(result['status'], setup_inputs.STATUS_REFUSAL)
        self.assertEqual(result['code'], 'SETUP_INPUT_REQUIRED')
        self.assertEqual(result['message'],
                         'setup input is required for: region, bucket_name')

    def test_non_empty_containers_are_provided_values(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name'],
            {'region': ['a', 'b'], 'bucket_name': {'k': 'v'}},
            True)
        self.assertEqual(result['status'], setup_inputs.STATUS_COMPLETE)

    def test_no_required_fields_is_complete(self):
        result = setup_inputs.collect_setup_inputs([], {}, True)
        self.assertEqual(result['status'], setup_inputs.STATUS_COMPLETE)
        self.assertEqual(result.get('fields'), [])

    def test_extra_keys_are_ignored(self):
        result = setup_inputs.collect_setup_inputs(
            ['region'], {'region': 'eu-west-2', 'bucket_name': 'ignored'},
            True)
        self.assertEqual(result['status'], setup_inputs.STATUS_COMPLETE)


class TerminalMissingCaseTest(unittest.TestCase):

    def test_missing_fields_are_returned_in_given_order(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name', 'zone'],
            {'bucket_name': 'demo-bucket'},
            True)
        self.assertEqual(result['status'], setup_inputs.STATUS_MISSING)
        self.assertEqual(result['missing'], ['region', 'zone'])
        self.assertNotIn('code', result)

    def test_only_the_first_required_field_is_missing(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name'],
            {'bucket_name': 'demo-bucket'},
            True)
        self.assertEqual(result['status'], setup_inputs.STATUS_MISSING)
        self.assertEqual(result['missing'], ['region'])

    def test_every_required_field_is_missing(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name'], {}, True)
        self.assertEqual(result['status'], setup_inputs.STATUS_MISSING)
        self.assertEqual(result['missing'], ['region', 'bucket_name'])


class NonTerminalMissingCaseTest(unittest.TestCase):

    def _assert_refusal_message_lists_only_missing_names(self, message):
        # zone is provided, so only the two missing names appear, in order.
        self.assertEqual(
            message,
            'setup input is required for: region, bucket_name')

    def test_refusal_uses_the_fixed_code_and_lists_missing_names_only(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name', 'zone'],
            {'zone': 'z-9'},
            False)
        self.assertEqual(result['status'], setup_inputs.STATUS_REFUSAL)
        self.assertEqual(result['code'],
                         setup_inputs.CODE_SETUP_INPUT_REQUIRED)
        self.assertEqual(result['code'], 'SETUP_INPUT_REQUIRED')
        self._assert_refusal_message_lists_only_missing_names(
            result['message'])

    def test_refusal_message_never_contains_a_value(self):
        provided = {'region': 'value-never-echoed',
                    'bucket_name': 'value-also-never-echoed'}
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name', 'zone'], provided, False)
        self.assertEqual(result['status'], setup_inputs.STATUS_REFUSAL)
        self.assertEqual(result['code'], 'SETUP_INPUT_REQUIRED')
        text = result['message']
        for value in provided.values():
            self.assertNotIn(value, text)
        self.assertEqual(text, 'setup input is required for: zone')

    def test_refusal_preserves_given_order_of_missing_names(self):
        result = setup_inputs.collect_setup_inputs(
            ['zone', 'region', 'bucket_name'],
            {'bucket_name': 'demo-bucket'},
            False)
        self.assertEqual(result['status'], setup_inputs.STATUS_REFUSAL)
        self.assertEqual(
            result['message'],
            'setup input is required for: zone, region')

    def test_refusal_lists_only_missing_names_not_provided_ones(self):
        result = setup_inputs.collect_setup_inputs(
            ['region', 'bucket_name', 'zone'],
            {'zone': 'z-9', 'region': 'us-east-1'},
            False)
        self.assertEqual(result['status'], setup_inputs.STATUS_REFUSAL)
        self.assertEqual(result['message'],
                         'setup input is required for: bucket_name')


class InvalidTypeCaseTest(unittest.TestCase):

    def assertInvalidType(self, call):
        result = call()
        self.assertEqual(result['status'], setup_inputs.STATUS_INVALID_TYPE)
        self.assertEqual(result['code'], setup_inputs.CODE_SETUP_INVALID_TYPE)
        self.assertIn('message', result)

    def test_field_names_not_a_list(self):
        self.assertInvalidType(
            lambda: setup_inputs.collect_setup_inputs(
                ('region',), {'region': 'us-east-1'}, True))

    def test_field_name_not_a_string(self):
        self.assertInvalidType(
            lambda: setup_inputs.collect_setup_inputs(
                [7], {7: 'value'}, True))

    def test_provided_not_a_mapping(self):
        self.assertInvalidType(
            lambda: setup_inputs.collect_setup_inputs(
                ['region'], ['us-east-1'], True))

    def test_interactive_not_a_bool(self):
        self.assertInvalidType(
            lambda: setup_inputs.collect_setup_inputs(
                ['region'], {'region': 'us-east-1'}, 1))

    def test_interactive_zero_is_rejected(self):
        self.assertInvalidType(
            lambda: setup_inputs.collect_setup_inputs(
                ['region'], {'region': 'us-east-1'}, 0))

    def test_none_arguments_are_rejected(self):
        self.assertInvalidType(
            lambda: setup_inputs.collect_setup_inputs(None, {}, True))
        self.assertInvalidType(
            lambda: setup_inputs.collect_setup_inputs(
                ['region'], None, True))
        self.assertInvalidType(
            lambda: setup_inputs.collect_setup_inputs(
                ['region'], {'region': 'us-east-1'}, None))

    def test_invalid_type_refusal_echoes_no_argument_value(self):
        value = 'value-that-must-not-leak'
        calls = (
            lambda: setup_inputs.collect_setup_inputs(
                [7], {7: value}, True),
            lambda: setup_inputs.collect_setup_inputs(
                ['region'], [value], True),
            lambda: setup_inputs.collect_setup_inputs(
                ['region'], {'region': value}, 1),
            lambda: setup_inputs.collect_setup_inputs(
                (value,), {'region': value}, True),
        )
        for call in calls:
            result = call()
            self.assertEqual(result['status'],
                             setup_inputs.STATUS_INVALID_TYPE)
            text = ''.join(str(part) for part in result.values())
            self.assertNotIn(value, text)

    def test_provided_values_are_never_echoed_in_any_result(self):
        provided = {'region': 'value-one', 'bucket_name': 'value-two'}
        results = (
            setup_inputs.collect_setup_inputs(
                ['region', 'bucket_name', 'zone'], provided, True),
            setup_inputs.collect_setup_inputs(
                ['region', 'bucket_name', 'zone'], provided, False),
            setup_inputs.collect_setup_inputs(
                ['region', 'bucket_name'], provided, True),
        )
        for result in results:
            text = ''.join(str(part) for part in result.values())
            for value in provided.values():
                self.assertNotIn(value, text)

    def test_invalid_type_has_fixed_code_not_input_required(self):
        result = setup_inputs.collect_setup_inputs(
            ['region'], {'region': 'us-east-1'}, 'yes')
        self.assertEqual(result['status'], setup_inputs.STATUS_INVALID_TYPE)
        self.assertEqual(result['code'], 'SETUP_INVALID_TYPE')
        self.assertNotEqual(result['code'], 'SETUP_INPUT_REQUIRED')

    def test_status_and_code_constants_have_the_required_values(self):
        self.assertEqual(setup_inputs.STATUS_COMPLETE, 'complete')
        self.assertEqual(setup_inputs.STATUS_MISSING, 'missing')
        self.assertEqual(setup_inputs.STATUS_REFUSAL, 'refusal')
        self.assertEqual(setup_inputs.STATUS_INVALID_TYPE, 'invalid_type')
        self.assertEqual(setup_inputs.CODE_SETUP_INPUT_REQUIRED,
                         'SETUP_INPUT_REQUIRED')
        self.assertEqual(setup_inputs.CODE_SETUP_INVALID_TYPE,
                         'SETUP_INVALID_TYPE')


if __name__ == '__main__':
    unittest.main()

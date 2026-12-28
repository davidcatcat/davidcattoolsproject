"""Unit tests for llmtool.project_checks (#2793 A13)."""

from types import MappingProxyType
import unittest

from llmtool.execution_mode import (
    EXECUTION_MODE_INVALID,
    EXECUTION_MODE_MISSING,
    EXECUTION_MODE_MULTIPLE,
)
from llmtool.project_checks import (
    CONFIGURED,
    NOT_TESTED,
    PROJECT_CHECKS_INVALID,
    PROJECT_CHECK_COMMAND_INVALID,
    PROJECT_CHECK_CONFLICTING_TARGET,
    PROJECT_CHECK_FIELD_MODE_MISMATCH,
    PROJECT_CHECK_GITHUB_CHECK_INVALID,
    PROJECT_CHECK_GITHUB_UNTRUSTED,
    PROJECT_CHECK_INTERNET_INVALID,
    PROJECT_CHECK_INVALID,
    PROJECT_CHECK_NAME_DUPLICATE,
    PROJECT_CHECK_NAME_INVALID,
    PROJECT_CHECK_NAME_MISSING,
    PROJECT_CHECK_REQUIRED_ONLY,
    PROJECT_CHECK_TARGET_MISSING,
    PROJECT_CHECK_TOOL_FOLDERS_INVALID,
    ProjectCheck,
    ProjectChecksError,
    ProjectChecksResult,
    validate_project_checks,
)


def _synthetic_ci_trust():
    return {
        'mode': 'github-hosted',
        'github_actions_app_id': 15368,
        'workflows': [
            {
                'path': '.github/workflows/synthetic-ci.yml',
                'name': 'Synthetic CI',
                'runner_names': None,
                'runner_labels': ['ubuntu-latest'],
                'code_check': 'synthetic-code-check',
                'docs_check': 'synthetic-docs-check',
            },
        ],
        'not_run_checks': ['synthetic-skipped-check'],
    }


class ProjectChecksValidTest(unittest.TestCase):
    def test_empty_list_is_valid_and_reports_not_tested(self):
        result = validate_project_checks([])
        self.assertEqual(result, ProjectChecksResult(status=NOT_TESTED, checks=()))

        tuple_result = validate_project_checks(())
        self.assertEqual(tuple_result, ProjectChecksResult(status=NOT_TESTED, checks=()))

    def test_valid_local_check(self):
        result = validate_project_checks([
            {
                'name': 'unit-local',
                'mode': 'local',
                'command': ['python3', '-m', 'unittest'],
            },
        ])
        self.assertEqual(result.status, CONFIGURED)
        self.assertEqual(
            result.checks,
            (
                ProjectCheck(
                    name='unit-local',
                    mode='local',
                    command=('python3', '-m', 'unittest'),
                    github_check=None,
                    required=True,
                ),
            ),
        )

    def test_containment_fields_of_a_local_check(self):
        entry = {'name': 'unit', 'mode': 'local', 'command': ['ok']}
        cases = (
            ({}, (), True),
            ({'tool_folders': [], 'internet': True}, (), True),
            ({'internet': False}, (), False),
            ({'tool_folders': ['/opt/one', '/opt/two words']},
             ('/opt/one', '/opt/two words'), True),
        )
        for fields, folders, internet in cases:
            with self.subTest(fields=fields):
                check, = validate_project_checks([{**entry, **fields}]).checks
                self.assertEqual((check.tool_folders, check.internet), (folders, internet))

    def test_valid_remote_check(self):
        result = validate_project_checks([
            {
                'name': 'unit-remote',
                'mode': 'remote',
                'command': ['pytest', '-q'],
                'required': True,
            },
        ])
        self.assertEqual(result.status, CONFIGURED)
        self.assertEqual(
            result.checks,
            (
                ProjectCheck(
                    name='unit-remote',
                    mode='remote',
                    command=('pytest', '-q'),
                    github_check=None,
                    required=True,
                ),
            ),
        )

    def test_valid_github_check_with_dict_and_mapping_proxy(self):
        ci_dict = _synthetic_ci_trust()
        ci_proxy = MappingProxyType({
            'mode': ci_dict['mode'],
            'github_actions_app_id': ci_dict['github_actions_app_id'],
            'workflows': tuple(MappingProxyType(w) for w in ci_dict['workflows']),
            'not_run_checks': tuple(ci_dict['not_run_checks']),
        })
        for ci_trust in (ci_dict, ci_proxy):
            with self.subTest(ci_type=type(ci_trust).__name__):
                result = validate_project_checks(
                    [
                        {
                            'name': 'ci-code',
                            'mode': 'github',
                            'github_check': 'synthetic-code-check',
                        },
                        {
                            'name': 'ci-docs',
                            'mode': 'github',
                            'github_check': 'synthetic-docs-check',
                        },
                    ],
                    ci_trust=ci_trust,
                )
                self.assertEqual(result.status, CONFIGURED)
                self.assertEqual(
                    result.checks,
                    (
                        ProjectCheck(
                            name='ci-code',
                            mode='github',
                            command=None,
                            github_check='synthetic-code-check',
                            required=True,
                        ),
                        ProjectCheck(
                            name='ci-docs',
                            mode='github',
                            command=None,
                            github_check='synthetic-docs-check',
                            required=True,
                        ),
                    ),
                )

    def test_valid_github_single_check_without_docs_or_code_check(self):
        code_only = _synthetic_ci_trust()
        code_only['workflows'][0]['docs_check'] = None
        result = validate_project_checks(
            [{'name': 'ci-code', 'mode': 'github', 'github_check': 'synthetic-code-check'}],
            ci_trust=code_only,
        )
        self.assertEqual(result.status, CONFIGURED)
        self.assertEqual(
            result.checks,
            (
                ProjectCheck(
                    name='ci-code',
                    mode='github',
                    command=None,
                    github_check='synthetic-code-check',
                    required=True,
                ),
            ),
        )

        docs_only = _synthetic_ci_trust()
        docs_only['workflows'][0]['code_check'] = None
        docs_result = validate_project_checks(
            [{'name': 'ci-docs', 'mode': 'github', 'github_check': 'synthetic-docs-check'}],
            ci_trust=docs_only,
        )
        self.assertEqual(docs_result.status, CONFIGURED)
        self.assertEqual(
            docs_result.checks,
            (
                ProjectCheck(
                    name='ci-docs',
                    mode='github',
                    command=None,
                    github_check='synthetic-docs-check',
                    required=True,
                ),
            ),
        )

    def test_valid_github_checks_from_entries_with_same_path(self):
        ci_trust = _synthetic_ci_trust()
        ci_trust['workflows'].append({
            'path': '.github/workflows/synthetic-ci.yml',
            'name': 'Synthetic CI Second',
            'runner_names': None,
            'runner_labels': ['ubuntu-latest'],
            'code_check': 'synthetic-second-code-check',
            'docs_check': 'synthetic-second-docs-check',
        })
        result = validate_project_checks(
            [
                {'name': 'ci-code', 'mode': 'github',
                 'github_check': 'synthetic-code-check'},
                {'name': 'ci-docs', 'mode': 'github',
                 'github_check': 'synthetic-docs-check'},
                {'name': 'ci-second-code', 'mode': 'github',
                 'github_check': 'synthetic-second-code-check'},
                {'name': 'ci-second-docs', 'mode': 'github',
                 'github_check': 'synthetic-second-docs-check'},
            ],
            ci_trust=ci_trust,
        )
        self.assertEqual(result.status, CONFIGURED)
        self.assertEqual(
            [check.github_check for check in result.checks],
            [
                'synthetic-code-check',
                'synthetic-docs-check',
                'synthetic-second-code-check',
                'synthetic-second-docs-check',
            ],
        )

    def test_valid_mixed_modes(self):
        result = validate_project_checks(
            [
                {'name': 'c1', 'mode': 'local', 'command': ['make', 'test']},
                {'name': 'c2', 'mode': 'remote', 'command': ['run-suite']},
                {'name': 'c3', 'mode': 'github', 'github_check': 'synthetic-code-check'},
            ],
            ci_trust=_synthetic_ci_trust(),
        )
        self.assertEqual(result.status, CONFIGURED)
        self.assertEqual([c.mode for c in result.checks], ['local', 'remote', 'github'])
        self.assertTrue(all(c.required is True for c in result.checks))


class ProjectChecksRefusalTest(unittest.TestCase):
    def assertRefuses(self, expected_code, checks, ci_trust=None, forbidden_text=None):
        with self.assertRaises(ProjectChecksError) as ctx:
            validate_project_checks(checks, ci_trust=ci_trust)
        exc = ctx.exception
        self.assertEqual(exc.code, expected_code)
        self.assertEqual(str(exc), expected_code)
        if forbidden_text is not None:
            self.assertNotIn(forbidden_text, str(exc))
            self.assertNotIn(forbidden_text, repr(exc))

    def test_non_sequence_checks_refused(self):
        for bad in (None, {}, 'sentinel_checks_str', 42, {'local'}):
            self.assertRefuses(PROJECT_CHECKS_INVALID, bad, forbidden_text='sentinel_checks_str')

    def test_non_mapping_entry_or_unknown_key_refused(self):
        self.assertRefuses(PROJECT_CHECK_INVALID, ['sentinel_entry'], forbidden_text='sentinel_entry')
        self.assertRefuses(
            PROJECT_CHECK_INVALID,
            [{'name': 'c1', 'mode': 'local', 'command': ['ok'], 'extra_sentinel': 1}],
            forbidden_text='extra_sentinel',
        )

    def test_optional_entry_refused(self):
        for bad_required in (False, None, 0, 'true'):
            self.assertRefuses(
                PROJECT_CHECK_REQUIRED_ONLY,
                [{'name': 'c1', 'mode': 'local', 'command': ['ok'], 'required': bad_required}],
            )

    def test_missing_or_invalid_name_refused(self):
        self.assertRefuses(PROJECT_CHECK_NAME_MISSING, [{'mode': 'local', 'command': ['ok']}])
        self.assertRefuses(
            PROJECT_CHECK_NAME_MISSING,
            [{'name': None, 'mode': 'local', 'command': ['ok']}],
        )
        self.assertRefuses(
            PROJECT_CHECK_NAME_MISSING,
            [{'name': '', 'mode': 'local', 'command': ['ok']}],
        )
        self.assertRefuses(
            PROJECT_CHECK_NAME_MISSING,
            [{'name': '   ', 'mode': 'local', 'command': ['ok']}],
        )
        self.assertRefuses(
            PROJECT_CHECK_NAME_INVALID,
            [{'name': 123, 'mode': 'local', 'command': ['ok']}],
        )
        self.assertRefuses(
            PROJECT_CHECK_NAME_INVALID,
            [{'name': 'bad\nname_sentinel', 'mode': 'local', 'command': ['ok']}],
            forbidden_text='sentinel',
        )

    def test_duplicate_check_name_in_entries_with_same_path_refused(self):
        ci_trust = _synthetic_ci_trust()
        ci_trust['workflows'].append({
            'path': '.github/workflows/synthetic-ci.yml',
            'name': 'Synthetic CI Second',
            'runner_names': None,
            'runner_labels': ['ubuntu-latest'],
            'code_check': 'synthetic-code-check',
            'docs_check': None,
        })
        self.assertRefuses(
            PROJECT_CHECK_GITHUB_UNTRUSTED,
            [{'name': 'ci-code', 'mode': 'github',
              'github_check': 'synthetic-code-check'}],
            ci_trust=ci_trust,
            forbidden_text='synthetic-code-check',
        )

    def test_duplicate_name_refused(self):
        self.assertRefuses(
            PROJECT_CHECK_NAME_DUPLICATE,
            [
                {'name': 'dup_sentinel', 'mode': 'local', 'command': ['a']},
                {'name': 'dup_sentinel', 'mode': 'remote', 'command': ['b']},
            ],
            forbidden_text='dup_sentinel',
        )

    def test_unknown_or_missing_mode_refused(self):
        self.assertRefuses(
            EXECUTION_MODE_MISSING,
            [{'name': 'c1', 'command': ['ok']}],
        )
        self.assertRefuses(
            EXECUTION_MODE_INVALID,
            [{'name': 'c1', 'mode': 'unknown_mode_sentinel', 'command': ['ok']}],
            forbidden_text='unknown_mode_sentinel',
        )
        self.assertRefuses(
            EXECUTION_MODE_INVALID,
            [{'name': 'c1', 'mode': 'unittest', 'command': ['ok']}],
            forbidden_text='unittest',
        )
        self.assertRefuses(
            EXECUTION_MODE_MULTIPLE,
            [{'name': 'c1', 'mode': 'local,remote', 'command': ['ok']}],
            forbidden_text='local,remote',
        )

    def test_both_or_neither_target_refused(self):
        self.assertRefuses(
            PROJECT_CHECK_CONFLICTING_TARGET,
            [
                {
                    'name': 'c1',
                    'mode': 'local',
                    'command': ['ok'],
                    'github_check': 'synthetic-code-check',
                },
            ],
            ci_trust=_synthetic_ci_trust(),
            forbidden_text='synthetic-code-check',
        )
        self.assertRefuses(
            PROJECT_CHECK_TARGET_MISSING,
            [{'name': 'c1', 'mode': 'local'}],
        )

    def test_wrong_field_for_mode_refused(self):
        self.assertRefuses(
            PROJECT_CHECK_FIELD_MODE_MISMATCH,
            [{'name': 'c1', 'mode': 'local', 'github_check': 'synthetic-code-check'}],
            ci_trust=_synthetic_ci_trust(),
            forbidden_text='synthetic-code-check',
        )
        self.assertRefuses(
            PROJECT_CHECK_FIELD_MODE_MISMATCH,
            [{'name': 'c1', 'mode': 'remote', 'github_check': 'synthetic-code-check'}],
            ci_trust=_synthetic_ci_trust(),
            forbidden_text='synthetic-code-check',
        )
        self.assertRefuses(
            PROJECT_CHECK_FIELD_MODE_MISMATCH,
            [{'name': 'c1', 'mode': 'github', 'command': ['sentinel_cmd']}],
            ci_trust=_synthetic_ci_trust(),
            forbidden_text='sentinel_cmd',
        )

    def test_containment_fields_refused_in_a_wrong_form(self):
        entry = {'name': 'c1', 'mode': 'local', 'command': ['ok']}
        for bad in (None, '/sentinel', ('/sentinel',), ['sentinel'], ['~/sentinel'],
                    ['/ok', ''], ['/ok', 1], ['/sentinel\n']):
            self.assertRefuses(PROJECT_CHECK_TOOL_FOLDERS_INVALID,
                               [{**entry, 'tool_folders': bad}], forbidden_text='sentinel')
        for bad in (None, 0, 1, 'sentinel', []):
            self.assertRefuses(PROJECT_CHECK_INTERNET_INVALID,
                               [{**entry, 'internet': bad}], forbidden_text='sentinel')

    def test_containment_fields_refused_for_the_other_modes(self):
        for entry in ({'name': 'c1', 'mode': 'remote', 'command': ['ok']},
                      {'name': 'c1', 'mode': 'github', 'github_check': 'synthetic-code-check'}):
            for fields in ({'tool_folders': []}, {'internet': True}):
                self.assertRefuses(PROJECT_CHECK_FIELD_MODE_MISMATCH, [{**entry, **fields}],
                                   ci_trust=_synthetic_ci_trust())

    def test_invalid_or_empty_command_element_refused(self):
        for bad_cmd in (
            None,
            [],
            (),
            ('sentinel_tuple_cmd',),
            'sentinel_str_cmd',
            ['ok', ''],
            ['   '],
            ['ok', 123],
        ):
            self.assertRefuses(
                PROJECT_CHECK_COMMAND_INVALID,
                [{'name': 'c1', 'mode': 'local', 'command': bad_cmd}],
                forbidden_text='sentinel',
            )

    def test_invalid_github_check_refused(self):
        for bad_check in (None, '', '   ', 42, 'bad\x00sentinel'):
            self.assertRefuses(
                PROJECT_CHECK_GITHUB_CHECK_INVALID,
                [{'name': 'c1', 'mode': 'github', 'github_check': bad_check}],
                ci_trust=_synthetic_ci_trust(),
                forbidden_text='sentinel',
            )

    def test_github_check_not_covered_by_ci_trust_refused(self):
        ci_trust = _synthetic_ci_trust()
        for trust_arg in (None, {}, {'workflows': []}, ci_trust):
            self.assertRefuses(
                PROJECT_CHECK_GITHUB_UNTRUSTED,
                [{'name': 'c1', 'mode': 'github', 'github_check': 'untrusted_sentinel'}],
                ci_trust=trust_arg,
                forbidden_text='untrusted_sentinel',
            )
        # Checks in not_run_checks are not covered by a trusted workflow.
        self.assertRefuses(
            PROJECT_CHECK_GITHUB_UNTRUSTED,
            [{'name': 'c1', 'mode': 'github', 'github_check': 'synthetic-skipped-check'}],
            ci_trust=ci_trust,
            forbidden_text='synthetic-skipped-check',
        )

    def test_unvalidated_ci_trust_or_workflow_entry_refused(self):
        # A bare mapping with workflows/code_check but without validated ci_trust
        # and workflow identity fields must be refused.
        minimal_untrusted = {'workflows': [{'code_check': 'synthetic-code-check'}]}

        bad_app_id = _synthetic_ci_trust()
        bad_app_id['github_actions_app_id'] = 99999

        bad_workflow_path = _synthetic_ci_trust()
        bad_workflow_path['workflows'][0]['path'] = 'untrusted.yml'

        bad_runner_labels = _synthetic_ci_trust()
        bad_runner_labels['workflows'][0]['runner_labels'] = ['self-hosted']

        bad_runner_names = _synthetic_ci_trust()
        bad_runner_names['workflows'][0]['runner_names'] = ['synthetic-runner']

        no_checks_covered = _synthetic_ci_trust()
        no_checks_covered['workflows'][0]['code_check'] = None
        no_checks_covered['workflows'][0]['docs_check'] = None

        for bad_trust in (
            minimal_untrusted,
            bad_app_id,
            bad_workflow_path,
            bad_runner_labels,
            bad_runner_names,
            no_checks_covered,
        ):
            self.assertRefuses(
                PROJECT_CHECK_GITHUB_UNTRUSTED,
                [{'name': 'c1', 'mode': 'github', 'github_check': 'synthetic-code-check'}],
                ci_trust=bad_trust,
                forbidden_text='synthetic-code-check',
            )


if __name__ == '__main__':
    unittest.main()

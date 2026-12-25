"""#3560: validated GitHub-mode checks -> GitHub check gate plan, fail closed."""

import builtins
from collections.abc import Mapping
from pathlib import Path
import socket
import subprocess
from types import MappingProxyType
import unittest
from unittest import mock

from llmtool import github_check_plan
from llmtool.github_check_gate import build_required_check_evidence
from llmtool.github_check_plan import (
    GITHUB_CHECK_PLAN_CHECK_UNCOVERED,
    GITHUB_CHECK_PLAN_CI_TRUST_INVALID,
    GITHUB_CHECK_PLAN_INVALID,
    GITHUB_CHECK_PLAN_NAME_UNUSABLE,
    GITHUB_CHECK_PLAN_READY,
    REFUSAL_CODES,
    GithubCheckPlan,
    GithubCheckPlanItem,
    plan_github_checks,
)
from llmtool.github_check_result import CHECK_RESULT_PASS, CheckResult
from llmtool.github_run_binding import GITHUB_RUN_BOUND
from llmtool.merge_gate_decision import ConfiguredCheck
from llmtool.project_checks import (
    CONFIGURED,
    NOT_TESTED,
    ProjectCheck,
    ProjectChecksError,
    ProjectChecksResult,
    validate_project_checks,
)
from llmtool.trust import TrustConfig

APP_ID = 15368
PATH_A = '.github/workflows/synthetic-a.yml'
PATH_B = '.github/workflows/synthetic-b.yml'
PROJECT = 'synthetic-project'
HEAD = 'b' * 40


def _workflow(path, name, code_check, docs_check):
    return {
        'path': path,
        'name': name,
        'runner_names': None,
        'runner_labels': ['ubuntu-latest'],
        'code_check': code_check,
        'docs_check': docs_check,
    }


def _ci_trust():
    """Synthetic settings: two workflows, checks on both, one docs check."""
    return {
        'mode': 'github-hosted',
        'github_actions_app_id': APP_ID,
        'workflows': [
            _workflow(PATH_A, 'Synthetic A', 'syn-a-code', 'syn-a-docs'),
            _workflow(PATH_B, 'Synthetic B', 'syn-b-code', None),
        ],
        'not_run_checks': [],
    }


def _github(name, github_check):
    return {'name': name, 'mode': 'github', 'github_check': github_check}


def _validated(entries, ci_trust=None):
    return validate_project_checks(entries, ci_trust=ci_trust or _ci_trust())


def _trust_config(ci_trust):
    return TrustConfig(
        schema_version=1,
        canonical_root='/synthetic/canonical',
        workspace_root='/synthetic/workspace',
        tasks_root='/synthetic/workspace/tasks',
        repository=None,
        ci_trust=ci_trust,
        tools=None,
        sha256='synthetic-digest',
        binding_sha256='synthetic-binding',
    )


def _refused(code):
    return GithubCheckPlan(code=code, items=())


class _Shifting(Mapping):
    """Synthetic mapping whose listed keys answer differently on each read."""

    def __init__(self, base, shifts):
        self._base = dict(base)
        self._shifts = {key: list(values) for key, values in shifts.items()}
        self.reads = {}

    def __getitem__(self, key):
        count = self.reads.get(key, 0)
        self.reads[key] = count + 1
        if key in self._shifts:
            values = self._shifts[key]
            return values[min(count, len(values) - 1)]
        return self._base[key]

    def __iter__(self):
        return iter(self._base)

    def __len__(self):
        return len(self._base)


class PlanItemsTest(unittest.TestCase):
    def test_one_item_per_github_entry_in_configured_order(self):
        result = _validated([
            _github('own-b', 'syn-b-code'),
            {'name': 'unit-local', 'mode': 'local', 'command': ['make', 'test']},
            _github('own-a-docs', 'syn-a-docs'),
            {'name': 'unit-remote', 'mode': 'remote', 'command': ['make', 'ci']},
            _github('own-a-code', 'syn-a-code'),
        ])
        plan = plan_github_checks(result, _ci_trust())
        self.assertTrue(plan.ready)
        self.assertEqual(plan, GithubCheckPlan(
            code=GITHUB_CHECK_PLAN_READY,
            items=(
                GithubCheckPlanItem(
                    configured_check=ConfiguredCheck(
                        name='own-b', mode='github', tests=('own-b',)),
                    github_check='syn-b-code', app_id=APP_ID,
                    workflow_path=PATH_B),
                GithubCheckPlanItem(
                    configured_check=ConfiguredCheck(
                        name='own-a-docs', mode='github', tests=('own-a-docs',)),
                    github_check='syn-a-docs', app_id=APP_ID,
                    workflow_path=PATH_A),
                GithubCheckPlanItem(
                    configured_check=ConfiguredCheck(
                        name='own-a-code', mode='github', tests=('own-a-code',)),
                    github_check='syn-a-code', app_id=APP_ID,
                    workflow_path=PATH_A),
            ),
        ))

    def test_each_configured_check_is_accepted_by_the_gate_as_it_stands(self):
        result = _validated([
            _github('own-a-code', 'syn-a-code'),
            _github('own-a-docs', 'syn-a-docs'),
            _github('own-b', 'syn-b-code'),
        ])
        plan = plan_github_checks(result, _ci_trust())
        self.assertEqual(len(plan.items), 3)
        for item in plan.items:
            with self.subTest(name=item.configured_check.name):
                evidence = build_required_check_evidence(
                    PROJECT, HEAD, item.configured_check,
                    CheckResult(status=CHECK_RESULT_PASS, run_id=7),
                    GITHUB_RUN_BOUND)
                self.assertEqual(evidence.state, 'passed')
                self.assertEqual(evidence.name, item.configured_check.name)
                self.assertEqual(evidence.selected_tests,
                                 (item.configured_check.name,))

    def test_gate_name_is_the_project_check_name_not_the_github_name(self):
        result = _validated([_github('own-name', 'syn-a-code')])
        (item,) = plan_github_checks(result, _ci_trust()).items
        self.assertEqual(item.configured_check.name, 'own-name')
        self.assertEqual(item.configured_check.tests, ('own-name',))
        self.assertEqual(item.github_check, 'syn-a-code')

    def test_docs_check_maps_to_its_own_workflow(self):
        result = _validated([_github('docs', 'syn-a-docs')])
        (item,) = plan_github_checks(result, _ci_trust()).items
        self.assertEqual(item.workflow_path, PATH_A)

    def test_two_entries_with_same_path_give_each_check_that_path(self):
        ci = _ci_trust()
        ci['workflows'] = [
            _workflow(PATH_A, 'Synthetic A', 'syn-a-code', 'syn-a-docs'),
            _workflow(PATH_A, 'Synthetic A Two',
                      'syn-a-second-code', 'syn-a-second-docs'),
        ]
        result = _validated([
            _github('own-a-code', 'syn-a-code'),
            _github('own-a-docs', 'syn-a-docs'),
            _github('own-a-second-code', 'syn-a-second-code'),
            _github('own-a-second-docs', 'syn-a-second-docs'),
        ], ci)
        plan = plan_github_checks(result, ci)
        self.assertEqual(plan.code, GITHUB_CHECK_PLAN_READY)
        self.assertEqual(
            [(item.github_check, item.workflow_path) for item in plan.items],
            [
                ('syn-a-code', PATH_A),
                ('syn-a-docs', PATH_A),
                ('syn-a-second-code', PATH_A),
                ('syn-a-second-docs', PATH_A),
            ],
        )

    def test_trust_config_and_read_only_settings_are_accepted(self):
        ci = _ci_trust()
        proxy = MappingProxyType({
            'mode': ci['mode'],
            'github_actions_app_id': ci['github_actions_app_id'],
            'workflows': tuple(MappingProxyType(w) for w in ci['workflows']),
            'not_run_checks': (),
        })
        result = _validated([_github('own-b', 'syn-b-code')])
        for settings in (proxy, _trust_config(proxy)):
            with self.subTest(kind=type(settings).__name__):
                plan = plan_github_checks(result, settings)
                self.assertEqual(plan.code, GITHUB_CHECK_PLAN_READY)
                self.assertEqual(plan.items[0].workflow_path, PATH_B)
                self.assertEqual(plan.items[0].app_id, APP_ID)


class NoGithubEntriesTest(unittest.TestCase):
    def test_empty_result_gives_empty_answer(self):
        result = validate_project_checks([])
        self.assertEqual(result.status, NOT_TESTED)
        for settings in (None, _ci_trust(), {}):
            with self.subTest(settings=type(settings).__name__):
                self.assertEqual(
                    plan_github_checks(result, settings),
                    GithubCheckPlan(code=GITHUB_CHECK_PLAN_READY, items=()))

    def test_local_and_remote_entries_produce_no_item_and_no_refusal(self):
        result = validate_project_checks([
            {'name': 'unit-local', 'mode': 'local', 'command': ['make', 'test']},
            {'name': 'unit-remote', 'mode': 'remote', 'command': ['make', 'ci']},
        ])
        for settings in (None, _ci_trust()):
            with self.subTest(settings=type(settings).__name__):
                self.assertEqual(
                    plan_github_checks(result, settings),
                    GithubCheckPlan(code=GITHUB_CHECK_PLAN_READY, items=()))


class RefusalTest(unittest.TestCase):
    def test_uncovered_github_check_refuses_whole_answer(self):
        # Validated against wider settings, planned against narrower ones.
        result = _validated([
            _github('own-a', 'syn-a-code'),
            _github('own-b', 'syn-b-code'),
        ])
        narrower = _ci_trust()
        narrower['workflows'] = [narrower['workflows'][0]]
        self.assertEqual(plan_github_checks(result, narrower),
                         _refused(GITHUB_CHECK_PLAN_CHECK_UNCOVERED))

    def test_settings_project_checks_would_not_accept_refuse(self):
        result = _validated([_github('own-a', 'syn-a-code')])
        bad_app = _ci_trust()
        bad_app['github_actions_app_id'] = 99
        bad_path = _ci_trust()
        bad_path['workflows'][0]['path'] = 'workflows/elsewhere.yml'
        duplicate_check = _ci_trust()
        duplicate_check['workflows'][1]['code_check'] = 'syn-a-code'
        extra_key = _ci_trust()
        extra_key['extra'] = 1
        no_checks = _ci_trust()
        for workflow in no_checks['workflows']:
            workflow['code_check'] = None
            workflow['docs_check'] = None
        cases = (None, {}, [], 'settings', bad_app, bad_path,
                 duplicate_check, extra_key, no_checks,
                 _trust_config(bad_app))
        for settings in cases:
            with self.subTest(settings=repr(settings)[:40]):
                self.assertEqual(plan_github_checks(result, settings),
                                 _refused(GITHUB_CHECK_PLAN_CI_TRUST_INVALID))

    def test_unreadable_settings_refuse_without_raising(self):
        class Exploding(dict):
            def keys(self):
                raise RuntimeError('synthetic')

        result = _validated([_github('own-a', 'syn-a-code')])
        self.assertEqual(plan_github_checks(result, Exploding(_ci_trust())),
                         _refused(GITHUB_CHECK_PLAN_CI_TRUST_INVALID))

    def test_settings_that_change_between_reads_use_only_the_judged_values(self):
        # F1 (#3736 v1): a later read must not bring in an unjudged value.
        result = _validated([_github('own-a', 'syn-a-code')])
        valid_then_other_app = _Shifting(
            _ci_trust(), {'github_actions_app_id': [APP_ID, APP_ID + 1]})
        workflows = _ci_trust()['workflows']
        shifting_path = _Shifting(
            workflows[0], {'path': [PATH_A, 'not/a/workflow/path']})
        valid_then_bad_path = _ci_trust()
        valid_then_bad_path['workflows'] = [shifting_path, workflows[1]]
        for settings in (valid_then_other_app,
                         _Shifting(valid_then_bad_path, {})):
            with self.subTest(settings=type(settings).__name__):
                plan = plan_github_checks(result, settings)
                self.assertEqual(plan.code, GITHUB_CHECK_PLAN_READY)
                self.assertEqual(plan.items[0].app_id, APP_ID)
                self.assertEqual(plan.items[0].workflow_path, PATH_A)
        self.assertEqual(valid_then_other_app.reads['github_actions_app_id'], 1)
        self.assertEqual(shifting_path.reads['path'], 1)

    def test_settings_invalid_on_first_read_refuse_even_if_later_valid(self):
        result = _validated([_github('own-a', 'syn-a-code')])
        other_then_valid_app = _Shifting(
            _ci_trust(), {'github_actions_app_id': [APP_ID + 1, APP_ID]})
        workflows = _ci_trust()['workflows']
        bad_then_valid_path = _ci_trust()
        bad_then_valid_path['workflows'] = [
            _Shifting(workflows[0], {'path': ['not/a/workflow/path', PATH_A]}),
            workflows[1],
        ]
        for settings in (other_then_valid_app, bad_then_valid_path):
            with self.subTest(settings=repr(settings)[:40]):
                self.assertEqual(plan_github_checks(result, settings),
                                 _refused(GITHUB_CHECK_PLAN_CI_TRUST_INVALID))

    def test_too_deeply_nested_settings_refuse_without_raising(self):
        result = _validated([_github('own-a', 'syn-a-code')])
        deep = _ci_trust()
        nested = []
        deep['not_run_checks'] = nested
        for _ in range(50):
            inner = []
            nested.append(inner)
            nested = inner
        cyclic = _ci_trust()
        loop = []
        loop.append(loop)
        cyclic['not_run_checks'] = loop
        for settings in (deep, cyclic):
            with self.subTest(settings=type(settings).__name__):
                self.assertEqual(plan_github_checks(result, settings),
                                 _refused(GITHUB_CHECK_PLAN_CI_TRUST_INVALID))

    def test_raw_configuration_and_other_types_refuse(self):
        raw = [_github('own-a', 'syn-a-code')]
        cases = (
            None, raw, tuple(raw), {'checks': raw}, 'checks', 3,
            (ProjectCheck(name='own-a', mode='github',
                          github_check='syn-a-code'),),
        )
        for value in cases:
            with self.subTest(value=repr(value)[:40]):
                self.assertEqual(plan_github_checks(value, _ci_trust()),
                                 _refused(GITHUB_CHECK_PLAN_INVALID))

    def test_malformed_result_shapes_refuse(self):
        good = ProjectCheck(name='own-a', mode='github',
                            github_check='syn-a-code')
        local = ProjectCheck(name='own-l', mode='local', command=('make',))
        cases = (
            ProjectChecksResult(status=NOT_TESTED, checks=(good,)),
            ProjectChecksResult(status=CONFIGURED, checks=()),
            ProjectChecksResult(status='OTHER', checks=(good,)),
            ProjectChecksResult(status=CONFIGURED, checks=[good]),
            ProjectChecksResult(status=None, checks=()),
            ProjectChecksResult(status=CONFIGURED, checks=({'name': 'x'},)),
            ProjectChecksResult(status=CONFIGURED, checks=(
                ProjectCheck(name='own-a', mode='other',
                             github_check='syn-a-code'),)),
            ProjectChecksResult(status=CONFIGURED, checks=(
                ProjectCheck(name='own-a', mode='github',
                             github_check=None),)),
            ProjectChecksResult(status=CONFIGURED, checks=(
                ProjectCheck(name='own-a', mode='github',
                             command=('make',), github_check='syn-a-code'),)),
            ProjectChecksResult(status=CONFIGURED, checks=(
                ProjectCheck(name='own-a', mode='github',
                             github_check='syn-a-code', required=False),)),
            ProjectChecksResult(status=CONFIGURED, checks=(local, good, None)),
        )
        for value in cases:
            with self.subTest(value=repr(value)[:60]):
                self.assertEqual(plan_github_checks(value, _ci_trust()),
                                 _refused(GITHUB_CHECK_PLAN_INVALID))

    def test_names_the_validator_cannot_produce_refuse(self):
        # F1 (#3736 v2): a hand-built result with a name the validator refuses
        # must not give READY, even when its GitHub check is covered.
        bad_names = ('bad\nname', 'bad\tname', 'bad\x7fname', 'bad\x00name',
                     '', '   ', '\n')
        for name in bad_names:
            with self.subTest(name=repr(name)):
                with self.assertRaises(ProjectChecksError):
                    _validated([_github(name, 'syn-a-code')])
                value = ProjectChecksResult(status=CONFIGURED, checks=(
                    ProjectCheck(name=name, mode='github',
                                 github_check='syn-a-code'),))
                self.assertEqual(plan_github_checks(value, _ci_trust()),
                                 _refused(GITHUB_CHECK_PLAN_INVALID))
        for github_check in ('syn-a\ncode', '', ' '):
            with self.subTest(github_check=repr(github_check)):
                value = ProjectChecksResult(status=CONFIGURED, checks=(
                    ProjectCheck(name='own-a', mode='github',
                                 github_check=github_check),))
                self.assertEqual(plan_github_checks(value, _ci_trust()),
                                 _refused(GITHUB_CHECK_PLAN_INVALID))

    def test_name_the_gate_would_not_accept_refuses(self):
        # project_checks accepts surrounding white space; the gate does not.
        spaced = _validated([_github(' own-a', 'syn-a-code')])
        duplicate = ProjectChecksResult(status=CONFIGURED, checks=(
            ProjectCheck(name='own-a', mode='github', github_check='syn-a-code'),
            ProjectCheck(name='own-a', mode='github', github_check='syn-b-code'),
        ))
        for value in (spaced, duplicate):
            with self.subTest(value=repr(value)[:60]):
                self.assertEqual(plan_github_checks(value, _ci_trust()),
                                 _refused(GITHUB_CHECK_PLAN_NAME_UNUSABLE))

    def test_refusal_codes_are_fixed_and_carry_no_input(self):
        self.assertEqual(REFUSAL_CODES, frozenset((
            GITHUB_CHECK_PLAN_INVALID,
            GITHUB_CHECK_PLAN_CI_TRUST_INVALID,
            GITHUB_CHECK_PLAN_CHECK_UNCOVERED,
            GITHUB_CHECK_PLAN_NAME_UNUSABLE,
        )))
        self.assertNotIn(GITHUB_CHECK_PLAN_READY, REFUSAL_CODES)
        plan = plan_github_checks(object(), object())
        self.assertIn(plan.code, REFUSAL_CODES)
        self.assertFalse(plan.ready)
        self.assertEqual(plan.items, ())

    def test_unexpected_internal_error_fails_closed(self):
        result = _validated([_github('own-a', 'syn-a-code')])
        with mock.patch.object(github_check_plan, '_github_entries',
                               side_effect=RuntimeError('synthetic')):
            self.assertEqual(plan_github_checks(result, _ci_trust()),
                             _refused(GITHUB_CHECK_PLAN_INVALID))


class PurityTest(unittest.TestCase):
    def test_no_file_process_network_or_environment_access(self):
        result = _validated([_github('own-a', 'syn-a-code')])
        trust = _ci_trust()
        forbidden = mock.Mock(side_effect=AssertionError('forbidden access'))
        with mock.patch.object(builtins, 'open', forbidden), \
                mock.patch.object(socket, 'socket', forbidden), \
                mock.patch.object(subprocess, 'run', forbidden), \
                mock.patch.object(subprocess, 'Popen', forbidden), \
                mock.patch('os.getenv', forbidden), \
                mock.patch('os.environ', mock.MagicMock(
                    __getitem__=forbidden, get=forbidden)):
            plan = plan_github_checks(result, trust)
        self.assertEqual(plan.code, GITHUB_CHECK_PLAN_READY)
        forbidden.assert_not_called()

    def test_module_imports_no_io_modules(self):
        names = vars(github_check_plan)
        for name in ('os', 'subprocess', 'socket', 'pathlib', 'urllib',
                     'http', 'shutil'):
            self.assertNotIn(name, names)

    def test_only_the_flow_and_project_merge_gate_modules_import_it(self):
        package = Path(github_check_plan.__file__).resolve().parent
        importers = []
        for path in sorted(package.rglob('*.py')):
            if path.name == 'github_check_plan.py':
                continue
            if 'github_check_plan' in path.read_text(encoding='utf-8'):
                importers.append(path.name)
        self.assertEqual(importers,
                         ['github_check_flow.py', 'project_merge_gate.py'])


if __name__ == '__main__':
    unittest.main()

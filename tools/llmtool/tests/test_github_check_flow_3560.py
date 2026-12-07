"""#3560 A13.2: GitHub checks -> merge-gate evidence through injected reads.

Every repository, commit, check name, workflow path and id here is synthetic.
The flow is driven only through its injected read function; no network, file,
Git, ``gh``, environment or credential access is used.
"""

import re
import unittest
from urllib.parse import unquote
from unittest import mock

from llmtool import github_check_flow
from llmtool.github_check_flow import (
    GITHUB_CHECK_FLOW_PLAN_REFUSED,
    GITHUB_CHECK_FLOW_READY,
    GithubCheckFlow,
    build_github_check_evidence,
)
from llmtool.github_check_gate import build_required_check_evidence
from llmtool.github_check_reader import DEFAULT_MAX_BYTES
from llmtool.merge_gate_decision import RequiredCheckEvidence, TestOutcome
from llmtool.project_checks import validate_project_checks

REPO = 'example-owner/example-repo'
OTHER_REPO = 'example-owner/other-repo'
HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
APP = 15368
PATH_A = '.github/workflows/synthetic-a.yml'
PATH_B = '.github/workflows/synthetic-b.yml'
OTHER_PATH = '.github/workflows/synthetic-other.yml'
CHECK_A = 'synthetic-a-check'
CHECK_B = 'synthetic-b-check'
NAME_A = 'own-a'
NAME_B = 'own-b'
SUITE_A = 8001
SUITE_B = 8002
RUN_A = 101
RUN_B = 102


def _workflow(path, code_check):
    return {
        'path': path,
        'name': path.rsplit('/', 1)[-1],
        'runner_names': None,
        'runner_labels': ['ubuntu-latest'],
        'code_check': code_check,
        'docs_check': None,
    }


def _ci_trust():
    return {
        'mode': 'github-hosted',
        'github_actions_app_id': APP,
        'workflows': [
            _workflow(PATH_A, CHECK_A),
            _workflow(PATH_B, CHECK_B),
        ],
        'not_run_checks': [],
    }


def _github(name, github_check):
    return {'name': name, 'mode': 'github', 'github_check': github_check}


def _validated(entries=None, ci_trust=None):
    if entries is None:
        entries = [_github(NAME_A, CHECK_A), _github(NAME_B, CHECK_B)]
    return validate_project_checks(
        entries, ci_trust=_ci_trust() if ci_trust is None else ci_trust)


def _check_run(run_id, name, suite_id, head_sha=HEAD, app_id=APP,
               status='completed', conclusion='success'):
    return {
        'id': run_id,
        'name': name,
        'head_sha': head_sha,
        'status': status,
        'conclusion': conclusion,
        'app': {'id': app_id},
        'check_suite': {'id': suite_id},
    }


def _workflow_run(suite_id, path, head_sha=HEAD, event='push',
                  repository=REPO):
    return {
        'id': 500 + suite_id,
        'check_suite_id': suite_id,
        'head_sha': head_sha,
        'event': event,
        'path': path,
        'repository': {'full_name': repository},
        'head_repository': {'full_name': repository},
    }


class Read:
    """A recording injected read over synthetic GitHub answers."""

    def __init__(self, check_runs=None, workflow_runs=None):
        self.check_runs = (dict(_default_check_runs())
                           if check_runs is None else check_runs)
        self.workflow_runs = (dict(_default_workflow_runs())
                              if workflow_runs is None else workflow_runs)
        self.calls = []
        self.raise_for = {}
        self.raw_for = {}

    def __call__(self, path, max_bytes=None):
        self.calls.append((path, max_bytes))
        if 'check-runs' in path:
            match = re.search(r'[?&]check_name=([^&]*)', path)
            name = unquote(match.group(1))
            if name in self.raise_for:
                raise RuntimeError(self.raise_for[name])
            if name in self.raw_for:
                return self.raw_for[name]
            runs = self.check_runs.get(name, [])
            return {'total_count': len(runs), 'check_runs': runs}
        if 'actions/runs' in path:
            match = re.search(r'[?&]check_suite_id=(\d+)', path)
            suite_id = int(match.group(1))
            run = self.workflow_runs[suite_id]
            return {'total_count': 1, 'workflow_runs': [run]}
        raise AssertionError('synthetic unexpected read path')

    @property
    def paths(self):
        return [path for path, _ in self.calls]


def _default_check_runs():
    return {
        CHECK_A: [_check_run(RUN_A, CHECK_A, SUITE_A)],
        CHECK_B: [_check_run(RUN_B, CHECK_B, SUITE_B)],
    }


def _default_workflow_runs():
    return {
        SUITE_A: _workflow_run(SUITE_A, PATH_A),
        SUITE_B: _workflow_run(SUITE_B, PATH_B),
    }


def _expected(name, state, outcome):
    return RequiredCheckEvidence(
        name=name,
        state=state,
        project=REPO,
        head=HEAD,
        recorded_mode='github',
        selected_tests=(name,),
        test_outcomes=(TestOutcome(name=name, outcome=outcome),),
    )


_OMITTED = object()


def _flow(checks=_OMITTED, ci_trust=_OMITTED, read=None, project=REPO,
          head=HEAD, **kwargs):
    return build_github_check_evidence(
        _validated() if checks is _OMITTED else checks,
        _ci_trust() if ci_trust is _OMITTED else ci_trust,
        project,
        head,
        Read() if read is None else read,
        **kwargs)


class ConfiguredOrderTest(unittest.TestCase):
    def test_two_checks_give_passed_evidence_in_configured_order(self):
        checks = _validated([
            _github(NAME_B, CHECK_B),
            {'name': 'unit-local', 'mode': 'local',
             'command': ['make', 'test']},
            _github(NAME_A, CHECK_A),
        ])
        answer = _flow(checks=checks)
        self.assertEqual(answer.code, GITHUB_CHECK_FLOW_READY)
        self.assertTrue(answer.ready)
        self.assertEqual(answer.evidence, (
            _expected(NAME_B, 'passed', 'passed'),
            _expected(NAME_A, 'passed', 'passed'),
        ))
        self.assertEqual(answer.items, answer.evidence)
        self.assertEqual(answer.required_checks, answer.evidence)

    def test_each_item_is_built_by_the_existing_gate_builder(self):
        with mock.patch.object(
                github_check_flow, 'build_required_check_evidence',
                wraps=build_required_check_evidence) as builder:
            answer = _flow()
        self.assertEqual(answer.code, GITHUB_CHECK_FLOW_READY)
        self.assertEqual(builder.call_count, 2)
        self.assertEqual(
            [call.args[2].name for call in builder.call_args_list],
            [NAME_A, NAME_B])


class NonPassedCheckTest(unittest.TestCase):
    def _cases(self):
        return (
            ('pull_request_event',
             lambda read: read.workflow_runs[SUITE_B].__setitem__(
                 'event', 'pull_request'),
             'unknown'),
            ('workflow_run_other_head',
             lambda read: read.workflow_runs[SUITE_B].__setitem__(
                 'head_sha', OTHER_HEAD),
             'unknown'),
            ('check_run_other_head',
             lambda read: read.check_runs[CHECK_B][0].__setitem__(
                 'head_sha', OTHER_HEAD),
             'missing'),
            ('other_workflow_path',
             lambda read: read.workflow_runs[SUITE_B].__setitem__(
                 'path', OTHER_PATH),
             'unknown'),
            ('other_app',
             lambda read: read.check_runs[CHECK_B][0].__setitem__(
                 'app', {'id': APP + 1}),
             'missing'),
            ('missing_check',
             lambda read: read.check_runs.__setitem__(CHECK_B, []),
             'missing'),
        )

    def test_a_bad_check_never_passes_and_the_other_check_is_still_judged(self):
        for label, mutate, expected_state in self._cases():
            with self.subTest(case=label):
                read = Read()
                mutate(read)
                answer = _flow(read=read)
                self.assertEqual(answer.code, GITHUB_CHECK_FLOW_READY)
                self.assertEqual(len(answer.evidence), 2)
                self.assertEqual(answer.evidence[0], _expected(
                    NAME_A, 'passed', 'passed'))
                self.assertEqual(answer.evidence[1].state, expected_state)
                self.assertNotEqual(answer.evidence[1].state, 'passed')


class ReadFailureTest(unittest.TestCase):
    MARKER = 'synthetic-read-response-text'

    def _assert_fail_closed(self, read, **kwargs):
        answer = _flow(read=read, **kwargs)
        self.assertEqual(answer.code, GITHUB_CHECK_FLOW_READY)
        self.assertEqual(answer.evidence[0], _expected(NAME_A, 'passed', 'passed'))
        self.assertEqual(answer.evidence[1].state, 'unknown')
        self.assertNotIn(self.MARKER, repr(answer))
        return answer

    def test_read_that_raises_gives_unknown_without_its_text(self):
        read = Read()
        read.raise_for[CHECK_B] = self.MARKER
        self._assert_fail_closed(read)

    def test_read_that_returns_text_gives_unknown_without_its_text(self):
        read = Read()
        read.raw_for[CHECK_B] = self.MARKER
        self._assert_fail_closed(read)

    def test_read_that_returns_a_non_object_gives_unknown(self):
        read = Read()
        read.raw_for[CHECK_B] = [self.MARKER]
        self._assert_fail_closed(read)

    def test_read_that_answers_too_large_gives_unknown_without_its_text(self):
        read = Read()
        # The bound admits the other check's normal answers; only this text is
        # over it.
        read.raw_for[CHECK_B] = self.MARKER + ('x' * 4096)
        self._assert_fail_closed(read, max_bytes=1024)


class PlanRefusalTest(unittest.TestCase):
    def test_plan_refusal_gives_one_fixed_refusal_and_no_read(self):
        # Validated against both workflows, planned against settings that cover
        # only CHECK_A, so CHECK_B is not covered.
        checks = _validated()
        narrow = _ci_trust()
        narrow['workflows'] = [narrow['workflows'][0]]
        read = mock.Mock(side_effect=AssertionError('read must not be called'))
        answer = _flow(checks=checks, ci_trust=narrow, read=read)
        self.assertEqual(answer, GithubCheckFlow(
            code=GITHUB_CHECK_FLOW_PLAN_REFUSED, evidence=()))
        self.assertFalse(answer.ready)
        self.assertEqual(read.call_count, 0)

    def test_invalid_checks_result_refuses_without_read(self):
        for value in (None, object(), [_github(NAME_A, CHECK_A)]):
            with self.subTest(value=repr(value)[:40]):
                read = mock.Mock(
                    side_effect=AssertionError('read must not be called'))
                answer = _flow(checks=value, read=read)
                self.assertEqual(answer.code, GITHUB_CHECK_FLOW_PLAN_REFUSED)
                self.assertEqual(answer.evidence, ())
                self.assertEqual(read.call_count, 0)


class NoGithubItemsTest(unittest.TestCase):
    def test_local_and_remote_checks_give_no_item_and_no_read(self):
        checks = validate_project_checks([
            {'name': 'unit-local', 'mode': 'local',
             'command': ['make', 'test']},
            {'name': 'unit-remote', 'mode': 'remote',
             'command': ['make', 'ci']},
        ])
        read = mock.Mock(side_effect=AssertionError('read must not be called'))
        answer = _flow(checks=checks, ci_trust=None, read=read)
        self.assertEqual(answer, GithubCheckFlow(
            code=GITHUB_CHECK_FLOW_READY, evidence=()))
        self.assertEqual(read.call_count, 0)

    def test_not_tested_result_gives_no_item_and_no_read(self):
        checks = validate_project_checks([])
        read = mock.Mock(side_effect=AssertionError('read must not be called'))
        answer = _flow(checks=checks, ci_trust=None, read=read)
        self.assertEqual(answer, GithubCheckFlow(
            code=GITHUB_CHECK_FLOW_READY, evidence=()))
        self.assertEqual(read.call_count, 0)


class ReadPathTest(unittest.TestCase):
    def test_reads_use_only_the_given_repository_and_head(self):
        read = Read()
        answer = _flow(read=read)
        self.assertEqual(answer.code, GITHUB_CHECK_FLOW_READY)
        self.assertEqual(len(read.calls), 4)
        for path, max_bytes in read.calls:
            self.assertTrue(path.startswith(f'repos/{REPO}/'), path)
            self.assertNotIn(OTHER_REPO, path)
            self.assertNotIn(OTHER_HEAD, path)
            self.assertEqual(max_bytes, DEFAULT_MAX_BYTES)

        check_paths = [path for path in read.paths if 'check-runs' in path]
        self.assertEqual(len(check_paths), 2)
        for path in check_paths:
            self.assertTrue(path.startswith(
                f'repos/{REPO}/commits/{HEAD}/check-runs?'), path)
        self.assertIn(f'check_name={CHECK_A}', check_paths[0])
        self.assertIn(f'check_name={CHECK_B}', check_paths[1])

        binding_paths = [path for path in read.paths if 'actions/runs' in path]
        self.assertEqual(len(binding_paths), 2)
        for path in binding_paths:
            self.assertTrue(path.startswith(
                f'repos/{REPO}/actions/runs?'), path)


if __name__ == '__main__':
    unittest.main()

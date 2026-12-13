"""#3560 A13.2: one project head's checks -> its merge decision.

Every repository, project, commit, check name, workflow path, command and
environment value here is synthetic.  The local run, the stored-result reader
and the GitHub read builder are replaced by recording stand-ins, so no
process, file, Git, ``gh`` or network access happens.  The real validation,
merge gate, GitHub reader and decision modules run below the join.
"""

import re
import unittest
from urllib.parse import unquote

from llmtool.github_check_fetch import (
    GITHUB_CHECK_FETCH_ENV_INVALID,
    GithubCheckFetchError,
)
from llmtool.local_check_result_store import (
    LOCAL_CHECK_RESULT_MALFORMED,
    LocalCheckResultStoreError,
)
from llmtool.local_check_runner import (
    LOCAL_EXECUTION_MODE,
    STATUS_EXITED,
    LocalCheckResult,
    StreamDigest,
)
from llmtool.merge_gate_decision import (
    MERGE_ALLOWED,
    FormalPass,
    HumanAcceptance,
    MergeGateDecision,
)
from llmtool.project_checks import (
    PROJECT_CHECK_TARGET_MISSING,
    validate_project_checks,
)
from llmtool.project_local_checks_run import (
    PROJECT_LOCAL_CHECKS_RUN_FAILED,
    ProjectLocalChecksError,
)
from llmtool.project_head_decision import (
    PROJECT_HEAD_DECISION_INVALID,
    decide_project_head,
)

REPO = 'example-owner/example-repo'
PROJECT = 'example-project'
HEAD = 'a' * 40
APP = 15368
GITHUB_CHECK = 'synthetic-github-check'
GITHUB_NAME = 'own-github'
LOCAL_NAME = 'own-local'
WORKFLOW_PATH = '.github/workflows/synthetic-a.yml'
SUITE = 8001
RUN = 101
SCOPE = 'synthetic scope'
REASON = 'synthetic reason'
ENV = {'PATH': '/synthetic/bin', 'SYNTHETIC_SETTING': 'synthetic-value'}

GITHUB_ENTRY = {'name': GITHUB_NAME, 'mode': 'github',
                'github_check': GITHUB_CHECK}
LOCAL_ENTRY = {'name': LOCAL_NAME, 'mode': 'local',
               'command': ['synthetic-tool', 'check']}

_EMPTY_DIGEST = StreamDigest(
    sha256='0' * 64, bytes_seen=0, bytes_read=0, bytes_truncated=0)


def _ci_trust():
    return {
        'mode': 'github-hosted',
        'github_actions_app_id': APP,
        'workflows': [{
            'path': WORKFLOW_PATH,
            'name': 'synthetic-a.yml',
            'runner_names': None,
            'runner_labels': ['ubuntu-latest'],
            'code_check': GITHUB_CHECK,
            'docs_check': None,
        }],
        'not_run_checks': [],
    }


def _trust(checks, ci_trust=None):
    return {
        'project_id': PROJECT,
        'repository': {'slug': REPO},
        'checks': checks,
        'ci_trust': _ci_trust() if ci_trust is None else ci_trust,
    }


def _local(exit_code=0):
    return LocalCheckResult(
        status=STATUS_EXITED, exit_code=exit_code, duration_seconds=0.1,
        stdout=_EMPTY_DIGEST, stderr=_EMPTY_DIGEST,
        execution_mode=LOCAL_EXECUTION_MODE)


class _Run:
    """A local-run stand-in that records and returns fixed outcomes."""

    def __init__(self, outcome=None, error=None):
        self.calls = []
        self.outcome = outcome
        self.error = error

    def __call__(self, project, checks, work_tree, head):
        self.calls.append((project, checks, work_tree, head))
        if self.error is not None:
            raise self.error
        return () if self.outcome is None else (self.outcome,)


class _Load:
    """A stored-result stand-in that records and returns a fixed mapping."""

    def __init__(self, results=None, error=None):
        self.calls = []
        self.results = {} if results is None else results
        self.error = error

    def __call__(self, project, head):
        self.calls.append((project, head))
        if self.error is not None:
            raise self.error
        return self.results


class _Fetch:
    """A GitHub read builder stand-in that records the environment it gets."""

    def __init__(self, read=None, error=None):
        self.calls = []
        self._read = read
        self.error = error

    def __call__(self, env):
        self.calls.append(env)
        if self.error is not None:
            raise self.error
        return self._read


class _GithubRead:
    """An in-memory read over synthetic GitHub answers."""

    def __init__(self):
        self.paths = []

    def __call__(self, path, max_bytes=None):
        self.paths.append(path)
        if 'check-runs' in path:
            name = unquote(re.search(r'[?&]check_name=([^&]*)', path).group(1))
            runs = ([{
                'id': RUN, 'name': GITHUB_CHECK, 'head_sha': HEAD,
                'status': 'completed', 'conclusion': 'success',
                'app': {'id': APP}, 'check_suite': {'id': SUITE},
            }] if name == GITHUB_CHECK else [])
            return {'total_count': len(runs), 'check_runs': runs}
        if 'actions/runs' in path:
            return {'total_count': 1, 'workflow_runs': [{
                'id': 500 + SUITE, 'check_suite_id': SUITE, 'head_sha': HEAD,
                'event': 'push', 'path': WORKFLOW_PATH,
                'repository': {'full_name': REPO},
                'head_repository': {'full_name': REPO},
            }]}
        raise AssertionError('synthetic unexpected read path')


def _decide(trust, **overrides):
    values = dict(work_tree='/synthetic/worktree', head=HEAD,
                  formal_pass=FormalPass(passed=True, head=HEAD),
                  merge_kind='automatic', env=ENV)
    values.update(overrides)
    return decide_project_head(trust, **values)


ALLOWED = MergeGateDecision(allowed=True, code=MERGE_ALLOWED)


def _refused(code):
    return MergeGateDecision(allowed=False, code=code)


class LocalCheckTest(unittest.TestCase):
    def test_stored_local_result_decides_and_the_run_gets_the_head(self):
        cases = (
            ('passing', _local(), ALLOWED),
            ('failing', _local(exit_code=1), _refused('REQUIRED_CHECK_FAILED')),
        )
        for label, result, expected in cases:
            with self.subTest(case=label):
                run = _Run(outcome=result)
                load = _Load(results={LOCAL_NAME: result})
                decision = _decide(
                    _trust([LOCAL_ENTRY]), run=run, load=load)
                self.assertEqual(decision, expected)
                self.assertEqual(run.calls, [(
                    PROJECT, validate_project_checks([LOCAL_ENTRY]).checks,
                    '/synthetic/worktree', HEAD)])
                self.assertEqual(load.calls, [(PROJECT, HEAD)])


class GithubCheckTest(unittest.TestCase):
    def test_fetch_is_built_from_the_caller_environment(self):
        read = _GithubRead()
        fetch = _Fetch(read=read)
        decision = _decide(_trust([GITHUB_ENTRY]), fetch=fetch)
        self.assertEqual(decision, ALLOWED)
        self.assertEqual(fetch.calls, [ENV])
        self.assertEqual([('check-runs' in path, 'actions/runs' in path)
                          for path in read.paths],
                         [(True, False), (False, True)])


class RefusalTest(unittest.TestCase):
    def test_each_part_refusal_becomes_a_refused_decision(self):
        cases = (
            ('check list', _trust([{'name': 'bad',
                                    'mode': 'local'}]), {},
             PROJECT_CHECK_TARGET_MISSING),
            ('local run', _trust([LOCAL_ENTRY]),
             {'run': _Run(error=ProjectLocalChecksError(
                 PROJECT_LOCAL_CHECKS_RUN_FAILED))},
             PROJECT_LOCAL_CHECKS_RUN_FAILED),
            ('stored result', _trust([LOCAL_ENTRY]),
             {'run': _Run(), 'load': _Load(
                 error=LocalCheckResultStoreError(
                     LOCAL_CHECK_RESULT_MALFORMED))},
             LOCAL_CHECK_RESULT_MALFORMED),
            ('environment', _trust([GITHUB_ENTRY]),
             {'fetch': _Fetch(error=GithubCheckFetchError(
                 GITHUB_CHECK_FETCH_ENV_INVALID))},
             GITHUB_CHECK_FETCH_ENV_INVALID),
        )
        for label, trust, overrides, code in cases:
            with self.subTest(case=label):
                self.assertEqual(_decide(trust, **overrides), _refused(code))

    def test_an_unexpected_error_is_refused_and_never_raised(self):
        decision = _decide(
            _trust([LOCAL_ENTRY]),
            run=_Run(error=RuntimeError('synthetic')))
        self.assertEqual(decision,
                         _refused(PROJECT_HEAD_DECISION_INVALID))


class NoCheckTest(unittest.TestCase):
    def test_automatic_merge_gets_the_untested_decision_without_any_part(self):
        run = _Run(error=AssertionError('run called'))
        load = _Load(error=AssertionError('store called'))
        fetch = _Fetch(error=AssertionError('fetch called'))
        decision = _decide(_trust([]), merge_kind='automatic', scope=SCOPE,
                           reason=REASON, run=run, load=load, fetch=fetch)
        self.assertEqual(decision,
                         _refused('NOT_TESTED_AUTO_MERGE_FORBIDDEN'))
        self.assertEqual((run.calls, load.calls, fetch.calls), ([], [], []))

    def test_manual_merge_uses_the_decision_modules_not_tested_rules(self):
        acceptance = HumanAcceptance(
            accepted=True, project=REPO, head=HEAD, authorized=True)
        self.assertEqual(
            _decide(_trust([]), merge_kind='manual', scope=SCOPE,
                    reason=REASON, human_acceptance=acceptance),
            ALLOWED)


if __name__ == '__main__':
    unittest.main()

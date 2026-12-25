"""#3560 A13.2: one project's configured checks -> its merge decision.

Every repository, commit, check name, workflow path, command and id here is
synthetic.  The real plan, reader, evidence, assembly and decision modules
run below the join; GitHub is reached only through an in-memory read function
supplied by the test.  No network, file, Git, ``gh``, environment, process or
credential access is used.
"""

import ast
from pathlib import Path
import re
import unittest
from urllib.parse import unquote

from llmtool import project_merge_gate
from llmtool.local_check_runner import (
    LOCAL_EXECUTION_MODE,
    STATUS_EXITED,
    STATUS_TIMEOUT,
    LocalCheckResult,
    StreamDigest,
)
from llmtool.merge_gate_decision import (
    MERGE_ALLOWED,
    FormalPass,
    HumanAcceptance,
    MergeGateDecision,
)
from llmtool.project_checks import validate_project_checks
from llmtool.project_merge_gate import decide_project_merge

REPO = 'example-owner/example-repo'
OTHER_REPO = 'example-owner/other-repo'
HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
APP = 15368
WORKFLOW_PATH = '.github/workflows/synthetic-a.yml'
GITHUB_CHECK = 'synthetic-a-check'
GITHUB_NAME = 'own-github'
LOCAL_NAME = 'own-local'
REMOTE_NAME = 'own-remote'
SUITE = 8001
RUN = 101
SCOPE = 'synthetic scope'
REASON = 'synthetic reason'

GITHUB_ENTRY = {'name': GITHUB_NAME, 'mode': 'github',
                'github_check': GITHUB_CHECK}
LOCAL_ENTRY = {'name': LOCAL_NAME, 'mode': 'local',
               'command': ['synthetic-tool', 'check']}
REMOTE_ENTRY = {'name': REMOTE_NAME, 'mode': 'remote',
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


def _check_run(head_sha=HEAD, status='completed', conclusion='success'):
    return {
        'id': RUN, 'name': GITHUB_CHECK, 'head_sha': head_sha,
        'status': status, 'conclusion': conclusion,
        'app': {'id': APP}, 'check_suite': {'id': SUITE},
    }


def _workflow_run(head_sha=HEAD):
    return {
        'id': 500 + SUITE, 'check_suite_id': SUITE, 'head_sha': head_sha,
        'event': 'push', 'path': WORKFLOW_PATH,
        'repository': {'full_name': REPO},
        'head_repository': {'full_name': REPO},
    }


class Read:
    """A recording in-memory read over synthetic GitHub answers."""

    def __init__(self, check_runs=None, workflow_run=None):
        self.check_runs = [_check_run()] if check_runs is None else check_runs
        self.workflow_run = (_workflow_run() if workflow_run is None
                             else workflow_run)
        self.paths = []

    def __call__(self, path, max_bytes=None):
        self.paths.append(path)
        if 'check-runs' in path:
            name = unquote(re.search(r'[?&]check_name=([^&]*)', path).group(1))
            runs = self.check_runs if name == GITHUB_CHECK else []
            return {'total_count': len(runs), 'check_runs': runs}
        if 'actions/runs' in path:
            return {'total_count': 1, 'workflow_runs': [self.workflow_run]}
        raise AssertionError('synthetic unexpected read path')


def _local(status=STATUS_EXITED, exit_code=0,
           execution_mode=LOCAL_EXECUTION_MODE):
    return LocalCheckResult(
        status=status, exit_code=exit_code, duration_seconds=0.1,
        stdout=_EMPTY_DIGEST, stderr=_EMPTY_DIGEST,
        execution_mode=execution_mode)


def _decide(entries, read=None, formal_pass=FormalPass(passed=True, head=HEAD),
            local_results=None, merge_kind='automatic', scope=None,
            reason=None, human_acceptance=None):
    return decide_project_merge(
        checks_result=validate_project_checks(entries, ci_trust=_ci_trust()),
        ci_trust=_ci_trust(), repository=REPO, head=HEAD,
        formal_pass=formal_pass, merge_kind=merge_kind,
        read=Read() if read is None else read, local_results=local_results,
        scope=scope, reason=reason, human_acceptance=human_acceptance)


ALLOWED = MergeGateDecision(allowed=True, code=MERGE_ALLOWED)


def _refused(code):
    return MergeGateDecision(allowed=False, code=code)


class GithubCheckTest(unittest.TestCase):
    def test_passed_bound_check_and_formal_pass_allow_automatic_merge(self):
        read = Read()
        self.assertEqual(_decide([GITHUB_ENTRY], read=read), ALLOWED)
        self.assertEqual([('check-runs' in path, 'actions/runs' in path)
                          for path in read.paths],
                         [(True, False), (False, True)])

    def test_check_not_passed_at_the_head_is_refused_by_the_decision(self):
        cases = (
            ('failed', Read(check_runs=[_check_run(conclusion='failure')]),
             'REQUIRED_CHECK_FAILED'),
            ('pending', Read(check_runs=[
                _check_run(status='in_progress', conclusion=None)]),
             'REQUIRED_CHECK_PENDING'),
            ('missing', Read(check_runs=[]), 'REQUIRED_CHECK_MISSING'),
            ('check run of another head',
             Read(check_runs=[_check_run(head_sha=OTHER_HEAD)]),
             'REQUIRED_CHECK_MISSING'),
            ('workflow run of another head',
             Read(workflow_run=_workflow_run(head_sha=OTHER_HEAD)),
             'REQUIRED_CHECK_UNKNOWN'),
        )
        for label, read, code in cases:
            with self.subTest(case=label):
                self.assertEqual(_decide([GITHUB_ENTRY], read=read),
                                 _refused(code))

    def test_push_run_under_a_newer_pull_request_run_allows_the_merge(self):
        name = 'tests (shard 1/3)'
        trust = _ci_trust()
        trust['workflows'][0]['code_check'] = name
        push = dict(_check_run(), name=name)
        pull_request = dict(push, id=RUN + 1, check_suite={'id': SUITE + 1})
        events = {SUITE: 'push', SUITE + 1: 'pull_request'}

        def read(path, max_bytes=None):
            if 'check-runs' in path:
                self.assertIn('check_name=tests%20%28shard%201%2F3%29&', path)
                return {'total_count': 2, 'check_runs': [pull_request, push]}
            suite = int(re.search(r'check_suite_id=(\d+)', path).group(1))
            return {'total_count': 1, 'workflow_runs': [dict(
                _workflow_run(), check_suite_id=suite, event=events[suite])]}

        decision = decide_project_merge(
            checks_result=validate_project_checks(
                [dict(GITHUB_ENTRY, github_check=name)], ci_trust=trust),
            ci_trust=trust, repository=REPO, head=HEAD,
            formal_pass=FormalPass(passed=True, head=HEAD),
            merge_kind='automatic', read=read)
        self.assertEqual(decision, ALLOWED)


class LocalCheckTest(unittest.TestCase):
    def test_supplied_local_result_decides_without_any_read(self):
        cases = (
            ('clean exit', _local(), ALLOWED),
            ('non-zero exit', _local(exit_code=1),
             _refused('REQUIRED_CHECK_FAILED')),
            ('time-out', _local(status=STATUS_TIMEOUT, exit_code=None),
             _refused('REQUIRED_CHECK_FAILED')),
        )
        for label, result, expected in cases:
            with self.subTest(case=label):
                read = Read()
                decision = _decide([LOCAL_ENTRY], read=read,
                                   local_results={LOCAL_NAME: result})
                self.assertEqual(decision, expected)
                self.assertEqual(read.paths, [])


class GithubAndLocalCheckTest(unittest.TestCase):
    def test_allowed_only_when_both_pass(self):
        cases = (
            ('both pass', Read(), _local(), ALLOWED),
            ('github fails',
             Read(check_runs=[_check_run(conclusion='failure')]), _local(),
             _refused('REQUIRED_CHECK_FAILED')),
            ('local fails', Read(), _local(exit_code=1),
             _refused('REQUIRED_CHECK_FAILED')),
        )
        for label, read, local, expected in cases:
            with self.subTest(case=label):
                decision = _decide([GITHUB_ENTRY, LOCAL_ENTRY], read=read,
                                   local_results={LOCAL_NAME: local})
                self.assertEqual(decision, expected)


class NoCheckTest(unittest.TestCase):
    ACCEPTANCE = HumanAcceptance(accepted=True, project=REPO, head=HEAD,
                                 authorized=True)

    def _manual(self, **overrides):
        values = dict(merge_kind='manual', scope=SCOPE, reason=REASON,
                      human_acceptance=self.ACCEPTANCE)
        values.update(overrides)
        read = Read()
        decision = _decide([], read=read, **values)
        self.assertEqual(read.paths, [])
        return decision

    def test_automatic_merge_is_refused(self):
        self.assertEqual(self._manual(merge_kind='automatic'),
                         _refused('NOT_TESTED_AUTO_MERGE_FORBIDDEN'))

    def test_manual_merge_needs_scope_reason_and_authorized_acceptance(self):
        self.assertEqual(self._manual(), ALLOWED)
        cases = (
            ('no scope', {'scope': None},
             'CHECK_EVIDENCE_NOT_TESTED_REFUSED'),
            ('no reason', {'reason': None},
             'CHECK_EVIDENCE_NOT_TESTED_REFUSED'),
            ('no acceptance', {'human_acceptance': None},
             'HUMAN_ACCEPTANCE_MISSING'),
            ('unauthorized', {'human_acceptance': HumanAcceptance(
                accepted=True, project=REPO, head=HEAD, authorized=False)},
             'HUMAN_ACCEPTANCE_UNAUTHORIZED'),
            ('another project', {'human_acceptance': HumanAcceptance(
                accepted=True, project=OTHER_REPO, head=HEAD,
                authorized=True)},
             'HUMAN_ACCEPTANCE_PROJECT_MISMATCH'),
            ('another head', {'human_acceptance': HumanAcceptance(
                accepted=True, project=REPO, head=OTHER_HEAD,
                authorized=True)},
             'HUMAN_ACCEPTANCE_HEAD_MISMATCH'),
        )
        for label, overrides, code in cases:
            with self.subTest(case=label):
                self.assertEqual(self._manual(**overrides), _refused(code))


class FormalAnswerTest(unittest.TestCase):
    def test_review_off_still_checks_local_evidence(self):
        for exit_code, expected in (
                (0, ALLOWED), (1, _refused('REQUIRED_CHECK_FAILED'))):
            with self.subTest(exit_code=exit_code):
                decision = decide_project_merge(
                    checks_result=validate_project_checks([LOCAL_ENTRY]),
                    ci_trust=None, repository=REPO, head=HEAD,
                    formal_pass=None, formal_review_required=False,
                    merge_kind='automatic', read=Read(),
                    local_results={LOCAL_NAME: _local(exit_code=exit_code)})
                self.assertEqual(decision, expected)

    def test_formal_answer_not_passed_for_the_head_refuses_passing_checks(self):
        cases = (
            ('missing', None, 'FORMAL_PASS_MISSING'),
            ('not passed', FormalPass(passed=False, head=HEAD),
             'FORMAL_PASS_NOT_PASSED'),
            ('another head', FormalPass(passed=True, head=OTHER_HEAD),
             'FORMAL_PASS_HEAD_MISMATCH'),
        )
        for label, formal_pass, code in cases:
            with self.subTest(case=label):
                decision = _decide([GITHUB_ENTRY, LOCAL_ENTRY],
                                   formal_pass=formal_pass,
                                   local_results={LOCAL_NAME: _local()})
                self.assertEqual(decision, _refused(code))


class RemoteCheckTest(unittest.TestCase):
    def test_remote_check_needs_a_clean_remote_result_of_its_own(self):
        remote = _local(execution_mode='remote')
        missing = _refused('CHECK_EVIDENCE_RESULT_MISSING')
        every = [GITHUB_ENTRY, LOCAL_ENTRY, REMOTE_ENTRY]
        cases = (
            ('clean remote result', [REMOTE_ENTRY],
             {REMOTE_NAME: remote}, ALLOWED),
            ('failed remote result', [REMOTE_ENTRY],
             {REMOTE_NAME: _local(exit_code=1, execution_mode='remote')},
             _refused('REQUIRED_CHECK_FAILED')),
            ('local result in its place', [REMOTE_ENTRY],
             {REMOTE_NAME: _local()}, _refused('REQUIRED_CHECK_UNKNOWN')),
            ('remote result for a local check', [LOCAL_ENTRY],
             {LOCAL_NAME: remote}, _refused('REQUIRED_CHECK_UNKNOWN')),
            ('missing alone', [REMOTE_ENTRY], {}, missing),
            ('missing beside passing checks', every,
             {LOCAL_NAME: _local()}, missing),
            ('all three kinds pass', every,
             {LOCAL_NAME: _local(), REMOTE_NAME: remote}, ALLOWED),
        )
        for label, entries, local_results, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(
                    _decide(entries, local_results=local_results), expected)


class ModuleBoundaryTest(unittest.TestCase):
    def test_module_uses_only_the_existing_modules_and_no_io(self):
        tree = ast.parse(Path(project_merge_gate.__file__).read_text(
            encoding='utf-8'))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add('.' * node.level + (node.module or ''))
        self.assertEqual(imported, {
            'collections.abc', '.check_evidence_assembly',
            '.github_check_plan', '.github_check_reader',
            '.merge_gate_decision',
        })
        names = {node.id for node in ast.walk(tree)
                 if isinstance(node, ast.Name)}
        attributes = {node.attr for node in ast.walk(tree)
                      if isinstance(node, ast.Attribute)}
        for forbidden in ('open', 'exec', 'eval', '__import__', 'os',
                          'subprocess', 'socket', 'environ', 'getenv'):
            with self.subTest(name=forbidden):
                self.assertNotIn(forbidden, names | attributes)

    def test_nothing_in_the_package_imports_the_module(self):
        module_path = Path(project_merge_gate.__file__).resolve()
        importers = set()
        for path in sorted(module_path.parent.rglob('*.py')):
            if path == module_path:
                continue
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ''] + [
                        alias.name for alias in node.names]
                else:
                    continue
                if any(name.split('.')[-1] == 'project_merge_gate'
                       for name in names):
                    importers.add(path.name)
        self.assertEqual(importers, {'project_head_decision.py'})


if __name__ == '__main__':
    unittest.main()

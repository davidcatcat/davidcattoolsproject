"""#2793: CLI review-dispatch test gate checks the private project check record."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from llmtool import (
    project_check_store,
    project_merge_decision,
    review_dispatch,
    task_advance,
    task_completion,
    task_submission_cli,
    trust,
)
from llmtool.cli import parser_for_cli
from llmtool.errors import LLMToolError
from llmtool.project_checks import validate_project_checks

OWNER = '3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e'
TASK = 'a' * 32
OTHER_TASK = '9' * 32
RUN = 'b' * 32
EXECUTOR = '4' * 32
HEAD = 'c' * 40
OTHER_HEAD = 'e' * 40
DIGEST = '1' * 64
OTHER_DIGEST = '2' * 64
PR = 17
PROJECT = 'sample-project'
OTHER_PROJECT = 'other-project'
DETAIL = 'synthetic-detail /fixture/private/location'

REQUIRED = review_dispatch.REVIEW_REMOTE_TEST_REQUIRED
UNREADABLE = review_dispatch.REVIEW_REMOTE_TEST_INPUT_UNREADABLE

LOCAL_UNIT = {'name': 'unit', 'mode': 'local', 'command': ['example-unit']}
LOCAL_LINT = {'name': 'lint', 'mode': 'local', 'command': ['example-lint']}
GITHUB_CI = {'name': 'ci', 'mode': 'github', 'github_check': 'build'}
CI_TRUST = {
    'mode': 'github-hosted',
    'github_actions_app_id': 15368,
    'not_run_checks': [],
    'workflows': [{
        'name': 'example.yml',
        'path': '.github/workflows/example.yml',
        'runner_names': None,
        'runner_labels': ['ubuntu-latest'],
        'code_check': 'build',
        'docs_check': None,
    }],
}


def _passed_github_read(path, max_bytes):
    """GitHub's answer for a passed check of the trusted workflow at HEAD."""
    if 'check-runs' in path:
        answer = {'total_count': 1, 'check_runs': [{
            'id': 7, 'name': 'build', 'head_sha': HEAD,
            'status': 'completed', 'conclusion': 'success',
            'app': {'id': 15368}, 'check_suite': {'id': 9001},
        }]}
    else:
        answer = {'total_count': 1, 'workflow_runs': [{
            'id': 501, 'check_suite_id': 9001, 'head_sha': HEAD,
            'event': 'push', 'path': '.github/workflows/example.yml',
            'repository': {'full_name': 'example/sample'},
            'head_repository': {'full_name': 'example/sample'},
        }]}
    return json.dumps(answer).encode('utf-8')


class _Store:
    """A read-only Task store that remembers attempted writes."""

    def __init__(self, record):
        self.record = record
        self.writes = []

    def get(self, task_id):
        if task_id != self.record.get('task_id'):
            raise LLMToolError(DETAIL)
        return dict(self.record)

    def compare_and_update(self, *args, **kwargs):
        self.writes.append((args, kwargs))

    def update(self, *args, **kwargs):
        self.writes.append((args, kwargs))


def _task_record(project_id=PROJECT, **changes):
    record = {
        'task_id': TASK,
        'run_id': RUN,
        'pm_session_id': 'pm-' + OWNER,
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'claude',
            'write_paths': ['src/app.py'],
        },
        'completion': {
            'executor_task_id': EXECUTOR,
            'evidence': {'common_dir': '/fixture/.git'},
        },
    }
    if project_id is not None:
        record['project_id'] = project_id
    record.update(changes)
    return record


def _project_mode(root, checks, *, key=PROJECT, digest=DIGEST, valid_checks=True):
    declared = (
        validate_project_checks(checks, CI_TRUST) if valid_checks else None
    )
    return task_advance.ProjectMode(
        key,
        'example/sample',
        ['https://github.com/example/sample.git'],
        str(root),
        'main',
        {'pull_request_write': True},
        declared_checks=declared,
        trust_digest=digest,
        ci_trust=CI_TRUST,
    )


def _write_check_record(
    *,
    project=PROJECT,
    task=TASK,
    head=HEAD,
    digest=DIGEST,
    checks=('unit',),
    outcomes=None,
    decision=project_check_store.DECISION_PASSED,
):
    project_check_store.claim_project_check_record(
        project, task, head, digest, list(checks)
    )
    if outcomes is None:
        outcomes = [(name, project_check_store.OUTCOME_PASS, None) for name in checks]
    for name, outcome, refusal in outcomes:
        if outcome == project_check_store.OUTCOME_REFUSED:
            project_check_store.save_project_check_refusal(
                project, task, head, digest, name, refusal
            )
        else:
            project_check_store.save_project_check_outcome(
                project, task, head, digest, name, outcome
            )
    if decision is not None:
        project_check_store.save_project_check_decision(
            project, task, head, digest, decision
        )


def _own_receipt(head=HEAD):
    value = {
        'task_id': TASK,
        'run_id': RUN,
        'executor_task': EXECUTOR,
        'source_sha': head,
        'result': 'PASS',
        'modules': ['test_gate_fixture_alpha'],
        'final': ['OK'],
        'failures': [],
        'ran_total': 1,
        'elapsed_s': 1.0,
    }
    value['receipt_digest'] = hashlib.sha256(
        task_advance._json_bytes(value)
    ).hexdigest()
    return value


class ProjectReviewTestGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        env = patch.dict(os.environ, {
            'HOME': str(self.home),
            'CLAUDE_CODE_SESSION_ID': '',
            'CODEX_THREAD_ID': '',
            trust.PROJECT_ENV: PROJECT,
        })
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)

    def _run_cli(self, record, project, *, registration=None, extra=()):
        args = parser_for_cli().parse_args([
            'task', 'review-dispatch', TASK, '--executor-task', EXECUTOR,
            '--pr', str(PR), '--pm-session', OWNER, *extra,
        ])
        store = _Store(record)
        if registration is None:
            registration = Mock(return_value=SimpleNamespace(result_sha=HEAD))
        github_get = Mock(side_effect=AssertionError('GitHub read'))
        load_project = (
            Mock(side_effect=project) if isinstance(project, Exception)
            else Mock(return_value=project)
        )
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(task_completion, 'read_d6_registration', registration), \
                patch.object(task_completion, '_github_get', github_get), \
                patch.object(task_advance, '_load_project', load_project), \
                patch.object(review_dispatch, 'dispatch_review',
                             return_value={'state': 'DISPATCHED'}) as dispatch, \
                redirect_stdout(output), redirect_stderr(errors):
            code = task_submission_cli.run_task_review_dispatch(args, store=store)
        self.assertEqual(store.writes, [])
        self.assertEqual(errors.getvalue(), '')
        github_get.assert_not_called()
        return SimpleNamespace(
            code=code, output=output.getvalue(), dispatch=dispatch,
            load_project=load_project,
        )

    def _gate_refusal(self, record, project, *, registration=None, version=1):
        if registration is None:
            registration = Mock(return_value=SimpleNamespace(result_sha=HEAD))
        github_get = Mock(side_effect=AssertionError('GitHub read'))
        load_project = (
            Mock(side_effect=project) if isinstance(project, Exception)
            else Mock(return_value=project)
        )
        with patch.object(task_completion, 'read_d6_registration', registration), \
                patch.object(task_completion, '_github_get', github_get), \
                patch.object(task_advance, '_load_project', load_project):
            refusal = review_dispatch.cli_test_gate_refusal(
                store=_Store(record), task_id=TASK, executor_task=EXECUTOR,
                pr_number=PR, version=version,
            )
        github_get.assert_not_called()
        return refusal

    def _assert_cli_refused(self, run, code):
        self.assertEqual(run.code, 1)
        run.dispatch.assert_not_called()
        lines = run.output.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {
            'task_id': TASK, 'step': 'REFUSED', 'result': None,
            'next': 'REFUSED', 'codes': [code], 'acked': [],
        })

    def test_allowed_start_when_declared_checks_passed_at_exact_commit(self):
        _write_check_record(checks=('lint', 'unit'))
        project = _project_mode(self.home, [LOCAL_LINT, LOCAL_UNIT, GITHUB_CI])
        with patch.object(project_merge_decision, '_github_read',
                          return_value=_passed_github_read):
            run = self._run_cli(_task_record(), project, extra=('--version', '91'))
        self.assertIsNone(run.code)
        run.dispatch.assert_called_once_with(
            store=unittest.mock.ANY, task_id=TASK, executor_task=EXECUTOR,
            pr_number=PR, version=91, reviewer=None,
        )
        self.assertEqual(json.loads(run.output), {'state': 'DISPATCHED'})

    def test_refused_without_checks_or_with_github_checks_only(self):
        _write_check_record(checks=('unit',))
        for checks in ([], [GITHUB_CI]):
            with self.subTest(checks=checks):
                project = _project_mode(self.home, checks)
                run = self._run_cli(_task_record(), project)
                self._assert_cli_refused(run, REQUIRED)

    def test_refused_for_missing_incomplete_failed_or_mismatched_records(self):
        project = _project_mode(self.home, [LOCAL_LINT, LOCAL_UNIT])
        with self.subTest('missing record'):
            self._assert_cli_refused(self._run_cli(_task_record(), project), REQUIRED)

        cases = (
            ('incomplete record', dict(checks=('lint', 'unit'), outcomes=[], decision=None)),
            ('not finished record', dict(
                checks=('lint', 'unit'),
                outcomes=[
                    ('lint', project_check_store.OUTCOME_PASS, None),
                    ('unit', project_check_store.OUTCOME_NOT_FINISHED, None),
                ],
                decision=project_check_store.DECISION_NOT_FINISHED,
            )),
            ('failed record', dict(
                checks=('lint', 'unit'),
                outcomes=[
                    ('lint', project_check_store.OUTCOME_PASS, None),
                    ('unit', project_check_store.OUTCOME_FAIL, None),
                ],
                decision=project_check_store.DECISION_FAILED,
            )),
            ('refused record', dict(
                checks=('lint', 'unit'),
                outcomes=[('lint', project_check_store.OUTCOME_REFUSED, 'CHECK_REFUSED')],
                decision=project_check_store.DECISION_REFUSED,
            )),
            ('wrong check order', dict(checks=('unit', 'lint'))),
            ('other check name', dict(checks=('lint', 'other'))),
            ('missing second check', dict(checks=('lint',))),
            ('other trust digest', dict(checks=('lint', 'unit'), digest=OTHER_DIGEST)),
            ('other commit head', dict(checks=('lint', 'unit'), head=OTHER_HEAD)),
            ('other task id', dict(checks=('lint', 'unit'), task=OTHER_TASK)),
        )
        for label, kwargs in cases:
            with self.subTest(label):
                with tempfile.TemporaryDirectory() as sub_home:
                    resolved = Path(sub_home).resolve()
                    with patch.dict(os.environ, {'HOME': str(resolved)}):
                        os.environ.pop('XDG_CONFIG_HOME', None)
                        os.environ.pop('XDG_STATE_HOME', None)
                        _write_check_record(**kwargs)
                        run = self._run_cli(_task_record(), project)
                        self._assert_cli_refused(run, REQUIRED)

    def test_refused_when_task_and_selected_project_disagree(self):
        _write_check_record(checks=('unit',))
        project = _project_mode(self.home, [LOCAL_UNIT])
        with self.subTest('task names another project'):
            run = self._run_cli(_task_record(project_id=OTHER_PROJECT), project)
            self._assert_cli_refused(run, REQUIRED)
            run.load_project.assert_not_called()

        with self.subTest('task names no project while project selected'):
            run = self._run_cli(_task_record(project_id=None), project)
            self._assert_cli_refused(run, REQUIRED)
            run.load_project.assert_not_called()

        with self.subTest('no project selected while task names project'):
            os.environ.pop(trust.PROJECT_ENV, None)
            run = self._run_cli(_task_record(project_id=PROJECT), project)
            self._assert_cli_refused(run, REQUIRED)
            run.load_project.assert_not_called()

    def test_unreadable_project_or_record_refuses_input_unreadable(self):
        project = _project_mode(self.home, [LOCAL_UNIT])
        with self.subTest('project load raises trust error'):
            run = self._run_cli(_task_record(), trust.TrustError('TRUST_MISSING'))
            self._assert_cli_refused(run, UNREADABLE)

        with self.subTest('project selection unavailable'):
            run = self._run_cli(
                _task_record(),
                task_advance._ProjectModeRefused(task_advance.PROJECT_SELECTION_UNAVAILABLE),
            )
            self._assert_cli_refused(run, UNREADABLE)

        with self.subTest('project declared checks invalid'):
            invalid_project = _project_mode(self.home, [LOCAL_UNIT], valid_checks=False)
            run = self._run_cli(_task_record(), invalid_project)
            self._assert_cli_refused(run, UNREADABLE)

        with self.subTest('record file malformed'):
            path = project_check_store.project_check_record_path(
                PROJECT, TASK, HEAD, DIGEST
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            for parent in (
                self.home / '.config',
                self.home / '.config' / 'llmtool',
                path.parent.parent.parent.parent.parent,
                path.parent.parent.parent.parent,
                path.parent.parent.parent,
                path.parent.parent,
                path.parent,
            ):
                parent.chmod(0o700)
            path.write_text('{not-json', encoding='utf-8')
            path.chmod(0o600)
            run = self._run_cli(_task_record(), project)
            self._assert_cli_refused(run, UNREADABLE)

        with self.subTest('store read raises'):
            with patch.object(
                project_check_store, 'load_project_check_record',
                side_effect=project_check_store.ProjectCheckStoreError(
                    project_check_store.PROJECT_CHECK_UNREADABLE
                ),
            ):
                self.assertEqual(self._gate_refusal(_task_record(), project), UNREADABLE)

    def test_bound_verdict_replay_stays_allowed_without_check_record(self):
        claim = {
            'executor_task': EXECUTOR,
            'pr': PR,
            'head_sha': HEAD,
            'version': 1,
            'state': 'COMPLETED',
            'review_result': {'verdict': 'FAIL'},
        }
        project = _project_mode(self.home, [LOCAL_UNIT])
        run = self._run_cli(_task_record(review_dispatch_claim=[claim]), project)
        self.assertIsNone(run.code)
        run.dispatch.assert_called_once()
        run.load_project.assert_not_called()

    def test_own_repository_task_answers_as_before(self):
        os.environ.pop(trust.PROJECT_ENV, None)
        own_record = _task_record(
            project_id=None,
            remote_test_receipts=[_own_receipt()],
            remote_test_outcomes=[],
        )
        own_record['developer']['write_paths'] = [
            'tools/llmtool/tests/test_gate_fixture_alpha.py'
        ]
        github = Mock(side_effect=lambda path: (
            {'number': PR, 'head': {'sha': HEAD}, 'state': 'open',
             'merged': False, 'changed_files': 1}
            if path == f'pulls/{PR}'
            else [{'filename': 'tools/llmtool/llmtool/gate_fixture.py', 'status': 'modified'}]
            if path == f'pulls/{PR}/files?per_page=100'
            else {'truncated': False, 'tree': []}
        ))
        registration = Mock(return_value=SimpleNamespace(result_sha=HEAD))
        with patch.object(task_completion, 'read_d6_registration', registration), \
                patch.object(task_completion, '_github_get', github):
            self.assertIsNone(
                review_dispatch.cli_test_gate_refusal(
                    store=_Store(own_record), task_id=TASK,
                    executor_task=EXECUTOR, pr_number=PR, version=1,
                )
            )
            no_evidence = dict(own_record, remote_test_receipts=[])
            self.assertEqual(
                review_dispatch.cli_test_gate_refusal(
                    store=_Store(no_evidence), task_id=TASK,
                    executor_task=EXECUTOR, pr_number=PR, version=1,
                ),
                REQUIRED,
            )


if __name__ == '__main__':
    unittest.main()

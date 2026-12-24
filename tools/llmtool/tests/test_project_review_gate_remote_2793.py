"""#2793: the CLI review-dispatch test gate reads local and remote records separately."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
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
RUN = 'b' * 32
EXECUTOR = '4' * 32
HEAD = 'c' * 40
OTHER_HEAD = 'e' * 40
DIGEST = '1' * 64
OTHER_DIGEST = '2' * 64
PR = 17
PROJECT = 'sample-project'
OTHER_PROJECT = 'other-project'
TASK_OTHER = '9' * 32
DETAIL = 'synthetic-detail /fixture/private/location'

REQUIRED = review_dispatch.REVIEW_REMOTE_TEST_REQUIRED
UNREADABLE = review_dispatch.REVIEW_REMOTE_TEST_INPUT_UNREADABLE

LOCAL_LINT = {'name': 'lint', 'mode': 'local', 'command': ['example-lint']}
LOCAL_UNIT = {'name': 'unit', 'mode': 'local', 'command': ['example-unit']}
REMOTE_BUILD = {'name': 'remote-build', 'mode': 'remote', 'command': ['example-build']}
REMOTE_DEVICE = {'name': 'remote-device', 'mode': 'remote', 'command': ['example-device']}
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


def _task_record(task_id=TASK, project_id=PROJECT):
    record = {
        'task_id': task_id,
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
    return record


def _project_mode(root, checks, *, key=PROJECT, digest=DIGEST):
    return task_advance.ProjectMode(
        key,
        'example/sample',
        ['https://github.com/example/sample.git'],
        str(root),
        'main',
        {'pull_request_write': True},
        declared_checks=validate_project_checks(checks, CI_TRUST),
        trust_digest=digest,
        ci_trust=CI_TRUST,
    )


def _write_local_record(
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
        outcomes = [
            (name, project_check_store.OUTCOME_PASS, None) for name in checks
        ]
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


def _write_remote_record(
    *,
    project=PROJECT,
    task=TASK,
    head=HEAD,
    digest=DIGEST,
    checks=('remote-build',),
    outcomes=None,
    decision=project_check_store.DECISION_PASSED,
):
    project_check_store.claim_project_remote_check_record(
        project, task, head, digest, list(checks)
    )
    if outcomes is None:
        outcomes = [
            (name, project_check_store.OUTCOME_PASS, None) for name in checks
        ]
    for name, outcome, refusal in outcomes:
        if outcome == project_check_store.OUTCOME_REFUSED:
            project_check_store.save_project_remote_check_refusal(
                project, task, head, digest, name, refusal
            )
        else:
            project_check_store.save_project_remote_check_outcome(
                project, task, head, digest, name, outcome
            )
    if decision is not None:
        project_check_store.save_project_remote_check_decision(
            project, task, head, digest, decision
        )


class ProjectReviewGateRemoteTests(unittest.TestCase):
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

    def _run_cli(self, record, project, *, extra=()):
        args = parser_for_cli().parse_args([
            'task', 'review-dispatch', record['task_id'], '--executor-task',
            EXECUTOR, '--pr', str(PR), '--pm-session', OWNER, *extra,
        ])
        store = _Store(record)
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
            store=store, github_get=github_get, load_project=load_project,
        )

    def _assert_allowed(self, run, task_id=TASK):
        self.assertIsNone(run.code)
        run.dispatch.assert_called_once_with(
            store=unittest.mock.ANY, task_id=task_id, executor_task=EXECUTOR,
            pr_number=PR, version=1, reviewer=None,
        )
        self.assertEqual(json.loads(run.output), {'state': 'DISPATCHED'})

    def _assert_refused(self, run, code, task_id=TASK):
        self.assertEqual(run.code, 1)
        run.dispatch.assert_not_called()
        lines = run.output.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {
            'task_id': task_id, 'step': 'REFUSED', 'result': None,
            'next': 'REFUSED', 'codes': [code], 'acked': [],
        })

    def _place_record_file(self, path, raw):
        path.parent.mkdir(parents=True, exist_ok=True)
        current = path.parent
        while current != self.home:
            current.chmod(0o700)
            current = current.parent
        path.write_bytes(raw)
        path.chmod(0o600)

    def test_remote_checks_only_allowed_with_passing_remote_record(self):
        _write_remote_record(checks=('remote-build',))
        project = _project_mode(self.home, [REMOTE_BUILD])
        local_path = project_check_store.project_check_record_path(
            PROJECT, TASK, HEAD, DIGEST
        )
        self.assertFalse(local_path.exists())
        run = self._run_cli(_task_record(), project)
        self._assert_allowed(run)
        run.load_project.assert_called_once_with(PROJECT)
        self.assertFalse(local_path.exists())

    def test_local_and_remote_checks_allowed_in_declaration_order(self):
        _write_local_record(checks=('lint', 'unit'))
        _write_remote_record(checks=('remote-build', 'remote-device'))
        project = _project_mode(self.home, [
            LOCAL_LINT, GITHUB_CI, REMOTE_BUILD, LOCAL_UNIT, REMOTE_DEVICE,
        ])
        with patch.object(project_merge_decision, '_github_read',
                          return_value=_passed_github_read):
            run = self._run_cli(_task_record(), project)
        self._assert_allowed(run)
        run.load_project.assert_called_once_with(PROJECT)

    def test_local_checks_only_allowed_with_passing_local_record(self):
        _write_local_record(checks=('unit',))
        project = _project_mode(self.home, [LOCAL_UNIT])
        run = self._run_cli(_task_record(), project)
        self._assert_allowed(run)

    def test_missing_incomplete_or_failed_records_refuse_required(self):
        both = [LOCAL_UNIT, REMOTE_BUILD]
        local_only = [LOCAL_UNIT]
        remote_only = [REMOTE_BUILD]

        def missing_local(task):
            _write_remote_record(task=task, checks=('remote-build',))

        def missing_remote(task):
            _write_local_record(task=task, checks=('unit',))

        def no_records(task):
            return None

        def claimed_local_only(task):
            _write_local_record(task=task, checks=('unit',), outcomes=(), decision=None)

        def claimed_remote_only(task):
            _write_remote_record(
                task=task, checks=('remote-build',), outcomes=(), decision=None
            )

        def local_pass_without_decision(task):
            _write_local_record(task=task, checks=('unit',), decision=None)

        def remote_pass_without_decision(task):
            _write_remote_record(
                task=task, checks=('remote-build',), decision=None
            )

        def failed_local(task):
            _write_local_record(
                task=task, checks=('unit',),
                outcomes=[('unit', project_check_store.OUTCOME_FAIL, None)],
                decision=project_check_store.DECISION_FAILED,
            )

        def failed_remote(task):
            _write_remote_record(
                task=task, checks=('remote-build',),
                outcomes=[('remote-build', project_check_store.OUTCOME_FAIL, None)],
                decision=project_check_store.DECISION_FAILED,
            )

        def refused_remote(task):
            _write_remote_record(
                task=task, checks=('remote-build',),
                outcomes=[(
                    'remote-build', project_check_store.OUTCOME_REFUSED,
                    'CHECK_REFUSED',
                )],
                decision=project_check_store.DECISION_REFUSED,
            )

        def unfinished_local(task):
            _write_local_record(
                task=task, checks=('unit',),
                outcomes=[(
                    'unit', project_check_store.OUTCOME_NOT_FINISHED, None,
                )],
                decision=project_check_store.DECISION_NOT_FINISHED,
            )

        cases = (
            ('missing local record', both, missing_local),
            ('missing remote record', both, missing_remote),
            ('missing remote record remote only', remote_only, no_records),
            ('incomplete local record', local_only, claimed_local_only),
            ('incomplete remote record', remote_only, claimed_remote_only),
            ('local pass without decision', local_only, local_pass_without_decision),
            ('remote pass without decision', remote_only, remote_pass_without_decision),
            ('failed local record', both, failed_local),
            ('failed remote record', both, failed_remote),
            ('refused remote record', remote_only, refused_remote),
            ('unfinished local record', local_only, unfinished_local),
        )
        for index, (label, checks, setup) in enumerate(cases, 1):
            with self.subTest(label):
                task = '%032x' % index
                setup(task)
                project = _project_mode(self.home, checks, key=PROJECT)
                run = self._run_cli(_task_record(task_id=task), project)
                self._assert_refused(run, REQUIRED, task_id=task)

    def test_foreign_or_misordered_records_refuse_required(self):
        def reversed_remote(task):
            _write_remote_record(
                task=task, checks=('remote-device', 'remote-build')
            )

        def wrong_remote_name(task):
            _write_remote_record(task=task, checks=('remote-other',))

        def missing_remote_check(task):
            _write_remote_record(task=task, checks=('remote-build',))

        def local_record_holds_remote(task):
            _write_local_record(task=task, checks=('unit', 'remote-build'))
            _write_remote_record(task=task, checks=('remote-build',))

        def remote_record_holds_local(task):
            _write_local_record(task=task, checks=('unit',))
            _write_remote_record(task=task, checks=('remote-build', 'unit'))

        def local_record_without_local_declared(task):
            _write_local_record(task=task, checks=('unit',))
            _write_remote_record(task=task, checks=('remote-build',))

        def remote_record_other_project(task):
            _write_remote_record(
                project=OTHER_PROJECT, task=task, checks=('remote-build',)
            )

        def remote_record_other_task(task):
            _write_remote_record(
                task=TASK_OTHER, checks=('remote-build',)
            )

        def remote_record_other_head(task):
            _write_remote_record(
                task=task, head=OTHER_HEAD, checks=('remote-build',)
            )

        def remote_record_other_digest(task):
            _write_remote_record(
                task=task, digest=OTHER_DIGEST, checks=('remote-build',)
            )

        cases = (
            ('remote record reversed order', [REMOTE_BUILD, REMOTE_DEVICE],
             reversed_remote),
            ('remote record wrong name', [REMOTE_BUILD], wrong_remote_name),
            ('remote record missing check', [REMOTE_BUILD, REMOTE_DEVICE],
             missing_remote_check),
            ('local record holds remote name', [LOCAL_UNIT, REMOTE_BUILD],
             local_record_holds_remote),
            ('remote record holds local name', [LOCAL_UNIT, REMOTE_BUILD],
             remote_record_holds_local),
            ('local record without local declared', [REMOTE_BUILD],
             local_record_without_local_declared),
            ('remote record other project', [REMOTE_BUILD],
             remote_record_other_project),
            ('remote record other task', [REMOTE_BUILD],
             remote_record_other_task),
            ('remote record other head', [REMOTE_BUILD],
             remote_record_other_head),
            ('remote record other digest', [REMOTE_BUILD],
             remote_record_other_digest),
        )
        for index, (label, checks, setup) in enumerate(cases, 101):
            with self.subTest(label):
                task = '%032x' % index
                setup(task)
                project = _project_mode(self.home, checks)
                run = self._run_cli(_task_record(task_id=task), project)
                self._assert_refused(run, REQUIRED, task_id=task)

        with self.subTest('remote record file names another project'):
            task = '%032x' % 201
            _write_remote_record(task=task, checks=('remote-build',))
            path = project_check_store.project_remote_check_record_path(
                PROJECT, task, HEAD, DIGEST
            )
            data = json.loads(path.read_text(encoding='utf-8'))
            data['project'] = OTHER_PROJECT
            path.write_text(json.dumps(data), encoding='utf-8')
            path.chmod(0o600)
            project = _project_mode(self.home, [REMOTE_BUILD])
            run = self._run_cli(_task_record(task_id=task), project)
            self._assert_refused(run, REQUIRED, task_id=task)

    def test_unreadable_records_refuse_input_unreadable(self):
        with self.subTest('malformed local record file'):
            task = '%032x' % 301
            path = project_check_store.project_check_record_path(
                PROJECT, task, HEAD, DIGEST
            )
            self._place_record_file(path, b'{not-json')
            project = _project_mode(self.home, [LOCAL_UNIT])
            run = self._run_cli(_task_record(task_id=task), project)
            self._assert_refused(run, UNREADABLE, task_id=task)

        with self.subTest('malformed remote record file'):
            task = '%032x' % 302
            path = project_check_store.project_remote_check_record_path(
                PROJECT, task, HEAD, DIGEST
            )
            self._place_record_file(path, b'{not-json')
            project = _project_mode(self.home, [REMOTE_BUILD])
            run = self._run_cli(_task_record(task_id=task), project)
            self._assert_refused(run, UNREADABLE, task_id=task)

        with self.subTest('local record load raises'):
            task = '%032x' % 303
            project = _project_mode(self.home, [LOCAL_UNIT])
            with patch.object(
                project_check_store,
                'load_project_check_record',
                side_effect=project_check_store.ProjectCheckStoreError(
                    project_check_store.PROJECT_CHECK_UNREADABLE
                ),
            ):
                run = self._run_cli(_task_record(task_id=task), project)
            self._assert_refused(run, UNREADABLE, task_id=task)

        with self.subTest('remote record load raises'):
            task = '%032x' % 304
            project = _project_mode(self.home, [REMOTE_BUILD])
            with patch.object(
                project_check_store,
                'load_project_remote_check_record',
                side_effect=project_check_store.ProjectCheckStoreError(
                    project_check_store.PROJECT_CHECK_UNREADABLE
                ),
            ):
                run = self._run_cli(_task_record(task_id=task), project)
            self._assert_refused(run, UNREADABLE, task_id=task)

    def test_github_only_or_no_checks_still_refuse_required(self):
        for index, checks in enumerate(([], [GITHUB_CI]), 401):
            with self.subTest(checks=checks):
                task = '%032x' % index
                _write_local_record(task=task, checks=('unit',))
                _write_remote_record(task=task, checks=('remote-build',))
                project = _project_mode(self.home, checks)
                run = self._run_cli(_task_record(task_id=task), project)
                self._assert_refused(run, REQUIRED, task_id=task)


if __name__ == '__main__':
    unittest.main()

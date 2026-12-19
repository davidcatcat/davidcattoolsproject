"""Issue #3662 item 2: hosted test workflow disabled detection and immediate stop."""

import contextlib
import copy
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import active_pm_inbox
from llmtool import github_identity
from llmtool import merge_train_store
from llmtool import remote_test
from llmtool import selfdev_test_backend
from llmtool import settings_migration
from llmtool import task_advance
from llmtool import task_submission_cli
from llmtool.task_store import TaskStore, _json_bytes, external_action_refusal
from llmtool.task_submission_cli import _record

import review_trust_fixture

try:
    from test_selfdev_test_backend_3560 import HOSTED_PLACE, write_place_setting
except ImportError:
    from tests.test_selfdev_test_backend_3560 import HOSTED_PLACE, write_place_setting


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


SHA = 'a' * 40
MAIN_SHA = 'e' * 40
TASK_ID = '1' * 32
RUN_ID = '2' * 32
PM_SESSION_ID = 'pm-' + '3' * 32
REF = 'refs/pull/123/head'
MODULES = ['test_hosted_workflow_disabled_3662']
EXECUTOR_TASK = 'd6-task'
PR_NUMBER = 17


def _make_task_record():
    request = 'Bounded hosted workflow disabled test task.'
    request_sha = hashlib.sha256(request.encode()).hexdigest()
    task = _record(
        TASK_ID, RUN_ID, PM_SESSION_ID, 'pm-profile', request,
        state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
        backend='NO_NATIVE_SESSION_ID_EXPOSED', request_sha=request_sha)
    task.update(
        pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                          'base_url': None},
        response='PM returned a bounded task.', error_code=None,
        pm_assignment={'schema_version': 1, 'route': 'codex', 'risk': 'LOW',
                       'goal': 'Produce a proposal diff.',
                       'acceptance': ['the proposal is recorded']},
    )
    return task


def _make_run(run_id, nonce):
    return {
        'id': run_id,
        'display_title': remote_test._HOSTED_TITLE_PREFIX + nonce,
        'head_branch': 'main',
        'path': remote_test._HOSTED_WORKFLOW_PATH,
        'actor': {'login': remote_test._hosted_actors()[0]},
        'triggering_actor': {'login': remote_test._hosted_actors()[0]},
    }


def _base_advance_record(**changes):
    record = {
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'pm_session_id': PM_SESSION_ID,
        'record_sha256': 'f' * 64,
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'read_paths': ['tools/llmtool/tests/test_hosted_workflow_disabled_3662.py'],
            'write_paths': [],
        },
        'completion': {
            'executor_task_id': EXECUTOR_TASK,
            'state': 'WAITING_REVIEW',
            'evidence': {
                'common_dir': '/repo/.git',
                'result': {'result_head': SHA},
            },
        },
        'review_dispatch_claim': [],
        'review_repair_claims': [],
        'completion_events': [],
        'remote_test_receipts': [],
        'remote_test_outcomes': [],
        'published_pr': {'pr': PR_NUMBER, 'head_sha': SHA},
    }
    record.update(changes)
    return record


def _d6():
    return {
        'root': '/repo/task',
        'task_id': EXECUTOR_TASK,
        'result_head': SHA,
        'recorded_result_head': SHA,
        'registered_result_head': SHA,
        'dirty': False,
    }


def _github():
    runs = [{'id': 1, 'head_sha': SHA, 'name': 'check (Linux 3.14)',
             'status': 'completed', 'conclusion': 'success'}]
    pr = {
        'number': PR_NUMBER,
        'head': {'sha': SHA},
        'state': 'open',
        'merged': False,
        'mergeable': True,
        'labels': [],
    }

    def get(path):
        if path == 'branches/main':
            return {'commit': {'sha': MAIN_SHA}}
        if path.startswith('compare/'):
            return {'status': 'ahead'}
        if path.startswith('commits/'):
            return {'total_count': len(runs), 'check_runs': copy.deepcopy(runs)}
        if path.endswith('/files?per_page=100'):
            return [{'filename': 'tools/llmtool/llmtool/remote_test_part4.py'}]
        if path.startswith('issues/'):
            return []
        if path == f'pulls/{PR_NUMBER}':
            return copy.deepcopy(pr)
        return []

    return get


def _outcome(code, *, result='UNAVAILABLE', sha=SHA, at=None):
    item = {'executor_task': EXECUTOR_TASK, 'sha': sha, 'result': result, 'code': code}
    if at is not None:
        item['at'] = at
    return item


def _receipt(result_value, **changes):
    value = {
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'executor_task': EXECUTOR_TASK,
        'source_sha': SHA,
        'result': result_value,
        'modules': MODULES,
        'ran_total': len(MODULES),
        'elapsed_s': 1.0,
    }
    if result_value == 'PASS':
        value['exit_code'] = 0
        value['failures'] = []
        value['final'] = [f'{m} ... OK' for m in MODULES]
    elif result_value == 'FAIL':
        value['exit_code'] = 1
        value['failures'] = list(MODULES)
        value['final'] = ['FAILED (failures=1)']
    value.update(changes)
    value['receipt_digest'] = hashlib.sha256(_json_bytes(value)).hexdigest()
    return value


class _FakeStore:
    def __init__(self, record):
        self.record = copy.deepcopy(record)

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return self.record

    def task_ids(self):
        return [self.record['task_id']]

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        code = external_action_refusal(self.record)
        if code is not None:
            error = RuntimeError(code)
            error.task_store_error_code = code
            raise error

    def record_published_pr(self, _task_id, pr, head_sha):
        self.record['published_pr'] = {'pr': pr, 'head_sha': head_sha}
        return self.record['published_pr']

    def append_remote_test_receipt(self, _task_id, receipt):
        self.record['remote_test_receipts'].append(receipt)
        return receipt

    def append_remote_test_outcome(self, _task_id, outcome):
        counter = len(self.record['remote_test_outcomes'])
        self.record['remote_test_outcomes'].append(outcome)
        return {'outcome': outcome, 'counter': counter, 'created': True}

    def record_completion_event(self, task_id, **event):
        saved = dict(event, task_id=task_id, pm_session_id=self.record['pm_session_id'],
                     state='PENDING')
        self.record['completion_events'].append(saved)
        return {'event': saved, 'created': True}


def _write_config(tmp, backend):
    """#4203: the place in the deployment setting (EC2: the default), in a new
    directory under tmp; the old test backend file is not written."""
    return write_place_setting(tempfile.mkdtemp(dir=tmp), backend)


def _run_advance(store, *, config_path, remote_test_fn=None):
    runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')
    if remote_test_fn is None:
        remote_test_fn = AssertionError('no exact-head test may start here')
    with patch.object(selfdev_test_backend, 'default_config_path', return_value=config_path), \
         patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(merge_train_store, 'find_by_pr', return_value=None), \
         patch.object(active_pm_inbox, 'ack', return_value={'acknowledged_now': True}), \
         patch.object(task_submission_cli, 'run_task_remote_test', side_effect=remote_test_fn), \
         redirect_stdout(io.StringIO()):
        return task_advance.advance(
            task_id=TASK_ID,
            store=store,
            pr_number=PR_NUMBER,
            cwd='/repo/task',
            github_get=_github(),
            publish_git_runner=runner,
            publish_gh_runner=runner,
            merge_gh_runner=runner,
        )


class HostedWorkflowDisabledDispatchTests(unittest.TestCase):
    def setUp(self):
        github_identity.set_test_login_seam("fixture-owner", "fixture-ai")
        self.addCleanup(github_identity.clear_test_login_seam)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = TaskStore(Path(self.temp_dir.name).resolve() / 'tasks')
        self.task = self.store.create(_make_task_record())

    def test_disabled_workflow_makes_no_dispatch_and_records_outcome(self):
        for state in ('disabled_manually', 'disabled_inactivity', 'disabled_fork', 'deleted'):
            with self.subTest(state=state):
                store = TaskStore(Path(self.temp_dir.name).resolve() / f'tasks-{state}')
                task = store.create(_make_task_record())
                get_paths = []
                post_calls = []

                def fake_get(path):
                    get_paths.append(path)
                    if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                        return {'state': state}
                    raise AssertionError(f'unexpected GET path: {path}')

                def fake_post(path, body):
                    post_calls.append((path, body))
                    raise AssertionError('POST must not be called when workflow is disabled')

                base_time = datetime(2026, 12, 8, 5, 0, 0, tzinfo=timezone.utc)
                outcome = remote_test._run_hosted(
                    store, TASK_ID, task,
                    executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                    get=fake_get, post=fake_post, now=base_time,
                )

                self.assertEqual(get_paths, [remote_test._HOSTED_WORKFLOW_API_PATH])
                self.assertEqual(post_calls, [])
                self.assertEqual(outcome['result'], 'UNAVAILABLE')
                self.assertEqual(outcome['code'], remote_test.HOSTED_WORKFLOW_DISABLED)

                stored = store.get(TASK_ID)
                self.assertEqual(stored.get('remote_test_dispatches', []), [])
                outcomes = stored.get('remote_test_outcomes', [])
                self.assertEqual(len(outcomes), 1)
                self.assertEqual(outcomes[0]['code'], remote_test.HOSTED_WORKFLOW_DISABLED)
                self.assertEqual(outcomes[0]['result'], 'UNAVAILABLE')
                self.assertEqual(
                    selfdev_test_backend.attempt_backend(outcomes[0]),
                    selfdev_test_backend.BACKEND_GITHUB_HOSTED,
                )

    def test_later_attempt_after_workflow_active_dispatches_normally(self):
        workflow_state = {'state': 'disabled_manually'}
        post_calls = []

        def fake_get(path):
            if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                return dict(workflow_state)
            stored = self.store.get(TASK_ID)
            nonce = stored['remote_test_dispatches'][0]['nonce']
            return {'workflow_runs': [_make_run(54321, nonce)]}

        def fake_post(path, body):
            post_calls.append((path, body))
            return 'DISPATCHED'

        base_time = datetime(2026, 12, 8, 5, 0, 0, tzinfo=timezone.utc)
        first = remote_test._run_hosted(
            self.store, TASK_ID, self.task,
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=fake_post, now=base_time,
        )
        self.assertEqual(first['code'], remote_test.HOSTED_WORKFLOW_DISABLED)
        self.assertEqual(post_calls, [])
        self.assertEqual(self.store.get(TASK_ID).get('remote_test_dispatches', []), [])

        # Workflow is re-enabled on GitHub.
        workflow_state['state'] = 'active'
        self.task = self.store.get(TASK_ID)
        tag, run_obj, nonce = remote_test._hosted_start(
            self.store, TASK_ID, self.task,
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=fake_get, post=fake_post, now=base_time,
        )
        self.assertEqual(tag, 'RUN')
        self.assertEqual(run_obj['id'], 54321)
        self.assertEqual(len(post_calls), 1)
        self.assertEqual(post_calls[0][0], remote_test._HOSTED_DISPATCH_PATH)
        dispatches = self.store.get(TASK_ID)['remote_test_dispatches']
        self.assertEqual(len(dispatches), 1)
        self.assertEqual(dispatches[0]['nonce'], nonce)
        self.assertEqual(dispatches[0]['state'], 'RUN_FOUND')

    def test_unreadable_workflow_state_keeps_current_behaviour(self):
        unreadable_responses = [
            OSError('GitHub unreachable'),
            None,
            [],
            'disabled',
            {},
            {'state': None},
            {'state': ''},
            {'state': '   '},
            {'state': 123},
        ]
        for idx, response in enumerate(unreadable_responses):
            with self.subTest(idx=idx, response=response):
                store = TaskStore(Path(self.temp_dir.name).resolve() / f'tasks-unreadable-{idx}')
                task = store.create(_make_task_record())
                post_calls = []

                def fake_post(path, body):
                    post_calls.append((path, body))
                    return 'DISPATCHED'

                def fake_get(path):
                    if path == remote_test._HOSTED_WORKFLOW_API_PATH:
                        if isinstance(response, Exception):
                            raise response
                        return response
                    stored = store.get(TASK_ID)
                    nonce = stored['remote_test_dispatches'][0]['nonce']
                    return {'workflow_runs': [_make_run(9000 + idx, nonce)]}

                tag, run_obj, _nonce = remote_test._hosted_start(
                    store, TASK_ID, task,
                    executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                    get=fake_get, post=fake_post,
                )
                self.assertEqual(tag, 'RUN')
                self.assertEqual(run_obj['id'], 9000 + idx)
                self.assertEqual(len(post_calls), 1)
                self.assertEqual(post_calls[0][0], remote_test._HOSTED_DISPATCH_PATH)


class HostedWorkflowDisabledAdvanceTests(unittest.TestCase):
    def setUp(self):
        github_identity.set_test_login_seam("fixture-owner", "fixture-ai")
        self.addCleanup(github_identity.clear_test_login_seam)

    def assert_disabled_message(self, message):
        self.assertIsInstance(message, str)
        # #4203: hosted is chosen in the deployment setting, so the message
        # names its hosted place, whose workflow is the hosted workflow.
        self.assertIn(HOSTED_PLACE, message)
        self.assertEqual(settings_migration.WORKFLOW, remote_test._HOSTED_WORKFLOW_PATH)
        self.assertIn('disabled', message.lower())
        self.assertIn('Owner', message)

    def test_advance_stops_at_first_occurrence_with_workflow_and_owner_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'github-hosted')
            store = _FakeStore(_base_advance_record())

            def fake_remote_test(args, *, store):
                outcome = _outcome(remote_test.HOSTED_WORKFLOW_DISABLED, sha=args.sha)
                store.append_remote_test_outcome(args.task_id, outcome)
                return {'result': 'UNAVAILABLE', 'code': remote_test.HOSTED_WORKFLOW_DISABLED}

            res1 = _run_advance(store, config_path=cfg, remote_test_fn=fake_remote_test)
            self.assertEqual(res1['step'], 'RUN_REMOTE_TEST')
            self.assertEqual(res1['codes'], [remote_test.HOSTED_WORKFLOW_DISABLED])
            self.assertEqual(res1['result']['backend'], 'github-hosted')
            self.assert_disabled_message(res1['result'].get('message'))
            self.assertEqual(res1['next'], res1['result']['message'])

            # Next advance stops at once without waiting for HOSTED_UNAVAILABLE_LIMIT.
            res2 = _run_advance(store, config_path=cfg)
            self.assertEqual(res2['step'], 'WAITING_OWNER')
            self.assertEqual(res2['codes'], [remote_test.HOSTED_WORKFLOW_DISABLED, 'OWNER_NOTICE'])
            self.assertEqual(res2['result']['owner_notice'], {
                'task_id': TASK_ID,
                'pr': PR_NUMBER,
                'head': SHA,
                'reason': remote_test.HOSTED_WORKFLOW_DISABLED,
                'backend': 'github-hosted',
            })
            self.assertEqual(res2['result']['backend'], 'github-hosted')
            self.assert_disabled_message(res2['result'].get('message'))
            self.assertEqual(res2['next'], res2['result']['message'])

    def test_disabled_outcome_does_not_count_toward_hosted_unavailable_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _write_config(tmp, 'github-hosted')
            pr = {'number': PR_NUMBER, 'head': {'sha': SHA}, 'state': 'open', 'merged': False}
            with patch.object(selfdev_test_backend, 'default_config_path', return_value=cfg):
                after_disabled = _base_advance_record(remote_test_outcomes=[
                    _outcome(remote_test.HOSTED_WORKFLOW_DISABLED),
                    _outcome('HOSTED_PENDING'),
                ])
                self.assertEqual(
                    task_advance._remote_test_hosted_unavailable_count(after_disabled, _d6()),
                    1,
                )
                self.assertEqual(
                    task_advance._pre_review_action(after_disabled, _d6(), pr, {}, SHA),
                    'RUN_REMOTE_TEST',
                )

                # A disabled outcome after one pending outcome stops immediately for disabled,
                # not for the unavailable count limit.
                disabled_last = _base_advance_record(remote_test_outcomes=[
                    _outcome('HOSTED_PENDING'),
                    _outcome(remote_test.HOSTED_WORKFLOW_DISABLED),
                ])
                self.assertEqual(
                    task_advance._remote_test_hosted_unavailable_count(disabled_last, _d6()),
                    0,
                )
                self.assertEqual(
                    task_advance._pre_review_action(disabled_last, _d6(), pr, {}, SHA),
                    'WAITING_OWNER',
                )

    def test_disabled_after_timeout_receipt_stops_and_ec2_ignores_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            hosted_cfg = _write_config(tmp, 'github-hosted')
            receipt = _receipt('TIMEOUT', actions={'run_id': 5},
                               started_at='2026-12-08T04:00:00Z',
                               ended_at='2026-12-08T04:30:00Z')
            store = _FakeStore(_base_advance_record(
                remote_test_receipts=[receipt],
                remote_test_outcomes=[
                    _outcome(remote_test.HOSTED_WORKFLOW_DISABLED, at='2026-12-08T05:00:00Z'),
                ],
            ))
            res = _run_advance(store, config_path=hosted_cfg)
            self.assertEqual(res['step'], 'WAITING_OWNER')
            self.assertEqual(res['codes'], [remote_test.HOSTED_WORKFLOW_DISABLED, 'OWNER_NOTICE'])
            self.assert_disabled_message(res['result'].get('message'))

            # Switching back to EC2 runs EC2 without being held by the hosted disabled outcome.
            ec2_cfg = _write_config(tmp, 'ec2')
            ec2_store = _FakeStore(_base_advance_record(
                remote_test_outcomes=[_outcome(remote_test.HOSTED_WORKFLOW_DISABLED)],
            ))
            calls = []

            def fake_ec2(args, *, store):
                calls.append(bool(getattr(args, 'hosted', False)))
                return {'result': 'PASS', 'code': 0}

            ec2_res = _run_advance(ec2_store, config_path=ec2_cfg, remote_test_fn=fake_ec2)
            self.assertEqual(calls, [False])
            self.assertEqual(ec2_res['step'], 'RUN_REMOTE_TEST')

    def test_disabled_after_pass_or_fail_receipt_stops_at_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            hosted_cfg = _write_config(tmp, 'github-hosted')
            for receipt_result in ('PASS', 'FAIL'):
                with self.subTest(receipt_result=receipt_result):
                    receipt = _receipt(
                        receipt_result,
                        actions={'run_id': 5},
                        started_at='2026-12-08T04:00:00Z',
                        ended_at='2026-12-08T04:30:00Z',
                    )
                    store = _FakeStore(_base_advance_record(
                        remote_test_receipts=[receipt],
                        remote_test_outcomes=[
                            _outcome(
                                remote_test.HOSTED_WORKFLOW_DISABLED,
                                at='2026-12-08T05:00:00Z',
                            ),
                        ],
                    ))
                    res = _run_advance(store, config_path=hosted_cfg)
                    self.assertEqual(res['step'], 'WAITING_OWNER')
                    self.assertEqual(
                        res['codes'],
                        [remote_test.HOSTED_WORKFLOW_DISABLED, 'OWNER_NOTICE'],
                    )
                    self.assert_disabled_message(res['result'].get('message'))

            # A newer PASS receipt after an older disabled outcome still proceeds to review.
            newer_pass = _receipt(
                'PASS',
                actions={'run_id': 6},
                started_at='2026-12-08T05:10:00Z',
                ended_at='2026-12-08T05:30:00Z',
            )
            newer_record = _base_advance_record(
                remote_test_receipts=[newer_pass],
                remote_test_outcomes=[
                    _outcome(
                        remote_test.HOSTED_WORKFLOW_DISABLED,
                        at='2026-12-08T05:00:00Z',
                    ),
                ],
            )
            pr = {'number': PR_NUMBER, 'head': {'sha': SHA}, 'state': 'open', 'merged': False}
            with patch.object(selfdev_test_backend, 'default_config_path', return_value=hosted_cfg):
                self.assertEqual(
                    task_advance._pre_review_action(newer_record, _d6(), pr, {}, SHA),
                    'DISPATCH_REVIEW',
                )

    def test_plan_advance_preserves_disabled_workflow_message(self):
        runner = lambda _root, _args: SimpleNamespace(returncode=0, stdout=b'')
        with tempfile.TemporaryDirectory() as tmp:
            hosted_cfg = _write_config(tmp, 'github-hosted')
            store = _FakeStore(_base_advance_record(remote_test_outcomes=[
                _outcome(remote_test.HOSTED_WORKFLOW_DISABLED),
            ]))
            with patch.object(selfdev_test_backend, 'default_config_path', return_value=hosted_cfg), \
                 patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
                 patch.object(task_advance, '_review_outcomes', return_value=[]), \
                 patch.object(merge_train_store, 'find_by_pr', return_value=None), \
                 patch.object(task_submission_cli, 'run_task_remote_test',
                              side_effect=AssertionError('a plan runs no test')), \
                 redirect_stdout(io.StringIO()):
                planned = task_advance.plan_advance(
                    task_id=TASK_ID, store=store, pr_number=PR_NUMBER,
                    cwd='/repo/task', github_get=_github(),
                    publish_git_runner=runner, publish_gh_runner=runner,
                    merge_gh_runner=runner,
                )
            self.assertEqual(planned['step'], 'WAITING_OWNER')
            self.assertEqual(planned['codes'], [remote_test.HOSTED_WORKFLOW_DISABLED, 'OWNER_NOTICE'])
            self.assert_disabled_message(planned.get('next'))
            self.assert_disabled_message((planned.get('result') or {}).get('message'))


if __name__ == '__main__':
    unittest.main()

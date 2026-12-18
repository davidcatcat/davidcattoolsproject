"""#3662 P2b: named hosted start refusals stop the head with a fixed message.

Synthetic values only; GitHub calls are injected, no network call is made and
no credential-shaped string is used.
"""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import merge_train_store
from llmtool import remote_test as rt
from llmtool import selfdev_test_backend
from llmtool import task_advance
from llmtool import task_submission_cli
from llmtool.task_store import TaskStore

try:
    import review_trust_fixture
    import test_remote_test_hosted_finish as finish_fixtures
    import test_hosted_workflow_disabled_3662 as disabled_fixtures
except ImportError:
    from tests import review_trust_fixture
    from tests import test_remote_test_hosted_finish as finish_fixtures
    from tests import test_hosted_workflow_disabled_3662 as disabled_fixtures


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


SHA = finish_fixtures.SHA
TASK_ID = finish_fixtures.TASK_ID
RUN_ID = finish_fixtures.RUN_ID
PM_SESSION_ID = finish_fixtures.PM_SESSION_ID
REF = finish_fixtures.REF
MODULES = finish_fixtures.MODULES
EXECUTOR_TASK = finish_fixtures.EXECUTOR_TASK
BASE_TIME = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
PR_NUMBER = disabled_fixtures.PR_NUMBER
PR = {'number': PR_NUMBER, 'head': {'sha': SHA}, 'state': 'open', 'merged': False}

NAMED_REFUSALS = (
    ('WORKFLOW_NOT_FOUND', rt.HOSTED_WORKFLOW_NOT_FOUND),
    ('INPUT_REFUSED', rt.HOSTED_INPUT_REFUSED),
)
FIXED_MESSAGES = {
    rt.HOSTED_WORKFLOW_NOT_FOUND: (
        'The GitHub-hosted test workflow (.github/workflows/llmtool-remote-test.yml) '
        'or ref was not found or is not accessible to this account on GitHub, so '
        'hosted remote tests cannot start and the Owner must check the workflow '
        'and ref before they can run.'
    ),
    rt.HOSTED_INPUT_REFUSED: (
        'The GitHub-hosted test workflow (.github/workflows/llmtool-remote-test.yml) '
        'refused an input of the test start request on GitHub, so hosted remote '
        'tests cannot start and the Owner must check the workflow inputs before '
        'they can run.'
    ),
}


def _answer(kind, reason=None, run_id=None):
    return rt._HostedAnswer(kind, reason=reason, run_id=run_id)


def _dispatch_post(status, answer):
    def post(path, body):
        if path != rt._HOSTED_DISPATCH_PATH:
            raise AssertionError(f'Unexpected POST path: {path}')
        return status, answer
    return post


def _workflow_only_get(paths):
    def get(path):
        paths.append(path)
        if path == rt._HOSTED_WORKFLOW_API_PATH:
            return {'state': 'active'}
        raise AssertionError(f'Unexpected GET path: {path}')
    return get


class HostedRefusedStartTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

    def _new_store(self, name):
        store = TaskStore(Path(self.temp_dir.name).resolve() / name)
        store.create(finish_fixtures._make_task_record(
            TASK_ID, RUN_ID, PM_SESSION_ID))
        return store

    def _start(self, store, get, post):
        return rt._hosted_start(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=get, post=post, now=BASE_TIME)

    def _run_hosted(self, store, get, post):
        return rt._run_hosted(
            store, TASK_ID, store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=get, post=post, now=BASE_TIME)

    def _unavailable_count(self, store):
        record = {
            'completion': {'executor_task_id': EXECUTOR_TASK},
            'remote_test_outcomes': store.get(TASK_ID)['remote_test_outcomes'],
        }
        return task_advance._remote_test_hosted_unavailable_count(
            record, {'result_head': SHA})

    def test_named_refusals_close_entry_with_own_code_and_no_listing(self):
        for index, (reason, code) in enumerate(NAMED_REFUSALS):
            with self.subTest(reason=reason):
                store = self._new_store(f'tasks-closed-{index}')
                paths = []
                post = _dispatch_post('UNCONFIRMED',
                                      _answer('REFUSED', reason=reason))
                result = self._start(store, _workflow_only_get(paths), post)
                self.assertEqual(
                    result, ('OUTCOME', 'UNAVAILABLE', code, None))
                self.assertEqual(paths, [rt._HOSTED_WORKFLOW_API_PATH])
                stored = store.get(TASK_ID)
                dispatches = stored['remote_test_dispatches']
                self.assertEqual(len(dispatches), 1)
                self.assertEqual(dispatches[0]['state'], 'ABANDONED')
                self.assertEqual(
                    [item for item in dispatches
                     if item['state'] in ('DISPATCHED', 'RUN_FOUND')],
                    [],
                )

    def test_named_refusals_record_own_code_not_counted(self):
        for index, (reason, code) in enumerate(NAMED_REFUSALS):
            with self.subTest(reason=reason):
                store = self._new_store(f'tasks-recorded-{index}')
                paths = []
                post = _dispatch_post('UNCONFIRMED',
                                      _answer('REFUSED', reason=reason))
                outcome = self._run_hosted(
                    store, _workflow_only_get(paths), post)
                self.assertEqual(
                    (outcome['result'], outcome['code']),
                    ('UNAVAILABLE', code),
                )
                self.assertEqual(paths, [rt._HOSTED_WORKFLOW_API_PATH])
                stored = store.get(TASK_ID)
                self.assertEqual(
                    stored['remote_test_dispatches'][0]['state'], 'ABANDONED')
                self.assertEqual(
                    [item['code'] for item in stored['remote_test_outcomes']],
                    [code],
                )
                self.assertNotIn(
                    code, selfdev_test_backend.HOSTED_UNAVAILABLE_CODES)
                self.assertEqual(self._unavailable_count(store), 0)

    def test_other_refusal_ends_start_and_no_answer_keeps_unconfirmed_and_both_count(self):
        cases = (
            ('OTHER', _dispatch_post(
                'UNCONFIRMED', _answer('REFUSED', reason='OTHER')),
             rt.HOSTED_START_REFUSED, 'ABANDONED'),
            ('NO_ANSWER', _dispatch_post(
                'UNCONFIRMED', _answer('NO_ANSWER')),
             'HOSTED_DISPATCH_UNCONFIRMED', 'DISPATCHED'),
        )
        for index, (label, post, expected_code, expected_state) in enumerate(cases):
            with self.subTest(label=label):
                start_store = self._new_store(f'tasks-unconfirmed-start-{index}')
                paths = []
                result = self._start(
                    start_store, _workflow_only_get(paths), post)
                self.assertEqual(paths, [rt._HOSTED_WORKFLOW_API_PATH])
                stored = start_store.get(TASK_ID)
                dispatch = stored['remote_test_dispatches'][0]
                self.assertEqual(result[0], 'OUTCOME')
                self.assertEqual(result[1], 'UNAVAILABLE')
                self.assertEqual(result[2], expected_code)
                if expected_state == 'ABANDONED':
                    self.assertIsNone(result[3])
                else:
                    self.assertEqual(result[3], dispatch['nonce'])
                self.assertEqual(dispatch['state'], expected_state)

                run_store = self._new_store(f'tasks-unconfirmed-run-{index}')
                paths = []
                outcome = self._run_hosted(
                    run_store, _workflow_only_get(paths), post)
                self.assertEqual(paths, [rt._HOSTED_WORKFLOW_API_PATH])
                self.assertEqual(
                    (outcome['result'], outcome['code']),
                    ('UNAVAILABLE', expected_code),
                )
                self.assertEqual(
                    run_store.get(TASK_ID)['remote_test_dispatches'][0]['state'],
                    expected_state,
                )
                self.assertEqual(self._unavailable_count(run_store), 1)

    def test_disabled_workflow_refusal_keeps_disabled_handling(self):
        store = self._new_store('tasks-disabled-refused')
        paths = []
        post = _dispatch_post(
            'UNCONFIRMED', _answer('REFUSED', reason='WORKFLOW_DISABLED'))
        result = self._start(store, _workflow_only_get(paths), post)
        self.assertEqual(
            result,
            ('OUTCOME', 'UNAVAILABLE', rt.HOSTED_WORKFLOW_DISABLED, None),
        )
        self.assertEqual(paths, [rt._HOSTED_WORKFLOW_API_PATH])
        self.assertEqual(
            store.get(TASK_ID)['remote_test_dispatches'][0]['state'],
            'ABANDONED',
        )

        run_store = self._new_store('tasks-disabled-refused-run')
        paths = []
        outcome = self._run_hosted(
            run_store, _workflow_only_get(paths), post)
        self.assertEqual(
            (outcome['result'], outcome['code']),
            ('UNAVAILABLE', rt.HOSTED_WORKFLOW_DISABLED),
        )
        self.assertEqual(paths, [rt._HOSTED_WORKFLOW_API_PATH])
        self.assertEqual(
            run_store.get(TASK_ID)['remote_test_dispatches'][0]['state'],
            'ABANDONED',
        )
        self.assertNotIn(
            rt.HOSTED_WORKFLOW_DISABLED,
            selfdev_test_backend.HOSTED_UNAVAILABLE_CODES,
        )
        self.assertEqual(self._unavailable_count(run_store), 0)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = disabled_fixtures._write_config(tmp, 'github-hosted')
            advance_store = disabled_fixtures._FakeStore(
                disabled_fixtures._base_advance_record(
                    remote_test_outcomes=[
                        disabled_fixtures._outcome(
                            rt.HOSTED_WORKFLOW_DISABLED, sha=SHA),
                    ]))
            res = disabled_fixtures._run_advance(
                advance_store, config_path=cfg)
            # #4203: the message for the place the deployment setting chose.
            with patch.object(selfdev_test_backend, 'default_config_path',
                              return_value=cfg):
                expected_message = task_advance._hosted_workflow_disabled_message()
            self.assertEqual(res['step'], 'WAITING_OWNER')
            self.assertEqual(
                res['codes'], [rt.HOSTED_WORKFLOW_DISABLED, 'OWNER_NOTICE'])
            self.assertEqual(
                res['result']['owner_notice']['reason'],
                rt.HOSTED_WORKFLOW_DISABLED,
            )
            self.assertEqual(
                res['result'].get('message'),
                expected_message,
            )


class HostedRefusedAdvanceTests(unittest.TestCase):
    def test_first_named_refusal_stops_for_owner_and_plan_shows_same(self):
        for index, (reason, code) in enumerate(NAMED_REFUSALS):
            with self.subTest(reason=reason):
                message = FIXED_MESSAGES[code]
                with tempfile.TemporaryDirectory() as tmp:
                    cfg = disabled_fixtures._write_config(tmp, 'github-hosted')
                    store = disabled_fixtures._FakeStore(
                        disabled_fixtures._base_advance_record())

                    def fake_remote_test(args, *, store, code=code):
                        outcome = disabled_fixtures._outcome(
                            code, sha=args.sha)
                        store.append_remote_test_outcome(args.task_id, outcome)
                        return {'result': 'UNAVAILABLE', 'code': code}

                    res1 = disabled_fixtures._run_advance(
                        store, config_path=cfg,
                        remote_test_fn=fake_remote_test)
                    self.assertEqual(res1['step'], 'RUN_REMOTE_TEST')
                    self.assertEqual(res1['codes'], [code])
                    self.assertEqual(res1['result']['backend'], 'github-hosted')
                    self.assertEqual(res1['result'].get('message'), message)
                    self.assertEqual(res1['next'], message)
                    self.assertNotIn('instruction', res1['result'])

                    res2 = disabled_fixtures._run_advance(
                        store, config_path=cfg)
                    self.assertEqual(res2['step'], 'WAITING_OWNER')
                    self.assertEqual(
                        res2['codes'], [code, 'OWNER_NOTICE'])
                    self.assertEqual(res2['result']['owner_notice'], {
                        'task_id': TASK_ID,
                        'pr': PR_NUMBER,
                        'head': SHA,
                        'reason': code,
                        'backend': 'github-hosted',
                    })
                    self.assertEqual(
                        res2['result']['backend'], 'github-hosted')
                    self.assertEqual(res2['result'].get('message'), message)
                    self.assertEqual(res2['next'], message)
                    self.assertNotIn('instruction', res2['result'])

                    plan_store = disabled_fixtures._FakeStore(
                        disabled_fixtures._base_advance_record(
                            remote_test_outcomes=[
                                disabled_fixtures._outcome(code, sha=SHA),
                            ]))
                    runner = lambda _root, _args: SimpleNamespace(
                        returncode=0, stdout=b'')
                    with patch.object(
                            selfdev_test_backend, 'default_config_path',
                            return_value=cfg), \
                         patch.object(task_advance, '_d6_snapshot',
                                      return_value=disabled_fixtures._d6()), \
                         patch.object(task_advance, '_review_outcomes',
                                      return_value=[]), \
                         patch.object(merge_train_store, 'find_by_pr',
                                      return_value=None), \
                         patch.object(task_submission_cli, 'run_task_remote_test',
                                      side_effect=AssertionError(
                                          'a plan runs no test')), \
                         redirect_stdout(io.StringIO()):
                        planned = task_advance.plan_advance(
                            task_id=TASK_ID, store=plan_store,
                            pr_number=PR_NUMBER, cwd='/repo/task',
                            github_get=disabled_fixtures._github(),
                            publish_git_runner=runner,
                            publish_gh_runner=runner,
                            merge_gh_runner=runner,
                        )
                    self.assertEqual(planned['step'], 'WAITING_OWNER')
                    self.assertEqual(
                        planned['codes'], [code, 'OWNER_NOTICE'])
                    self.assertEqual(planned.get('next'), message)
                    self.assertEqual(
                        (planned.get('result') or {}).get('message'), message)

    def test_stop_releases_after_later_outcome_receipt_or_head_move(self):
        for index, (reason, code) in enumerate(NAMED_REFUSALS):
            with self.subTest(reason=reason):
                with tempfile.TemporaryDirectory() as tmp:
                    cfg = disabled_fixtures._write_config(tmp, 'github-hosted')
                    with patch.object(
                            selfdev_test_backend, 'default_config_path',
                            return_value=cfg):
                        later_outcome = disabled_fixtures._base_advance_record(
                            remote_test_outcomes=[
                                disabled_fixtures._outcome(
                                    code, at='2026-12-08T05:00:00Z'),
                                disabled_fixtures._outcome(
                                    'HOSTED_PENDING',
                                    at='2026-12-08T05:05:00Z'),
                            ])
                        self.assertEqual(
                            task_advance._pre_review_action(
                                later_outcome, disabled_fixtures._d6(),
                                PR, {}, SHA),
                            'RUN_REMOTE_TEST',
                        )

                        newer_pass = disabled_fixtures._receipt(
                            'PASS',
                            actions={'run_id': 6},
                            started_at='2026-12-08T05:10:00Z',
                            ended_at='2026-12-08T05:30:00Z',
                        )
                        later_receipt = disabled_fixtures._base_advance_record(
                            remote_test_receipts=[newer_pass],
                            remote_test_outcomes=[
                                disabled_fixtures._outcome(
                                    code, at='2026-12-08T05:00:00Z'),
                            ])
                        self.assertEqual(
                            task_advance._pre_review_action(
                                later_receipt, disabled_fixtures._d6(),
                                PR, {}, SHA),
                            'DISPATCH_REVIEW',
                        )

                        moved_record = disabled_fixtures._base_advance_record(
                            remote_test_outcomes=[
                                disabled_fixtures._outcome(
                                    code, at='2026-12-08T05:00:00Z'),
                            ])
                        moved_pr = dict(
                            PR, head={'sha': disabled_fixtures.MAIN_SHA})
                        self.assertEqual(
                            task_advance._pre_review_action(
                                moved_record,
                                {'result_head': disabled_fixtures.MAIN_SHA},
                                moved_pr, {}, disabled_fixtures.MAIN_SHA),
                            'RUN_REMOTE_TEST',
                        )

    def test_other_refusal_unconfirmed_still_reaches_unavailable_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = disabled_fixtures._write_config(tmp, 'github-hosted')
            record = disabled_fixtures._base_advance_record(
                remote_test_outcomes=[
                    disabled_fixtures._outcome(
                        'HOSTED_DISPATCH_UNCONFIRMED',
                        at='2026-12-08T05:00:00Z'),
                    disabled_fixtures._outcome(
                        'HOSTED_DISPATCH_UNCONFIRMED',
                        at='2026-12-08T05:05:00Z'),
                ])
            store = disabled_fixtures._FakeStore(record)
            with patch.object(selfdev_test_backend, 'default_config_path',
                              return_value=cfg):
                self.assertEqual(
                    task_advance._remote_test_hosted_unavailable_count(
                        record, disabled_fixtures._d6()),
                    2,
                )
                self.assertEqual(
                    task_advance._pre_review_action(
                        record, disabled_fixtures._d6(), PR, {}, SHA),
                    'WAITING_OWNER',
                )
                res = disabled_fixtures._run_advance(store, config_path=cfg)
                expected_instruction = (
                    selfdev_test_backend.switch_to_ec2_instruction())
            self.assertEqual(res['step'], 'WAITING_OWNER')
            self.assertEqual(
                res['codes'],
                [task_advance.REMOTE_TEST_HOSTED_UNAVAILABLE, 'OWNER_NOTICE'],
            )
            self.assertEqual(
                res['result']['owner_notice']['reason'],
                task_advance.REMOTE_TEST_HOSTED_UNAVAILABLE,
            )
            self.assertEqual(
                res['result'].get('instruction'), expected_instruction)
            self.assertNotIn('message', res['result'])


if __name__ == '__main__':
    unittest.main()

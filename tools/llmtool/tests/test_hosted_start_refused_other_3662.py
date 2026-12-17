"""#3662 P5: clear hosted start refusals of the other kind end their start.

Synthetic values only; GitHub calls are injected, no network call is made and
no credential-shaped string is used.
"""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from llmtool import remote_test as rt
from llmtool import selfdev_test_backend
from llmtool import task_advance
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


def _gh_error_post(status_code, message, *, calls=None):
    """Build a post double returning ('UNCONFIRMED', _hosted_answer(...)) from JSON."""
    payload = json.dumps({'message': message, 'status': status_code}).encode('utf-8')
    stderr = f'gh: HTTP {status_code} (HTTP {status_code})\n'.encode('ascii')

    def post(path, body):
        if path != rt._HOSTED_DISPATCH_PATH:
            raise AssertionError(f'Unexpected POST path: {path}')
        if calls is not None:
            calls.append((path, body['inputs']['nonce']))
        return 'UNCONFIRMED', rt._hosted_answer(1, payload, stderr)

    return post


def _workflow_only_get(paths):
    def get(path):
        paths.append(path)
        if path == rt._HOSTED_WORKFLOW_API_PATH:
            return {'state': 'active'}
        raise AssertionError(f'Unexpected GET path: {path}')
    return get


class HostedStartRefusedOtherTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

    def _new_store(self, name):
        store = TaskStore(Path(self.temp_dir.name).resolve() / name)
        store.create(finish_fixtures._make_task_record(
            TASK_ID, RUN_ID, PM_SESSION_ID))
        return store

    def _unavailable_count(self, store):
        record = {
            'completion': {'executor_task_id': EXECUTOR_TASK},
            'remote_test_outcomes': store.get(TASK_ID)['remote_test_outcomes'],
        }
        return task_advance._remote_test_hosted_unavailable_count(
            record, {'result_head': SHA})

    def test_answer_distinguishes_rate_limit_from_other_refusals(self):
        rate_cases = (
            (429, 'Too Many Requests'),
            (429, 'API rate limit exceeded for synthetic actor.'),
            (403, 'API rate limit exceeded for synthetic actor.'),
            (403, 'You have exceeded a secondary rate limit. Please wait.'),
        )
        for status_code, message in rate_cases:
            with self.subTest(status=status_code, message=message):
                payload = json.dumps({'message': message, 'status': str(status_code)}).encode('utf-8')
                stderr = f'gh: error (HTTP {status_code})\n'.encode('ascii')
                ans = rt._hosted_answer(1, payload, stderr)
                self.assertEqual(ans, rt._HostedAnswer('REFUSED', reason='RATE_LIMITED'))

        other_cases = (
            (403, 'Resource not accessible by integration'),
            (422, 'Workflow does not have workflow_dispatch trigger'),
            (400, 'Bad request'),
            (422, 'rate limit wording on non-403/429 status'),
        )
        for status_code, message in other_cases:
            with self.subTest(status=status_code, message=message):
                payload = json.dumps({'message': message, 'status': str(status_code)}).encode('utf-8')
                stderr = f'gh: error (HTTP {status_code})\n'.encode('ascii')
                ans = rt._hosted_answer(1, payload, stderr)
                self.assertEqual(ans, rt._HostedAnswer('REFUSED', reason='OTHER'))

        no_answer_cases = (
            (1, b'{"message":"Internal Server Error","status":"500"}', b'gh: error (HTTP 500)'),
            (1, b'{"message":"Request Timeout","status":"408"}', b'gh: error (HTTP 408)'),
            (1, b'not json', b'gh: error (HTTP 429)'),
            (1, b'{"message":"Too Many Requests"}', b''),
        )
        for exit_code, out, err in no_answer_cases:
            with self.subTest(exit_code=exit_code, out=out):
                self.assertEqual(
                    rt._hosted_answer(exit_code, out, err),
                    rt._HostedAnswer('NO_ANSWER'),
                )

    def test_clear_refusals_end_start_count_and_next_advance_sends_one_new_request(self):
        cases = (
            ('rate_limit', '403', 'API rate limit exceeded SYNTHETIC_RATE_MARKER_9918',
             rt.HOSTED_RATE_LIMITED),
            ('other', '422', 'Unprocessable entity SYNTHETIC_OTHER_MARKER_9917',
             rt.HOSTED_START_REFUSED),
        )
        self.assertNotEqual(rt.HOSTED_RATE_LIMITED, rt.HOSTED_START_REFUSED)
        for label, status_code, marker_msg, expected_code in cases:
            with self.subTest(label=label):
                store = self._new_store(f'tasks-{label}')
                post_calls = []
                get_paths = []
                post = _gh_error_post(status_code, marker_msg, calls=post_calls)
                get = _workflow_only_get(get_paths)

                with tempfile.TemporaryDirectory() as tmp:
                    cfg = disabled_fixtures._write_config(tmp, 'github-hosted')
                    adv_store = disabled_fixtures._FakeStore(
                        disabled_fixtures._base_advance_record())

                    def fake_remote_test(args, *, store, _rt_store=store, _post=post, _get=get):
                        outcome = rt._run_hosted(
                            _rt_store, TASK_ID, _rt_store.get(TASK_ID),
                            executor_task=EXECUTOR_TASK, sha=args.sha,
                            ref=REF, modules=MODULES, get=_get, post=_post,
                            now=BASE_TIME)
                        store.append_remote_test_outcome(
                            args.task_id,
                            disabled_fixtures._outcome(outcome['code'], sha=args.sha))
                        return outcome

                    res1 = disabled_fixtures._run_advance(
                        adv_store, config_path=cfg, remote_test_fn=fake_remote_test)
                    self.assertEqual(res1['step'], 'RUN_REMOTE_TEST')
                    self.assertEqual(res1['codes'], [expected_code])
                    self.assertEqual(
                        res1['result'].get('message'),
                        task_advance._HOSTED_UNAVAILABLE_START_MESSAGES[expected_code],
                    )
                    self.assertEqual(
                        res1['next'],
                        task_advance._HOSTED_UNAVAILABLE_START_MESSAGES[expected_code],
                    )
                    self.assertEqual(len(post_calls), 1)
                    self.assertEqual(get_paths, [rt._HOSTED_WORKFLOW_API_PATH])
                    self.assertEqual(
                        store.get(TASK_ID)['remote_test_dispatches'][0]['state'],
                        'ABANDONED',
                    )
                    self.assertIn(expected_code, selfdev_test_backend.HOSTED_UNAVAILABLE_CODES)
                    self.assertEqual(self._unavailable_count(store), 1)
                    self.assertNotIn(marker_msg, json.dumps(store.get(TASK_ID)))
                    self.assertNotIn(marker_msg, json.dumps(res1))

                    # Next advance sends exactly one new request with no wait in between.
                    res2 = disabled_fixtures._run_advance(
                        adv_store, config_path=cfg, remote_test_fn=fake_remote_test)
                    self.assertEqual(res2['step'], 'RUN_REMOTE_TEST')
                    self.assertEqual(res2['codes'], [expected_code])
                    self.assertEqual(len(post_calls), 2)
                    self.assertNotEqual(post_calls[0][1], post_calls[1][1])
                    self.assertEqual(
                        [d['state'] for d in store.get(TASK_ID)['remote_test_dispatches']],
                        ['ABANDONED', 'ABANDONED'],
                    )
                    self.assertEqual(self._unavailable_count(store), 2)
                    self.assertEqual(
                        res2['result'].get('instruction'),
                        selfdev_test_backend.switch_to_ec2_instruction(cfg),
                    )
                    self.assertEqual(
                        res2['result'].get('message'),
                        task_advance._HOSTED_UNAVAILABLE_START_MESSAGES[expected_code],
                    )
                    self.assertNotIn(marker_msg, json.dumps(store.get(TASK_ID)))
                    self.assertNotIn(marker_msg, json.dumps(res2))

                    # Third advance stops for Owner, as the unconfirmed start code does.
                    res3 = disabled_fixtures._run_advance(adv_store, config_path=cfg)
                    self.assertEqual(res3['step'], 'WAITING_OWNER')
                    self.assertEqual(
                        res3['codes'],
                        [task_advance.REMOTE_TEST_HOSTED_UNAVAILABLE, 'OWNER_NOTICE'],
                    )
                    self.assertEqual(
                        res3['result'].get('instruction'),
                        selfdev_test_backend.switch_to_ec2_instruction(cfg),
                    )

    def test_no_answer_and_named_refusals_unchanged_and_no_github_text_kept(self):
        # 1. Incomplete error / NO_ANSWER keeps HOSTED_DISPATCH_UNCONFIRMED and DISPATCHED.
        no_ans_store = self._new_store('tasks-no-answer')
        no_ans_calls = []
        no_ans_msg = 'Internal error SYNTHETIC_NO_ANS_MARKER_9919'
        no_ans_post = _gh_error_post('500', no_ans_msg, calls=no_ans_calls)
        get_paths = []
        out1 = rt._run_hosted(
            no_ans_store, TASK_ID, no_ans_store.get(TASK_ID),
            executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
            get=_workflow_only_get(get_paths), post=no_ans_post, now=BASE_TIME)
        self.assertEqual((out1['result'], out1['code']), ('UNAVAILABLE', 'HOSTED_DISPATCH_UNCONFIRMED'))
        self.assertEqual(no_ans_store.get(TASK_ID)['remote_test_dispatches'][0]['state'], 'DISPATCHED')
        self.assertEqual(self._unavailable_count(no_ans_store), 1)
        self.assertNotIn(no_ans_msg, json.dumps(no_ans_store.get(TASK_ID)))

        # 2. Three named refusals keep their own codes, ABANDONED state, and 0 unavailable count.
        named_cases = (
            ('422', 'Workflow is disabled SYNTHETIC_DISABLED_9920', rt.HOSTED_WORKFLOW_DISABLED),
            ('404', 'Not Found', rt.HOSTED_WORKFLOW_NOT_FOUND),
            ('422', 'Unexpected inputs provided: foo SYNTHETIC_INPUT_9921', rt.HOSTED_INPUT_REFUSED),
        )
        for index, (status_code, message, expected_code) in enumerate(named_cases):
            with self.subTest(expected_code=expected_code):
                store = self._new_store(f'tasks-named-{index}')
                paths = []
                out = rt._run_hosted(
                    store, TASK_ID, store.get(TASK_ID),
                    executor_task=EXECUTOR_TASK, sha=SHA, ref=REF, modules=MODULES,
                    get=_workflow_only_get(paths),
                    post=_gh_error_post(status_code, message), now=BASE_TIME)
                self.assertEqual((out['result'], out['code']), ('UNAVAILABLE', expected_code))
                self.assertEqual(store.get(TASK_ID)['remote_test_dispatches'][0]['state'], 'ABANDONED')
                self.assertEqual(self._unavailable_count(store), 0)
                self.assertNotIn(message, json.dumps(store.get(TASK_ID)))


if __name__ == '__main__':
    unittest.main()

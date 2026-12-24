"""#2793: the small start of Claude before a Developer run on the user's own machine.

No Claude, network or real sign-in: the small start gets a runner stand-in, and
the delegate runs with the stand-ins of the present Claude delegate tests. Test
data rule (Owner #763 A): no credential-shaped string; the text that must never
be shown is a sentence of plain words.
"""

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import stat
import tempfile
from argparse import Namespace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_claude_several_hosts_3718 as hosts
import test_remote_claude_route_wiring_3718 as wiring
import test_task_retry_start as retry
from llmtool import claude_signin_start as start
from llmtool import start_failure
from llmtool import task_submission_cli as cli
from llmtool.developer_routes import base
from llmtool.developer_routes.claude import ClaudeRoute
from llmtool.errors import LLMToolError
from llmtool.worker_availability_quota import _OWNER_RECOVERY_MARKER

CODE = 'CLAUDE_ACCOUNT_SIGNIN_FAILED'
RECOVERY = 'llmtool worker-quota-recovered claude-developer --owner-relay'
PRIVATE = 'the quiet garden answer nobody may see'
MODEL = 'claude-test-1'
EXECUTABLE = '/nonexistent/bin/claude'
GUIDES = Path(__file__).resolve().parents[3] / 'docs' / 'guides'

setUpModule = wiring.setUpModule
tearDownModule = wiring.tearDownModule


def answer(**fields):
    """An answer in the shape of the real program; a good one has a null status."""
    value = {'type': 'result', 'subtype': 'success', 'is_error': False,
             'api_error_status': None, 'result': PRIVATE}
    value.update(fields)
    return json.dumps(value).encode('utf-8')


def api_error(status):
    """The real program keeps the subtype success on an API error."""
    return answer(is_error=True, api_error_status=status)


class SmallStartTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        environment = patch.dict(os.environ, {
            'HOME': str(self.home), 'PROJECT_NOTE': PRIVATE})
        environment.start()
        self.addCleanup(environment.stop)
        for name in ('XDG_CONFIG_HOME', 'XDG_STATE_HOME'):
            os.environ.pop(name, None)
        self.route = ClaudeRoute({'executable': EXECUTABLE,
                                  'config_dir': str(self.home / 'account')})

    def ask(self, result):
        """Run the small start; return (its answer, all that was printed)."""
        def runner(*_args):
            if isinstance(result, BaseException):
                raise result
            return result
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown), contextlib.redirect_stderr(shown):
            refused = start.signin_refused(self.route, MODEL, runner=runner)
        return refused, shown.getvalue()

    def test_the_start_gets_a_fixed_text_no_tool_and_an_empty_private_folder(self):
        seen = []

        def runner(argv, cwd, env, timeout):
            seen.append((argv, cwd, env, timeout, os.listdir(cwd),
                         stat.S_IMODE(os.stat(cwd).st_mode)))
            return 0, answer(), b''
        with patch.object(base, '_default_runner', runner):
            self.assertIs(start.signin_refused(self.route, MODEL), False)
        (argv, cwd, env, timeout, files, mode), = seen
        self.assertEqual(argv, [
            EXECUTABLE, '-p', '--output-format', 'json', '--model', MODEL,
            '--no-session-persistence', '--restricted', '--tools', '',
            '--permission-mode', 'default', '--permission-prompts', 'none',
            '--strict-mcp-config', '--', 'Reply with the single word OK.'])
        self.assertEqual((files, mode, timeout), ([], 0o700, 60))
        self.assertFalse(os.path.exists(cwd))
        self.assertEqual(env, self.route.build_env(cwd))
        self.assertEqual(env['CLAUDE_CONFIG_DIR'], str(self.home / 'account'))
        self.assertNotIn(PRIVATE, env.values())

    def test_only_an_authentication_error_refuses_and_nothing_is_shown(self):
        noise = PRIVATE.encode()
        for status in (401, 403):
            with self.subTest(status=status):
                self.assertEqual(self.ask((1, api_error(status), noise)), (True, ''))
        others = {
            'good answer': (0, answer(), noise), 'quota': (1, api_error(429), noise),
            'service': (1, api_error(500), noise), 'unreadable': (1, noise, noise),
            'not text': (1, b'\xff', noise), 'time limit': TimeoutError(PRIVATE),
            'no program': FileNotFoundError(PRIVATE),
        }
        for name, result in others.items():
            with self.subTest(result=name):
                self.assertEqual(self.ask(result), (False, ''))

    def test_a_stop_by_the_user_passes_through(self):
        with self.assertRaises(KeyboardInterrupt):
            self.ask(KeyboardInterrupt())


class DelegateTests(wiring._TmpCase):
    """The real Claude delegate; the small start and the route run are stand-ins."""

    def delegate(self, run, *, refused, full=()):
        """Return (status or refusal, the order of the starts)."""
        order = []
        local = wiring._local_runner([])

        def small(route, model):
            order.append(('small', route.config['executable'], model, run.store.writes))
            return refused

        def developer(*args, **kwargs):
            order.append(('developer',))
            return local(*args, **kwargs)
        with patch.object(start, 'signin_refused', small), \
                patch.object(cli, 'run_route', developer):
            try:
                return hosts._run_with_full(run, *full), order
            except LLMToolError as exc:
                return exc, order

    def mac_run(self, name='a', **more):
        return wiring._Run(self.tmp, name=name, dir_transport=wiring._never,
                           process_transport=wiring._never, **more)

    def test_an_authentication_error_refuses_before_any_write(self):
        run = self.mac_run()
        before = copy.deepcopy(run.store.task)
        error, order = self.delegate(run, refused=True)
        self.assertEqual(error.code, CODE)
        self.assertIs(error.prelaunch_refusal, True)
        self.assertTrue(str(error).startswith(CODE + ': '), str(error))
        for part in ('claude-developer is not held', 'sign in to Claude again',
                     'give the same command again'):
            self.assertIn(part, str(error))
        self.assertEqual(order, [('small', wiring.LOCAL_EXECUTABLE, wiring.MODEL, 0)])
        self.assertEqual((run.store.writes, run.store.task), (0, before))
        self.assertEqual((run.d6 / 'src.py').read_bytes(), wiring.ORIGINAL)

    def test_every_other_result_leaves_the_developer_run_as_it_is(self):
        run = self.mac_run()
        status, order = self.delegate(run, refused=False)
        self.assertEqual((status, [item[0] for item in order]), (0, ['small', 'developer']))
        self.assertEqual(run.developer['state'], 'DEVELOPER_RESPONDED')

    def test_a_caller_with_its_own_route_runner_starts_nothing(self):
        run = self.mac_run(route_runner=wiring._local_runner([]))
        self.assertEqual(self.delegate(run, refused=True), (0, []))

    def test_a_given_stand_in_is_asked_also_with_an_own_route_runner(self):
        run = self.mac_run()
        with run.active(), self.assertRaises(LLMToolError) as caught:
            cli.run_task_claude_delegate(
                run.args, store=run.store, route_runner=wiring._never,
                route_setting_path=run.setting_path, signin_start=lambda _route, _model: True)
        self.assertEqual((caught.exception.code, run.store.writes), (CODE, 0))

    def test_a_present_hold_refuses_before_the_start_and_names_the_recovery(self):
        run = self.mac_run()
        with patch.object(cli, '_claude_auth_hold_refusal',
                          return_value=start_failure.AUTH_HOLD_REFUSAL_CODE):
            error, order = self.delegate(run, refused=False)
        self.assertEqual((error.code, order), ('WORKER_AUTH_UNAVAILABLE', []))
        self.assertIn('until a worker quota recovery is recorded; no Task or D6 write was made',
                      str(error))
        self.assertIn(RECOVERY, str(error))
        self.assertIn('ai-program-sign-in', str(error))

    def test_a_run_on_a_remote_host_has_no_small_start(self):
        run = wiring._Run(self.tmp, setting=wiring._remote_setting(),
                          dir_transport=wiring._DirTransport(),
                          process_transport=wiring._ProcessTransport())
        self.assertEqual(self.delegate(run, refused=True), (0, []))

    def test_a_run_that_comes_to_the_mac_from_full_hosts_only_renews(self):
        run = self.mac_run(setting=hosts._setting(hosts._first(), full_to_mac='on'))
        status, order = self.delegate(run, refused=True, full=(hosts.FIRST,))
        self.assertEqual((status, [item[0] for item in order]), (0, ['small', 'developer']))


class QuotaGateMessageTests(unittest.TestCase):
    def test_the_gate_message_of_a_hold_names_the_recovery(self):
        store = SimpleNamespace(get_worker_observations=lambda: {
            'claude-developer': {'quota': {}}})
        with patch.object(start_failure, 'is_auth_hold', return_value=True):
            text = cli._quota_gate_message(store, 'claude-developer', 'X')
        self.assertTrue(text.startswith(
            'WORKER_AUTH_UNAVAILABLE: claude-developer is held after an authentication '
            'refusal until a worker quota recovery is recorded; no Task or D6 write was made'))
        self.assertIn(RECOVERY, text)


class RetryStartTests(unittest.TestCase):
    setUp = retry.TaskRetryStartTests.setUp
    first_delegate = retry.TaskRetryStartTests.first_delegate
    started_task = retry.TaskRetryStartTests.started_task

    def test_retry_start_goes_the_same_way(self):
        before = self.started_task()
        task_id, route = before['task_id'], retry.Route()
        args = Namespace(task_id=task_id, executor_task=retry.D6, pm_session=retry.PM_SESSION)
        with patch.object(cli, 'run_route', route), \
                patch.object(start, 'signin_refused', return_value=True) as small:
            with self.assertRaises(LLMToolError) as caught:
                cli.run_task_retry_start(args, store=self.store, d6_unchanged=retry.clean_probe)
            self.assertEqual((caught.exception.code, route.requests), (CODE, []))
            self.assertEqual(self.store.get(task_id), before)
            small.return_value = False
            self.assertEqual(cli.run_task_retry_start(
                args, store=self.store, d6_unchanged=retry.clean_probe), 0)
        self.assertEqual((small.call_count, len(route.requests)), (2, 1))


class GuideTests(unittest.TestCase):
    def test_the_guides_name_the_recovery_and_both_codes(self):
        page = (GUIDES / 'ai-program-sign-in.md').read_text(encoding='utf-8')
        for part in (_OWNER_RECOVERY_MARKER, RECOVERY, 'LLMTOOL_PROJECT=', CODE,
                     'llmtool task retry-start <task-id> --executor-task'):
            self.assertIn(part, page)
        rows = (GUIDES / 'a13-project-refusals.md').read_text(encoding='utf-8')
        for code in (CODE, 'WORKER_AUTH_UNAVAILABLE'):
            self.assertEqual(rows.count('\n| `' + code + '` |'), 1)


if __name__ == '__main__':
    unittest.main()

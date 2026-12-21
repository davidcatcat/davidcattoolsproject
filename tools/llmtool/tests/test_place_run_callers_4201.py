"""Claude and OpenCode host calls through the prepared executor (#4201)."""

import inspect
from unittest.mock import patch

from llmtool import place_run, remote_developer_run as remote
from llmtool import task_submission_cli as cli

import test_opencode_remote_run_3987 as opencode
import test_remote_claude_route_wiring_3718 as claude

setUpModule = claude.setUpModule
tearDownModule = claude.tearDownModule

DEFAULTS = inspect.signature(remote.run_remote_developer).parameters


class HostCallerTests(opencode._RemoteCase):
    def _check(self, mechanism, host_run, route, entry, root, head, ref, path, timeout,
               dirs, process):
        mechanism.assert_called_once()
        request, executor = mechanism.call_args.args
        self.assertIsInstance(executor, place_run.PreparedExecutor)
        self.assertEqual((request.route, request.role), (route, route + '-developer'))
        host_run.assert_called_once()
        sent = host_run.call_args.kwargs
        self.assertEqual(sent['host_entry'], entry)
        self.assertEqual(sent['d6_root'], root)
        self.assertEqual(sent['head_sha'], head)
        self.assertEqual(sent['ref'], ref)
        self.assertEqual(sent['write_paths'], (path,))
        self.assertEqual(sent['account_name'], 'acct-alpha')
        self.assertIs(sent['run_fn'], executor.run_fn)
        self.assertIs(sent['dir_transport'], dirs)
        self.assertIs(sent['process_transport'], process)
        self.assertNotIn('request_tests', sent)
        self.assertEqual(sent['timeout'], timeout)
        bounds = {'wall_seconds': timeout}
        for key, arg in [('prompt_bytes', 'max_prompt_bytes'), ('stdout_bytes', 'max_stdout_bytes'),
                         ('stderr_bytes', 'max_stderr_bytes'), ('changed_entries', 'max_entries'),
                         ('changed_bytes', 'max_total_bytes')]:
            bounds[key] = DEFAULTS[arg].default
            self.assertEqual(sent[arg], bounds[key])
        self.assertEqual(sent['max_file_bytes'], DEFAULTS['max_file_bytes'].default)
        self.assertEqual(request.bounds, bounds)

    def _claude(self):
        return claude._Run(self.tmp, setting=claude._remote_setting(),
                           dir_transport=claude._DirTransport(),
                           process_transport=claude._ProcessTransport())

    def test_claude_host(self):
        task = self._claude()
        with patch.object(place_run, 'run', wraps=place_run.run) as mechanism, \
                patch.object(remote, 'run_remote_developer',
                             wraps=remote.run_remote_developer) as host_run:
            self.assertEqual(task.run(), 0)
        self._check(mechanism, host_run, 'claude', claude._host_entry(), str(task.d6),
                    claude.HEAD, claude.BRANCH, 'src.py', task.developer['timeout_seconds'],
                    task.dir_transport, task.process_transport)
        self.assertEqual((task.d6 / 'src.py').read_bytes(), claude.CHANGED)

    def test_opencode_host(self):
        with patch.object(place_run, 'run', wraps=place_run.run) as mechanism, \
                patch.object(remote, 'run_remote_developer',
                             wraps=remote.run_remote_developer) as host_run:
            result, dirs, process = self._run()
        self._check(mechanism, host_run, 'opencode', self.entry, self.root,
                    opencode.HEAD, opencode.REF, 'source.py', 5, dirs, process)
        self.assertEqual(result.text, 'remote result')
        self.assertEqual(host_run.call_args.kwargs['prompt'], b'bounded task prompt')

    def test_missing_limit_reaches_no_host_and_records_no_place(self):
        task = self._claude()
        places = cli._OpenCodeRunPlace([self.entry])
        with patch.object(remote, 'DEFAULT_MAX_ENTRIES', None), \
                patch.object(remote, 'run_remote_developer') as host_run, \
                patch.object(place_run, 'run', wraps=place_run.run) as mechanism:
            self.assertEqual(task.run(), 1)
            self.assertEqual(task.developer['state'], 'DEVELOPER_UNAVAILABLE')
            self.assertEqual(task.developer['error_code'], place_run.PLACE_RUN_BOUND_MISSING)
            self.assertNotIn('run_place', task.developer)
            with self.assertRaises(opencode.DirectOpenCodeError) as caught:
                self._run(prelaunch_validate=places.wrap(lambda: True), overflow_to_local=True,
                          more_host_entries=(dict(self.entry, host='second.example'),))
            error = caught.exception
            self.assertEqual(error.direct_opencode_code, place_run.PLACE_RUN_BOUND_MISSING)
            self.assertEqual(error.launch_state, place_run.NOT_LAUNCHED)
            self.assertFalse(error.attempted)
            self.assertIsNone(places.place(error))
            self.assertEqual(mechanism.call_count, 2)
            host_run.assert_not_called()

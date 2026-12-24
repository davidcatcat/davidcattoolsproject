"""#4950: a Claude host run with the command tool has a practice repository.

Each run goes the real way from the delegate to the words sent to the host and
back into the Developer record. The host is scripted; as a real one, it reports
the practice repository's own directory when it is read without being told of
it. No SSH, network, host access or provider process. Fixed, harmless words
only (Owner #763 A).
"""

import json
import subprocess
import unittest
from unittest.mock import patch

from llmtool import claude_run_commands, remote_run_test_request, task_store
from llmtool import task_submission_cli as cli
from llmtool import test_request_run

import test_claude_host_commands_4139 as host
import test_developer_place_selection_4198 as places
import test_practice_packet_4950 as packets
import test_remote_claude_route_wiring_3718 as wiring

setUpModule = host.setUpModule
tearDownModule = host.tearDownModule

PRACTICE = claude_run_commands.PRACTICE_FIELD
PACKET_KEY = 'developer_practice_repository'
READ = ['src.py', 'tools/llmtool/tests/test_alpha.py']
WRITE = ['src.py']
GIT_ENTRY = {'path': '.git', 'status': 'added', 'kind': 'directory'}


class _Dirs(host._DirTransport):
    """The scripted host directory; it also runs a request's tests."""

    def __init__(self, *, creation_fails=False):
        super().__init__()
        self.creation_fails = creation_fails
        # Each step and whether the host was told of a practice repository.
        self.steps = []
        self.with_practice = set()

    def __call__(self, argv, script, timeout):
        words = list(argv)[list(argv).index('python3') + 5:]
        op, told = words[0], words[-1] == 'practice'
        self.steps.append((op, told))
        if op == 'tests':
            reply = {'ok': True, 'status': 0, 'output': ''}
        elif op == 'prepare' and told and self.creation_fails:
            reply = {'ok': False, 'code': 'PRACTICE_FAILED'}
        else:
            if op == 'prepare' and told:
                self.with_practice.add(words[3])
            result = super().__call__(argv, script, timeout)
            if op != 'collect' or told or words[3] not in self.with_practice:
                return result
            reply = json.loads(result.stdout)
            reply['entries'].insert(0, GIT_ENTRY)
        return subprocess.CompletedProcess(argv, 0, json.dumps(reply).encode('utf-8'), b'')


class _Process(host._ProofTransport):
    """The scripted CLI run; with a request channel it asks for the tests once."""

    def __init__(self):
        super().__init__()
        self.answers = []

    def __call__(self, argv, script, timeout):
        if argv[-1] != remote_run_test_request.LOADER:
            return super().__call__(argv, script, timeout)
        channel = timeout.request_channel
        status, text, digest = channel.requests.answer(channel.directory, 60)
        self.answers.append((status, text))
        channel.requests.count += 1
        channel.requests.results.append((status, digest))
        return super().__call__([*argv[:-1], '-'], script, timeout)


class PracticeClaudeRunTests(host._TmpCase):
    def _run(self, name, *, commands=('first',), **dirs):
        run = host._with_records(
            host._Run(self.tmp, name=name, dir_transport=_Dirs(**dirs),
                      process_transport=_Process()), self.tmp / ('records-' + name))
        places._deploy_tests(run, 'claude', commands=commands)
        run.patches.append(patch.object(cli, '_assignment_paths', return_value=(READ, WRITE)))
        status = run.run()
        task_store._check_developer_practice(run.developer)
        return status, run

    def test_a_run_with_the_command_tool_works_in_a_practice_repository(self):
        status, run = self._run('a')
        self.assertEqual((status, run.developer['state']), (0, 'DEVELOPER_RESPONDED'))
        # The run's directory, the fresh one of the tests, the run's again.
        self.assertEqual(run.dir_transport.steps, [
            ('prepare', True), ('collect', True), ('prepare', False), ('tests', False),
            ('remove', False), ('collect', True), ('remove', False)])
        self.assertEqual(run.process_transport.answers, [(0, b'')])
        self.assertEqual(run.developer['test_requests']['results'][0]['exit_code'], 0)
        self.assertEqual((run.d6 / 'src.py').read_bytes(), wiring.CHANGED)
        self.assertIs(run.developer[PRACTICE], True)
        self.assertEqual(packets._packet(run.developer)[PACKET_KEY], packets.PRACTICE_PART)

    def test_a_host_run_without_the_command_tool_has_none(self):
        # Commands are on at the second host only, so the prompt is the one
        # for a command tool while this run, on the first host, has none.
        status, run = self._run('b', commands=('second',))
        self.assertEqual((status, run.developer['state']), (0, 'DEVELOPER_RESPONDED'))
        [payload] = run.process_transport.runs
        self.assertEqual(host._tools(payload['args']), host.FILE_TOOLS_ARGS)
        self.assertIn('Without a command tool, do not use Git.', payload['args'][-1])
        self.assertEqual(run.dir_transport.steps,
                         [('prepare', False), ('collect', False), ('remove', False)])
        self.assertNotIn(PRACTICE, run.developer)
        self.assertNotIn(PACKET_KEY, packets._packet(run.developer))

    def test_a_failed_creation_starts_no_program_and_leaves_no_fact(self):
        status, run = self._run('c', creation_fails=True)
        self.assertEqual((status, run.developer['state'], run.developer['error_code']),
                         (1, 'DEVELOPER_UNAVAILABLE', 'PRACTICE_FAILED'))
        # One attempt, removed again; no second one without the repository.
        self.assertEqual(run.dir_transport.steps, [('prepare', True), ('remove', False)])
        self.assertEqual((run.process_transport.runs, run.process_transport.probes), ([], []))
        run.for_platform.assert_not_called()
        self.assertNotIn(PRACTICE, run.developer)

    def test_an_opencode_run_with_commands_has_none(self):
        run = host._with_records(places._OpenCodeDispatch(self.tmp, name='d'),
                                 self.tmp / 'records-d')
        places._deploy_tests(run, 'opencode')
        run.patches.append(patch.object(cli, '_assignment_paths', return_value=(READ, WRITE)))
        self.assertEqual(run.dispatch(), 0)
        [request] = run.requests
        self.assertIn(places.BASH, request['opencode_settings']['permissions'])
        self.assertNotIn('practice', request)
        with patch.object(test_request_run, 'run_test_request') as asked:
            request['request_tests'](directory='/work/current', timeout=9)
        self.assertNotIn('practice', asked.call_args.kwargs)
        self.assertNotIn('practice', request['prompt'].decode('utf-8'))
        self.assertNotIn(PRACTICE, run.store.task['developer'])


if __name__ == '__main__':
    unittest.main()

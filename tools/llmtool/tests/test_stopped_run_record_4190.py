"""Confirmed host deadlines, using recorded events and a controlled host clock."""

import json
import subprocess
import unittest
from unittest.mock import Mock, patch

from llmtool import developer_stopped_run, remote_run_dir, task_completion
import test_claude_host_commands_4139 as claude
import test_opencode_host_commands_4139 as opencode
import test_opencode_remote_fallback_3987 as fallback
import test_remote_run_dir_3718 as directory

setUpModule = claude.setUpModule
tearDownModule = claude.tearDownModule


class _Counts(claude._DirTransport):
    def __call__(self, argv, script, timeout):
        if fallback._words(argv)[0] == 'counts':
            self.ops.append('counts')
            return subprocess.CompletedProcess(
                argv, 0, b'{"ok":true,"changed_files":2,"changed_bytes":17}', b'')
        return super().__call__(argv, script, timeout)


def _stopped_stream(kind, events, *, last, confirmed=True):
    host = claude._host_script_namespace()
    host['time'] = Mock()
    host['time'].monotonic.return_value = last
    stream = host[kind](65536, commands=True)
    output = stream.feed(events)
    end = stream.activity.timeout_frame(100) if confirmed else b'T 0\n'
    frames = claude.STARTED + b'B boot-1\nS\nO %d\n' % len(output) + output + end

    def transport(argv, script, timeout):
        if argv[-1] != '-':
            return subprocess.CompletedProcess(argv, 255, b'', b'')
        return subprocess.CompletedProcess(argv, 0, frames, b'')

    return transport


def _proved(transport):
    """Report the host's complete proof before the launch, as a host with commands on does."""
    def proved(argv, script, timeout):
        result = transport(argv, script, timeout)
        if argv[-1] == '-' and 'required_points' in claude._payload(script):
            raw = json.dumps(dict(writes=True, reads=True, git=True, network=True,
                                  digest=claude.DIGEST)).encode()
            result.stdout = result.stdout.replace(b'S\n', b'P %d\n' % len(raw) + raw + b'S\n', 1)
        return result
    return proved


def _facts(events, age):
    return {'launch_state': 'LAUNCHED', 'stop_confirmed': True,
            'event_count': events, 'last_event_age_ms': age,
            'changed_files': 2, 'changed_bytes': 17}


class ClaudeStopTests(claude._TmpCase):
    def test_commands_and_events_until_stop(self):
        # Drop the normal result. The init event counts even though the host
        # filter omits it from the command stream.
        events = b'\n'.join(claude._command_stream().splitlines()[:-1]) + b'\n'
        run = claude._Run(
            self.tmp, setting=claude._remote(commands_on=True), dir_transport=_Counts(),
            process_transport=_proved(
                _stopped_stream('_ClaudeStreamFilter', events, last=100)))
        claude._with_records(run, self.tmp / 'records')
        self.assertEqual(run.run(), 1)
        record = run.developer
        self.assertEqual((record['state'], record['error_code']), ('BLOCKED', 'CLAUDE_TIMEOUT'))
        self.assertEqual(record['stopped_run'], _facts(6, 0))
        self.assertTrue(developer_stopped_run.valid(record))
        self.assertEqual(record['commands'], claude.EXPECTED_COMMANDS)
        self.assertNotIn(claude.TEST_OUTPUT, repr(record))
        self.assertEqual(run.dir_transport.ops, ['prepare', 'counts', 'remove'])
        self.assertEqual(run._worktree_diff(run.d6, None), ([], b''))

    def test_no_events_or_unconfirmed_stop(self):
        for name, confirmed in [('a', True), ('b', False)]:
            run = claude._Run(
                self.tmp, name=name, setting=claude._remote_setting(), dir_transport=_Counts(),
                process_transport=_stopped_stream('_ClaudeStreamFilter', b'', last=0,
                                                   confirmed=confirmed))
            self.assertEqual(run.run(), 1)
            self.assertNotIn('commands', run.developer)
            if confirmed:
                self.assertEqual(run.developer['stopped_run'], _facts(0, None))
            else:
                self.assertNotIn('stopped_run', run.developer)
                self.assertEqual(run.dir_transport.ops, ['prepare', 'remove'])


class OpenCodeStopTests(fallback._Case):
    def test_no_events_after_initial_command(self):
        events = opencode._line(opencode._event('make test', status='running'))
        dirs = _Counts()
        original = (self.root / 'source.py').read_bytes()
        tree = opencode._tree(self.root, 'source.py')
        with patch.object(task_completion, '_git', return_value=tree), \
                self.assertRaises(opencode.remote.DirectOpenCodeError) as caught:
            self._run(dir_transport=dirs, **opencode.commands_on(),
                      process_transport=_stopped_stream('_OpenCodeStreamFilter', events, last=3))
        self.assertEqual(dirs.ops, ['prepare', 'counts', 'remove'])
        self.assertEqual(list(self.root.iterdir()), [self.root / 'source.py'])
        self.assertEqual((self.root / 'source.py').read_bytes(), original)
        route = opencode.route
        dispatch = self.tmp / 'dispatch'
        dispatch.mkdir()
        run = route._Dispatch(dispatch, outcome=caught.exception, setting={
            'route': 'remote', 'host_entry': self.entry, 'remote_commands': 'on'})
        self.assertEqual(run.dispatch(), 1)
        record = run.store.task['developer']
        self.assertEqual((record['state'], record['error_code']),
                         ('DEVELOPER_OUTCOME_UNKNOWN', 'REMOTE_RUN_TIMEOUT'))
        self.assertEqual(record['stopped_run'], _facts(1, 97000))
        self.assertTrue(developer_stopped_run.valid(record))
        self.assertEqual(record['commands'], [{'command': 'make test', 'end': 'NO_RESULT'}])
        self.assertNotIn('build details', repr(record))


class DirectoryTests(unittest.TestCase):
    def test_only_totals_leave_the_host_before_removal(self):
        host = directory.HostProgramTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        run = host.prepared()
        (run / 'a.txt').write_bytes(b'alpha xyz\n')  # changed, same size
        (run / 'outside.txt').write_bytes(b'outside')

        def transport(*args):
            answer = host.host(*args)
            self.assertEqual(json.loads(answer.stdout),
                             {'ok': True, 'changed_files': 2, 'changed_bytes': 17})
            self.assertEqual(answer.stderr, b'')
            return answer

        counts = remote_run_dir.changed_counts(
            user=directory.USER, host=directory.HOST, repo_path=str(host.repo),
            directory=str(run), sha=host.sha_two, timeout=120,
            base=str(host.base), transport=transport)
        self.assertEqual(counts, {'changed_files': 2, 'changed_bytes': 17})
        self.assertTrue(host.remove(str(run))['ok'])
        self.assertFalse(run.exists())
        self.assertEqual(host.host.ops(), ['prepare', 'counts', 'remove'])

"""OpenCode host permissions, command evidence and delivery (#4139)."""

import base64
import dataclasses
import hashlib
import json
import os
import unittest
from unittest.mock import patch

from llmtool import claude_run_commands as bounds
from llmtool import deployment_setting
from llmtool import developer_place_selection as place_selection
from llmtool import opencode_run_commands as commands
from llmtool import remote_developer_run, remote_run_result, task_completion, task_store
from llmtool.developer_place_selection import NEEDS_PROOF
from llmtool.errors import LLMToolError

import test_opencode_remote_route_3987 as route
import test_opencode_remote_run_3987 as remote
import test_remote_opencode_sandbox_3987 as sandbox
import test_remote_run_dir_3718 as directory


# #4139: the permission action the installed CLI's version 2 settings know for
# running a command. The stream events below still use the earlier tool name.
BASH = {'action': 'shell', 'resource': '*', 'effect': 'allow'}
# A fixed, non-secret stand-in for the digest of a complete boundary probe.
_PROBE_DIGEST = hashlib.sha256(b'complete opencode boundary').hexdigest()


def commands_on(decisions=None):
    """Run keywords that turn commands on the way the product does.

    A selection whose own decision for the first named host is on, as after a
    complete boundary probe there; every other position keeps the default off
    answer. ``decisions`` (optional) collects what the run records.
    """
    evidence = deployment_setting.BoundaryEvidence(
        'first', 'opencode', 'place', _PROBE_DIGEST, writes_confined=True,
        reads_confined=True, git_protected=True, network_confined=True,
        probe_verified=True)
    decision = place_selection.Decision(
        'deployment', evidence, deployment_setting.Ability('on', 'place', _PROBE_DIGEST))
    recorded = [] if decisions is None else decisions
    return dict(selection=place_selection.Selection('opencode', first=decision),
                record_decision=lambda item, withheld=None: recorded.append((item, withheld)))


def _event(command, status='completed', code=0, call='first'):
    state = {'status': status, 'input': {'command': command},
             'metadata': {'exit': code, 'output': 'build details'},
             'output': 'test details'}
    return {'type': 'tool_use', 'sessionID': remote.SESSION,
            'part': {'tool': 'bash', 'callID': call, 'state': state}}


def _line(item):
    return json.dumps(item).encode() + b'\n'


def _tree(root, *names):
    records = []
    for name in names:
        data = (root / name).read_bytes()
        oid = hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()
        records.append(f'100644 blob {oid}\t{name}\0'.encode())
    return b''.join(records)


class HostTests(remote._RemoteCase):
    def test_command_permission_and_record_from_the_host_only(self):
        (self.root / 'asset').write_bytes(b'\xff')
        (self.root / '.gitignore').write_text('*.cache\n')
        tree = _tree(self.root, 'source.py', '.gitignore', 'asset')
        events = (_line(_event('make test')) +
                  _line(_event('make build', code=2, call='next')) + remote._events())
        with patch.object(task_completion, '_git', return_value=tree) as listing, \
                patch.object(remote, '_events', return_value=events):
            result, _, proc = self._run(**commands_on())
            listing.assert_called_once_with(
                self.root, ('ls-tree', '-r', '-z', '--full-tree', remote.HEAD))
        expected = json.loads(remote._encoded_settings())
        for obj in (expected, expected['agents'][remote.AGENT]):
            obj['permissions'].append(BASH)
        payload = proc.runs[0]
        self.assertEqual(json.loads(base64.b64decode(payload['opencode_settings_b64'])), expected)
        self.assertTrue(payload['opencode_commands'])
        self.assertEqual(result.commands, [{'command': 'make test', 'end': 'SUCCEEDED'},
                                           {'command': 'make build', 'end': 'FAILED'}])
        self.assertEqual(result.executed_host, self.entry['host'])
        outcome = dataclasses.replace(route._result(), executed_on='HOST',
                                      executed_host=self.entry['host'], commands=result.commands)
        # Commands on at the place of the pair: only this run's host proof decides.
        run = route._Dispatch(self.tmp, outcome=outcome, setting={
            'route': 'remote', 'host_entry': self.entry, 'remote_commands': 'on'})
        self.assertEqual(run.dispatch(), 0)
        self.assertEqual(run.runs[0]['selection'].command_need(0), NEEDS_PROOF)
        developer = run.store.task['developer']
        self.assertEqual(developer['commands'], result.commands)
        task_store._check_developer_commands(developer)
        with self.assertRaises(LLMToolError) as caught:
            task_store._check_developer_commands(dict(developer, provider_profile='agy'))
        self.assertEqual(caught.exception.task_store_error_code, 'DEVELOPER_COMMANDS_INVALID')

    def test_no_tool_for_absent_or_refused_commit_file(self):
        extra = self.root / 'extra.txt'
        extra.write_text('committed text')
        tree = _tree(self.root, 'source.py', 'extra.txt')
        os.link(extra, self.root / 'another')
        for opts in ({}, commands_on()):
            with self.subTest(opts=opts), patch.object(task_completion, '_git', return_value=tree):
                result, _, proc = self._run(**opts)
                self.assertIsNone(result.commands)
                self.assertEqual(base64.b64decode(proc.runs[0]['opencode_settings_b64']),
                                 remote._encoded_settings())

    def test_the_old_option_is_refused_as_unknown(self):
        with self.assertRaises(TypeError) as caught:
            self._run(remote_commands=True)
        self.assertIn('remote_commands', str(caught.exception))

    def test_launched_failure_keeps_screened_command_without_output(self):
        tree = _tree(self.root, 'source.py')
        with patch.object(task_completion, '_git', return_value=tree), \
                patch.object(remote, '_events', return_value=_line(_event('make test'))), \
                patch.object(bounds, 'command_withheld', return_value=True), \
                self.assertRaises(remote.DirectOpenCodeError) as caught:
            self._run(**commands_on(), process_transport=remote._ProcessTransport('failed'))
        self.assertEqual(caught.exception.commands,
                         [{'command': bounds.WITHHELD, 'end': 'SUCCEEDED'}])

    def test_evidence_bounds_and_running_call(self):
        events = [_event('make test', 'running'), _event('make test', 'error'),
                  _event('ls', 'running', call='second')]
        events.extend(_event('x' * 300, call=str(i)) for i in range(bounds.MAX_COMMANDS))
        records = commands.collect_commands(events)
        self.assertEqual(records[:2], [{'command': 'make test', 'end': 'FAILED'},
                                       {'command': 'ls', 'end': 'NO_RESULT'}])
        self.assertEqual(len(records), bounds.MAX_COMMANDS)
        self.assertEqual(len(records[-1]['command']), bounds.MAX_COMMAND_CHARS)
        self.assertTrue(bounds.valid_commands(records))


class StreamTests(sandbox._OpenCodeCase):
    def test_host_drops_command_output_before_transport(self):
        # The host now recognises the command tool by the rule after deny-all.
        self.settings['permissions'].insert(
            0, {'action': '*', 'resource': '*', 'effect': 'deny'})
        self.settings['permissions'].append(BASH)
        self.cli = sandbox._make_cli(self.cli.parent, self.marker,
                                     output=_line(_event('make test', code=1)))
        _, code, out, _, _ = self._run()
        self.assertEqual(code, 0)
        self.assertNotIn(b'details', out)
        self.assertEqual(commands.collect_commands([json.loads(out)]),
                         [{'command': 'make test', 'end': 'FAILED'}])


class DeliveryTests(unittest.TestCase):
    def test_committed_ignore_rules_and_write_list_still_apply(self):
        host = directory.HostProgramTests()
        self.addCleanup(host.doCleanups)
        host.setUp()
        origin = host.root / 'origin'
        (origin / '.gitignore').write_text('*.cache\n')
        host._commit(origin, 'ignore build cache')
        host.sha_two = directory._git('-C', origin, 'rev-parse', 'HEAD')
        run = host.prepared()
        (run / 'test.cache').write_text('ignored')
        (run / 'stray.txt').write_text('outside')
        entries = host.collect(str(run))['entries']
        self.assertEqual([e['path'] for e in entries], ['stray.txt'])
        code, paths = remote_run_result.check_returned_set(
            remote_developer_run._to_screen_entries(entries), ['a.txt'], 4096, 65536, 100)
        self.assertEqual((code, paths), ('REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS', ()))

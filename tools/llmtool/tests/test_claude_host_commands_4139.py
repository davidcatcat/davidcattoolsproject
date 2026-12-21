"""#4139: the command tool of a Claude Developer run on a remote host.

Source: Owner 2026-12-12, #4139 relay c7648178479 decision 2 (Developers may
run commands and tests themselves, tests only on EC2 or GitHub Actions and
never on the Owner's Mac; the PM is told what was run).

No SSH, network, host access or provider process: the Claude runs go through
the injected transports and route runner of test_remote_claude_route_wiring_3718
(as test_developer_run_place_3963 does). The stream-filter tests run the real
host script locally through the stand-in sandbox of
test_remote_run_process_3718, with a stand-in CLI that only prints a recorded
event stream (as test_remote_claude_stream_bound_3718 does). Commands and
outputs are fixed, non-secret words only (Owner #763 A).
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import claude_run_commands as commands
from llmtool import remote_run_process as rrp
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool import test_output_excerpts
from llmtool.developer_routes import RouteError, load_route_config
from llmtool.developer_routes.base import MAX_STDOUT_BYTES
from llmtool.developer_routes.claude import ClaudeRoute, _ClaudeStdoutCollector
from llmtool.errors import LLMToolError

from test_claude_several_hosts_3718 import FIRST, SECOND, _first, _run_with_full, _second
from test_remote_claude_route_wiring_3718 import (
    EFFORT, LOCAL_EXECUTABLE, MODEL, SESSION, STARTED, _DirTransport, _ProcessTransport, _Run,
    _TmpCase, _expected_args, _host_entry, _local_runner, _never, _payload, _remote_setting,
    setUpModule, tearDownModule)
from test_remote_run_process_3718 import (
    _STANDIN_SANDBOX_BODY, _local_script_transport, _make_standin_executable)

__all__ = ('setUpModule', 'tearDownModule')

FILE_TOOLS_ARGS = ['--tools', 'Read,Edit,Write,Glob,Grep']
COMMAND_TOOL_ARGS = ['--tools', 'Read,Edit,Write,Glob,Grep,Bash', '--allowedTools', 'Bash']
TEST_COMMAND = 'python3 -m unittest discover -s tests'
BUILD_COMMAND = 'make build'
LIST_COMMAND = 'ls -la'
TEST_OUTPUT = 'Ran 3 tests in 0.1s OK'
BUILD_OUTPUT = 'make: no rule to make target build'


def _bash(tool_id, command):
    return {'type': 'assistant', 'message': {'content': [
        {'type': 'tool_use', 'id': tool_id, 'name': 'Bash',
         'input': {'command': command, 'description': 'step'}}]}}


def _bash_result(tool_id, is_error, text):
    return {'type': 'user', 'message': {'content': [
        {'type': 'tool_result', 'tool_use_id': tool_id, 'is_error': is_error,
         'content': text}]}}


RESULT_EVENT = {'type': 'result', 'subtype': 'success', 'is_error': False,
                'session_id': SESSION, 'result': 'Changed src.py.',
                'usage': {'input_tokens': 3, 'output_tokens': 2},
                'modelUsage': {MODEL: {'outputTokens': 2}}}


def _lines(events):
    return b''.join(json.dumps(event).encode('utf-8') + b'\n' for event in events)


def _command_stream():
    """A recorded run: a test run that passed, a build that failed, and a
    listing whose result never came back."""
    return _lines([
        {'type': 'system', 'subtype': 'init'},
        _bash('toolu_a', TEST_COMMAND), _bash_result('toolu_a', False, TEST_OUTPUT),
        _bash('toolu_b', BUILD_COMMAND), _bash_result('toolu_b', True, BUILD_OUTPUT),
        _bash('toolu_c', LIST_COMMAND),
        RESULT_EVENT,
    ])


class _CommandTransport(_ProcessTransport):
    """The scripted remote CLI run of the harness, with _command_stream()."""

    def __call__(self, argv, script, timeout):
        argv = list(argv)
        if argv[-1] != '-':
            return super().__call__(argv, script, timeout)
        self.runs.append(_payload(script))
        if self.on_run is not None:
            self.on_run()
        out = _command_stream()
        frames = (STARTED + b'B boot-1\nS\n' + b'O %d\n' % len(out) + out + b'E 0\n' +
                  b'X 0\n')
        return subprocess.CompletedProcess(argv, 0, frames, b'')


DIGEST = hashlib.sha256(b'complete boundary for this run').hexdigest()


class _ProofTransport(_CommandTransport):
    """Report the probe before either refusing or starting the scripted CLI.

    ``plain`` starts the harness's own scripted run (no command events)
    in place of _command_stream().
    """

    def __init__(self, *, network=True, plain=False, on_run=None):
        super().__init__(on_run=on_run)
        self.evidence = dict(writes=True, reads=True, git=True, network=network, digest=DIGEST)
        self.probes = []
        self.plain = plain

    def _started(self, argv, script, timeout):
        if self.plain:
            return _ProcessTransport.__call__(self, argv, script, timeout)
        return super().__call__(argv, script, timeout)

    def __call__(self, argv, script, timeout):
        if argv[-1] == '-':
            payload = _payload(script)
            if 'required_points' in payload:
                self.probes.append(payload)
                raw = json.dumps(self.evidence).encode()
                frame = b'P %d\n' % len(raw) + raw
                if not all(self.evidence[key] for key in payload['required_points']):
                    return subprocess.CompletedProcess(
                        argv, 0, STARTED + b'B boot-1\n' + frame +
                        b'R BOUNDARY_UNPROVED\n', b'')
                result = self._started(argv, script, timeout)
                result.stdout = result.stdout.replace(b'S\n', frame + b'S\n', 1)
                return result
        return self._started(argv, script, timeout)


def _with_records(run, root):
    """Exercise the real atomic writer alongside the injected Task store."""
    files = task_store.TaskStore(root)
    run.store._dirfd = files._dirfd
    run.store._write_sidecar_at = files._write_sidecar_at
    run.records = files.root
    return run


def _remote(*entries, commands_on=False, full_to_mac=False):
    """The pair for remote Claude places, with commands on at each or at none."""
    value = {'route': 'remote', 'host_entries': list(entries or [_host_entry()])}
    if commands_on:
        value['remote_commands'] = 'on'
    if full_to_mac:
        value['full_to_mac'] = 'on'
    return value


def _tools(args):
    index = args.index('--tools')
    return args[index:args.index('--permission-mode')]


def _command_args(prompt):
    return ClaudeRoute({'executable': LOCAL_EXECUTABLE}).build_argv(
        LOCAL_EXECUTABLE, {'model': MODEL, 'effort': EFFORT, 'prompt': prompt,
                           commands.REQUEST_KEY: True})[1:]


EXPECTED_COMMANDS = [{'command': TEST_COMMAND, 'end': commands.END_SUCCEEDED},
                     {'command': BUILD_COMMAND, 'end': commands.END_FAILED},
                     {'command': LIST_COMMAND, 'end': commands.END_NO_RESULT}]


class HostRunToolTests(_TmpCase):
    def _host_run(self, commands_on, *, name='a', transport=None):
        """A host run of the pair: commands on with the host's complete proof, or off."""
        if transport is None:
            transport = _ProofTransport() if commands_on else _CommandTransport()
        run = _Run(self.tmp, name=name, setting=_remote(commands_on=commands_on),
                   dir_transport=_DirTransport(), process_transport=transport)
        return _with_records(run, self.tmp / ('records-' + name))

    def test_commands_on_with_the_proof_give_a_host_run_the_command_tool(self):
        run = self._host_run(True)
        self.assertEqual(run.run(), 0)
        args = run.process_transport.runs[0]['args']
        self.assertEqual(_tools(args), COMMAND_TOOL_ARGS)
        self.assertEqual(args, _command_args(args[-1]))
        self.assertEqual(run.developer['state'], 'DEVELOPER_RESPONDED')

    def test_commands_off_give_the_file_tools_of_main(self):
        run = self._host_run(False)
        self.assertEqual(run.run(), 0)
        args = run.process_transport.runs[0]['args']
        self.assertEqual(_tools(args), FILE_TOOLS_ARGS)
        self.assertEqual(args, _expected_args(args[-1]))
        self.assertNotIn(commands.FIELD, run.developer)

    def test_the_record_lists_each_command_and_its_end_without_output(self):
        run = self._host_run(True)
        self.assertEqual(run.run(), 0)
        developer = run.developer
        self.assertEqual(developer[commands.FIELD], EXPECTED_COMMANDS)
        self.assertNotIn('stopped_run', developer)
        stored = json.dumps(developer)
        self.assertNotIn(TEST_OUTPUT, stored)
        self.assertNotIn(BUILD_OUTPUT, stored)
        task_store._check_developer_commands(developer)

    def test_a_run_that_started_no_command_records_an_empty_list(self):
        run = self._host_run(True, transport=_ProofTransport(plain=True))
        self.assertEqual(run.run(), 0)
        self.assertEqual(run.developer[commands.FIELD], [])

    def test_a_file_outside_the_write_list_is_refused_with_the_code_of_main(self):
        runs = []

        def stray():
            (runs[0].d6 / 'stray.txt').write_bytes(b'stray\n')
        run = self._host_run(True, transport=_ProofTransport(on_run=stray))
        runs.append(run)
        self.assertEqual(run.run(), 1)
        self.assertEqual(_tools(run.process_transport.runs[0]['args']), COMMAND_TOOL_ARGS)
        developer = run.developer
        self.assertEqual(developer['state'], 'BLOCKED')
        self.assertEqual(developer['error_code'], 'CLAUDE_WRITE_SCOPE_VIOLATION')
        self.assertIsNone(developer['artifact'])
        self.assertEqual(developer[commands.FIELD], EXPECTED_COMMANDS)

    def test_a_route_configuration_that_cannot_be_read_refuses_before_any_run(self):
        real_load = load_route_config
        # A directory where the routes file should be: reading it fails.
        unreadable = self.tmp / 'unreadable-routes.json'
        unreadable.mkdir()
        # A routes file whose remote_commands value is not a plain on or off.
        routes = real_load()['routes']
        not_plain = self.tmp / 'not-plain-routes.json'
        not_plain.write_text(json.dumps({'schema_version': 1, 'routes': {
            'agy': routes['agy'],
            'claude': dict(routes['claude'], **{commands.SETTING_KEY: 'yes'})}}))
        for name, path in (('a', unreadable), ('b', not_plain)):
            with self.subTest(path=path.name):
                # The code main gives for this file.
                with self.assertRaises(RouteError) as main_caught:
                    real_load(path)
                self.assertEqual(main_caught.exception.code, 'ROUTE_CONFIG_INVALID')
                run = _Run(self.tmp, name=name, setting=_remote_setting(),
                           route_runner=_never, dir_transport=_DirTransport(),
                           process_transport=_CommandTransport())
                # The real reader, sent to this file in place of the default one.
                run.patches.append(mock.patch.object(
                    cli, 'load_route_config',
                    side_effect=lambda path=None, bad=path: real_load(
                        bad if path is None else path)))
                with run.active():
                    with self.assertRaises(RouteError) as caught:
                        run.delegate()
                self.assertEqual(caught.exception.code, main_caught.exception.code)
                # Refused before the Task write, any host call or any run.
                self.assertEqual(run.store.writes, 0)
                self.assertIsNone(run.developer)
                self.assertEqual(run.dir_transport.ops, [])
                self.assertEqual(run.process_transport.runs, [])
                self.assertEqual(run.process_transport.host_checks, 0)


class MacRunToolTests(_TmpCase):
    def _assert_file_tools(self, requests):
        self.assertEqual(len(requests), 1)
        request = requests[0][0]
        self.assertNotIn(commands.REQUEST_KEY, request)
        args = ClaudeRoute({'executable': LOCAL_EXECUTABLE}).build_argv(
            LOCAL_EXECUTABLE, request)[1:]
        self.assertEqual(_tools(args), FILE_TOOLS_ARGS)
        self.assertEqual(args, _expected_args(request['prompt']))

    def test_a_mac_run_has_the_file_tools(self):
        requests = []
        run = _Run(self.tmp, setting=json.dumps({'route': 'mac'}).encode('utf-8'),
                   route_runner=_local_runner(requests), dir_transport=_never,
                   process_transport=_never)
        self.assertEqual(run.run(), 0)
        self._assert_file_tools(requests)
        self.assertNotIn(commands.FIELD, run.developer)
        self.assertNotIn('stopped_run', run.developer)

    def test_a_run_sent_to_the_mac_by_full_hosts_has_the_file_tools(self):
        # Commands on at both hosts or at none: the local place has none.
        for name, value in (('a', True), ('b', False)):
            with self.subTest(commands_on=value):
                requests = []
                run = _Run(
                    self.tmp, name=name,
                    setting=_remote(_first(), _second(), commands_on=value, full_to_mac=True),
                    route_runner=_local_runner(requests), dir_transport=_DirTransport(),
                    process_transport=_ProcessTransport())
                self.assertEqual(_run_with_full(run, FIRST, SECOND), 0)
                self._assert_file_tools(requests)
                self.assertNotIn(commands.FIELD, run.developer)


class SettingReaderTests(_TmpCase):
    def _write(self, value=None, *, present=False):
        routes = load_route_config()['routes']
        claude = dict(routes['claude'])
        if present:
            claude[commands.SETTING_KEY] = value
        path = self.tmp / 'routes.json'
        path.write_text(json.dumps({'schema_version': 1,
                                    'routes': {'agy': routes['agy'], 'claude': claude}}))
        return path

    def test_the_reader_refuses_the_old_command_key_for_on_and_off(self):
        for value in ('on', 'off'):
            with self.subTest(value=value):
                with self.assertRaises(RouteError) as caught:
                    load_route_config(self._write(value, present=True))
                self.assertEqual(caught.exception.code, 'ROUTE_CONFIG_INVALID')

    def test_a_configuration_without_the_old_key_loads_as_before(self):
        loaded = load_route_config(self._write())
        shipped = load_route_config()['routes']
        self.assertEqual(loaded['routes']['agy'], shipped['agy'])
        self.assertEqual(loaded['routes']['claude'], shipped['claude'])

    def test_the_configuration_fallback_helpers_are_gone(self):
        for name in ('remote_commands_on', 'command_tool_wanted', 'setting_value_ok'):
            self.assertFalse(hasattr(commands, name))


class CommandRecordTests(unittest.TestCase):
    def test_the_list_is_bounded(self):
        long_command = 'echo' + ' word' * 80
        events = [_bash('toolu_long', long_command), _bash('toolu_lines', 'make build\nmake test')]
        for index in range(commands.MAX_COMMANDS + 6):
            events.append(_bash('toolu_%d' % index, LIST_COMMAND))
            events.append(_bash_result('toolu_%d' % index, False, TEST_OUTPUT))
        found = commands.collect_commands(events)
        self.assertEqual(len(found), commands.MAX_COMMANDS)
        self.assertEqual(len(found[0]['command']), commands.MAX_COMMAND_CHARS)
        self.assertEqual(found[1], {'command': 'make build make test',
                                    'end': commands.END_NO_RESULT})
        self.assertTrue(commands.valid_commands(found))


def _kept_command(tool_id, command):
    return {'type': 'assistant', 'message': {'content': [
        {'type': 'tool_use', 'name': 'Bash', 'input': {'command': command}, 'id': tool_id}]}}


def _kept_result(tool_id, is_error):
    return {'type': 'user', 'message': {'content': [
        {'type': 'tool_result', 'tool_use_id': tool_id, 'is_error': is_error}]}}


# What may cross from the host for _command_stream(): ids, bounded commands
# and failure flags only.
EXPECTED_KEPT = [_kept_command('toolu_a', TEST_COMMAND), _kept_result('toolu_a', False),
                 _kept_command('toolu_b', BUILD_COMMAND), _kept_result('toolu_b', True),
                 _kept_command('toolu_c', LIST_COMMAND), RESULT_EVENT]


def _events(stream):
    return [json.loads(line) for line in stream.decode('utf-8').splitlines() if line.strip()]


def _file_tool_args(prompt):
    return ClaudeRoute({'executable': LOCAL_EXECUTABLE}).build_argv(
        LOCAL_EXECUTABLE, {'model': MODEL, 'effort': EFFORT, 'prompt': prompt})[1:]


def _host_stdout(frames):
    """The stdout bytes the host script itself sent, from its raw frames."""
    pos = frames.index(b'\n') + 1
    out = bytearray()
    while pos < len(frames):
        nl = frames.index(b'\n', pos)
        header = frames[pos:nl]
        pos = nl + 1
        if header[:2] in (b'O ', b'E ', b'G '):
            size = int(header[2:])
            if header[:1] == b'O':
                out.extend(frames[pos:pos + size])
            pos += size
    return bytes(out)


def _script_payload(script):
    marker = "base64.b64decode('"
    start = script.index(marker) + len(marker)
    return json.loads(base64.b64decode(script[start:script.index("'", start)]).decode('utf-8'))


class HostStreamFilterTests(unittest.TestCase):
    """The real host script and the Mac receipt filter, from one recorded stream."""

    @classmethod
    def setUpClass(cls):
        cls._sandbox_dir = tempfile.mkdtemp(prefix='commands-sandbox-')
        tool = Path(cls._sandbox_dir) / 'bwrap'
        tool.write_text(f'#!{sys.executable} -IS\n{_STANDIN_SANDBOX_BODY}', encoding='utf-8')
        tool.chmod(0o755)
        cls._sandbox_tool = str(tool)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._sandbox_dir, ignore_errors=True)

    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name)
        self.remote = self.tmp / 'remote'
        self.remote.mkdir()
        self.config = self.tmp / 'config'
        self.config.mkdir()
        self.frames = []
        self.scripts = []

    def _run(self, raw, args, *, max_stdout_bytes=65536):
        body = ('import sys\n'
                f'sys.stdout.buffer.write({raw!r})\n'
                'sys.stdout.buffer.flush()\n')
        cli_path = _make_standin_executable(self.tmp, 'fake_claude.py', body)
        inner = _local_script_transport()

        def transport(argv, script, timeout):
            self.scripts.append(script)
            result = inner(argv, script, timeout)
            self.frames.append(result.stdout)
            return result

        runner = rrp.build_remote_runner(
            host='host.example', user='runner', remote_executable=str(cli_path),
            remote_dir=str(self.remote), expected_executable=LOCAL_EXECUTABLE,
            config_dir=str(self.config), max_stdout_bytes=max_stdout_bytes,
            sandbox_executable=self._sandbox_tool, transport=transport)
        return runner([LOCAL_EXECUTABLE, *args], str(self.remote), {}, 30)

    def test_with_the_setting_on_only_ids_commands_and_failure_flags_cross(self):
        raw = _command_stream()
        code, out, _err = self._run(raw, _command_args('prompt'))
        self.assertEqual(code, 0)
        self.assertIs(_script_payload(self.scripts[0]).get('claude_commands'), True)
        # The host-side filter: what the host itself sent.
        host_sent = _host_stdout(self.frames[0])
        self.assertEqual(_events(host_sent), EXPECTED_KEPT)
        for text in (TEST_OUTPUT, BUILD_OUTPUT, 'step'):
            self.assertNotIn(text.encode('utf-8'), host_sent)
        # The Mac-side filter, fed the same recorded stream, keeps the same.
        receipt = rrp._ClaudeStreamFilter(MAX_STDOUT_BYTES, commands=True)
        self.assertEqual(receipt.feed(raw) + receipt.finish(), host_sent)
        self.assertEqual(out, host_sent)
        collector = _ClaudeStdoutCollector(MAX_STDOUT_BYTES, commands=True)
        collector.feed(raw)
        self.assertEqual(collector.finish(), host_sent)
        # The Developer record is filled from that filtered stream.
        route = ClaudeRoute({'executable': LOCAL_EXECUTABLE})
        route._command_tool = True
        parsed = route.parse_output(out, b'', '')
        self.assertEqual(parsed['status'], 'DONE')
        self.assertEqual(route.run_commands(), EXPECTED_COMMANDS)

    def test_with_the_setting_off_the_stream_is_that_of_main(self):
        raw = _command_stream()
        code, out, _err = self._run(raw, _file_tool_args('prompt'))
        self.assertEqual(code, 0)
        self.assertNotIn('claude_commands', _script_payload(self.scripts[0]))
        self.assertEqual(_events(out), [RESULT_EVENT])
        self.assertEqual(_host_stdout(self.frames[0]), out)
        receipt = rrp._ClaudeStreamFilter(MAX_STDOUT_BYTES)
        self.assertEqual(receipt.feed(raw) + receipt.finish(), out)

    def test_many_or_very_long_commands_are_cut_at_the_bound_of_main(self):
        many = []
        for index in range(200):
            many.append(_bash('toolu_%d' % index, LIST_COMMAND))
            many.append(_bash_result('toolu_%d' % index, False, TEST_OUTPUT))
        very_long = [_bash('toolu_long', 'echo ' + 'w' * 8192)]
        for name, events in (('many', many), ('long', very_long)):
            raw = _lines(events + [RESULT_EVENT])
            with self.subTest(stream=name):
                with self.assertRaises(RouteError) as caught:
                    self._run(raw, _command_args('prompt'), max_stdout_bytes=4096)
                self.assertEqual(caught.exception.code, rrp.REMOTE_OUTPUT_TOO_LARGE)
                # Fed as the host reads it: chunks of at most 8192 bytes.
                receipt = rrp._ClaudeStreamFilter(4096, commands=True)
                with self.assertRaises(rrp._ClaudeStreamTooLarge):
                    for start in range(0, len(raw), 8192):
                        receipt.feed(raw[start:start + 8192])
                    receipt.finish()
        # Under a larger bound one long command keeps only its bounded text.
        receipt = rrp._ClaudeStreamFilter(65536, commands=True)
        kept = receipt.feed(_lines(very_long)) + receipt.finish()
        self.assertEqual(_events(kept), [_kept_command(
            'toolu_long', ('echo ' + 'w' * 8192)[:commands.MAX_COMMAND_CHARS])])


def _host_script_namespace():
    """The host script's own definitions, loaded without running it."""
    namespace = {'__name__': 'llmtool_host_script_4139'}
    exec(compile(rrp._REMOTE_SCRIPT_TEMPLATE, '<host-script>', 'exec'), namespace)
    return namespace


def _withhold_build(text):
    """The injected decision: withhold only the build command."""
    return text == BUILD_COMMAND


def _failing_decision(_text):
    raise RuntimeError('decision failed')


# What crosses from the host for _command_stream() when the build command is
# withheld: its call id and the marker, in its place, with its result flag.
EXPECTED_WITHHELD_KEPT = [
    _kept_command('toolu_a', TEST_COMMAND), _kept_result('toolu_a', False),
    _kept_command('toolu_b', commands.WITHHELD), _kept_result('toolu_b', True),
    _kept_command('toolu_c', LIST_COMMAND), RESULT_EVENT]

EXPECTED_WITHHELD_COMMANDS = [
    {'command': TEST_COMMAND, 'end': commands.END_SUCCEEDED},
    {'command': commands.WITHHELD, 'end': commands.END_FAILED},
    {'command': LIST_COMMAND, 'end': commands.END_NO_RESULT}]


class HostWithheldMarkerTests(unittest.TestCase):
    """A command the Mac would withhold leaves the host only as the marker."""

    def setUp(self):
        self.host = _host_script_namespace()

    def _host_sent(self, decision):
        host_filter = self.host['_ClaudeStreamFilter'](
            MAX_STDOUT_BYTES, commands=True, withheld=decision)
        raw = _command_stream()
        return host_filter.feed(raw) + host_filter.finish()

    def test_the_host_filter_sends_the_marker_only_for_a_withheld_command(self):
        sent = self._host_sent(_withhold_build)
        self.assertEqual(_events(sent), EXPECTED_WITHHELD_KEPT)
        for text in (BUILD_COMMAND, TEST_OUTPUT, BUILD_OUTPUT):
            self.assertNotIn(text.encode('utf-8'), sent)
        # A decision that withholds nothing sends every bounded command.
        self.assertEqual(_events(self._host_sent(lambda _text: False)), EXPECTED_KEPT)
        # A decision that fails withholds.
        self.assertEqual(
            [event['message']['content'][0]['input']['command']
             for event in _events(self._host_sent(_failing_decision))
             if event['type'] == 'assistant'],
            [commands.WITHHELD] * 3)

    def test_the_host_decides_with_the_mac_screen(self):
        self.assertNotEqual(commands.host_screen_source(), commands._HOST_SCREEN_FALLBACK)
        self.assertEqual(self.host['_CLAUDE_COMMAND_LIMITS'][4], commands.WITHHELD)
        for name in commands._HOST_SCREEN_PATTERNS:
            with self.subTest(pattern=name):
                self.assertEqual(self.host[name].pattern,
                                 getattr(test_output_excerpts, name).pattern)
                self.assertEqual(self.host[name].flags,
                                 getattr(test_output_excerpts, name).flags)
        for text in (TEST_COMMAND, BUILD_COMMAND, LIST_COMMAND, commands.WITHHELD):
            with self.subTest(text=text):
                self.assertIs(self.host['_claude_command_withheld'](text),
                              commands.command_withheld(text))

    def test_a_withheld_command_keeps_its_place_and_end_in_the_record(self):
        host_sent = self._host_sent(_withhold_build)
        # The Mac-side filter, fed what the host sent, keeps it unchanged.
        receipt = rrp._ClaudeStreamFilter(MAX_STDOUT_BYTES, commands=True)
        received = receipt.feed(host_sent) + receipt.finish()
        self.assertEqual(received, host_sent)
        # The Mac-side filter with the same decision, fed the recorded stream,
        # keeps what the host sent.
        direct = rrp._ClaudeStreamFilter(MAX_STDOUT_BYTES, commands=True,
                                         withheld=_withhold_build)
        self.assertEqual(direct.feed(_command_stream()) + direct.finish(), host_sent)
        collector = _ClaudeStdoutCollector(MAX_STDOUT_BYTES, commands=True)
        collector.feed(received)
        route = ClaudeRoute({'executable': LOCAL_EXECUTABLE})
        route._command_tool = True
        parsed = route.parse_output(collector.finish(), b'', '')
        self.assertEqual(parsed['status'], 'DONE')
        self.assertEqual(route.run_commands(), EXPECTED_WITHHELD_COMMANDS)
        # The record's own screen accepts it.
        task_store._check_developer_commands(
            {'provider_profile': 'claude', commands.FIELD: route.run_commands()})


class StoreFieldTests(unittest.TestCase):
    def _developer(self, **changes):
        developer = {'provider_profile': 'claude'}
        developer.update(changes)
        return developer

    def test_the_store_accepts_the_bounded_shape_and_a_record_without_it(self):
        self.assertIn(commands.FIELD, task_store._DEVELOPER_OPTIONAL_FIELDS)
        task_store._check_developer_commands(self._developer())
        for value in ([], EXPECTED_COMMANDS,
                      [{'command': commands.WITHHELD, 'end': commands.END_ENDED}],
                      [{'command': LIST_COMMAND, 'end': commands.END_SUCCEEDED}] *
                      commands.MAX_COMMANDS):
            with self.subTest(value=value):
                task_store._check_developer_commands(self._developer(commands=value))

    def test_the_store_refuses_any_other_shape(self):
        item = {'command': LIST_COMMAND, 'end': commands.END_SUCCEEDED}
        bad = (None, {}, 'ls', [None], [{'command': LIST_COMMAND}],
               [dict(item, end='DONE')], [dict(item, command='')],
               [dict(item, command='x' * (commands.MAX_COMMAND_CHARS + 1))],
               [dict(item, command='make\nbuild')], [dict(item, output=TEST_OUTPUT)],
               [item] * (commands.MAX_COMMANDS + 1))
        cases = [self._developer(commands=value) for value in bad]
        cases.append(self._developer(provider_profile='agy', commands=[]))
        for developer in cases:
            with self.subTest(developer=developer):
                with self.assertRaises(LLMToolError) as caught:
                    task_store._check_developer_commands(developer)
                self.assertEqual(caught.exception.task_store_error_code,
                                 commands.COMMANDS_INVALID)


if __name__ == '__main__':
    unittest.main()

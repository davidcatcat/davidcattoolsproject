"""#3484 on a host (#3718): bound the kept Claude stream, not what the CLI read.

Every host call runs the real host script locally through the same stand-in
sandbox the other #3718 tests use; no SSH, network or host access happens. The
padding here is synthetic and is only read/stream volume, never a credential.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from llmtool import remote_run_process as rrp
from llmtool.developer_routes import RouteError
from llmtool.developer_routes.claude import (
    ClaudeRoute,
    _collect_outside_reads,
    map_remote_stream,
)

from test_remote_run_process_3718 import (
    _STANDIN_SANDBOX_BODY,
    _local_script_transport,
    _make_standin_executable,
)

SESSION = '12345678-1234-4123-8123-123456789abc'
MODEL = 'claude-test-model'
_SANDBOX_DIR = None
_SANDBOX_TOOL = None


def setUpModule():
    global _SANDBOX_DIR, _SANDBOX_TOOL
    _SANDBOX_DIR = tempfile.mkdtemp(prefix='stream-bound-sandbox-')
    tool = Path(_SANDBOX_DIR) / 'bwrap'
    tool.write_text(f'#!{sys.executable} -IS\n{_STANDIN_SANDBOX_BODY}', encoding='utf-8')
    tool.chmod(0o755)
    _SANDBOX_TOOL = str(tool)


def tearDownModule():
    if _SANDBOX_DIR is not None:
        import shutil
        shutil.rmtree(_SANDBOX_DIR, ignore_errors=True)


def _assistant_line(host_dir, outside='/opt/outside/notes.txt'):
    event = {
        'type': 'assistant',
        'message': {'role': 'assistant', 'content': [
            {'type': 'tool_use', 'id': 't1', 'name': 'Read',
             'input': {'file_path': host_dir + '/src.py'}},
            {'type': 'tool_use', 'id': 't2', 'name': 'Read',
             'input': {'file_path': outside}},
            {'type': 'tool_use', 'id': 't3', 'name': 'Glob',
             'input': {'pattern': '*.py', 'path': host_dir + '/other'}},
        ]},
    }
    return json.dumps(event, separators=(',', ':'))


def _result_line(text='Done.'):
    return json.dumps({
        'type': 'result', 'subtype': 'success', 'is_error': False,
        'session_id': SESSION, 'result': text,
        'usage': {'input_tokens': 3, 'output_tokens': 2},
        'modelUsage': {MODEL: {'outputTokens': 2}},
    }, separators=(',', ':'))


def _user_tool_result_line(size):
    return json.dumps({
        'type': 'user',
        'message': {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 't1', 'content': 'x' * size},
        ]},
    }, separators=(',', ':'))


def _lines(parts):
    return ('\n'.join(parts) + '\n').encode('utf-8')


def _mac_kept(raw):
    collector = ClaudeRoute({'executable': '/bin/claude'}).stdout_collector()
    collector.feed(raw)
    return collector.finish()


def _events(stream):
    return [json.loads(line) for line in stream.decode('utf-8').splitlines() if line.strip()]


class _Case(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name)
        self.remote = self.tmp / 'remote'
        self.remote.mkdir()
        self.config = self.tmp / 'config'
        self.config.mkdir()

    def _cli(self, payload):
        body = (
            'import sys\n'
            f'sys.stdout.buffer.write({payload!r})\n'
            'sys.stdout.buffer.flush()\n'
        )
        return _make_standin_executable(self.tmp, 'fake_claude.py', body)

    def _runner(self, cli, *, max_stdout_bytes=4096, claude=True):
        return rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable=str(cli),
            remote_dir=str(self.remote),
            expected_executable='/local/claude',
            config_dir=str(self.config) if claude else None,
            max_stdout_bytes=max_stdout_bytes,
            sandbox_executable=_SANDBOX_TOOL,
            transport=_local_script_transport(),
        )

    def _run(self, runner):
        return runner(['/local/claude'], str(self.remote), {}, 30)


class LargeReadsKeepSmallStreamTests(_Case):
    def test_large_reads_with_small_kept_part_finish_like_the_mac(self):
        raw = _lines([
            _assistant_line(str(self.remote)),
            _user_tool_result_line(64 * 1024),
            _user_tool_result_line(64 * 1024),
            _result_line('Completed edit.'),
        ])
        self.assertGreater(len(raw), 4096)
        code, out, err = self._run(self._runner(self._cli(raw), max_stdout_bytes=4096))
        self.assertEqual(code, 0)
        self.assertEqual(err, b'')
        self.assertLessEqual(len(out), 4096)
        self.assertEqual(out, _mac_kept(raw))
        parsed = ClaudeRoute({'executable': '/bin/claude'}).parse_output(out, b'', '')
        self.assertEqual(parsed['status'], 'DONE')
        self.assertEqual(parsed['summary'], 'Completed edit.')

    def test_kept_part_over_the_bound_still_ends_remote_output_too_large(self):
        raw = _lines([_result_line('y' * 8192)])
        runner = self._runner(self._cli(raw), max_stdout_bytes=2048)
        with self.assertRaises(RouteError) as caught:
            self._run(runner)
        self.assertEqual(caught.exception.code, rrp.REMOTE_OUTPUT_TOO_LARGE)
        self.assertIs(caught.exception.facts.get('result_known'), False)
        self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')

    def test_a_large_read_volume_is_dropped_and_the_buffer_stays_bounded(self):
        big_line = _user_tool_result_line(200 * 1024).encode('utf-8')
        raw = _lines([
            _assistant_line(str(self.remote)),
            big_line.decode('utf-8'),
            _result_line('Kept.'),
        ])
        code, out, _err = self._run(self._runner(self._cli(raw), max_stdout_bytes=2048))
        self.assertEqual(code, 0)
        self.assertLessEqual(len(out), 2048)
        self.assertEqual(out, _mac_kept(raw))

        # The filter never holds a discarded line past the bound: the buffer
        # stays at most max_bytes + 1 while the line streams in, by size.
        stream_filter = rrp._ClaudeStreamFilter(2048)
        pieces = []
        for start in range(0, len(big_line), 4096):
            pieces.append(stream_filter.feed(big_line[start:start + 4096]))
            self.assertLessEqual(len(stream_filter._line_buf), 2049)
        pieces.append(stream_filter.feed(b'\n'))
        pieces.append(stream_filter.finish())
        self.assertEqual(b''.join(pieces), b'')


class ReadMetadataTests(_Case):
    def test_read_metadata_matches_the_mac_stream(self):
        host_dir = str(self.remote)
        host_stream = _lines([_assistant_line(host_dir), _result_line()])
        mac_stream = _lines([_assistant_line('/local/d6'), _result_line()])
        code, host_out, _err = self._run(
            self._runner(self._cli(host_stream), max_stdout_bytes=65536))
        self.assertEqual(code, 0)

        prefix = host_dir + '/'

        def mapper(path):
            return path[len(prefix):] if path.startswith(prefix) else None

        mapped = map_remote_stream(host_out, mapper, '/local/d6')
        scope = ('src.py',)
        host_reads = _collect_outside_reads(_events(mapped), '/local/d6', scope)
        mac_reads = _collect_outside_reads(_events(_mac_kept(mac_stream)),
                                           '/local/d6', scope)
        self.assertEqual(host_reads, mac_reads)
        self.assertEqual(host_reads, {'count': 2,
                                      'targets': ('[outside-repo]', 'other')})


class OtherRouteShapeTests(_Case):
    def test_a_run_without_a_config_dir_still_bounds_the_whole_stream(self):
        raw = _lines([_user_tool_result_line(8192), _result_line()])
        runner = self._runner(self._cli(raw), max_stdout_bytes=2048, claude=False)
        with self.assertRaises(RouteError) as caught:
            self._run(runner)
        self.assertEqual(caught.exception.code, rrp.REMOTE_OUTPUT_TOO_LARGE)

    def test_only_the_claude_shape_asks_for_the_bounded_stream(self):
        # OpenCode and AGY name no config directory, so their host script is
        # the unchanged one that counts the whole stream.
        scripts = []

        def transport(argv, script, timeout):
            scripts.append(script)
            return subprocess.CompletedProcess(
                argv, 0, b'LLMTOOL_RUN_V1:STARTED\nX 0\n', b'')

        def payload(script):
            marker = "base64.b64decode('"
            start = script.index(marker) + len(marker)
            return json.loads(
                base64.b64decode(script[start:script.index("'", start)]).decode('utf-8'))

        claude = rrp.build_remote_runner(
            host='host.example', user='runner', remote_executable='/bin/claude',
            remote_dir='/srv/run', expected_executable='/local/claude',
            config_dir='/srv/config', sandbox_executable=_SANDBOX_TOOL,
            transport=transport)
        claude(['/local/claude'], '/local/d6', {}, 10)
        other = rrp.build_remote_runner(
            host='host.example', user='runner', remote_executable='/bin/claude',
            remote_dir='/srv/run', expected_executable='/local/claude',
            sandbox_executable=_SANDBOX_TOOL, transport=transport)
        other(['/local/claude'], '/local/d6', {}, 10)

        self.assertIs(payload(scripts[0]).get('claude_stream'), True)
        self.assertNotIn('claude_stream', payload(scripts[1]))


if __name__ == '__main__':
    unittest.main()

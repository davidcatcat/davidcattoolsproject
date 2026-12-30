"""Tests for tools/llmtool/llmtool/remote_developer_run.py (#3718)."""

from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import remote_run_dir as rrd
from llmtool import remote_run_process as rrp
from llmtool import remote_run_result as rrr
from llmtool.developer_routes.base import RouteError

# #3897: the host script now runs the CLI only inside the host sandbox tool.
# Some R-2/R-3 tests run the host script locally, so a stand-in sandbox tool
# that skips the sandbox options and runs the command after "--" keeps their
# outcomes. Confinement itself is pinned in test_remote_launch_state_3897.py.
_STANDIN_SANDBOX_BODY = (
    'import os, sys\n'
    'args = sys.argv[1:]\n'
    'cwd = None\n'
    'i = 0\n'
    'while i < len(args):\n'
    '    a = args[i]\n'
    '    if a == "--":\n'
    '        i += 1\n'
    '        break\n'
    '    if a == "--chdir":\n'
    '        cwd = args[i + 1]\n'
    '    if a in ("--proc", "--dev", "--tmpfs", "--chdir"):\n'
    '        i += 2\n'
    '    elif a in ("--ro-bind", "--ro-bind-try", "--bind", "--bind-try"):\n'
    '        i += 3\n'
    '    else:\n'
    '        i += 1\n'
    'else:\n'
    '    sys.exit(125)\n'
    'cmd = args[i:]\n'
    'if not cmd:\n'
    '    sys.exit(125)\n'
    'if cwd is not None:\n'
    '    os.chdir(cwd)\n'
    'os.execv(cmd[0], cmd)\n'
)
_STANDIN_SANDBOX_DIR: str | None = None
_STANDIN_SANDBOX_PATCH = None


def setUpModule():
    global _STANDIN_SANDBOX_DIR, _STANDIN_SANDBOX_PATCH
    _STANDIN_SANDBOX_DIR = tempfile.mkdtemp(prefix='standin-sandbox-')
    tool = Path(_STANDIN_SANDBOX_DIR) / 'bwrap'
    tool.write_text(f'#!{sys.executable} -IS\n{_STANDIN_SANDBOX_BODY}', encoding='utf-8')
    tool.chmod(0o755)
    _STANDIN_SANDBOX_PATCH = mock.patch.object(rrp, 'SANDBOX_EXECUTABLE', str(tool))
    _STANDIN_SANDBOX_PATCH.start()


def tearDownModule():
    if _STANDIN_SANDBOX_PATCH is not None:
        _STANDIN_SANDBOX_PATCH.stop()
    if _STANDIN_SANDBOX_DIR is not None:
        shutil.rmtree(_STANDIN_SANDBOX_DIR, ignore_errors=True)

SHA = 'a' * 40
REF = 'refs/heads/task-branch'
HEX_DIR = '0123456789abcdef0123456789abcdef'
REMOTE_DIR = f'/tmp/llmtool-run-dir.{HEX_DIR}/files'


def _host_entry(**overrides):
    entry = {
        'host': 'build-host.example',
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': '/usr/local/bin/claude',
        'config_dirs': {
            'acct-alpha': '/srv/claude/alpha',
            'acct-beta': '/srv/claude/beta',
        },
    }
    entry.update(overrides)
    return entry


def _dir_words(argv):
    idx = argv.index('python3')
    return argv[idx + 5:]


class _ScriptedDirTransport:
    def __init__(self, *, directory=REMOTE_DIR, entries=None, prepare_fail=None,
                 collect_fail=None, remove_fail=None, events=None):
        self.directory = directory
        self.entries = entries if entries is not None else []
        self.prepare_fail = prepare_fail
        self.collect_fail = collect_fail
        self.remove_fail = remove_fail
        self.events = events if events is not None else []
        self.calls = []

    def __call__(self, argv, script, timeout):
        words = _dir_words(argv)
        op = words[0]
        self.calls.append((op, words, list(argv), timeout))
        self.events.append(('dir', op))
        if op == 'prepare':
            if self.prepare_fail is not None:
                if isinstance(self.prepare_fail, BaseException):
                    raise self.prepare_fail
                return subprocess.CompletedProcess(argv, 0, self.prepare_fail, b'')
            target_dir = words[3]
            self.directory = target_dir
            payload = {'ok': True, 'directory': target_dir, 'commit': SHA}
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode('utf-8'), b'')
        if op == 'collect':
            if self.collect_fail is not None:
                if isinstance(self.collect_fail, BaseException):
                    raise self.collect_fail
                return subprocess.CompletedProcess(argv, 0, self.collect_fail, b'')
            payload = {'ok': True, 'entries': self.entries}
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode('utf-8'), b'')
        if op == 'remove':
            if self.remove_fail is not None:
                if isinstance(self.remove_fail, BaseException):
                    raise self.remove_fail
                return subprocess.CompletedProcess(argv, 0, self.remove_fail, b'')
            payload = {'ok': True, 'state': 'REMOVED'}
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode('utf-8'), b'')
        raise AssertionError(f'unexpected dir op: {op}')


def _framed_process_transport(*, exit_code=0, stdout=b'ok\n', stderr=b'', events=None,
                             boot_id='boot-default', hold_state='REBOOTED'):
    calls = []

    def transport(argv, script, timeout):
        calls.append((tuple(argv), script, timeout))
        if events is not None:
            events.append(('process', tuple(argv)))
        if script == rdr._HOST_HOLD_CHECK_SCRIPT:
            payload = json.dumps({'ok': True, 'state': hold_state}, separators=(',', ':')).encode('utf-8') + b'\n'
            return subprocess.CompletedProcess(argv, 0, payload, b'')
        frames = (
            b'LLMTOOL_RUN_V1:STARTED\n'
            + (f'B {boot_id}\n'.encode('ascii') if boot_id else b'')
            + f'O {len(stdout)}\n'.encode('ascii') + stdout
            + f'E {len(stderr)}\n'.encode('ascii') + stderr
            + f'X {exit_code}\n'.encode('ascii')
        )
        return subprocess.CompletedProcess(argv, 0, frames, b'')

    transport.calls = calls
    return transport


def _decode_runner_payload(script: str) -> dict:
    marker = "base64.b64decode('"
    start = script.index(marker) + len(marker)
    end = script.index("'", start)
    return json.loads(base64.b64decode(script[start:end]).decode('utf-8'))


class FullRunOrderAndD6StateTests(unittest.TestCase):
    def test_full_run_order_and_d6_state_no_git_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            (d6 / 'existing.txt').write_bytes(b'old-content\n')
            (d6 / 'to_remove.txt').write_bytes(b'bye\n')
            (d6 / 'untouched.txt').write_bytes(b'keep\n')

            events = []
            entries = [
                {
                    'path': 'existing.txt',
                    'status': 'changed',
                    'kind': 'file',
                    'size': 12,
                    'executable': False,
                    'content_b64': base64.b64encode(b'new-content\n').decode('ascii'),
                },
                {
                    'path': 'sub/added.sh',
                    'status': 'added',
                    'kind': 'file',
                    'size': 9,
                    'executable': True,
                    'content_b64': base64.b64encode(b'#!/bin/sh').decode('ascii'),
                },
                {
                    'path': 'to_remove.txt',
                    'status': 'removed',
                    'kind': 'file',
                    'size': 4,
                },
            ]
            dir_t = _ScriptedDirTransport(entries=entries, events=events)
            proc_t = _framed_process_transport(events=events)
            seen_in_caller = {}

            def run_fn(runner, mapper):
                events.append(('caller', 'start'))
                code, out, err = runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 30)
                seen_in_caller['mapped'] = mapper(dir_t.directory + '/existing.txt')
                events.append(('caller', 'end'))
                return {'exit': code, 'out': out, 'err': err}

            with mock.patch.object(subprocess, 'run', side_effect=AssertionError('unexpected subprocess.run')):
                result = rdr.run_remote_developer(
                    host_entry=_host_entry(),
                    d6_root=d6,
                    head_sha=SHA,
                    ref=REF,
                    write_paths=('existing.txt', 'sub/added.sh', 'to_remove.txt'),
                    account_name='acct-alpha',
                    run_fn=run_fn,
                    dir_transport=dir_t,
                    process_transport=proc_t,
                )

            self.assertTrue(result['ok'], result)
            self.assertEqual(result['code'], rdr.REMOTE_RUN_ACCEPTED)
            self.assertEqual(result['removal'], 'REMOVED')
            self.assertTrue(result['removal_confirmed'])
            self.assertEqual(result['applied_paths'], ('existing.txt', 'sub/added.sh', 'to_remove.txt'))
            self.assertEqual(seen_in_caller['mapped'], 'existing.txt')

            self.assertEqual(
                [ev[0] if ev[0] == 'caller' else ev[1] for ev in events],
                ['prepare', 'caller',
                 ('ssh', '-F', '/dev/null', '-T', '-o', 'BatchMode=yes',
                  '-o', 'ForwardAgent=no', '-o', 'ForwardX11=no', '-o', 'ClearAllForwardings=yes',
                  '-o', 'PermitLocalCommand=no',
                  '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15',
                  '-o', 'ServerAliveCountMax=3',
                  'runner@build-host.example', 'python3', '-'),
                 'caller', 'collect', 'remove'],
            )
            self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'collect', 'remove'])
            self.assertEqual((d6 / 'existing.txt').read_bytes(), b'new-content\n')
            self.assertEqual((d6 / 'sub/added.sh').read_bytes(), b'#!/bin/sh')
            self.assertTrue(bool(os.stat(d6 / 'sub/added.sh').st_mode & stat.S_IXUSR))
            self.assertFalse((d6 / 'to_remove.txt').exists())
            self.assertEqual((d6 / 'untouched.txt').read_bytes(), b'keep\n')

    def test_partial_apply_failure_rolls_back_d6_working_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            (d6 / 'first.txt').write_bytes(b'original-first\n')
            (d6 / 'to_remove.txt').write_bytes(b'keep-me\n')
            (d6 / 'blocked_dir').mkdir()
            (d6 / 'blocked_dir' / 'inside.txt').write_bytes(b'non-empty\n')

            entries = [
                {
                    'path': 'first.txt',
                    'status': 'changed',
                    'kind': 'file',
                    'size': 12,
                    'executable': True,
                    'content_b64': base64.b64encode(b'new-content\n').decode('ascii'),
                },
                {
                    'path': 'new_sub/added.txt',
                    'status': 'added',
                    'kind': 'file',
                    'size': 5,
                    'executable': False,
                    'content_b64': base64.b64encode(b'hello').decode('ascii'),
                },
                {
                    'path': 'to_remove.txt',
                    'status': 'removed',
                    'kind': 'file',
                    'size': 7,
                },
                {
                    'path': 'blocked_dir',
                    'status': 'added',
                    'kind': 'file',
                    'size': 4,
                    'executable': False,
                    'content_b64': base64.b64encode(b'fail').decode('ascii'),
                },
            ]
            dir_t = _ScriptedDirTransport(entries=entries)
            proc_t = _framed_process_transport()

            res = rdr.run_remote_developer(
                host_entry=_host_entry(),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=('first.txt', 'new_sub/added.txt', 'to_remove.txt', 'blocked_dir'),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: 'ok',
                dir_transport=dir_t,
                process_transport=proc_t,
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rdr.REMOTE_APPLY_FAILED)
            self.assertTrue(res['removal_confirmed'])
            self.assertEqual((d6 / 'first.txt').read_bytes(), b'original-first\n')
            self.assertFalse(bool(os.stat(d6 / 'first.txt').st_mode & stat.S_IXUSR))
            self.assertEqual((d6 / 'to_remove.txt').read_bytes(), b'keep-me\n')
            self.assertFalse((d6 / 'new_sub').exists())
            self.assertTrue((d6 / 'blocked_dir' / 'inside.txt').is_file())

    def test_accepted_symlink_removal_applies_and_parent_symlink_still_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            (d6 / 'target.txt').write_bytes(b'keep-target\n')
            os.symlink('target.txt', d6 / 'old_link')
            outside_dir = Path(tmp) / 'outside_dir'
            outside_dir.mkdir()
            (outside_dir / 'outside.txt').write_bytes(b'untouched\n')
            os.symlink(outside_dir, d6 / 'dir_link')

            dir_t = _ScriptedDirTransport(entries=[
                {
                    'path': 'old_link',
                    'status': 'removed',
                    'kind': 'symlink',
                },
            ])
            res = rdr.run_remote_developer(
                host_entry=_host_entry(),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=('old_link',),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: 'ok',
                dir_transport=dir_t,
                process_transport=_framed_process_transport(),
            )
            self.assertTrue(res['ok'], res)
            self.assertEqual(res['code'], rdr.REMOTE_RUN_ACCEPTED)
            self.assertEqual(res['applied_paths'], ('old_link',))
            self.assertFalse((d6 / 'old_link').is_symlink())
            self.assertFalse((d6 / 'old_link').exists())
            self.assertEqual((d6 / 'target.txt').read_bytes(), b'keep-target\n')

            dir_t_parent = _ScriptedDirTransport(entries=[
                {
                    'path': 'dir_link/outside.txt',
                    'status': 'removed',
                    'kind': 'file',
                    'size': 10,
                },
            ])
            res_parent = rdr.run_remote_developer(
                host_entry=_host_entry(),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=('dir_link/outside.txt',),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: 'ok',
                dir_transport=dir_t_parent,
                process_transport=_framed_process_transport(),
            )
            self.assertFalse(res_parent['ok'])
            self.assertEqual(res_parent['code'], rdr.REMOTE_APPLY_FAILED)
            self.assertEqual((outside_dir / 'outside.txt').read_bytes(), b'untouched\n')

    def test_hardlinked_target_is_replaced_without_altering_outside_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / 'outside.txt'
            outside.write_bytes(b'outside-original\n')
            os.chmod(outside, 0o600)

            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            linked = d6 / 'linked.txt'
            os.link(outside, linked)
            outside_ino = outside.stat().st_ino
            self.assertEqual(linked.stat().st_ino, outside_ino)

            new_bytes = b'inside-updated\n'
            dir_t = _ScriptedDirTransport(entries=[
                {
                    'path': 'linked.txt',
                    'status': 'changed',
                    'kind': 'file',
                    'size': len(new_bytes),
                    'executable': True,
                    'content_b64': base64.b64encode(new_bytes).decode('ascii'),
                },
            ])
            res = rdr.run_remote_developer(
                host_entry=_host_entry(),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=('linked.txt',),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: 'ok',
                dir_transport=dir_t,
                process_transport=_framed_process_transport(),
            )
            self.assertTrue(res['ok'], res)
            self.assertEqual(res['code'], rdr.REMOTE_RUN_ACCEPTED)
            self.assertEqual(linked.read_bytes(), new_bytes)
            self.assertTrue(bool(os.stat(linked).st_mode & stat.S_IXUSR))
            self.assertNotEqual(linked.stat().st_ino, outside_ino)
            self.assertEqual(outside.read_bytes(), b'outside-original\n')
            self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o600)


class RunnerTargetAndConfigDirTests(unittest.TestCase):
    def test_runner_targets_prepared_dir_host_user_exe_and_account_config_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()

            for account, expected_cfg in (
                ('acct-alpha', '/srv/claude/alpha'),
                ('acct-beta', '/srv/claude/beta'),
            ):
                with self.subTest(account=account):
                    dir_t = _ScriptedDirTransport()
                    proc_t = _framed_process_transport()

                    def run_fn(runner, _mapper):
                        return runner(
                            ['/usr/local/bin/claude', '--version'],
                            str(d6),
                            {'MAC_ONLY_ENV': 'must_not_pass', 'CLAUDE_CONFIG_DIR': '/mac/wrong'},
                            25,
                        )

                    res = rdr.run_remote_developer(
                        host_entry=_host_entry(),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name=account,
                        run_fn=run_fn,
                        dir_transport=dir_t,
                        process_transport=proc_t,
                    )
                    self.assertTrue(res['ok'], res)
                    self.assertEqual(len(proc_t.calls), 1)
                    ssh_argv, script, _timeout = proc_t.calls[0]
                    self.assertIn('runner@build-host.example', ssh_argv)
                    payload = _decode_runner_payload(script)
                    self.assertEqual(payload['dir'], dir_t.directory)
                    self.assertEqual(payload['executable'], '/usr/local/bin/claude')
                    self.assertEqual(payload['config_dir'], expected_cfg)
                    self.assertTrue(payload['launch_record_path'].startswith('/tmp/llmtool-run-launch.'))
                    self.assertNotIn('MAC_ONLY_ENV', script)
                    self.assertNotIn('/mac/wrong', script)


class ValidationAndNoFallbackTests(unittest.TestCase):
    def test_missing_account_refused_with_zero_transport_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _ScriptedDirTransport()
            proc_t = _framed_process_transport()

            res = rdr.run_remote_developer(
                host_entry=_host_entry(),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-missing',
                run_fn=lambda _r, _m: AssertionError('must not run'),
                dir_transport=dir_t,
                process_transport=proc_t,
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rdr.REMOTE_ACCOUNT_MISSING)
            self.assertEqual(dir_t.calls, [])
            self.assertEqual(proc_t.calls, [])

    def test_invalid_host_entry_refused_with_zero_transport_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            bad_entries = (
                None,
                [],
                {},
                _host_entry(host='-bad-host'),
                _host_entry(user='root'),
                _host_entry(repo_path='relative/repo'),
                _host_entry(executable='claude'),
                _host_entry(config_dirs={}),
                _host_entry(config_dirs={'acct-alpha': 'relative/cfg'}),
                _host_entry(port=2222),
                _host_entry(port=22),
                _host_entry(port='2222'),
                _host_entry(extra_key='unexpected'),
            )
            for bad in bad_entries:
                with self.subTest(bad=bad):
                    dir_t = _ScriptedDirTransport()
                    proc_t = _framed_process_transport()
                    res = rdr.run_remote_developer(
                        host_entry=bad,
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        run_fn=lambda _r, _m: AssertionError('must not run'),
                        dir_transport=dir_t,
                        process_transport=proc_t,
                    )
                    self.assertFalse(res['ok'])
                    self.assertEqual(res['code'], rdr.REMOTE_HOST_ENTRY_INVALID)
                    self.assertEqual(dir_t.calls, [])
                    self.assertEqual(proc_t.calls, [])

    def test_unsupported_port_argument_refused_with_zero_transport_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            for bad_port in (2222, 22, '2222'):
                with self.subTest(port=bad_port):
                    dir_t = _ScriptedDirTransport()
                    proc_t = _framed_process_transport()
                    res = rdr.run_remote_developer(
                        host_entry=_host_entry(),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        run_fn=lambda _r, _m: AssertionError('must not run'),
                        port=bad_port,
                        dir_transport=dir_t,
                        process_transport=proc_t,
                    )
                    self.assertFalse(res['ok'])
                    self.assertEqual(res['code'], rdr.REMOTE_ARGUMENT_INVALID)
                    self.assertEqual(dir_t.calls, [])
                    self.assertEqual(proc_t.calls, [])


class ConcurrencyGuardTests(unittest.TestCase):
    def test_second_run_for_same_host_refused_and_readmitted_after_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()

            for exit_mode in ('success', 'refusal', 'exception'):
                with self.subTest(exit_mode=exit_mode):
                    entered = threading.Event()
                    release = threading.Event()
                    first_result = {}

                    entries = []
                    if exit_mode == 'refusal':
                        entries = [{'path': 'outside.txt', 'status': 'added', 'kind': 'file', 'size': 1,
                                    'executable': False, 'content_b64': 'YQ=='}]

                    dir_t1 = _ScriptedDirTransport(entries=entries)
                    proc_t1 = _framed_process_transport()

                    def first_caller(_runner, _mapper):
                        entered.set()
                        self.assertTrue(release.wait(timeout=5))
                        if exit_mode == 'exception':
                            raise RuntimeError('synthetic caller failure')
                        return 'done'

                    def run_first():
                        first_result['val'] = rdr.run_remote_developer(
                            host_entry=_host_entry(),
                            d6_root=d6,
                            head_sha=SHA,
                            ref=REF,
                            write_paths=('allowed.txt',),
                            account_name='acct-alpha',
                            run_fn=first_caller,
                            dir_transport=dir_t1,
                            process_transport=proc_t1,
                        )

                    t = threading.Thread(target=run_first)
                    t.start()
                    self.assertTrue(entered.wait(timeout=5))

                    dir_t2 = _ScriptedDirTransport()
                    proc_t2 = _framed_process_transport()
                    second = rdr.run_remote_developer(
                        host_entry=_host_entry(),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=('allowed.txt',),
                        account_name='acct-alpha',
                        run_fn=lambda _r, _m: AssertionError('must not run'),
                        dir_transport=dir_t2,
                        process_transport=proc_t2,
                    )
                    self.assertFalse(second['ok'])
                    self.assertEqual(second['code'], rdr.REMOTE_HOST_BUSY)
                    self.assertEqual(dir_t2.calls, [])
                    self.assertEqual(proc_t2.calls, [])

                    release.set()
                    t.join(timeout=5)
                    self.assertFalse(t.is_alive())
                    if exit_mode == 'success':
                        self.assertTrue(first_result['val']['ok'])
                    else:
                        self.assertFalse(first_result['val']['ok'])

                    # After first ends, a new run for the same host is admitted.
                    dir_t3 = _ScriptedDirTransport()
                    proc_t3 = _framed_process_transport()
                    third = rdr.run_remote_developer(
                        host_entry=_host_entry(),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=('allowed.txt',),
                        account_name='acct-alpha',
                        run_fn=lambda _r, _m: 'ok-after',
                        dir_transport=dir_t3,
                        process_transport=proc_t3,
                    )
                    self.assertTrue(third['ok'])
                    self.assertEqual([c[0] for c in dir_t3.calls], ['prepare', 'collect', 'remove'])

    def test_cross_process_run_for_same_host_refused_and_readmitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            entered_flag = Path(tmp) / 'entered'
            release_flag = Path(tmp) / 'release'

            child_script = (
                "import json, pathlib, subprocess, time, sys\n"
                "from llmtool import remote_developer_run as rdr\n"
                f"d6 = pathlib.Path({str(d6)!r})\n"
                f"entered = pathlib.Path({str(entered_flag)!r})\n"
                f"release = pathlib.Path({str(release_flag)!r})\n"
                "def dir_t(argv, script, timeout):\n"
                "    op = argv[argv.index('python3') + 5]\n"
                "    if op == 'prepare':\n"
                "        payload = {'ok': True, 'directory': argv[argv.index('python3') + 8], 'commit': "
                f"{SHA!r}"
                "}\n"
                "    elif op == 'collect':\n"
                "        payload = {'ok': True, 'entries': []}\n"
                "    else:\n"
                "        payload = {'ok': True, 'state': 'REMOVED'}\n"
                "    return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode('utf-8'), b'')\n"
                "def proc_t(argv, script, timeout):\n"
                "    return subprocess.CompletedProcess(argv, 0, b'LLMTOOL_RUN_V1:STARTED\\nO 0\\nE 0\\nX 0\\n', b'')\n"
                "def run_fn(_r, _m):\n"
                "    entered.write_text('1', encoding='utf-8')\n"
                "    deadline = time.monotonic() + 10.0\n"
                "    while not release.exists():\n"
                "        if time.monotonic() > deadline:\n"
                "            raise TimeoutError('child wait timeout')\n"
                "        time.sleep(0.02)\n"
                "    return 'child-ok'\n"
                f"res = rdr.run_remote_developer(host_entry={_host_entry()!r}, d6_root=d6, head_sha={SHA!r}, "
                f"ref={REF!r}, write_paths=(), account_name='acct-alpha', run_fn=run_fn, "
                "dir_transport=dir_t, process_transport=proc_t)\n"
                "assert res['ok'], res\n"
            )
            env = dict(os.environ)
            tools_dir = str(Path(__file__).resolve().parents[1])
            env['PYTHONPATH'] = tools_dir + (os.pathsep + env['PYTHONPATH'] if 'PYTHONPATH' in env else '')

            proc = subprocess.Popen(
                [sys.executable, '-c', child_script],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                import time
                deadline = time.monotonic() + 10.0
                while not entered_flag.exists():
                    if proc.poll() is not None:
                        out, err = proc.communicate(timeout=2)
                        self.fail(f'child exited early: {proc.returncode} {out} {err}')
                    if time.monotonic() > deadline:
                        self.fail('timed out waiting for child process to enter run_fn')
                    time.sleep(0.02)

                dir_t2 = _ScriptedDirTransport()
                proc_t2 = _framed_process_transport()
                second = rdr.run_remote_developer(
                    host_entry=_host_entry(),
                    d6_root=d6,
                    head_sha=SHA,
                    ref=REF,
                    write_paths=(),
                    account_name='acct-alpha',
                    run_fn=lambda _r, _m: AssertionError('must not run'),
                    dir_transport=dir_t2,
                    process_transport=proc_t2,
                )
                self.assertFalse(second['ok'])
                self.assertEqual(second['code'], rdr.REMOTE_HOST_BUSY)
                self.assertEqual(dir_t2.calls, [])
                self.assertEqual(proc_t2.calls, [])

                release_flag.write_text('1', encoding='utf-8')
                out, err = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, f'child failed: {out} {err}')

                dir_t3 = _ScriptedDirTransport()
                proc_t3 = _framed_process_transport()
                third = rdr.run_remote_developer(
                    host_entry=_host_entry(),
                    d6_root=d6,
                    head_sha=SHA,
                    ref=REF,
                    write_paths=(),
                    account_name='acct-alpha',
                    run_fn=lambda _r, _m: 'ok-after-child',
                    dir_transport=dir_t3,
                    process_transport=proc_t3,
                )
                self.assertTrue(third['ok'], third)
                self.assertEqual([c[0] for c in dir_t3.calls], ['prepare', 'collect', 'remove'])
            finally:
                if proc.poll() is None:
                    release_flag.write_text('1', encoding='utf-8')
                    proc.kill()
                    proc.wait(timeout=5)

    def test_unknown_cleanup_holds_host_while_boot_id_unchanged_or_unreadable(self):
        host = 'held-host.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()

            def timeout_after_start(argv, _script, _timeout):
                raise subprocess.TimeoutExpired(
                    cmd=list(argv),
                    timeout=10,
                    output=b'LLMTOOL_RUN_V1:STARTED\nB boot-uuid-1\n',
                )

            dir_t1 = _ScriptedDirTransport()
            res1 = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10),
                dir_transport=dir_t1,
                process_transport=timeout_after_start,
            )
            self.assertFalse(res1['ok'])
            self.assertEqual(res1['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertEqual(res1['removal'], 'REMOVED')
            self.assertTrue(res1['removal_confirmed'])
            self.assertFalse(res1['process_cleanup_confirmed'])
            self.assertEqual(res1['underlying_code'], rrp.REMOTE_CONNECTION_LOST)
            self.assertEqual([c[0] for c in dir_t1.calls], ['prepare', 'remove'])
            self.assertTrue(hold_path.exists())
            hold_data = json.loads(hold_path.read_text(encoding='utf-8'))
            self.assertNotIn('boot_id', hold_data)
            self.assertTrue(hold_data['launch_record_path'].startswith('/tmp/llmtool-run-launch.'))

            # 1. Boot identifier unchanged -> hold kept, zero CLI launches.
            dir_t2 = _ScriptedDirTransport()
            boot_calls_same = []

            def boot_same(argv, script, _timeout):
                boot_calls_same.append((tuple(argv), script))
                return subprocess.CompletedProcess(argv, 0, b'{"ok":true,"state":"SAME_BOOT"}\n', b'')

            res2 = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: AssertionError('must not launch CLI while held'),
                dir_transport=dir_t2,
                process_transport=boot_same,
            )
            self.assertFalse(res2['ok'])
            self.assertEqual(res2['code'], rdr.REMOTE_HOST_HELD)
            self.assertIn('confirmed cleanup or host restart', res2.get('message', '').lower())
            self.assertFalse(res2['process_cleanup_confirmed'])
            self.assertEqual(len(boot_calls_same), 1)
            self.assertEqual(boot_calls_same[0][0][-1], hold_data['launch_record_path'])
            self.assertEqual(boot_calls_same[0][1], rdr._HOST_HOLD_CHECK_SCRIPT)
            self.assertEqual(dir_t2.calls, [])
            self.assertTrue(hold_path.exists())

            # 2. Boot identifier or launch record cannot be read -> hold kept, zero CLI launches.
            bad_checks = (
                subprocess.CompletedProcess([], 1, b'', b'err'),
                subprocess.CompletedProcess([], 0, b'not-json', b''),
                subprocess.CompletedProcess([], 0, b'{"ok":false,"code":"BOOT_ID_UNAVAILABLE"}', b''),
                subprocess.CompletedProcess([], 0, b'{"ok":false,"code":"LAUNCH_RECORD_UNREADABLE"}', b''),
                subprocess.CompletedProcess([], 0, b'{"ok":true,"state":""}', b''),
                subprocess.TimeoutExpired(cmd=['ssh'], timeout=30),
            )
            for bad in bad_checks:
                with self.subTest(bad=bad):
                    dir_t_bad = _ScriptedDirTransport()

                    def check_bad(argv, _script, _timeout, outcome=bad):
                        if isinstance(outcome, BaseException):
                            raise outcome
                        return outcome

                    res_bad = rdr.run_remote_developer(
                        host_entry=_host_entry(host=host),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        run_fn=lambda _r, _m: AssertionError('must not launch CLI while held'),
                        dir_transport=dir_t_bad,
                        process_transport=check_bad,
                    )
                    self.assertFalse(res_bad['ok'])
                    self.assertEqual(res_bad['code'], rdr.REMOTE_HOST_HELD)
                    self.assertEqual(dir_t_bad.calls, [])
                    self.assertTrue(hold_path.exists())

    def test_different_boot_id_ends_hold_and_admits_run(self):
        host = 'rebooted-host.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()

            def timeout_after_start(argv, _script, _timeout):
                raise subprocess.TimeoutExpired(
                    cmd=list(argv),
                    timeout=10,
                    output=b'LLMTOOL_RUN_V1:STARTED\nB boot-uuid-1\n',
                )

            res1 = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10),
                dir_transport=_ScriptedDirTransport(),
                process_transport=timeout_after_start,
            )
            self.assertFalse(res1['ok'])
            self.assertEqual(res1['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertTrue(hold_path.exists())

            dir_t2 = _ScriptedDirTransport()
            proc_calls = []

            def rebooted_then_run(argv, script, _timeout):
                proc_calls.append(tuple(argv))
                if script == rdr._HOST_HOLD_CHECK_SCRIPT:
                    return subprocess.CompletedProcess(argv, 0, b'{"ok":true,"state":"REBOOTED"}\n', b'')
                frames = b'LLMTOOL_RUN_V1:STARTED\nB boot-uuid-2\nO 2\nokE 0\nX 0\n'
                return subprocess.CompletedProcess(argv, 0, frames, b'')

            res2 = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'ok'], str(d6), {}, 10),
                dir_transport=dir_t2,
                process_transport=rebooted_then_run,
            )
            self.assertTrue(res2['ok'], res2)
            self.assertTrue(res2['process_cleanup_confirmed'])
            self.assertEqual([c[0] for c in dir_t2.calls], ['prepare', 'collect', 'remove'])
            self.assertEqual(len(proc_calls), 2)
            self.assertFalse(hold_path.exists())

    def test_confirmed_termination_and_confirmed_non_launch_end_hold(self):
        for case_name, frames, expected_code in (
            ('confirmed-termination', b'LLMTOOL_RUN_V1:STARTED\nB boot-1\nT 1\n', rdr.REMOTE_RUN_TIMEOUT),
            ('confirmed-non-launch', b'LLMTOOL_RUN_V1:STARTED\nB boot-1\nR HOST_UNSUPPORTED\n', rrp.REMOTE_HOST_UNSUPPORTED),
        ):
            with self.subTest(case=case_name):
                host = f'{case_name}.example'
                hold_path = rdr._host_hold_path(host.casefold())
                hold_path.unlink(missing_ok=True)
                self.addCleanup(lambda p=hold_path: p.unlink(missing_ok=True))

                with tempfile.TemporaryDirectory() as tmp:
                    d6 = Path(tmp) / 'd6'
                    d6.mkdir()

                    def proc_t1(argv, _script, _timeout, payload=frames):
                        return subprocess.CompletedProcess(argv, 0, payload, b'')

                    res1 = rdr.run_remote_developer(
                        host_entry=_host_entry(host=host),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10),
                        dir_transport=_ScriptedDirTransport(),
                        process_transport=proc_t1,
                    )
                    self.assertFalse(res1['ok'])
                    self.assertEqual(res1['code'], expected_code)
                    self.assertTrue(res1['process_cleanup_confirmed'])
                    self.assertFalse(hold_path.exists())

                    res2 = rdr.run_remote_developer(
                        host_entry=_host_entry(host=host),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        run_fn=lambda _r, _m: 'admitted',
                        dir_transport=_ScriptedDirTransport(),
                        process_transport=_framed_process_transport(),
                    )
                    self.assertTrue(res2['ok'], res2)

    def test_no_process_check_answer_ends_hold(self):
        host = 'no-proc-scan.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()

            def timeout_after_start(argv, _script, _timeout):
                raise subprocess.TimeoutExpired(
                    cmd=list(argv),
                    timeout=10,
                    output=b'LLMTOOL_RUN_V1:STARTED\nB boot-uuid-1\n',
                )

            res1 = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10),
                dir_transport=_ScriptedDirTransport(),
                process_transport=timeout_after_start,
            )
            self.assertEqual(res1['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertTrue(hold_path.exists())

            # A fake host answer saying no matching processes must NOT end the hold.
            dir_t2 = _ScriptedDirTransport()
            res2 = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: AssertionError('must not launch CLI while held'),
                dir_transport=dir_t2,
                process_transport=lambda argv, _s, _t: subprocess.CompletedProcess(
                    argv, 0, b'{"ok":true,"active":false}\n', b''
                ),
            )
            self.assertFalse(res2['ok'])
            self.assertEqual(res2['code'], rdr.REMOTE_HOST_HELD)
            self.assertEqual(dir_t2.calls, [])
            self.assertTrue(hold_path.exists())

    def test_hold_survives_mac_controller_restart_and_reread_under_lock(self):
        host = 'restart-survivor.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()

            def timeout_after_start(argv, _script, _timeout):
                raise subprocess.TimeoutExpired(
                    cmd=list(argv),
                    timeout=10,
                    output=b'LLMTOOL_RUN_V1:STARTED\nB boot-uuid-1\n',
                )

            res1 = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10),
                dir_transport=_ScriptedDirTransport(),
                process_transport=timeout_after_start,
            )
            self.assertEqual(res1['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertTrue(hold_path.exists())

            child_script = (
                "import json, pathlib, subprocess\n"
                "from llmtool import remote_developer_run as rdr\n"
                f"d6 = pathlib.Path({str(d6)!r})\n"
                "dir_calls = []\n"
                "def dir_t(argv, script, timeout):\n"
                "    dir_calls.append(argv)\n"
                "    raise AssertionError('dir_transport must not be called while held')\n"
                "def proc_t(argv, script, timeout):\n"
                "    return subprocess.CompletedProcess(argv, 0, b'{\"ok\":true,\"state\":\"SAME_BOOT\"}\\n', b'')\n"
                f"res = rdr.run_remote_developer(host_entry={_host_entry(host=host)!r}, d6_root=d6, "
                f"head_sha={SHA!r}, ref={REF!r}, write_paths=(), account_name='acct-alpha', "
                "run_fn=lambda _r, _m: AssertionError('must not launch CLI'), "
                "dir_transport=dir_t, process_transport=proc_t)\n"
                "assert not res['ok'] and res['code'] == rdr.REMOTE_HOST_HELD, res\n"
                "assert dir_calls == [], dir_calls\n"
            )
            env = dict(os.environ)
            tools_dir = str(Path(__file__).resolve().parents[1])
            env['PYTHONPATH'] = tools_dir + (os.pathsep + env['PYTHONPATH'] if 'PYTHONPATH' in env else '')
            proc = subprocess.run(
                [sys.executable, '-c', child_script],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f'{proc.stdout} {proc.stderr}')
            self.assertTrue(hold_path.exists())

    def test_controller_exit_during_cli_run_persists_boot_id_and_recovers_on_reboot(self):
        host = 'crash-during-ssh.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()

            child_script = (
                "import json, os, pathlib, subprocess\n"
                "from llmtool import remote_developer_run as rdr\n"
                f"d6 = pathlib.Path({str(d6)!r})\n"
                "def dir_t(argv, script, timeout):\n"
                "    op = argv[argv.index('python3') + 5]\n"
                "    if op == 'prepare':\n"
                "        payload = {'ok': True, 'directory': argv[argv.index('python3') + 8], 'commit': "
                f"{SHA!r}"
                "}\n"
                "    elif op == 'collect':\n"
                "        payload = {'ok': True, 'entries': []}\n"
                "    else:\n"
                "        payload = {'ok': True, 'state': 'REMOVED'}\n"
                "    return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode('utf-8'), b'')\n"
                "def proc_t(argv, script, timeout):\n"
                "    os._exit(1)\n"
                f"rdr.run_remote_developer(host_entry={_host_entry(host=host)!r}, d6_root=d6, "
                f"head_sha={SHA!r}, ref={REF!r}, write_paths=(), account_name='acct-alpha', "
                "run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10), "
                "dir_transport=dir_t, process_transport=proc_t)\n"
            )
            env = dict(os.environ)
            tools_dir = str(Path(__file__).resolve().parents[1])
            env['PYTHONPATH'] = tools_dir + (os.pathsep + env['PYTHONPATH'] if 'PYTHONPATH' in env else '')
            proc = subprocess.run(
                [sys.executable, '-c', child_script],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 1, f'{proc.stdout} {proc.stderr}')
            self.assertTrue(hold_path.exists())
            hold_data = json.loads(hold_path.read_text(encoding='utf-8'))
            self.assertNotIn('boot_id', hold_data)
            self.assertTrue(hold_data['launch_record_path'].startswith('/tmp/llmtool-run-launch.'))

            dir_t_same = _ScriptedDirTransport()
            res_same = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: AssertionError('must not launch CLI while held'),
                dir_transport=dir_t_same,
                process_transport=lambda argv, _s, _t: subprocess.CompletedProcess(
                    argv, 0, b'{"ok":true,"state":"SAME_BOOT"}\n', b''
                ),
            )
            self.assertFalse(res_same['ok'])
            self.assertEqual(res_same['code'], rdr.REMOTE_HOST_HELD)
            self.assertEqual(dir_t_same.calls, [])
            self.assertTrue(hold_path.exists())

            dir_t_reboot = _ScriptedDirTransport()
            res_reboot = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'ok'], str(d6), {}, 10),
                dir_transport=dir_t_reboot,
                process_transport=_framed_process_transport(boot_id='boot-crash-2', hold_state='REBOOTED'),
            )
            self.assertTrue(res_reboot['ok'], res_reboot)
            self.assertTrue(res_reboot['process_cleanup_confirmed'])
            self.assertEqual([c[0] for c in dir_t_reboot.calls], ['prepare', 'collect', 'remove'])
            self.assertFalse(hold_path.exists())

    def test_host_restart_before_cli_launch_does_not_clear_hold_after_controller_exit(self):
        host = 'restart-before-launch.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            host_boot = ['boot-old']
            host_launch_records = {}

            child_script = (
                "import json, os, pathlib, subprocess\n"
                "from llmtool import remote_developer_run as rdr\n"
                f"d6 = pathlib.Path({str(d6)!r})\n"
                f"rec_file = pathlib.Path({str(Path(tmp) / 'host_records.json')!r})\n"
                "def dir_t(argv, script, timeout):\n"
                "    op = argv[argv.index('python3') + 5]\n"
                "    if op == 'prepare':\n"
                "        payload = {'ok': True, 'directory': argv[argv.index('python3') + 8], 'commit': "
                f"{SHA!r}"
                "}\n"
                "    elif op == 'collect':\n"
                "        payload = {'ok': True, 'entries': []}\n"
                "    else:\n"
                "        payload = {'ok': True, 'state': 'REMOVED'}\n"
                "    return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode('utf-8'), b'')\n"
                "def proc_t(argv, script, timeout):\n"
                "    import base64\n"
                "    marker = \"base64.b64decode('\"\n"
                "    s = script.index(marker) + len(marker)\n"
                "    e = script.index(\"'\", s)\n"
                "    p = json.loads(base64.b64decode(script[s:e]).decode('utf-8'))\n"
                "    rec_file.write_text(json.dumps({p['launch_record_path']: 'boot-new'}), encoding='utf-8')\n"
                "    os._exit(1)\n"
                f"rdr.run_remote_developer(host_entry={_host_entry(host=host)!r}, d6_root=d6, "
                f"head_sha={SHA!r}, ref={REF!r}, write_paths=(), account_name='acct-alpha', "
                "run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10), "
                "dir_transport=dir_t, process_transport=proc_t)\n"
            )
            env = dict(os.environ)
            tools_dir = str(Path(__file__).resolve().parents[1])
            env['PYTHONPATH'] = tools_dir + (os.pathsep + env['PYTHONPATH'] if 'PYTHONPATH' in env else '')
            proc = subprocess.run(
                [sys.executable, '-c', child_script],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 1, f'{proc.stdout} {proc.stderr}')
            self.assertTrue(hold_path.exists())
            host_boot[0] = 'boot-new'
            host_launch_records.update(json.loads((Path(tmp) / 'host_records.json').read_text(encoding='utf-8')))

            def host_check_transport(argv, script, _timeout):
                if script == rdr._HOST_HOLD_CHECK_SCRIPT:
                    rec_path = argv[-1]
                    recorded = host_launch_records.get(rec_path)
                    if recorded is None:
                        reply = {'ok': True, 'state': 'RECORD_ABSENT'}
                    elif recorded == host_boot[0]:
                        reply = {'ok': True, 'state': 'SAME_BOOT'}
                    else:
                        host_launch_records.pop(rec_path, None)
                        reply = {'ok': True, 'state': 'REBOOTED'}
                    return subprocess.CompletedProcess(
                        argv, 0, json.dumps(reply, separators=(',', ':')).encode('utf-8'), b''
                    )
                frames = f'LLMTOOL_RUN_V1:STARTED\nB {host_boot[0]}\nO 2\nokE 0\nX 0\n'.encode('ascii')
                return subprocess.CompletedProcess(argv, 0, frames, b'')

            dir_t_same = _ScriptedDirTransport()
            res_same = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: AssertionError('must not launch CLI while held on boot-new'),
                dir_transport=dir_t_same,
                process_transport=host_check_transport,
            )
            self.assertFalse(res_same['ok'])
            self.assertEqual(res_same['code'], rdr.REMOTE_HOST_HELD)
            self.assertEqual(dir_t_same.calls, [])
            self.assertTrue(hold_path.exists())

            host_boot[0] = 'boot-newer'
            dir_t_reboot = _ScriptedDirTransport()
            res_reboot = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'ok'], str(d6), {}, 10),
                dir_transport=dir_t_reboot,
                process_transport=host_check_transport,
            )
            self.assertTrue(res_reboot['ok'], res_reboot)
            self.assertFalse(hold_path.exists())

    def test_absent_record_answer_keeps_hold_and_cancel_or_terminated_ends_hold(self):
        host = 'decision-states.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            rdr._persist_host_hold(
                host.casefold(),
                {
                    'host': host.casefold(),
                    'user': 'runner',
                    'remote_dir': REMOTE_DIR,
                    'base': '/tmp',
                    'launch_record_path': f'/tmp/llmtool-run-launch.{HEX_DIR}',
                },
            )
            dir_t_absent = _ScriptedDirTransport()
            res_absent = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: AssertionError('must not launch CLI on RECORD_ABSENT'),
                dir_transport=dir_t_absent,
                process_transport=_framed_process_transport(hold_state='RECORD_ABSENT'),
            )
            self.assertFalse(res_absent['ok'])
            self.assertEqual(res_absent['code'], rdr.REMOTE_HOST_HELD)
            self.assertEqual(dir_t_absent.calls, [])
            self.assertTrue(hold_path.exists())

            for clearing_state in ('CANCELLED', 'TERMINATED'):
                with self.subTest(state=clearing_state):
                    rdr._persist_host_hold(
                        host.casefold(),
                        {
                            'host': host.casefold(),
                            'user': 'runner',
                            'remote_dir': REMOTE_DIR,
                            'base': '/tmp',
                            'launch_record_path': f'/tmp/llmtool-run-launch.{HEX_DIR}',
                        },
                    )
                    dir_t = _ScriptedDirTransport()
                    proc_t = _framed_process_transport(hold_state=clearing_state)
                    res = rdr.run_remote_developer(
                        host_entry=_host_entry(host=host),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'ok'], str(d6), {}, 10),
                        dir_transport=dir_t,
                        process_transport=proc_t,
                    )
                    self.assertTrue(res['ok'], res)
                    self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'collect', 'remove'])
                    self.assertFalse(hold_path.exists())

    def test_atomic_decision_pending_interval_same_boot_reboot_terminated_and_unreadable(self):
        host = 'atomic-decision.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        def _run_host_script(script, argv, boot_id_value):
            with tempfile.TemporaryDirectory() as site_tmp:
                site_dir = Path(site_tmp)
                (site_dir / 'sitecustomize.py').write_text(
                    'import builtins, ctypes, io, sys\n'
                    'sys.platform = "linux"\n'
                    '_orig_cdll = ctypes.CDLL\n'
                    'class _FakeLibc:\n'
                    '    def __init__(self, real):\n'
                    '        self._real = real\n'
                    '    def __getattr__(self, name):\n'
                    '        return getattr(self._real, name)\n'
                    '    def prctl(self, *_args):\n'
                    '        return 0\n'
                    'def _patched_cdll(name, *args, **kwargs):\n'
                    '    if name is None:\n'
                    '        return _FakeLibc(_orig_cdll(name, *args, **kwargs))\n'
                    '    return _orig_cdll(name, *args, **kwargs)\n'
                    'ctypes.CDLL = _patched_cdll\n'
                    '_orig_open = builtins.open\n'
                    'def _patched_open(file, *args, **kwargs):\n'
                    '    if file == "/proc/sys/kernel/random/boot_id":\n'
                    f'        return io.StringIO({(boot_id_value + chr(10))!r})\n'
                    '    return _orig_open(file, *args, **kwargs)\n'
                    'builtins.open = _patched_open\n',
                    encoding='utf-8',
                )
                env = dict(os.environ)
                existing_pp = env.get('PYTHONPATH', '')
                env['PYTHONPATH'] = f'{site_dir}{os.pathsep}{existing_pp}' if existing_pp else str(site_dir)
                argv_list = list(argv)
                script_args = argv_list[argv_list.index('-') + 1:] if '-' in argv_list else []
                proc = subprocess.run(
                    [sys.executable, '-', *script_args],
                    input=script.encode('utf-8'),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=env,
                    timeout=10,
                    check=False,
                )
                return subprocess.CompletedProcess(list(argv), proc.returncode, proc.stdout, proc.stderr)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            d6 = tmp_path / 'd6'
            d6.mkdir()
            host_base = tmp_path / 'host_base'
            host_base.mkdir()
            run_sub = host_base / f'llmtool-run-dir.{HEX_DIR}'
            run_files = run_sub / 'files'
            run_files.mkdir(parents=True)
            cli_marker = tmp_path / 'cli_started'
            standin = tmp_path / 'fake_cli.py'
            standin.write_text(
                f'#!{sys.executable}\n'
                f'open({str(cli_marker)!r}, "w", encoding="utf-8").write("started")\n'
                'print("ok")\n',
                encoding='utf-8',
            )
            standin.chmod(0o755)
            decision_path = host_base / f'llmtool-run-launch.{HEX_DIR}'

            # 1. Pending-command interval: capture launch script, fail before sending,
            #    controller's own cancel claim is not reached -> hold stays and admission
            #    refuses without creating decision; when the failing run's own cancel claim
            #    succeeds, no hold is recorded and late launch refuses and starts nothing.
            captured_launch = {}

            def capture_and_exit(argv, script, _timeout):
                if script != rdr._HOST_CANCEL_CLAIM_SCRIPT:
                    captured_launch['argv'] = tuple(argv)
                    captured_launch['script'] = script
                raise RuntimeError('controller exited before SSH reached host')

            res_crash = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, executable=str(standin)),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda runner, _m: runner([str(standin), '-p', 'hi'], str(d6), {}, 10),
                dir_transport=_ScriptedDirTransport(directory=str(run_files)),
                process_transport=capture_and_exit,
            )
            self.assertFalse(res_crash['ok'])
            self.assertEqual(res_crash['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertTrue(hold_path.exists())
            crash_hold = json.loads(hold_path.read_text(encoding='utf-8'))
            decision_path = Path(crash_hold['launch_record_path'])
            captured_remote_dir = Path(crash_hold['remote_dir'])
            captured_remote_dir.mkdir(parents=True, exist_ok=True)
            self.assertFalse(decision_path.exists())

            current_boot = ['boot-interval-1']

            def real_host_transport(argv, script, _timeout):
                return _run_host_script(script, argv, current_boot[0])

            res_held = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, executable=str(standin)),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda _r, _m: AssertionError('must not launch while held'),
                dir_transport=_ScriptedDirTransport(),
                process_transport=real_host_transport,
            )
            self.assertFalse(res_held['ok'])
            self.assertEqual(res_held['code'], rdr.REMOTE_HOST_HELD)
            self.assertFalse(decision_path.exists())
            self.assertTrue(hold_path.exists())

            # Now clear the local hold and simulate a failing run whose own cancel claim succeeds.
            hold_path.unlink(missing_ok=True)
            cancelled_launch = {}

            def fail_launch_then_cancel_claim(argv, script, _timeout):
                if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                    return _run_host_script(script, argv, current_boot[0])
                cancelled_launch['argv'] = tuple(argv)
                cancelled_launch['script'] = script
                raise ConnectionError('transport failed before reaching host')

            res_cancelled = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, executable=str(standin)),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda runner, _m: runner([str(standin), '-p', 'hi'], str(d6), {}, 10),
                dir_transport=_ScriptedDirTransport(directory=str(run_files)),
                process_transport=fail_launch_then_cancel_claim,
            )
            self.assertFalse(res_cancelled['ok'])
            self.assertEqual(res_cancelled['code'], rrp.REMOTE_CONNECTION_FAILED)
            self.assertTrue(res_cancelled['process_cleanup_confirmed'])
            self.assertFalse(hold_path.exists())
            cancelled_payload = json.loads(
                base64.b64decode(
                    cancelled_launch['script'].split("base64.b64decode('", 1)[1].split("'", 1)[0]
                ).decode('utf-8')
            )
            cancelled_decision = Path(cancelled_payload['launch_record_path'])
            self.assertEqual(json.loads(cancelled_decision.read_text(encoding='utf-8')), {'decision': 'cancel'})

            # Now the late launch arrives on the host -> must refuse and start nothing.
            Path(cancelled_payload['dir']).mkdir(parents=True, exist_ok=True)
            late_cp = _run_host_script(cancelled_launch['script'], cancelled_launch['argv'], current_boot[0])
            with self.assertRaises(RouteError) as late_ctx:
                rrp._parse_framed_output(late_cp.stdout, max_stdout_bytes=65536, max_stderr_bytes=65536)
            self.assertEqual(late_ctx.exception.code, rrp.REMOTE_LAUNCH_DECISION_EXISTS)
            self.assertFalse(cli_marker.exists())

            # 2. Launch first, then admission on same boot (held) and different boot (ended).
            decision_path.unlink(missing_ok=True)
            captured_remote_dir.mkdir(parents=True, exist_ok=True)
            rdr._persist_host_hold(
                host.casefold(),
                {
                    'host': host.casefold(),
                    'user': 'runner',
                    'remote_dir': str(captured_remote_dir),
                    'base': str(host_base),
                    'launch_record_path': str(decision_path),
                },
            )
            late_cp2 = _run_host_script(captured_launch['script'], captured_launch['argv'], 'boot-same-1')
            self.assertEqual(late_cp2.returncode, 0)
            self.assertTrue(cli_marker.exists())
            cli_marker.unlink()

            # Remove .terminated to simulate uncertain/in-flight launch without confirmed cleanup.
            term_path = Path(str(decision_path) + '.terminated')
            term_path.unlink(missing_ok=True)

            current_boot[0] = 'boot-same-1'
            res_same = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, executable=str(standin)),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda _r, _m: AssertionError('must not launch while held on same boot'),
                dir_transport=_ScriptedDirTransport(),
                process_transport=real_host_transport,
            )
            self.assertFalse(res_same['ok'])
            self.assertEqual(res_same['code'], rdr.REMOTE_HOST_HELD)
            self.assertTrue(hold_path.exists())

            # Different boot -> hold ends.
            current_boot[0] = 'boot-after-reboot-2'
            res_reboot = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, executable=str(standin)),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda _r, _m: 'admitted-after-reboot',
                dir_transport=_ScriptedDirTransport(),
                process_transport=real_host_transport,
            )
            self.assertTrue(res_reboot['ok'], res_reboot)
            self.assertFalse(hold_path.exists())

            # 3. Unreadable / partial decision -> hold stays.
            for bad_mode in ('partial', 'chmod0'):
                with self.subTest(bad_mode=bad_mode):
                    decision_path.unlink(missing_ok=True)
                    if bad_mode == 'partial':
                        decision_path.write_text('{"decision":', encoding='utf-8')
                    else:
                        decision_path.write_text('{"decision":"cancel"}', encoding='utf-8')
                        decision_path.chmod(0o000)
                    rdr._persist_host_hold(
                        host.casefold(),
                        {
                            'host': host.casefold(),
                            'user': 'runner',
                            'remote_dir': str(run_files),
                            'base': str(host_base),
                            'launch_record_path': str(decision_path),
                        },
                    )
                    res_bad = rdr.run_remote_developer(
                        host_entry=_host_entry(host=host, executable=str(standin)),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        base=str(host_base),
                        run_fn=lambda _r, _m: AssertionError('must not launch on unreadable decision'),
                        dir_transport=_ScriptedDirTransport(),
                        process_transport=real_host_transport,
                    )
                    if bad_mode == 'chmod0':
                        decision_path.chmod(0o600)
                    self.assertFalse(res_bad['ok'])
                    self.assertEqual(res_bad['code'], rdr.REMOTE_HOST_HELD)
                    self.assertTrue(hold_path.exists())

    def test_held_admission_with_existing_record_performs_no_host_writes(self):
        host = 'held-no-writes.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            d6 = tmp_path / 'd6'
            d6.mkdir()
            host_base = tmp_path / 'host_base'
            host_base.mkdir()
            run_sub = host_base / f'llmtool-run-dir.{HEX_DIR}'
            run_files = run_sub / 'files'
            run_files.mkdir(parents=True)
            decision_path = host_base / f'llmtool-run-launch.{HEX_DIR}'
            term_path = Path(str(decision_path) + '.terminated')
            mutations_log = tmp_path / 'mutations.log'
            current_boot = ['boot-no-write-1']

            def run_host_script_recording_writes(argv, script, _timeout):
                with tempfile.TemporaryDirectory() as site_tmp:
                    site_dir = Path(site_tmp)
                    (site_dir / 'sitecustomize.py').write_text(
                        'import builtins, io, os, sys, tempfile\n'
                        f'_LOG_PATH = {str(mutations_log)!r}\n'
                        '_orig_open = builtins.open\n'
                        '_orig_os_open = os.open\n'
                        '_orig_mkstemp = tempfile.mkstemp\n'
                        '_orig_chmod = os.chmod\n'
                        '_orig_link = os.link\n'
                        '_orig_unlink = os.unlink\n'
                        '_orig_replace = os.replace\n'
                        '_orig_rename = os.rename\n'
                        '_orig_remove = os.remove\n'
                        'def _record(op):\n'
                        '    with _orig_open(_LOG_PATH, "a", encoding="utf-8") as fh:\n'
                        '        fh.write(op + "\\n")\n'
                        'def _patched_open(file, mode="r", *args, **kwargs):\n'
                        '    if file == "/proc/sys/kernel/random/boot_id":\n'
                        f'        return io.StringIO({(current_boot[0] + chr(10))!r})\n'
                        '    if any(ch in str(mode) for ch in ("w", "a", "x", "+")):\n'
                        '        _record(f"open:{mode}:{file}")\n'
                        '    return _orig_open(file, mode, *args, **kwargs)\n'
                        '_WRITE_FLAGS = (\n'
                        '    os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND\n'
                        ')\n'
                        'def _patched_os_open(path, flags, *args, **kwargs):\n'
                        '    if flags & _WRITE_FLAGS:\n'
                        '        _record(f"os.open:{path}")\n'
                        '    return _orig_os_open(path, flags, *args, **kwargs)\n'
                        'def _patched_mkstemp(*args, **kwargs):\n'
                        '    _record("tempfile.mkstemp")\n'
                        '    return _orig_mkstemp(*args, **kwargs)\n'
                        'def _patched_chmod(path, mode, *args, **kwargs):\n'
                        '    _record(f"os.chmod:{path}")\n'
                        '    return _orig_chmod(path, mode, *args, **kwargs)\n'
                        'def _patched_link(src, dst, *args, **kwargs):\n'
                        '    _record(f"os.link:{dst}")\n'
                        '    return _orig_link(src, dst, *args, **kwargs)\n'
                        'def _patched_unlink(path, *args, **kwargs):\n'
                        '    _record(f"os.unlink:{path}")\n'
                        '    return _orig_unlink(path, *args, **kwargs)\n'
                        'def _patched_replace(src, dst, *args, **kwargs):\n'
                        '    _record(f"os.replace:{dst}")\n'
                        '    return _orig_replace(src, dst, *args, **kwargs)\n'
                        'def _patched_rename(src, dst, *args, **kwargs):\n'
                        '    _record(f"os.rename:{dst}")\n'
                        '    return _orig_rename(src, dst, *args, **kwargs)\n'
                        'def _patched_remove(path, *args, **kwargs):\n'
                        '    _record(f"os.remove:{path}")\n'
                        '    return _orig_remove(path, *args, **kwargs)\n'
                        'builtins.open = _patched_open\n'
                        'os.open = _patched_os_open\n'
                        'tempfile.mkstemp = _patched_mkstemp\n'
                        'os.chmod = _patched_chmod\n'
                        'os.link = _patched_link\n'
                        'os.unlink = _patched_unlink\n'
                        'os.replace = _patched_replace\n'
                        'os.rename = _patched_rename\n'
                        'os.remove = _patched_remove\n',
                        encoding='utf-8',
                    )
                    env = dict(os.environ)
                    env['PYTHONDONTWRITEBYTECODE'] = '1'
                    existing_pp = env.get('PYTHONPATH', '')
                    env['PYTHONPATH'] = f'{site_dir}{os.pathsep}{existing_pp}' if existing_pp else str(site_dir)
                    argv_list = list(argv)
                    script_args = argv_list[argv_list.index('-') + 1:] if '-' in argv_list else []
                    proc = subprocess.run(
                        [sys.executable, '-', *script_args],
                        input=script.encode('utf-8'),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        env=env,
                        timeout=10,
                        check=False,
                    )
                    return subprocess.CompletedProcess(list(argv), proc.returncode, proc.stdout, proc.stderr)

            def _persist_hold():
                rdr._persist_host_hold(
                    host.casefold(),
                    {
                        'host': host.casefold(),
                        'user': 'runner',
                        'remote_dir': str(run_files),
                        'base': str(host_base),
                        'launch_record_path': str(decision_path),
                    },
                )

            def _read_mutations():
                if not mutations_log.exists():
                    return []
                return [line for line in mutations_log.read_text(encoding='utf-8').splitlines() if line]

            # 1. Existing same-boot launch record without termination -> held with zero host writes.
            decision_path.write_text(
                json.dumps({'decision': 'launch', 'boot_id': 'boot-no-write-1'}),
                encoding='utf-8',
            )
            _persist_hold()
            mutations_log.unlink(missing_ok=True)
            res_same = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda _r, _m: AssertionError('must not launch while held'),
                dir_transport=_ScriptedDirTransport(),
                process_transport=run_host_script_recording_writes,
            )
            self.assertFalse(res_same['ok'])
            self.assertEqual(res_same['code'], rdr.REMOTE_HOST_HELD)
            self.assertTrue(hold_path.exists())
            self.assertEqual(_read_mutations(), [])

            # 2. Malformed, unreadable, and symlink decision records -> held with zero host writes.
            for mode in ('malformed', 'chmod0', 'symlink'):
                with self.subTest(mode=mode):
                    decision_path.unlink(missing_ok=True)
                    if mode == 'malformed':
                        decision_path.write_text('{"decision":', encoding='utf-8')
                    elif mode == 'chmod0':
                        decision_path.write_text('{"decision":"cancel"}', encoding='utf-8')
                        decision_path.chmod(0o000)
                    else:
                        target = tmp_path / 'symlink-target.json'
                        target.write_text('{"decision":"cancel"}', encoding='utf-8')
                        decision_path.symlink_to(target)
                    _persist_hold()
                    mutations_log.unlink(missing_ok=True)
                    res_bad = rdr.run_remote_developer(
                        host_entry=_host_entry(host=host),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        base=str(host_base),
                        run_fn=lambda _r, _m: AssertionError('must not launch on bad decision'),
                        dir_transport=_ScriptedDirTransport(),
                        process_transport=run_host_script_recording_writes,
                    )
                    if mode == 'chmod0':
                        decision_path.chmod(0o600)
                    self.assertFalse(res_bad['ok'])
                    self.assertEqual(res_bad['code'], rdr.REMOTE_HOST_HELD)
                    self.assertTrue(hold_path.exists())
                    self.assertEqual(_read_mutations(), [])

            # 3. Existing terminated record -> hold clears with zero host writes during check.
            decision_path.unlink(missing_ok=True)
            decision_path.write_text(
                json.dumps({'decision': 'launch', 'boot_id': 'boot-no-write-1'}),
                encoding='utf-8',
            )
            term_path.write_text(
                json.dumps({'terminated': True, 'boot_id': 'boot-no-write-1'}),
                encoding='utf-8',
            )
            _persist_hold()
            mutations_log.unlink(missing_ok=True)

            def admit_and_check_transport(argv, script, _timeout):
                # Only the hold-check script runs when run_fn does not invoke runner.
                return run_host_script_recording_writes(argv, script, _timeout)

            res_term = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda _r, _m: 'admitted-terminated',
                dir_transport=_ScriptedDirTransport(),
                process_transport=admit_and_check_transport,
            )
            self.assertTrue(res_term['ok'], res_term)
            self.assertEqual(res_term['result'], 'admitted-terminated')
            self.assertFalse(hold_path.exists())
            self.assertEqual(_read_mutations(), [])

    def _run_host_script_recording_writes(self, argv, script, *, boot_id, mutations_log):
        with tempfile.TemporaryDirectory() as site_tmp:
            site_dir = Path(site_tmp)
            (site_dir / 'sitecustomize.py').write_text(
                'import builtins, io, os, sys, tempfile\n'
                f'_LOG_PATH = {str(mutations_log)!r}\n'
                '_orig_open = builtins.open\n'
                '_orig_os_open = os.open\n'
                '_orig_mkstemp = tempfile.mkstemp\n'
                '_orig_chmod = os.chmod\n'
                '_orig_link = os.link\n'
                '_orig_unlink = os.unlink\n'
                '_orig_replace = os.replace\n'
                '_orig_rename = os.rename\n'
                '_orig_remove = os.remove\n'
                'def _record(op):\n'
                '    with _orig_open(_LOG_PATH, "a", encoding="utf-8") as fh:\n'
                '        fh.write(op + "\\n")\n'
                'def _patched_open(file, mode="r", *args, **kwargs):\n'
                '    if file == "/proc/sys/kernel/random/boot_id":\n'
                f'        return io.StringIO({(boot_id + chr(10))!r})\n'
                '    if any(ch in str(mode) for ch in ("w", "a", "x", "+")):\n'
                '        _record(f"open:{mode}:{file}")\n'
                '    return _orig_open(file, mode, *args, **kwargs)\n'
                '_WRITE_FLAGS = (\n'
                '    os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND\n'
                ')\n'
                'def _patched_os_open(path, flags, *args, **kwargs):\n'
                '    if flags & _WRITE_FLAGS:\n'
                '        _record(f"os.open:{path}")\n'
                '    return _orig_os_open(path, flags, *args, **kwargs)\n'
                'def _patched_mkstemp(*args, **kwargs):\n'
                '    _record("tempfile.mkstemp")\n'
                '    return _orig_mkstemp(*args, **kwargs)\n'
                'def _patched_chmod(path, mode, *args, **kwargs):\n'
                '    _record(f"os.chmod:{path}")\n'
                '    return _orig_chmod(path, mode, *args, **kwargs)\n'
                'def _patched_link(src, dst, *args, **kwargs):\n'
                '    _record(f"os.link:{dst}")\n'
                '    return _orig_link(src, dst, *args, **kwargs)\n'
                'def _patched_unlink(path, *args, **kwargs):\n'
                '    _record(f"os.unlink:{path}")\n'
                '    return _orig_unlink(path, *args, **kwargs)\n'
                'def _patched_replace(src, dst, *args, **kwargs):\n'
                '    _record(f"os.replace:{dst}")\n'
                '    return _orig_replace(src, dst, *args, **kwargs)\n'
                'def _patched_rename(src, dst, *args, **kwargs):\n'
                '    _record(f"os.rename:{dst}")\n'
                '    return _orig_rename(src, dst, *args, **kwargs)\n'
                'def _patched_remove(path, *args, **kwargs):\n'
                '    _record(f"os.remove:{path}")\n'
                '    return _orig_remove(path, *args, **kwargs)\n'
                'builtins.open = _patched_open\n'
                'os.open = _patched_os_open\n'
                'tempfile.mkstemp = _patched_mkstemp\n'
                'os.chmod = _patched_chmod\n'
                'os.link = _patched_link\n'
                'os.unlink = _patched_unlink\n'
                'os.replace = _patched_replace\n'
                'os.rename = _patched_rename\n'
                'os.remove = _patched_remove\n',
                encoding='utf-8',
            )
            env = dict(os.environ)
            env['PYTHONDONTWRITEBYTECODE'] = '1'
            existing_pp = env.get('PYTHONPATH', '')
            env['PYTHONPATH'] = f'{site_dir}{os.pathsep}{existing_pp}' if existing_pp else str(site_dir)
            argv_list = list(argv)
            script_args = argv_list[argv_list.index('-') + 1:] if '-' in argv_list else []
            proc = subprocess.run(
                [sys.executable, '-', *script_args],
                input=script.encode('utf-8'),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                timeout=10,
                check=False,
            )
            return subprocess.CompletedProcess(list(argv), proc.returncode, proc.stdout, proc.stderr)

    def test_uncertain_transport_failure_whose_cancel_claim_succeeds_records_no_hold(self):
        host = 'cancel-claim-ok.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            d6 = tmp_path / 'd6'
            d6.mkdir()
            host_base = tmp_path / 'host_base'
            host_base.mkdir()
            mutations_log = tmp_path / 'mutations.log'
            seen_scripts = []

            def fail_then_claim_cancel(argv, script, _timeout):
                seen_scripts.append(script)
                if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                    return self._run_host_script_recording_writes(
                        argv, script, boot_id='boot-cancel-1', mutations_log=mutations_log
                    )
                raise subprocess.TimeoutExpired(cmd=list(argv), timeout=10, output=b'')

            res = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10),
                dir_transport=_ScriptedDirTransport(),
                process_transport=fail_then_claim_cancel,
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rrp.REMOTE_CONNECTION_FAILED)
            self.assertTrue(res['process_cleanup_confirmed'])
            self.assertFalse(hold_path.exists())
            self.assertEqual(len(seen_scripts), 2)
            self.assertEqual(seen_scripts[1], rdr._HOST_CANCEL_CLAIM_SCRIPT)

            # Next run is admitted immediately without any hold check.
            next_calls = []

            def admit_next(argv, script, _timeout):
                next_calls.append(script)
                return subprocess.CompletedProcess(
                    argv, 0, b'LLMTOOL_RUN_V1:STARTED\nB boot-cancel-1\nO 2\nokE 0\nX 0\n', b''
                )

            res_next = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'ok'], str(d6), {}, 10),
                dir_transport=_ScriptedDirTransport(),
                process_transport=admit_next,
            )
            self.assertTrue(res_next['ok'], res_next)
            self.assertEqual(len(next_calls), 1)
            self.assertNotEqual(next_calls[0], rdr._HOST_HOLD_CHECK_SCRIPT)

    def test_uncertain_failure_with_existing_launch_records_hold_and_later_admissions_make_no_host_writes(self):
        host = 'already-launched.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            d6 = tmp_path / 'd6'
            d6.mkdir()
            host_base = tmp_path / 'host_base'
            host_base.mkdir()
            mutations_log = tmp_path / 'mutations.log'

            def launch_created_then_dropped(argv, script, _timeout):
                if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                    return self._run_host_script_recording_writes(
                        argv, script, boot_id='boot-launch-9', mutations_log=mutations_log
                    )
                payload = _decode_runner_payload(script)
                Path(payload['launch_record_path']).write_text(
                    json.dumps({'decision': 'launch', 'boot_id': 'boot-launch-9'}),
                    encoding='utf-8',
                )
                raise subprocess.TimeoutExpired(
                    cmd=list(argv),
                    timeout=10,
                    output=b'LLMTOOL_RUN_V1:STARTED\nB boot-launch-9\n',
                )

            res1 = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10),
                dir_transport=_ScriptedDirTransport(),
                process_transport=launch_created_then_dropped,
            )
            self.assertFalse(res1['ok'])
            self.assertEqual(res1['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertFalse(res1['process_cleanup_confirmed'])
            self.assertTrue(hold_path.exists())
            hold_data = json.loads(hold_path.read_text(encoding='utf-8'))
            self.assertEqual(hold_data.get('boot_id'), 'boot-launch-9')

            mutations_log.unlink(missing_ok=True)
            for _attempt in range(2):
                dir_t_later = _ScriptedDirTransport()
                res_later = rdr.run_remote_developer(
                    host_entry=_host_entry(host=host),
                    d6_root=d6,
                    head_sha=SHA,
                    ref=REF,
                    write_paths=(),
                    account_name='acct-alpha',
                    base=str(host_base),
                    run_fn=lambda _r, _m: AssertionError('must not launch while held'),
                    dir_transport=dir_t_later,
                    process_transport=lambda argv, script, _t: self._run_host_script_recording_writes(
                        argv, script, boot_id='boot-launch-9', mutations_log=mutations_log
                    ),
                )
                self.assertFalse(res_later['ok'])
                self.assertEqual(res_later['code'], rdr.REMOTE_HOST_HELD)
                self.assertEqual(dir_t_later.calls, [])
                self.assertTrue(hold_path.exists())
            recorded_writes = (
                [line for line in mutations_log.read_text(encoding='utf-8').splitlines() if line]
                if mutations_log.exists() else []
            )
            self.assertEqual(recorded_writes, [])

    def test_hold_ends_on_cancel_termination_or_changed_boot_id(self):
        for case_name in ('cancel', 'terminated', 'rebooted'):
            with self.subTest(case=case_name), tempfile.TemporaryDirectory() as tmp:
                host = f'end-hold-{case_name}.example'
                hold_path = rdr._host_hold_path(host.casefold())
                hold_path.unlink(missing_ok=True)
                self.addCleanup(lambda p=hold_path: p.unlink(missing_ok=True))

                tmp_path = Path(tmp)
                d6 = tmp_path / 'd6'
                d6.mkdir()
                host_base = tmp_path / 'host_base'
                host_base.mkdir()
                decision_path = host_base / f'llmtool-run-launch.{HEX_DIR}'
                term_path = Path(str(decision_path) + '.terminated')
                mutations_log = tmp_path / 'mutations.log'

                if case_name == 'cancel':
                    decision_path.write_text(json.dumps({'decision': 'cancel'}), encoding='utf-8')
                    current_boot = 'boot-1'
                elif case_name == 'terminated':
                    decision_path.write_text(
                        json.dumps({'decision': 'launch', 'boot_id': 'boot-1'}), encoding='utf-8'
                    )
                    term_path.write_text(
                        json.dumps({'terminated': True, 'boot_id': 'boot-1'}), encoding='utf-8'
                    )
                    current_boot = 'boot-1'
                else:
                    decision_path.write_text(
                        json.dumps({'decision': 'launch', 'boot_id': 'boot-1'}), encoding='utf-8'
                    )
                    current_boot = 'boot-2'

                rdr._persist_host_hold(
                    host.casefold(),
                    {
                        'host': host.casefold(),
                        'user': 'runner',
                        'remote_dir': REMOTE_DIR,
                        'base': str(host_base),
                        'launch_record_path': str(decision_path),
                    },
                )
                dir_t = _ScriptedDirTransport()
                res = rdr.run_remote_developer(
                    host_entry=_host_entry(host=host),
                    d6_root=d6,
                    head_sha=SHA,
                    ref=REF,
                    write_paths=(),
                    account_name='acct-alpha',
                    base=str(host_base),
                    run_fn=lambda _r, _m: f'ended-{case_name}',
                    dir_transport=dir_t,
                    process_transport=lambda argv, script, _t, b=current_boot, m=mutations_log: (
                        self._run_host_script_recording_writes(argv, script, boot_id=b, mutations_log=m)
                    ),
                )
                self.assertTrue(res['ok'], res)
                self.assertEqual(res['result'], f'ended-{case_name}')
                self.assertFalse(hold_path.exists())
                self.assertEqual(
                    [line for line in mutations_log.read_text(encoding='utf-8').splitlines() if line]
                    if mutations_log.exists() else [],
                    [],
                )

    def test_controller_stopped_before_cancel_claim_holds_without_host_writes_until_evidence(self):
        host = 'stopped-before-claim.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            d6 = tmp_path / 'd6'
            d6.mkdir()
            host_base = tmp_path / 'host_base'
            host_base.mkdir()
            mutations_log = tmp_path / 'mutations.log'

            child_script = (
                "import json, os, pathlib, subprocess\n"
                "from llmtool import remote_developer_run as rdr\n"
                f"d6 = pathlib.Path({str(d6)!r})\n"
                "def dir_t(argv, script, timeout):\n"
                "    op = argv[argv.index('python3') + 5]\n"
                "    if op == 'prepare':\n"
                "        payload = {'ok': True, 'directory': argv[argv.index('python3') + 8], 'commit': "
                f"{SHA!r}"
                "}\n"
                "    elif op == 'collect':\n"
                "        payload = {'ok': True, 'entries': []}\n"
                "    else:\n"
                "        payload = {'ok': True, 'state': 'REMOVED'}\n"
                "    return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode('utf-8'), b'')\n"
                "def proc_t(argv, script, timeout):\n"
                "    os._exit(1)\n"
                f"rdr.run_remote_developer(host_entry={_host_entry(host=host)!r}, d6_root=d6, "
                f"head_sha={SHA!r}, ref={REF!r}, write_paths=(), account_name='acct-alpha', "
                f"base={str(host_base)!r}, "
                "run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10), "
                "dir_transport=dir_t, process_transport=proc_t)\n"
            )
            env = dict(os.environ)
            tools_dir = str(Path(__file__).resolve().parents[1])
            env['PYTHONPATH'] = tools_dir + (os.pathsep + env['PYTHONPATH'] if 'PYTHONPATH' in env else '')
            proc = subprocess.run(
                [sys.executable, '-c', child_script],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 1, f'{proc.stdout} {proc.stderr}')
            self.assertTrue(hold_path.exists())
            hold_data = json.loads(hold_path.read_text(encoding='utf-8'))
            decision_path = Path(hold_data['launch_record_path'])
            self.assertFalse(decision_path.exists())

            # Later admissions refuse without creating or modifying any host file.
            dir_t_held = _ScriptedDirTransport()
            res_held = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda _r, _m: AssertionError('must not launch while held'),
                dir_transport=dir_t_held,
                process_transport=lambda argv, script, _t: self._run_host_script_recording_writes(
                    argv, script, boot_id='boot-stopped-1', mutations_log=mutations_log
                ),
            )
            self.assertFalse(res_held['ok'])
            self.assertEqual(res_held['code'], rdr.REMOTE_HOST_HELD)
            self.assertEqual(dir_t_held.calls, [])
            self.assertFalse(decision_path.exists())
            self.assertTrue(hold_path.exists())
            self.assertEqual(
                [line for line in mutations_log.read_text(encoding='utf-8').splitlines() if line]
                if mutations_log.exists() else [],
                [],
            )

            # Once real evidence appears (e.g., termination record for the launch), admission succeeds.
            decision_path.write_text(
                json.dumps({'decision': 'launch', 'boot_id': 'boot-stopped-1'}), encoding='utf-8'
            )
            Path(str(decision_path) + '.terminated').write_text(
                json.dumps({'terminated': True, 'boot_id': 'boot-stopped-1'}), encoding='utf-8'
            )
            res_admitted = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(host_base),
                run_fn=lambda _r, _m: 'admitted-after-evidence',
                dir_transport=_ScriptedDirTransport(),
                process_transport=lambda argv, script, _t: self._run_host_script_recording_writes(
                    argv, script, boot_id='boot-stopped-1', mutations_log=mutations_log
                ),
            )
            self.assertTrue(res_admitted['ok'], res_admitted)
            self.assertEqual(res_admitted['result'], 'admitted-after-evidence')
            self.assertFalse(hold_path.exists())

    def test_prelaunch_boot_id_failure_refuses_without_cli_launch_or_hold(self):
        host = 'prelaunch-boot-fail.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _ScriptedDirTransport()

            def proc_fail_boot(argv, _script, _timeout):
                return subprocess.CompletedProcess(
                    argv, 0, b'LLMTOOL_RUN_V1:STARTED\nR BOOT_ID_UNAVAILABLE\n', b''
                )

            res = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10),
                dir_transport=dir_t,
                process_transport=proc_fail_boot,
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rrp.REMOTE_CONNECTION_FAILED)
            self.assertTrue(res['process_cleanup_confirmed'])
            self.assertTrue(res['removal_confirmed'])
            self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'remove'])
            self.assertFalse(hold_path.exists())

            res_next = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'ok'], str(d6), {}, 10),
                dir_transport=_ScriptedDirTransport(),
                process_transport=_framed_process_transport(boot_id='boot-ok-next'),
            )
            self.assertTrue(res_next['ok'], res_next)


class CleanupAndScreenRefusalTests(unittest.TestCase):
    def test_run_dir_removed_on_every_exit_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()

            # 1. prepare failure -> prepare attempts removal
            dir_t = _ScriptedDirTransport(
                prepare_fail=json.dumps({'ok': False, 'code': 'COMMIT_MISMATCH'}).encode('utf-8')
            )
            res = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=d6, head_sha=SHA, ref=REF,
                write_paths=(), account_name='acct-alpha',
                run_fn=lambda _r, _m: None, dir_transport=dir_t,
                process_transport=_framed_process_transport(),
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], 'COMMIT_MISMATCH')
            self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'remove'])

            # 2. collect failure -> collect attempts removal
            dir_t = _ScriptedDirTransport(
                collect_fail=json.dumps({'ok': False, 'code': 'FILE_LIMIT'}).encode('utf-8')
            )
            res = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=d6, head_sha=SHA, ref=REF,
                write_paths=(), account_name='acct-alpha',
                run_fn=lambda _r, _m: None, dir_transport=dir_t,
                process_transport=_framed_process_transport(),
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], 'FILE_LIMIT')
            self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'collect', 'remove'])

            # 3. result-screen refusal -> remove called, D6 unchanged
            (d6 / 'keep.txt').write_bytes(b'original')
            dir_t = _ScriptedDirTransport(entries=[{
                'path': 'outside.txt', 'status': 'added', 'kind': 'file',
                'size': 3, 'executable': False, 'content_b64': 'YWJj',
            }])
            res = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=d6, head_sha=SHA, ref=REF,
                write_paths=('keep.txt',), account_name='acct-alpha',
                run_fn=lambda _r, _m: None, dir_transport=dir_t,
                process_transport=_framed_process_transport(),
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rrr.REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS)
            self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'collect', 'remove'])
            self.assertEqual((d6 / 'keep.txt').read_bytes(), b'original')
            self.assertFalse((d6 / 'outside.txt').exists())

            # 4. timeout from caller
            dir_t = _ScriptedDirTransport()
            def raise_timeout(_r, _m):
                raise TimeoutError('timed out')
            res = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=d6, head_sha=SHA, ref=REF,
                write_paths=(), account_name='acct-alpha',
                run_fn=raise_timeout, dir_transport=dir_t,
                process_transport=_framed_process_transport(),
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rdr.REMOTE_RUN_TIMEOUT)
            self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'remove'])

            # 5. exception from caller
            dir_t = _ScriptedDirTransport()
            def raise_err(_r, _m):
                raise RuntimeError('boom')
            res = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=d6, head_sha=SHA, ref=REF,
                write_paths=(), account_name='acct-alpha',
                run_fn=raise_err, dir_transport=dir_t,
                process_transport=_framed_process_transport(),
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rdr.REMOTE_CALLER_FAILED)
            self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'remove'])

    def test_unconfirmed_removal_is_never_reported_as_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _ScriptedDirTransport(
                remove_fail=json.dumps({'ok': False, 'code': 'REMOVE_FAILED'}).encode('utf-8')
            )
            res = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=d6, head_sha=SHA, ref=REF,
                write_paths=(), account_name='acct-alpha',
                run_fn=lambda _r, _m: 'ok', dir_transport=dir_t,
                process_transport=_framed_process_transport(),
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
            self.assertFalse(res['removal_confirmed'])
            self.assertEqual(res['removal'], 'REMOVE_FAILED')
            self.assertIsNone(res['underlying_code'])

    def test_remove_transport_exception_reports_unconfirmed_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _ScriptedDirTransport(
                remove_fail=RuntimeError('synthetic remove transport failure')
            )
            res = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=d6, head_sha=SHA, ref=REF,
                write_paths=(), account_name='acct-alpha',
                run_fn=lambda _r, _m: 'ok', dir_transport=dir_t,
                process_transport=_framed_process_transport(),
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
            self.assertFalse(res['removal_confirmed'])
            self.assertEqual(res['removal'], rrd.HOST_FAILED)
            self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'collect', 'remove'])

            # Host lock must be released so a subsequent run is admitted.
            dir_t_next = _ScriptedDirTransport()
            next_res = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=d6, head_sha=SHA, ref=REF,
                write_paths=(), account_name='acct-alpha',
                run_fn=lambda _r, _m: 'ok-after', dir_transport=dir_t_next,
                process_transport=_framed_process_transport(),
            )
            self.assertTrue(next_res['ok'], next_res)

    def test_unconfirmed_removal_after_prepare_or_collect_failure_reports_unconfirmed(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()

            dir_t_prep = _ScriptedDirTransport(
                prepare_fail=json.dumps({'ok': False, 'code': 'COMMIT_MISMATCH'}).encode('utf-8'),
                remove_fail=json.dumps({'ok': False, 'code': 'REMOVE_FAILED'}).encode('utf-8'),
            )
            res_prep = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=d6, head_sha=SHA, ref=REF,
                write_paths=(), account_name='acct-alpha',
                run_fn=lambda _r, _m: None, dir_transport=dir_t_prep,
                process_transport=_framed_process_transport(),
            )
            self.assertFalse(res_prep['ok'])
            self.assertEqual(res_prep['code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
            self.assertFalse(res_prep['removal_confirmed'])
            self.assertEqual(res_prep['removal'], 'REMOVE_FAILED')
            self.assertEqual(res_prep['underlying_code'], 'COMMIT_MISMATCH')

            dir_t_coll = _ScriptedDirTransport(
                collect_fail=json.dumps({'ok': False, 'code': 'FILE_LIMIT'}).encode('utf-8'),
                remove_fail=json.dumps({'ok': False, 'code': 'REMOVE_FAILED'}).encode('utf-8'),
            )
            res_coll = rdr.run_remote_developer(
                host_entry=_host_entry(), d6_root=d6, head_sha=SHA, ref=REF,
                write_paths=(), account_name='acct-alpha',
                run_fn=lambda _r, _m: None, dir_transport=dir_t_coll,
                process_transport=_framed_process_transport(),
            )
            self.assertFalse(res_coll['ok'])
            self.assertEqual(res_coll['code'], rdr.REMOTE_REMOVAL_UNCONFIRMED)
            self.assertFalse(res_coll['removal_confirmed'])
            self.assertEqual(res_coll['removal'], 'REMOVE_FAILED')
            self.assertEqual(res_coll['underlying_code'], 'FILE_LIMIT')

    def test_sticky_unknown_across_reinvoication_and_skips_collect_apply(self):
        host = 'sticky-host.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            (d6 / 'keep.txt').write_bytes(b'original')

            dir_t = _ScriptedDirTransport(entries=[{
                'path': 'keep.txt',
                'status': 'changed',
                'kind': 'file',
                'size': 7,
                'executable': False,
                'content_b64': base64.b64encode(b'changed').decode('ascii'),
            }])
            proc_calls = []

            def timeout_once_then_confirm(argv, script, _timeout):
                if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                    raise subprocess.TimeoutExpired(cmd=list(argv), timeout=10, output=b'')
                proc_calls.append(tuple(argv))
                if len(proc_calls) == 1:
                    raise subprocess.TimeoutExpired(
                        cmd=list(argv),
                        timeout=10,
                        output=b'LLMTOOL_RUN_V1:STARTED\n',
                    )
                return subprocess.CompletedProcess(
                    argv, 0, b'LLMTOOL_RUN_V1:STARTED\nO 2\nokE 0\nX 0\n', b''
                )

            seen = {}

            def swallowing_caller(runner, _mapper):
                try:
                    runner(['/usr/local/bin/claude', '-p', 'first'], str(d6), {}, 10)
                except RouteError as exc:
                    seen['first_err'] = exc.code
                try:
                    runner(['/usr/local/bin/claude', '-p', 'second'], str(d6), {}, 10)
                except RouteError as exc:
                    seen['second_err'] = exc.code
                seen['status'] = runner.last_cleanup_status
                return 'swallowed'

            res = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=('keep.txt',),
                account_name='acct-alpha',
                run_fn=swallowing_caller,
                dir_transport=dir_t,
                process_transport=timeout_once_then_confirm,
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertTrue(res['removal_confirmed'])
            self.assertFalse(res['process_cleanup_confirmed'])
            self.assertEqual(seen['first_err'], rrp.REMOTE_CONNECTION_LOST)
            self.assertEqual(seen['second_err'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertEqual(seen['status'], 'UNKNOWN')
            self.assertEqual(len(proc_calls), 1)
            self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'remove'])
            self.assertEqual((d6 / 'keep.txt').read_bytes(), b'original')
            self.assertTrue(hold_path.exists())

    def test_confirmed_non_launch_does_not_create_hold_and_readmits(self):
        host = 'nonlaunch-host.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t1 = _ScriptedDirTransport()
            proc_t1 = _framed_process_transport()

            res1 = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/wrong/executable'], str(d6), {}, 10),
                dir_transport=dir_t1,
                process_transport=proc_t1,
            )
            self.assertFalse(res1['ok'])
            self.assertEqual(res1['code'], rrp.REMOTE_RUN_INVALID)
            self.assertTrue(res1['process_cleanup_confirmed'])
            self.assertEqual(proc_t1.calls, [])
            self.assertFalse(hold_path.exists())

            dir_t2 = _ScriptedDirTransport()
            proc_t2 = _framed_process_transport()
            res2 = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: 'ok-after-nonlaunch',
                dir_transport=dir_t2,
                process_transport=proc_t2,
            )
            self.assertTrue(res2['ok'], res2)
            self.assertEqual(proc_t2.calls, [])

    def test_unconfirmed_removal_and_unconfirmed_process_cleanup_reported_separately(self):
        host = 'both-unconfirmed.example'
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _ScriptedDirTransport(
                remove_fail=json.dumps({'ok': False, 'code': 'REMOVE_FAILED'}).encode('utf-8')
            )

            def timeout_after_start(argv, _script, _timeout):
                raise subprocess.TimeoutExpired(
                    cmd=list(argv),
                    timeout=10,
                    output=b'LLMTOOL_RUN_V1:STARTED\n',
                )

            res = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10),
                dir_transport=dir_t,
                process_transport=timeout_after_start,
            )
            self.assertFalse(res['ok'])
            self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertEqual(res['removal'], 'REMOVE_FAILED')
            self.assertFalse(res['removal_confirmed'])
            self.assertFalse(res['process_cleanup_confirmed'])
            self.assertEqual(res['underlying_code'], rrp.REMOTE_CONNECTION_LOST)
            self.assertTrue(hold_path.exists())


class MapperTests(unittest.TestCase):
    def test_mapper_maps_inside_run_dir_and_rejects_all_others(self):
        mapper = rdr._build_mapper(REMOTE_DIR)
        self.assertEqual(mapper(REMOTE_DIR + '/a.py'), 'a.py')
        self.assertEqual(mapper(REMOTE_DIR + '/dir/sub/file.txt'), 'dir/sub/file.txt')

        rejected = (
            None,
            123,
            '',
            'a.py',
            REMOTE_DIR,
            REMOTE_DIR + '/',
            REMOTE_DIR + '_other/a.py',
            '/tmp/other/a.py',
            f'/tmp/llmtool-run-dir.{HEX_DIR}/marker',
            REMOTE_DIR + '/../marker',
            REMOTE_DIR + '/dir/../a.py',
            REMOTE_DIR + '/./a.py',
            REMOTE_DIR + '//a.py',
            REMOTE_DIR + '/a.py/',
            REMOTE_DIR + '/a\\b.py',
            'file://' + REMOTE_DIR + '/a.py',
            REMOTE_DIR + '/.git/config',
            REMOTE_DIR + '/a\x00b',
        )
        for bad in rejected:
            with self.subTest(bad=bad):
                self.assertIsNone(mapper(bad))



class ExplicitBoundTests(unittest.TestCase):
    """#4200: the run's stream and prompt bounds are explicit inputs; main's values are the defaults."""

    def _run(self, host, **kwargs):
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        params = {
            'host_entry': _host_entry(host=host), 'd6_root': tmp.name, 'head_sha': SHA,
            'ref': REF, 'write_paths': (), 'account_name': 'acct-alpha',
            'run_fn': lambda runner, _m: runner(['/usr/local/bin/claude'], tmp.name, {}, 10),
            'dir_transport': _ScriptedDirTransport(),
        }
        params.update(kwargs)
        return rdr.run_remote_developer(**params)

    def test_stream_bounds_reach_the_host_runner(self):
        built = []
        real = rrp.build_remote_runner

        def build(**kwargs):
            built.append({key: kwargs[key] for key in ('max_stdout_bytes', 'max_stderr_bytes')})
            return real(**kwargs)

        with mock.patch.object(rrp, 'build_remote_runner', build):
            main_values = self._run('bounds-main.example',
                                    process_transport=_framed_process_transport())
            given = self._run('bounds-given.example', max_stdout_bytes=4444,
                              max_stderr_bytes=555,
                              process_transport=_framed_process_transport())
        self.assertTrue(main_values['ok'], main_values)
        self.assertTrue(given['ok'], given)
        self.assertEqual(built, [
            {'max_stdout_bytes': rrp.MAX_STDOUT_BYTES, 'max_stderr_bytes': rrp.MAX_STDERR_BYTES},
            {'max_stdout_bytes': 4444, 'max_stderr_bytes': 555},
        ])

    def test_a_prompt_over_its_bound_is_refused_before_any_host_call(self):
        dir_transport = _ScriptedDirTransport()
        process_transport = _framed_process_transport()
        res = self._run('bounds-prompt.example', cli='agy', prompt='hello',
                        max_prompt_bytes=4,
                        host_entry=_host_entry(host='bounds-prompt.example',
                                               writable_state_dir='/srv/agy'),
                        dir_transport=dir_transport, process_transport=process_transport)
        self.assertEqual(res['code'], rdr.REMOTE_ARGUMENT_INVALID)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertEqual((dir_transport.calls, process_transport.calls), ([], []))


if __name__ == '__main__':
    unittest.main()

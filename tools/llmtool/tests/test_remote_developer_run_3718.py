"""Tests for tools/llmtool/llmtool/remote_developer_run.py (#3718)."""

from __future__ import annotations

import base64
import json
import os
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


def _framed_process_transport(*, exit_code=0, stdout=b'ok\n', stderr=b'', events=None):
    calls = []

    def transport(argv, script, timeout):
        calls.append((tuple(argv), script, timeout))
        if events is not None:
            events.append(('process', tuple(argv)))
        frames = (
            b'LLMTOOL_RUN_V1:STARTED\n'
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
                ['prepare', 'caller', ('ssh', '-F', '/dev/null', '-T', '-o', 'BatchMode=yes',
                 '-o', 'ForwardAgent=no', '-o', 'ForwardX11=no', '-o', 'ClearAllForwardings=yes',
                 '-o', 'PermitLocalCommand=no', 'runner@build-host.example', 'python3', '-'),
                 'caller', 'collect', 'remove'],
            )
            self.assertEqual([c[0] for c in dir_t.calls], ['prepare', 'collect', 'remove'])
            self.assertEqual((d6 / 'existing.txt').read_bytes(), b'new-content\n')
            self.assertEqual((d6 / 'sub/added.sh').read_bytes(), b'#!/bin/sh')
            self.assertTrue(bool(os.stat(d6 / 'sub/added.sh').st_mode & stat.S_IXUSR))
            self.assertFalse((d6 / 'to_remove.txt').exists())
            self.assertEqual((d6 / 'untouched.txt').read_bytes(), b'keep\n')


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


if __name__ == '__main__':
    unittest.main()

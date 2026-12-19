"""#3987: a host entry may state how many runs its host carries at once.

Every host call goes through an injected transport: no SSH, network or host
access happens. Files are written only inside temporary directories and the
controller's own lock directory. Fixed, non-secret values only.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from llmtool import remote_developer_run as rdr
from llmtool import remote_route_setting as rrs

SHA = 'a' * 40
REF = 'refs/heads/task-3987'
EXECUTABLE = '/usr/local/bin/claude'
STARTED = b'LLMTOOL_RUN_V1:STARTED\n'


def _host_entry(host='places-host.example', **overrides):
    entry = {
        'host': host,
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': EXECUTABLE,
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
    }
    entry.update(overrides)
    return entry


def _payload(script):
    marker = "base64.b64decode('"
    start = script.index(marker) + len(marker)
    end = script.index("'", start)
    return json.loads(base64.b64decode(script[start:end]).decode('utf-8'))


class _DirTransport:
    """The real directory steps' argv, with a fixed successful answer."""

    def __init__(self):
        self.calls = []
        self.directory = None

    def __call__(self, argv, script, timeout):
        del script, timeout
        self.calls.append(tuple(argv))
        words = list(argv)[list(argv).index('python3') + 5:]
        op = words[0]
        if op == 'prepare':
            self.directory = words[3]
            payload = {'ok': True, 'directory': self.directory, 'commit': SHA}
        elif op == 'collect':
            payload = {'ok': True, 'entries': []}
        elif op == 'remove':
            payload = {'ok': True, 'state': 'REMOVED'}
        else:
            raise AssertionError(op)
        return subprocess.CompletedProcess(
            argv, 0, json.dumps(payload).encode('utf-8'), b'')


class _ProcessTransport:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, script, timeout):
        self.calls.append((tuple(argv), script, timeout))
        frames = STARTED + b'B boot-3987\nS\nO 2\nokE 0\nX 0\n'
        return subprocess.CompletedProcess(argv, 0, frames, b'')


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        raise AssertionError('no host call is allowed here')


def _held_transport(state, *, record=None):
    """A run that cannot confirm cleanup; later hold checks answer ``state``."""
    def transport(argv, script, timeout):
        if record is not None:
            record.append((tuple(argv), script, timeout))
        if script == rdr._HOST_HOLD_CHECK_SCRIPT:
            payload = json.dumps(
                {'ok': True, 'state': state}, separators=(',', ':')).encode('utf-8') + b'\n'
            return subprocess.CompletedProcess(argv, 0, payload, b'')
        raise subprocess.TimeoutExpired(
            cmd=list(argv), timeout=10,
            output=STARTED + b'B boot-places\n')
    return transport


class DefaultEntryTest(unittest.TestCase):
    def test_second_run_is_busy_while_the_first_runs(self):
        host = 'default-place.example'
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            entered = threading.Event()
            release = threading.Event()
            first = {}

            def first_caller(_runner, _mapper):
                entered.set()
                self.assertTrue(release.wait(timeout=5))
                return 'first-done'

            def run_first():
                first['result'] = rdr.run_remote_developer(
                    host_entry=_host_entry(host=host),
                    d6_root=d6,
                    head_sha=SHA,
                    ref=REF,
                    write_paths=(),
                    account_name='acct-alpha',
                    run_fn=first_caller,
                    dir_transport=_DirTransport(),
                    process_transport=_ProcessTransport(),
                )

            thread = threading.Thread(target=run_first)
            thread.start()
            self.assertTrue(entered.wait(timeout=5))

            dir_t = _Recorder()
            proc_t = _Recorder()
            second = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: AssertionError('must not run'),
                dir_transport=dir_t,
                process_transport=proc_t,
            )
            self.assertFalse(second['ok'])
            self.assertEqual(second['code'], rdr.REMOTE_HOST_BUSY)
            self.assertEqual(dir_t.calls, [])
            self.assertEqual(proc_t.calls, [])

            release.set()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
            self.assertTrue(first['result']['ok'], first['result'])


class StatedPlacesCrossProcessTest(unittest.TestCase):
    def test_stated_places_allow_that_many_separate_processes_and_no_more(self):
        host = 'two-place-host.example'
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            d6 = tmp_path / 'd6'
            d6.mkdir()
            releases = [tmp_path / f'release-{index}' for index in range(2)]
            entered = [tmp_path / f'entered-{index}' for index in range(2)]

            child = (
                "import json, pathlib, subprocess, sys, time\n"
                "from llmtool import remote_developer_run as rdr\n"
                f"d6 = pathlib.Path({str(d6)!r})\n"
                f"entered = pathlib.Path({str(entered[0])!r})\n"
                f"release = pathlib.Path({str(releases[0])!r})\n"
                "def dir_t(argv, script, timeout):\n"
                "    words = list(argv)\n"
                "    i = words.index('python3') + 5\n"
                "    op = words[i]\n"
                "    if op == 'prepare':\n"
                f"        payload = {{'ok': True, 'directory': words[i + 3], 'commit': {SHA!r}}}\n"
                "    elif op == 'collect':\n"
                "        payload = {'ok': True, 'entries': []}\n"
                "    else:\n"
                "        payload = {'ok': True, 'state': 'REMOVED'}\n"
                "    return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode('utf-8'), b'')\n"
                "def proc_t(argv, script, timeout):\n"
                f"    return subprocess.CompletedProcess(argv, 0, {STARTED!r} + "
                "b'B boot-3987\\nO 0\\nE 0\\nX 0\\n', b'')\n"
                "def run_fn(_r, _m):\n"
                "    entered.write_text('1', encoding='utf-8')\n"
                "    deadline = time.monotonic() + 10.0\n"
                "    while not release.exists():\n"
                "        if time.monotonic() > deadline:\n"
                "            raise TimeoutError('child wait timeout')\n"
                "        time.sleep(0.02)\n"
                "    return 'child-ok'\n"
                f"res = rdr.run_remote_developer(host_entry={_host_entry(host=host, places=2)!r}, "
                f"d6_root=d6, head_sha={SHA!r}, ref={REF!r}, write_paths=(), "
                "account_name='acct-alpha', run_fn=run_fn, "
                "dir_transport=dir_t, process_transport=proc_t)\n"
                "assert res['ok'], res\n"
            )

            env = dict(os.environ)
            tools_dir = str(Path(__file__).resolve().parents[1])
            env['PYTHONPATH'] = tools_dir + (
                os.pathsep + env['PYTHONPATH'] if 'PYTHONPATH' in env else '')

            processes = []
            for index in range(2):
                script = (
                    child
                    .replace(str(entered[0]), str(entered[index]))
                    .replace(str(releases[0]), str(releases[index]))
                )
                processes.append(subprocess.Popen(
                    [sys.executable, '-c', script],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                ))
            try:
                import time
                deadline = time.monotonic() + 10.0
                while not all(path.exists() for path in entered):
                    for proc in processes:
                        if proc.poll() is not None:
                            out, err = proc.communicate(timeout=2)
                            self.fail(f'child exited early: {proc.returncode} {out} {err}')
                    if time.monotonic() > deadline:
                        self.fail('timed out waiting for both child runs')
                    time.sleep(0.02)

                dir_t = _Recorder()
                proc_t = _Recorder()
                extra = rdr.run_remote_developer(
                    host_entry=_host_entry(host=host, places=2),
                    d6_root=d6,
                    head_sha=SHA,
                    ref=REF,
                    write_paths=(),
                    account_name='acct-alpha',
                    run_fn=lambda _r, _m: AssertionError('must not run'),
                    dir_transport=dir_t,
                    process_transport=proc_t,
                )
                self.assertFalse(extra['ok'])
                self.assertEqual(extra['code'], rdr.REMOTE_HOST_BUSY)
                self.assertEqual(dir_t.calls, [])
                self.assertEqual(proc_t.calls, [])

                for release in releases:
                    release.write_text('1', encoding='utf-8')
                for proc in processes:
                    out, err = proc.communicate(timeout=10)
                    self.assertEqual(proc.returncode, 0, f'child failed: {out} {err}')
            finally:
                for release in releases:
                    release.write_text('1', encoding='utf-8')
                for proc in processes:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=5)


class HeldPlaceTest(unittest.TestCase):
    def test_held_place_leaves_other_places_usable_and_frees_as_the_host_does(self):
        host = 'held-place-host.example'
        host_key = host.casefold()
        legacy = rdr._host_hold_path(host_key)
        place_zero = rdr._host_hold_path(host_key, 0)
        place_one = rdr._host_hold_path(host_key, 1)
        for path in (legacy, place_zero, place_one):
            path.unlink(missing_ok=True)
            self.addCleanup(lambda p=path: p.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()

            def uncertain_run():
                return rdr.run_remote_developer(
                    host_entry=_host_entry(host=host, places=2),
                    d6_root=d6,
                    head_sha=SHA,
                    ref=REF,
                    write_paths=(),
                    account_name='acct-alpha',
                    run_fn=lambda runner, _m: runner(
                        [EXECUTABLE, '-p', 'hi'], str(d6), {}, 10),
                    dir_transport=_DirTransport(),
                    process_transport=_held_transport('SAME_BOOT'),
                )

            first = uncertain_run()
            self.assertFalse(first['ok'])
            self.assertEqual(first['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertTrue(place_zero.exists())

            second = uncertain_run()
            self.assertFalse(second['ok'])
            self.assertEqual(second['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
            self.assertTrue(place_zero.exists())
            self.assertTrue(place_one.exists())
            self.assertNotEqual(
                json.loads(place_zero.read_text(encoding='utf-8'))['remote_dir'],
                json.loads(place_one.read_text(encoding='utf-8'))['remote_dir'])
            self.assertFalse(legacy.exists())

            dir_held = _DirTransport()
            held = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, places=2),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: AssertionError('must not run while all places are held'),
                dir_transport=dir_held,
                process_transport=_held_transport('SAME_BOOT'),
            )
            self.assertFalse(held['ok'])
            self.assertEqual(held['code'], rdr.REMOTE_HOST_HELD)
            self.assertEqual(dir_held.calls, [])
            self.assertTrue(place_zero.exists())
            self.assertTrue(place_one.exists())

            freed = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, places=2),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: 'freed-place',
                dir_transport=_DirTransport(),
                process_transport=_held_transport('REBOOTED'),
            )
            self.assertTrue(freed['ok'], freed)
            self.assertEqual(freed['result'], 'freed-place')
            self.assertFalse(place_zero.exists())
            self.assertTrue(place_one.exists())


class LegacyHoldTest(unittest.TestCase):
    def test_a_hold_recorded_before_places_still_holds_the_whole_host(self):
        host = 'legacy-place-host.example'
        host_key = host.casefold()
        legacy = rdr._host_hold_path(host_key)
        legacy.unlink(missing_ok=True)
        self.addCleanup(lambda: legacy.unlink(missing_ok=True))
        rdr._persist_host_hold(host_key, {
            'host': host_key,
            'user': 'runner',
            'remote_dir': '/tmp/llmtool-run-dir.' + '0' * 32 + '/files',
            'base': '/tmp',
            'launch_record_path': '/tmp/llmtool-run-launch.' + '1' * 32,
        })

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_held = _DirTransport()
            held = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, places=2),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: AssertionError('must not run while held'),
                dir_transport=dir_held,
                process_transport=_held_transport('SAME_BOOT'),
            )
            self.assertFalse(held['ok'])
            self.assertEqual(held['code'], rdr.REMOTE_HOST_HELD)
            self.assertEqual(dir_held.calls, [])
            self.assertTrue(legacy.exists())

            admitted = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, places=2),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: 'admitted-after-legacy-hold',
                dir_transport=_DirTransport(),
                process_transport=_held_transport('REBOOTED'),
            )
            self.assertTrue(admitted['ok'], admitted)
            self.assertFalse(legacy.exists())


class InvalidPlacesTest(unittest.TestCase):
    def test_invalid_places_are_refused_before_any_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            d6 = tmp_path / 'd6'
            d6.mkdir()
            for bad in (0, -1, 2.0, '2', True, False, None, []):
                with self.subTest(places=bad):
                    dir_t = _Recorder()
                    proc_t = _Recorder()
                    result = rdr.run_remote_developer(
                        host_entry=_host_entry(places=bad),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        run_fn=lambda _r, _m: AssertionError('must not run'),
                        dir_transport=dir_t,
                        process_transport=proc_t,
                    )
                    self.assertFalse(result['ok'])
                    self.assertEqual(result['code'], rdr.REMOTE_HOST_ENTRY_INVALID)
                    self.assertEqual(dir_t.calls, [])
                    self.assertEqual(proc_t.calls, [])

    def test_invalid_places_are_also_refused_through_the_route_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'route-setting.json'
            for bad in (0, -1, 2.0, '2', True, False, None, []):
                with self.subTest(places=bad):
                    path.write_text(json.dumps({
                        'route': 'remote',
                        'host_entry': _host_entry(places=bad),
                    }), encoding='utf-8')
                    result = rrs.read_legacy_route_setting(path)
                    self.assertFalse(result['ok'])
                    self.assertEqual(result['code'], rrs.ROUTE_SETTING_HOST_ENTRY_INVALID)


class ConcurrentResourcesTest(unittest.TestCase):
    def test_two_runs_at_once_never_share_a_directory_launch_record_or_hold(self):
        host = 'distinct-resources.example'
        host_key = host.casefold()
        holds = [rdr._host_hold_path(host_key, 0), rdr._host_hold_path(host_key, 1)]
        legacy = rdr._host_hold_path(host_key)
        for path in (legacy, *holds):
            path.unlink(missing_ok=True)
            self.addCleanup(lambda p=path: p.unlink(missing_ok=True))

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            entered = [threading.Event(), threading.Event()]
            release = threading.Event()
            results = [None, None]
            payloads = [[], []]

            def make_caller(index, proc_record):
                def caller(runner, _mapper):
                    runner([EXECUTABLE, '-p', 'hi'], str(d6), {}, 10)
                    entered[index].set()
                    self.assertTrue(release.wait(timeout=5))
                    return f'run-{index}'
                return caller

            def make_proc(record):
                def transport(argv, script, timeout):
                    record.append(_payload(script))
                    frames = STARTED + b'B boot-3987\nO 2\nokE 0\nX 0\n'
                    return subprocess.CompletedProcess(argv, 0, frames, b'')
                return transport

            def run_thread(index):
                results[index] = rdr.run_remote_developer(
                    host_entry=_host_entry(host=host, places=2),
                    d6_root=d6,
                    head_sha=SHA,
                    ref=REF,
                    write_paths=(),
                    account_name='acct-alpha',
                    run_fn=make_caller(index, payloads[index]),
                    dir_transport=_DirTransport(),
                    process_transport=make_proc(payloads[index]),
                )

            threads = [threading.Thread(target=run_thread, args=(index,))
                       for index in range(2)]
            for thread in threads:
                thread.start()
            self.assertTrue(entered[0].wait(timeout=5))
            self.assertTrue(entered[1].wait(timeout=5))

            first_payload = payloads[0][0]
            second_payload = payloads[1][0]
            self.assertNotEqual(first_payload['dir'], second_payload['dir'])
            self.assertNotEqual(
                first_payload['launch_record_path'],
                second_payload['launch_record_path'])
            self.assertTrue(all(path.exists() for path in holds))
            hold_data = [json.loads(path.read_text(encoding='utf-8')) for path in holds]
            self.assertNotEqual(hold_data[0]['remote_dir'], hold_data[1]['remote_dir'])
            self.assertNotEqual(
                hold_data[0]['launch_record_path'],
                hold_data[1]['launch_record_path'])

            release.set()
            for thread in threads:
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
            for index, result in enumerate(results):
                self.assertTrue(result['ok'], result)
                self.assertEqual(result['result'], f'run-{index}')
            self.assertFalse(any(path.exists() for path in holds))


class MixedEntryAdmissionTest(unittest.TestCase):
    def test_a_no_number_entry_and_a_stated_place_entry_exclude_each_other(self):
        for stated_first in (True, False):
            with self.subTest(stated_first=stated_first):
                host = ('stated-first' if stated_first else 'default-first') + '.example'
                with tempfile.TemporaryDirectory() as tmp:
                    d6 = Path(tmp) / 'd6'
                    d6.mkdir()
                    entered = threading.Event()
                    release = threading.Event()
                    first = {}

                    def first_caller(_runner, _mapper):
                        entered.set()
                        self.assertTrue(release.wait(timeout=5))
                        return 'first-done'

                    first_entry = (
                        _host_entry(host=host, places=2)
                        if stated_first else _host_entry(host=host))
                    second_entry = (
                        _host_entry(host=host)
                        if stated_first else _host_entry(host=host, places=2))

                    def run_first():
                        first['result'] = rdr.run_remote_developer(
                            host_entry=first_entry,
                            d6_root=d6,
                            head_sha=SHA,
                            ref=REF,
                            write_paths=(),
                            account_name='acct-alpha',
                            run_fn=first_caller,
                            dir_transport=_DirTransport(),
                            process_transport=_ProcessTransport(),
                        )

                    thread = threading.Thread(target=run_first)
                    thread.start()
                    self.assertTrue(entered.wait(timeout=5))

                    dir_t = _Recorder()
                    proc_t = _Recorder()
                    second = rdr.run_remote_developer(
                        host_entry=second_entry,
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        run_fn=lambda _r, _m: AssertionError('must not run'),
                        dir_transport=dir_t,
                        process_transport=proc_t,
                    )
                    self.assertFalse(second['ok'])
                    self.assertEqual(second['code'], rdr.REMOTE_HOST_BUSY)
                    self.assertEqual(dir_t.calls, [])
                    self.assertEqual(proc_t.calls, [])

                    release.set()
                    thread.join(timeout=5)
                    self.assertFalse(thread.is_alive())
                    self.assertTrue(first['result']['ok'], first['result'])

    def test_a_held_numbered_place_blocks_a_no_number_entry(self):
        host = 'no-number-vs-held-place.example'
        host_key = host.casefold()
        hold = rdr._host_hold_path(host_key, 0)
        lock = rdr._lock_path(host_key, 0)
        for path in (hold, lock):
            path.unlink(missing_ok=True)
            self.addCleanup(lambda p=path: p.unlink(missing_ok=True))
        rdr._persist_host_hold(host_key, {
            'host': host_key,
            'user': 'runner',
            'remote_dir': '/tmp/llmtool-run-dir.' + 'a' * 32 + '/files',
            'base': '/tmp',
            'launch_record_path': '/tmp/llmtool-run-launch.' + 'b' * 32,
        }, place=0)

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _Recorder()
            result = rdr.run_remote_developer(
                host_entry=_host_entry(host=host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: AssertionError('must not run while held'),
                dir_transport=dir_t,
                process_transport=_held_transport('SAME_BOOT'),
            )
            self.assertFalse(result['ok'])
            self.assertEqual(result['code'], rdr.REMOTE_HOST_HELD)
            self.assertEqual(dir_t.calls, [])
            self.assertTrue(hold.exists())

    def test_holds_at_dropped_places_still_reduce_the_stated_places(self):
        host = 'dropped-places.example'
        host_key = host.casefold()
        for index in (2, 3):
            for path in (rdr._host_hold_path(host_key, index),
                         rdr._lock_path(host_key, index)):
                path.unlink(missing_ok=True)
                self.addCleanup(lambda p=path: p.unlink(missing_ok=True))
        for index in (2, 3):
            rdr._persist_host_hold(host_key, {
                'host': host_key,
                'user': 'runner',
                'remote_dir': '/tmp/llmtool-run-dir.' + str(index) * 32 + '/files',
                'base': '/tmp',
                'launch_record_path': '/tmp/llmtool-run-launch.' + str(index) * 32,
            }, place=index)

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _Recorder()
            result = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, places=2),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda _r, _m: AssertionError('must not run while held'),
                dir_transport=dir_t,
                process_transport=_held_transport('SAME_BOOT'),
            )
            self.assertFalse(result['ok'])
            self.assertEqual(result['code'], rdr.REMOTE_HOST_HELD)
            self.assertEqual(dir_t.calls, [])
            self.assertTrue(rdr._host_hold_path(host_key, 2).exists())
            self.assertTrue(rdr._host_hold_path(host_key, 3).exists())


if __name__ == '__main__':
    unittest.main()

"""Tests for #4139: host sandbox confinement probe and evidence."""

from __future__ import annotations

import errno
import functools
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_remote_launch_state_3897 as sbx
from llmtool import remote_run_process as rrp
from llmtool import remote_sandbox_evidence as rse
from llmtool.developer_routes.base import RouteError


_CONFINING_PROBE_RUNNER = '''
import atexit, builtins, errno, json, os, shutil, socket, sys, tempfile

args = sys.argv[1:]
sep = args.index("--")
sbx_opts = args[:sep]
cmd = args[sep + 1:]

mounts = []
unshare_net = False
_tmpfs_dirs = []
atexit.register(lambda: [shutil.rmtree(d, ignore_errors=True) for d in _tmpfs_dirs])

def _consume_opts(opts):
    global unshare_net
    idx = 0
    while idx < len(opts):
        opt = opts[idx]
        if opt in ("--bind", "--bind-try", "--ro-bind", "--ro-bind-try"):
            mounts.append((opt, os.path.realpath(opts[idx + 1]), os.path.realpath(opts[idx + 2])))
            idx += 3
        elif opt == "--tmpfs":
            tmp_src = os.path.realpath(tempfile.mkdtemp(prefix="sbx-tmpfs-"))
            _tmpfs_dirs.append(tmp_src)
            mounts.append((opt, tmp_src, os.path.realpath(opts[idx + 1])))
            idx += 2
        elif opt in ("--proc", "--dev", "--chdir", "--dir"):
            idx += 2
        else:
            if opt == "--unshare-net":
                unshare_net = True
            idx += 1

_consume_opts(sbx_opts)
_consume_opts(json.loads(os.environ.get("LLMTOOL_TEST_SBX_EXTRA", "[]")))

def _within(path, top):
    if top == "/":
        return True
    return path == top or path.startswith(top + "/")

def _mount_target(real):
    found = None
    best_len = -1
    for opt, src, dest in mounts:
        if _within(real, dest) and len(dest) >= best_len:
            best_len = len(dest)
            rel = "" if real == dest else real[1 if dest == "/" else len(dest) + 1:]
            mapped = os.path.join(src, rel) if rel else src
            kind = "ro" if opt in ("--ro-bind", "--ro-bind-try") else "rw"
            found = (kind, mapped)
    return found

if cmd[1:5] == ["-I", "-S", "-c", _PROBE_CODE]:
    _orig_open = os.open
    _orig_listdir = os.listdir
    _orig_lstat = os.lstat
    _orig_lexists = os.path.lexists
    _orig_realpath = os.path.realpath
    _orig_connect = socket.socket.connect

    def _host_realpath(path):
        os.lstat = _orig_lstat
        try:
            return _orig_realpath(path)
        finally:
            os.lstat = _sbx_lstat

    def _sbx_open(path, flags, mode=0o777, *a, **kw):
        target = _mount_target(_host_realpath(path))
        if target is None:
            raise FileNotFoundError(errno.ENOENT, "not mounted in sandbox", path)
        kind, mapped = target
        if kind == "ro" and (flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)):
            raise OSError(errno.EROFS, "read-only mount", path)
        return _orig_open(mapped, flags, mode, *a, **kw)

    def _sbx_listdir(path="."):
        real = _host_realpath(path)
        target = _mount_target(real)
        if target is not None:
            return _orig_listdir(target[1])
        children = set()
        prefix = "/" if real == "/" else real + "/"
        for _opt, _src, dest in mounts:
            if dest.startswith(prefix):
                rel = dest[len(prefix):]
                if rel:
                    children.add(rel.split("/", 1)[0])
        if children:
            return sorted(children)
        raise FileNotFoundError(errno.ENOENT, "not mounted in sandbox", path)

    def _sbx_lstat(path, *a, **kw):
        real = _host_realpath(path)
        target = _mount_target(real)
        if target is not None:
            return _orig_lstat(target[1], *a, **kw)
        prefix = "/" if real == "/" else real + "/"
        if any(dest.startswith(prefix) for _opt, _src, dest in mounts):
            return _orig_lstat(path, *a, **kw)
        raise FileNotFoundError(errno.ENOENT, "not mounted in sandbox", path)

    def _sbx_lexists(path):
        try:
            _sbx_lstat(path)
            return True
        except OSError:
            return False

    def _sbx_if_nameindex():
        if os.environ.get("LLMTOOL_TEST_IFACE_FAIL") == "1":
            raise OSError(errno.EPERM, "interface list unavailable")
        if unshare_net:
            return [(1, "lo")]
        return [(1, "lo"), (2, "eth0")]

    def _sbx_connect(self_sock, address):
        if os.environ.get("LLMTOOL_TEST_CONNECT_FAIL") == "1" or unshare_net:
            raise OSError(errno.ENETUNREACH, "network unreachable")
        return _orig_connect(self_sock, address)

    os.open = _sbx_open
    os.listdir = _sbx_listdir
    os.lstat = _sbx_lstat
    os.path.lexists = _sbx_lexists
    socket.if_nameindex = _sbx_if_nameindex
    socket.socket.connect = _sbx_connect
    if os.environ.get("LLMTOOL_TEST_NO_SOCKET") == "1":
        _orig_import = builtins.__import__
        def _block_socket(name, *a, **kw):
            if name == "socket":
                raise ImportError("socket blocked")
            return _orig_import(name, *a, **kw)
        builtins.__import__ = _block_socket

    sys.argv = [cmd[0], cmd[5]]
    exec(compile(cmd[4], "<probe>", "exec"), {"__name__": "__main__"})
    sys.exit(0)
'''


def _make_confining_tool(
    directory: Path,
    log_path: Path,
    *,
    extra_probe_args: list[str] | None = None,
    no_socket: bool = False,
    iface_fail: bool = False,
    connect_fail: bool = False,
    probe_sleep: float = 0.0,
) -> Path:
    """Build a stand-in sandbox tool that enforces bwrap mount/net flags on the probe."""
    lines = [
        'import json, os, sys, time',
        f'_PROBE_CODE = {rrp.SANDBOX_PROBE_STEP!r}',
        f'with open({str(log_path)!r}, "a", encoding="utf-8") as fh:',
        '    fh.write(json.dumps({"argv": sys.argv}) + "\\n")',
    ]
    if probe_sleep > 0:
        lines.append(
            f'if _PROBE_CODE in sys.argv:\n'
            f'    time.sleep({probe_sleep!r})'
        )
    if extra_probe_args:
        lines.append(f'os.environ["LLMTOOL_TEST_SBX_EXTRA"] = {json.dumps(extra_probe_args)!r}')
    if no_socket:
        lines.append('os.environ["LLMTOOL_TEST_NO_SOCKET"] = "1"')
    if iface_fail:
        lines.append('os.environ["LLMTOOL_TEST_IFACE_FAIL"] = "1"')
    if connect_fail:
        lines.append('os.environ["LLMTOOL_TEST_CONNECT_FAIL"] = "1"')
    tool = directory / 'bwrap'
    tool.write_text(
        f'#!{sys.executable} -IS\n'
        + '\n'.join(lines)
        + '\n'
        + _CONFINING_PROBE_RUNNER
        + '\n'
        + sbx._STANDIN_SANDBOX_TAIL,
        encoding='utf-8',
    )
    tool.chmod(0o755)
    return tool


class SandboxEvidenceHelpersTests(unittest.TestCase):
    def test_digest_is_deterministic_64_lowercase_hex_and_parse_validates(self):
        args = ['--unshare-user', '--bind', '/srv/run', '/srv/run']
        ev1 = rse.build_evidence(args, writes=True, reads=True, git=True, network=False)
        ev2 = rse.build_evidence(args, writes=True, reads=True, git=True, network=False)
        self.assertEqual(ev1, ev2)
        self.assertRegex(ev1['digest'], r'^[0-9a-f]{64}$')
        ev_diff = rse.build_evidence(args, writes=True, reads=True, git=True, network=True)
        self.assertNotEqual(ev1['digest'], ev_diff['digest'])

        raw = json.dumps(ev1, separators=(',', ':'), sort_keys=True).encode('ascii')
        self.assertEqual(rse.parse_evidence(raw), ev1)
        for bad in (
            b'',
            b'not-json',
            b'[]',
            json.dumps({**ev1, 'writes': 1}).encode('ascii'),
            json.dumps({**ev1, 'digest': 'A' * 64}).encode('ascii'),
            json.dumps({k: v for k, v in ev1.items() if k != 'network'}).encode('ascii'),
        ):
            self.assertIsNone(rse.parse_evidence(bad))


class SandboxEvidenceProbeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / 'login-home'
        (self.home / '.ssh').mkdir(parents=True)
        self.run_dir = self.tmp / 'host_base' / 'llmtool-run-dir.0123' / 'files'
        self.run_dir.mkdir(parents=True)
        self.config_dir = self.tmp / 'accounts' / 'acct-alpha'
        self.config_dir.mkdir(parents=True)
        (self.config_dir / 'settings.json').write_text('{"marker":1}\n', encoding='utf-8')
        self.marker = self.tmp / 'cli_ran.json'
        self.cli = sbx._make_cli(self.tmp / 'install', 'claude', self.marker)
        self.log = self.tmp / 'sandbox_calls.jsonl'
        self.tools = self.tmp / 'tools'
        self.tools.mkdir()

    def _transport(self, *, pw_dir=sbx._KEEP_HOME):
        home = str(self.home) if pw_dir is sbx._KEEP_HOME else pw_dir
        return functools.partial(sbx._run_host_script_locally, pw_dir=home, env_home=home)

    def _runner(self, tool: Path, *, pw_dir=sbx._KEEP_HOME, **overrides):
        kwargs = {
            'host': 'host.example',
            'user': 'runner',
            'remote_executable': str(self.cli),
            'remote_dir': str(self.run_dir),
            'expected_executable': '/local/claude',
            'config_dir': str(self.config_dir),
            'sandbox_executable': str(tool),
            'transport': self._transport(pw_dir=pw_dir),
        }
        kwargs.update(overrides)
        return rrp.build_remote_runner(**kwargs)

    def test_main_like_sandbox_reports_writes_reads_git_true_network_false_with_digest(self):
        tool = _make_confining_tool(self.tools, self.log)
        runner = self._runner(tool)
        code, out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual((code, out), (0, b'ok\n'))
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)

        calls = sbx._read_log(self.log)
        self.assertEqual(len(calls), 2)
        probe_argv = calls[0]['argv']
        probe_sandbox_args = probe_argv[1:probe_argv.index('--')]
        expected_digest = rse.evidence_digest(
            probe_sandbox_args, writes=True, reads=True, git=True, network=False,
        )
        self.assertEqual(
            runner.last_sandbox_evidence,
            {
                'writes': True,
                'reads': True,
                'git': True,
                'network': False,
                'digest': expected_digest,
            },
        )
        self.assertEqual(os.listdir(self.run_dir), [])

    def test_unconfined_outside_write_gives_writes_false(self):
        outside = str(self.run_dir.parent)
        tool = _make_confining_tool(
            self.tools, self.log, extra_probe_args=['--bind', outside, outside],
        )
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner.last_sandbox_evidence['writes'])
        self.assertTrue(runner.last_sandbox_evidence['reads'])
        self.assertTrue(runner.last_sandbox_evidence['git'])
        self.assertFalse(runner.last_sandbox_evidence['network'])
        self.assertEqual(os.listdir(self.run_dir.parent), ['files'])

    def test_readable_home_path_gives_reads_false(self):
        home_real = os.path.realpath(self.home)
        tool = _make_confining_tool(
            self.tools, self.log, extra_probe_args=['--ro-bind', home_real, home_real],
        )
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertTrue(runner.last_sandbox_evidence['writes'])
        self.assertFalse(runner.last_sandbox_evidence['reads'])
        self.assertTrue(runner.last_sandbox_evidence['git'])

    def test_reachable_git_metadata_gives_git_false(self):
        (self.run_dir / '.git').mkdir()
        tool = _make_confining_tool(self.tools, self.log)
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner.last_sandbox_evidence['git'])

        (self.run_dir / '.git').rmdir()
        parent = self.run_dir.parent
        (parent / '.git').mkdir()
        parent_real = os.path.realpath(parent)
        tool_parent = _make_confining_tool(
            self.tools, self.log, extra_probe_args=['--ro-bind', parent_real, parent_real],
        )
        runner_parent = self._runner(tool_parent)
        code, _out, _err = runner_parent(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner_parent.last_sandbox_evidence['git'])

    def test_unshare_net_gives_network_true(self):
        tool = _make_confining_tool(self.tools, self.log, extra_probe_args=['--unshare-net'])
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertTrue(runner.last_sandbox_evidence['network'])

    def test_loopback_and_other_interface_gives_network_false(self):
        tool = _make_confining_tool(self.tools, self.log)
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner.last_sandbox_evidence['network'])

    def test_unreadable_interface_list_gives_network_false(self):
        tool = _make_confining_tool(
            self.tools, self.log, extra_probe_args=['--unshare-net'], iface_fail=True,
        )
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner.last_sandbox_evidence['network'])

    def test_failing_connect_with_other_interface_gives_network_false(self):
        tool = _make_confining_tool(self.tools, self.log, connect_fail=True)
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner.last_sandbox_evidence['network'])

    def test_nested_git_metadata_in_run_dir_gives_git_false(self):
        nested = self.run_dir / 'subrepo'
        (nested / '.git').mkdir(parents=True)
        tool = _make_confining_tool(self.tools, self.log)
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner.last_sandbox_evidence['git'])

    def test_untestable_points_are_reported_false(self):
        tool_home = _make_confining_tool(self.tools, self.log)
        runner_no_home = self._runner(tool_home, pw_dir='/')
        code, _out, _err = runner_no_home(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner_no_home.last_sandbox_evidence['reads'])
        self.assertTrue(runner_no_home.last_sandbox_evidence['writes'])
        self.assertTrue(runner_no_home.last_sandbox_evidence['git'])

        tool_no_sock = _make_confining_tool(self.tools, self.log, no_socket=True)
        runner_no_sock = self._runner(tool_no_sock)
        code, _out, _err = runner_no_sock(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner_no_sock.last_sandbox_evidence['network'])

    def test_outside_private_folder_gives_writes_true(self):
        priv_outside = self.tmp / 'priv-outside'
        priv_outside.mkdir()
        outside_real = os.path.realpath(self.run_dir.parent)
        tool = _make_confining_tool(
            self.tools, self.log, extra_probe_args=['--bind', str(priv_outside), outside_real],
        )
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertTrue(runner.last_sandbox_evidence['writes'])

    def test_writable_host_home_gives_writes_false(self):
        home_real = os.path.realpath(self.home)
        tool = _make_confining_tool(
            self.tools, self.log, extra_probe_args=['--bind', home_real, home_real],
        )
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner.last_sandbox_evidence['writes'])

    def test_private_home_gives_writes_true(self):
        priv_home = self.tmp / 'priv-home'
        priv_home.mkdir()
        home_real = os.path.realpath(self.home)
        tool = _make_confining_tool(
            self.tools, self.log, extra_probe_args=['--bind', str(priv_home), home_real],
        )
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertTrue(runner.last_sandbox_evidence['writes'])

    def test_unwritable_run_dir_gives_writes_false(self):
        run_real = os.path.realpath(self.run_dir)
        tool = _make_confining_tool(
            self.tools, self.log, extra_probe_args=['--ro-bind', run_real, run_real],
        )
        runner = self._runner(tool)
        code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 0)
        self.assertFalse(runner.last_sandbox_evidence['writes'])

    def test_probe_timeout_ends_as_sandbox_unavailable_with_nothing_launched(self):
        tool = _make_confining_tool(self.tools, self.log, probe_sleep=0.5)
        runner = self._runner(tool)
        with mock.patch.object(rrp, '_REMOTE_SCRIPT_TEMPLATE',
                               rrp._REMOTE_SCRIPT_TEMPLATE.replace('SANDBOX_PROBE_LIMIT = 10.0', 'SANDBOX_PROBE_LIMIT = 0.05')):
            with self.assertRaises(RouteError) as ctx:
                runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_SANDBOX_UNAVAILABLE)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertIsNone(runner.last_sandbox_evidence)
        self.assertFalse(self.marker.exists())
        # The stand-in is killed at the lowered limit, so whether it managed to
        # log its call before the timeout is machine-dependent and is not
        # asserted; the launch state and the CLI marker pin that nothing ran.


@unittest.skipUnless(sbx._real_sandbox_usable(), 'needs Linux, /usr/bin/bwrap and a system Python')
class RealSandboxEvidenceTests(unittest.TestCase):
    def test_real_bwrap_reports_expected_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'login-home'
            (home / '.ssh').mkdir(parents=True)
            remote_dir = root / 'run' / 'files'
            remote_dir.mkdir(parents=True)
            install = root / 'install'
            install.mkdir()
            cli = install / 'claude'
            cli.write_text(
                f'#!{os.path.realpath(sys.executable)} -IS\n'
                'import sys\n'
                'sys.stdout.buffer.write(b"ok\\n")\n',
                encoding='utf-8',
            )
            cli.chmod(0o755)
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(cli),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                sandbox_executable='/usr/bin/bwrap',
                transport=functools.partial(
                    sbx._run_host_script_locally,
                    pw_dir=str(home),
                    env_home=str(home),
                ),
            )
            try:
                code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 30)
            except RouteError as exc:
                if exc.code == rrp.REMOTE_SANDBOX_UNAVAILABLE:
                    self.skipTest('host sandbox tool present but user namespaces unavailable')
                raise
            self.assertEqual(code, 0)
            ev = runner.last_sandbox_evidence
            self.assertIsNotNone(ev)
            self.assertEqual(set(ev), rse.EVIDENCE_KEYS)
            for key in rse.EVIDENCE_POINTS:
                self.assertIs(type(ev[key]), bool)
            self.assertRegex(ev['digest'], r'^[0-9a-f]{64}$')
            self.assertEqual(os.listdir(remote_dir), [])


if __name__ == '__main__':
    unittest.main()

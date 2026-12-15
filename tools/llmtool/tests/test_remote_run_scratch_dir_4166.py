"""#4166: an unconfined remote run's temporary directory lives in its run directory."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from llmtool import remote_run_dir as rrd
from llmtool import remote_run_process as rrp
from test_remote_run_process_3718 import (
    _STANDIN_SANDBOX_BODY,
    _local_script_transport,
    _make_standin_executable,
)
from test_remote_run_dir_3718 import FLAGS, _words

USER = 'runner'
HOST = 'host.example'


class _LocalDirs:
    def __init__(self):
        self.ops = []

    def __call__(self, argv, script, timeout):
        self.ops.append(_words(argv)[0])
        return subprocess.run(
            [sys.executable, *FLAGS, *_words(argv)],
            input=script.encode('utf-8'), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=timeout, check=False)


def _standin_sandbox(root: Path) -> Path:
    tool = root / 'bwrap'
    tool.write_text(f'#!{sys.executable} -IS\n{_STANDIN_SANDBOX_BODY}', encoding='utf-8')
    tool.chmod(0o755)
    return tool


def _valid_run_dir(root: Path) -> tuple[Path, Path]:
    base = root / 'runs'
    base.mkdir(mode=0o700)
    top = base / ('llmtool-run-dir.' + 'a' * 32)
    top.mkdir(mode=0o700)
    files = top / 'files'
    files.mkdir(mode=0o700)
    (top / 'marker').write_bytes(b'llmtool-run-dir v1\n' + b'b' * 32 + b'\n')
    return base, files


class UnconfinedScratchTests(unittest.TestCase):
    def test_unconfined_run_gets_a_private_scratch_dir_removed_with_the_run_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            if not rrd._absolute(str(root)):
                self.skipTest('temporary path has characters the module refuses')
            base, files = _valid_run_dir(root)
            cfg = root / 'config'
            cfg.mkdir(mode=0o700)
            outside = root / 'host-tmp'
            outside.mkdir(mode=0o700)
            cli = _make_standin_executable(
                root, 'cli.py',
                'import json, os, stat, sys\n'
                'tmp = os.environ.get("TMPDIR")\n'
                'info = os.stat(tmp)\n'
                'open(os.path.join(tmp, "scratch.txt"), "w").write("scratch")\n'
                'sys.stdout.write(json.dumps({"tmp": tmp, "mode": stat.S_IMODE(info.st_mode),'
                ' "uid": info.st_uid, "exists": os.path.isdir(tmp)}))\n'
                'sys.stdout.flush()\n')
            runner = rrp.build_remote_runner(
                host=HOST, user=USER, remote_executable=str(cli),
                remote_dir=str(files), expected_executable='/local/claude',
                config_dir=str(cfg), sandbox_executable=str(_standin_sandbox(root)),
                transport=_local_script_transport(env_override={
                    'PATH': os.environ.get('PATH', ''), 'TMPDIR': str(outside)}))
            args = ['--tools', 'Read,Edit,Write,Glob,Grep,Bash',
                    '--allowedTools', 'Bash', '--', 'prompt']
            code, out, _err = runner(['/local/claude', *args], str(root), {}, 30)
            self.assertEqual(code, 0)
            seen = json.loads(out.decode('utf-8'))
            scratch = Path(seen['tmp'])
            self.assertIn(files, scratch.parents)
            self.assertEqual(seen['mode'], 0o700)
            self.assertEqual(seen['uid'], os.getuid())
            self.assertTrue(seen['exists'])
            self.assertTrue((scratch / 'scratch.txt').is_file())
            dirs = _LocalDirs()
            reply = rrd.remove(user=USER, host=HOST, directory=str(files), timeout=30,
                               base=str(base), transport=dirs)
            self.assertEqual(reply, {'ok': True, 'state': 'REMOVED'})
            self.assertFalse(os.path.lexists(scratch))
            self.assertFalse(os.path.lexists(files.parent))
            self.assertTrue(outside.is_dir())
            self.assertEqual(os.listdir(outside), [])
            # An invalid run directory path is refused with the code of main.
            self.assertEqual(
                rrd.remove(user=USER, host=HOST, directory=str(base / 'other'),
                           timeout=30, base=str(base), transport=dirs),
                {'ok': False, 'code': 'DIRECTORY_REFUSED'})
            self.assertEqual(dirs.ops, ['remove'])

    def test_confined_run_keeps_the_host_tmpdir_and_sandbox_mounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            if not rrd._absolute(str(root)):
                self.skipTest('temporary path has characters the module refuses')
            _base, files = _valid_run_dir(root)
            cfg = root / 'config'
            cfg.mkdir(mode=0o700)
            cli = _make_standin_executable(
                root, 'cli.py',
                'import json, os, sys\n'
                'sys.stderr.write(json.dumps('
                '{k: os.environ.get(k) for k in ("TMPDIR", "HOME", "PATH")}))\n')
            runner = rrp.build_remote_runner(
                host=HOST, user=USER, remote_executable=str(cli),
                remote_dir=str(files), expected_executable='/local/claude',
                config_dir=str(cfg), sandbox_executable=str(_standin_sandbox(root)),
                transport=_local_script_transport(env_override={
                    'PATH': os.environ.get('PATH', ''), 'TMPDIR': str(root / 'host-tmp'),
                    'HOME': str(root)}))
            code, _out, err = runner(['/local/claude'], str(root), {}, 30)
            self.assertEqual(code, 0)
            seen = json.loads(err.decode('utf-8'))
            self.assertEqual(seen['TMPDIR'], str(root / 'host-tmp'))
            self.assertFalse((files / rrd.SCRATCH_DIR).exists())


if __name__ == '__main__':
    unittest.main()

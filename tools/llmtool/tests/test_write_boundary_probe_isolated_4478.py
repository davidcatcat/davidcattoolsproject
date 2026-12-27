"""Verify that every write-boundary probe starts Python isolated."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from llmtool.developer_routes.write_boundary import SandboxExecBoundary


class WriteBoundaryProbeIsolatedTests(unittest.TestCase):
    def test_probes_run_python_isolated_with_planted_root_module(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            root = home / 'repo'
            git = root / '.git'
            git.mkdir(parents=True)
            own = home / 'own'
            own.mkdir(parents=True)
            denied = home / '.ssh'
            denied.mkdir(parents=True)

            marker = home / 'planted_module_ran.txt'
            (root / 'pathlib.py').write_text(
                f'open({str(marker)!r}, "w", encoding="utf-8").write("ran")\n',
                encoding='utf-8',
            )

            env_path = os.environ.get('PATH', '/usr/bin:/bin')
            with mock.patch.object(Path, 'home', return_value=home), \
                 mock.patch('subprocess.check_output', return_value=os.fsencode(git)), \
                 mock.patch.dict(os.environ, {'PATH': env_path}, clear=True):
                boundary = SandboxExecBoundary(
                    executable=sys.executable,
                    allow_gw_agent_tmp=True,
                    allow_claude_tmp=True,
                    own_read_dirs=(own,),
                )
                prefix, _ = boundary.prepare(root, ['out'])
                self.assertEqual(prefix[:2], [sys.executable, '-p'])

                calls = []

                def stand_in_wrapper_runner(argv, cwd, env, timeout):
                    calls.append(argv)
                    self.assertEqual(argv[:2], [sys.executable, '-p'])
                    result = subprocess.run(
                        argv[3:],
                        cwd=cwd,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        timeout=timeout,
                    )
                    return result.returncode, result.stdout, result.stderr

                boundary.verify(root, ['out'], runner=stand_in_wrapper_runner)

            self.assertFalse(marker.exists())
            self.assertFalse((root / '__pycache__').exists())
            self.assertGreaterEqual(len(calls), 17)
            for argv in calls:
                self.assertEqual(argv[4:7], ['-I', '-B', '-c'])

            # Control: without -I/-B (and -S so site/editable hooks do not
            # preload pathlib), the probe loads root/pathlib.py.
            control_argv = [calls[0][3], '-S', '-c', calls[0][7]]
            subprocess.run(
                control_argv,
                cwd=str(root),
                env={'PATH': env_path, 'PYTHONDONTWRITEBYTECODE': '1'},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
            )
            self.assertTrue(marker.exists())


if __name__ == '__main__':
    unittest.main()

"""#2793: claude_bg_dispatch.py runs from a packed npm tree without layout patches."""

import contextlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parents[1]
CHECKOUT_SCRIPT = TOOLS / 'scripts' / 'claude_bg_dispatch.py'
BUILD_TREE_PATH = TOOLS / 'npm' / 'build_tree.py'


def _load_build_tree():
    spec = importlib.util.spec_from_file_location(
        'npm_build_tree_2793', BUILD_TREE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_tree_mod = _load_build_tree()


def _clean_env(extra=None):
    env = dict(os.environ)
    for name in ('PYTHONPATH', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME'):
        env.pop(name, None)
    if extra:
        env.update(extra)
    return env


def _write_file(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')


_PACKED_PROBE = (
    'import contextlib\n'
    'import io\n'
    'from pathlib import Path\n'
    'import runpy\n'
    'import sys\n'
    'script = Path(sys.argv[1]).resolve()\n'
    'python_dir = Path(sys.argv[2]).resolve()\n'
    'other_site = Path(sys.argv[3]).resolve()\n'
    'sys.path.insert(0, str(other_site))\n'
    'sys.argv = [str(script), "--help"]\n'
    'out = io.StringIO()\n'
    'with contextlib.redirect_stdout(out):\n'
    '    try:\n'
    '        runpy.run_path(str(script), run_name="__main__")\n'
    '    except SystemExit as exc:\n'
    '        if exc.code != 0:\n'
    '            raise SystemExit(f"unexpected exit code: {exc.code}")\n'
    'if "usage:" not in out.getvalue().lower():\n'
    '    raise SystemExit("missing usage output")\n'
    'llmtool_file = Path(sys.modules["llmtool"].__file__).resolve()\n'
    'expected_llmtool = (python_dir / "llmtool" / "__init__.py").resolve()\n'
    'if llmtool_file != expected_llmtool:\n'
    '    raise SystemExit(f"wrong llmtool: {llmtool_file}")\n'
    'import yaml\n'
    'yaml_file = Path(yaml.__file__).resolve()\n'
    'expected_yaml = (python_dir / "_vendor" / "yaml" / "__init__.py").resolve()\n'
    'if yaml_file != expected_yaml or getattr(yaml, "MARKER", None) != "packed-vendor":\n'
    '    raise SystemExit(f"wrong yaml: {yaml_file}")\n'
    'resolved_paths = [Path(p).resolve() for p in sys.path if p]\n'
    'if (python_dir / "llmtool").resolve() in resolved_paths:\n'
    '    raise SystemExit("package directory must not be on sys.path")\n'
    'if Path(sys.path[0]).resolve() != python_dir:\n'
    '    raise SystemExit(f"unexpected sys.path[0]: {sys.path[0]}")\n'
    'if Path(sys.path[1]).resolve() != (python_dir / "_vendor").resolve():\n'
    '    raise SystemExit(f"unexpected sys.path[1]: {sys.path[1]}")\n'
)


_CHECKOUT_PROBE = (
    'import contextlib\n'
    'import io\n'
    'from pathlib import Path\n'
    'import runpy\n'
    'import sys\n'
    'script = Path(sys.argv[1]).resolve()\n'
    'tools_dir = Path(sys.argv[2]).resolve()\n'
    'sys.argv = [str(script), "--help"]\n'
    'out = io.StringIO()\n'
    'with contextlib.redirect_stdout(out):\n'
    '    try:\n'
    '        runpy.run_path(str(script), run_name="__main__")\n'
    '    except SystemExit as exc:\n'
    '        if exc.code != 0:\n'
    '            raise SystemExit(f"unexpected exit code: {exc.code}")\n'
    'if "usage:" not in out.getvalue().lower():\n'
    '    raise SystemExit("missing usage output")\n'
    'llmtool_file = Path(sys.modules["llmtool"].__file__).resolve()\n'
    'if llmtool_file != (tools_dir / "llmtool" / "__init__.py").resolve():\n'
    '    raise SystemExit(f"wrong llmtool: {llmtool_file}")\n'
    'if str(tools_dir) not in sys.path:\n'
    '    raise SystemExit("checkout tools_dir missing from sys.path")\n'
)


class PackedBgDispatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.pkg_dir = self.base / 'pkg'
        self.work_dir = self.base / 'work'
        self.home_dir = self.base / 'home'
        self.work_dir.mkdir()
        self.home_dir.mkdir()
        build_tree_mod.build_tree(TOOLS, self.pkg_dir)
        self.packed_script = (
            self.pkg_dir / 'python' / 'llmtool' / 'scripts' / 'claude_bg_dispatch.py'
        )

    def test_packed_script_starts_in_isolated_mode_and_shows_help(self):
        proc = subprocess.run(
            [sys.executable, '-I', str(self.packed_script), '--help'],
            cwd=str(self.work_dir),
            env=_clean_env({'HOME': str(self.home_dir)}),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn('usage:', proc.stdout.lower())
        self.assertIn('dispatch', proc.stdout)

    def test_packed_script_uses_own_llmtool_and_vendored_pyyaml_over_other_site(self):
        python_dir = self.pkg_dir / 'python'
        _write_file(
            python_dir / '_vendor' / 'yaml' / '__init__.py',
            'MARKER = "packed-vendor"\n',
        )
        other_site = self.base / 'other_site'
        _write_file(
            other_site / 'llmtool' / '__init__.py',
            'raise RuntimeError("wrong llmtool imported")\n',
        )
        _write_file(
            other_site / 'yaml' / '__init__.py',
            'raise RuntimeError("wrong yaml imported")\n',
        )

        proc = subprocess.run(
            [sys.executable, '-B', str(self.packed_script), '--help'],
            cwd=str(self.work_dir),
            env=_clean_env({
                'HOME': str(self.home_dir),
                'PYTHONPATH': str(other_site),
            }),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn('usage:', proc.stdout.lower())

        probe = subprocess.run(
            [
                sys.executable,
                '-I',
                '-c',
                _PACKED_PROBE,
                str(self.packed_script),
                str(python_dir),
                str(other_site),
            ],
            cwd=str(self.work_dir),
            env=_clean_env({'HOME': str(self.home_dir)}),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(probe.returncode, 0, msg=probe.stdout + probe.stderr)

    def test_checkout_script_starts_and_preserves_search_path(self):
        proc = subprocess.run(
            [sys.executable, '-I', str(CHECKOUT_SCRIPT), '--help'],
            cwd=str(self.work_dir),
            env=_clean_env({'HOME': str(self.home_dir)}),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn('usage:', proc.stdout.lower())

        probe = subprocess.run(
            [
                sys.executable,
                '-I',
                '-c',
                _CHECKOUT_PROBE,
                str(CHECKOUT_SCRIPT),
                str(TOOLS),
            ],
            cwd=str(self.work_dir),
            env=_clean_env({'HOME': str(self.home_dir)}),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(probe.returncode, 0, msg=probe.stdout + probe.stderr)

        before_count = sys.path.count(str(TOOLS))
        spec = importlib.util.spec_from_file_location(
            'claude_bg_dispatch_module_check_2793', CHECKOUT_SCRIPT
        )
        module = importlib.util.module_from_spec(spec)
        with contextlib.redirect_stdout(io.StringIO()):
            spec.loader.exec_module(module)
        self.assertEqual(module._PACKAGE_ROOT, TOOLS)
        if before_count:
            self.assertEqual(sys.path.count(str(TOOLS)), before_count)


if __name__ == '__main__':
    unittest.main()

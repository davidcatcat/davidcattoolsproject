"""Tests for tools/llmtool/npm/build_tree.py."""

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import os
from pathlib import Path
import stat
import tempfile
import unittest

from llmtool import resource_locator


TOOLS = Path(__file__).resolve().parents[1]
BUILD_TREE_PATH = TOOLS / 'npm' / 'build_tree.py'


def _load_build_tree():
    spec = importlib.util.spec_from_file_location('npm_build_tree', BUILD_TREE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_tree_mod = _load_build_tree()


def _write_file(path, content, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    os.chmod(path, mode)


def _create_synthetic_tree(root):
    _write_file(root / 'llmtool' / '__init__.py', '"""Synthetic package."""\n')
    _write_file(root / 'llmtool' / 'core.py', 'VALUE = 1\n')
    _write_file(root / 'llmtool' / 'subpkg' / '__init__.py', '')
    _write_file(root / 'llmtool' / 'subpkg' / 'helper.py', 'def ping():\n    return "ok"\n')
    _write_file(root / 'llmtool' / 'skills' / 'alpha' / 'SKILL.md', '# Alpha\n')
    _write_file(root / 'llmtool' / 'skills' / 'alpha' / 'notes.txt', 'ignore me\n')
    _write_file(root / 'llmtool' / 'skills' / 'nested' / 'deep' / 'SKILL.md', '# Too deep\n')
    _write_file(root / 'llmtool' / '__pycache__' / 'core.cpython-311.pyc', 'compiled')
    _write_file(root / 'llmtool' / 'stale.pyc', 'compiled')
    _write_file(root / 'llmtool' / 'tests' / 'test_inner.py', 'assert True\n')
    _write_file(root / 'llmtool' / 'demo.egg-info' / 'PKG-INFO', 'Name: demo\n')

    _write_file(root / 'scripts' / 'd6_worktree_lifecycle.py', '# lifecycle\n', mode=0o755)
    _write_file(root / 'scripts' / 'claude_bg_dispatch.py', '# bg dispatch\n', mode=0o755)
    _write_file(root / 'scripts' / 'unrelated.py', '# should not be copied\n')

    _write_file(root / 'tests' / 'test_outer.py', 'assert True\n')
    _write_file(root / 'build' / 'lib' / 'llmtool' / 'ghost.py', 'GHOST = 1\n')
    _write_file(root / 'llmtool.egg-info' / 'PKG-INFO', 'Name: llmtool\n')
    _write_file(root / 'llmtool.py', '# top-level wrapper\n')
    _write_file(root / 'README.md', '# readme\n')


def _snapshot_tree(root):
    entries = {}
    for path in sorted(root.rglob('*')):
        rel = path.relative_to(root).as_posix()
        if path.is_file():
            entries[rel] = (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    return entries


class BuildTreeTests(unittest.TestCase):
    def test_synthetic_tree_respects_allowlist_and_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / 'src_llmtool'
            out = tmp_path / 'out'
            _create_synthetic_tree(src)

            written = build_tree_mod.build_tree(src, out)

            expected = [
                'python/llmtool/__init__.py',
                'python/llmtool/core.py',
                'python/llmtool/scripts/claude_bg_dispatch.py',
                'python/llmtool/scripts/d6_worktree_lifecycle.py',
                'python/llmtool/skills/alpha/SKILL.md',
                'python/llmtool/subpkg/__init__.py',
                'python/llmtool/subpkg/helper.py',
            ]
            self.assertEqual(written, expected)

            snapshot = _snapshot_tree(out)
            self.assertEqual(sorted(snapshot), expected)
            for rel, (_, mode) in snapshot.items():
                self.assertEqual(mode, 0o644, rel)

            installed_pkg = out / 'python' / 'llmtool'
            candidates = resource_locator.script_candidate_dirs(installed_pkg / 'core.py')
            self.assertIn((installed_pkg / 'scripts').resolve(), [c.resolve() for c in candidates])
            located = resource_locator.locate_resource(
                'd6_worktree_lifecycle.py', candidates, 'MISSING_SCRIPT'
            )
            self.assertEqual(
                located.resolve(),
                (installed_pkg / 'scripts' / 'd6_worktree_lifecycle.py').resolve(),
            )

    def test_real_repository_tree_readonly_and_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_a = tmp_path / 'out_a'
            out_b = tmp_path / 'out_b'

            written_a = build_tree_mod.build_tree(TOOLS, out_a)
            written_b = build_tree_mod.build_tree(TOOLS, out_b)

            self.assertEqual(written_a, written_b)
            self.assertEqual(written_a, sorted(written_a))
            self.assertIn('python/llmtool/__init__.py', written_a)
            self.assertIn('python/llmtool/scripts/d6_worktree_lifecycle.py', written_a)
            self.assertIn('python/llmtool/scripts/claude_bg_dispatch.py', written_a)
            self.assertTrue(
                any(
                    path.startswith('python/llmtool/skills/') and path.endswith('/SKILL.md')
                    for path in written_a
                )
            )
            for rel in written_a:
                self.assertNotIn('__pycache__', rel)
                self.assertNotIn('/tests/', rel)
                self.assertNotIn('.egg-info', rel)
                self.assertFalse(rel.endswith(('.pyc', '.pyo')))

            snap_a = _snapshot_tree(out_a)
            snap_b = _snapshot_tree(out_b)
            self.assertEqual(snap_a, snap_b)
            self.assertEqual(sorted(snap_a), written_a)
            for rel, (_, mode) in snap_a.items():
                self.assertEqual(mode, 0o644, rel)

    def test_refuses_output_inside_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / 'repo'
            (repo / '.git').mkdir(parents=True)
            src = repo / 'tools' / 'llmtool'
            _create_synthetic_tree(src)

            for bad_out in (repo / 'out', src / 'out', repo):
                with self.subTest(bad_out=bad_out):
                    with self.assertRaises(build_tree_mod.BuildTreeError):
                        build_tree_mod.build_tree(src, bad_out)
            self.assertFalse((repo / 'out').exists())
            self.assertFalse((src / 'out').exists())

        real_inside = TOOLS / 'npm' / '_disallowed_test_out'
        with self.assertRaises(build_tree_mod.BuildTreeError):
            build_tree_mod.build_tree(TOOLS, real_inside)
        self.assertFalse(real_inside.exists())

    def test_refuses_non_empty_or_file_output_and_allows_empty_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / 'src'
            _create_synthetic_tree(src)

            empty_out = tmp_path / 'empty_out'
            empty_out.mkdir()
            written = build_tree_mod.build_tree(src, empty_out)
            self.assertIn('python/llmtool/__init__.py', written)

            non_empty_out = tmp_path / 'non_empty_out'
            marker = non_empty_out / 'keep.txt'
            _write_file(marker, 'existing')
            with self.assertRaises(build_tree_mod.BuildTreeError):
                build_tree_mod.build_tree(src, non_empty_out)
            self.assertEqual(marker.read_text(encoding='utf-8'), 'existing')
            self.assertFalse((non_empty_out / 'python').exists())

            file_out = tmp_path / 'file_out'
            _write_file(file_out, 'not a dir')
            with self.assertRaises(build_tree_mod.BuildTreeError):
                build_tree_mod.build_tree(src, file_out)

    def test_refuses_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target = tmp_path / 'target.py'
            _write_file(target, 'X = 1\n')

            cases = (
                ('pkg_file', lambda src: (src / 'llmtool' / 'link.py').symlink_to(target)),
                ('pkg_dir', lambda src: (src / 'llmtool' / 'linked_dir').symlink_to(tmp_path)),
                ('skill_file', lambda src: (
                    (src / 'llmtool' / 'skills' / 'beta').mkdir(parents=True),
                    (src / 'llmtool' / 'skills' / 'beta' / 'SKILL.md').symlink_to(target),
                )),
                ('script_file', lambda src: (
                    (src / 'scripts' / 'd6_worktree_lifecycle.py').unlink(),
                    (src / 'scripts' / 'd6_worktree_lifecycle.py').symlink_to(target),
                )),
            )
            for name, mutate in cases:
                with self.subTest(case=name):
                    src = tmp_path / f'src_{name}'
                    out = tmp_path / f'out_{name}'
                    _create_synthetic_tree(src)
                    mutate(src)
                    with self.assertRaises(build_tree_mod.BuildTreeError):
                        build_tree_mod.build_tree(src, out)
                    self.assertFalse(out.exists())

            src_ok = tmp_path / 'src_ok'
            _create_synthetic_tree(src_ok)
            symlink_out = tmp_path / 'symlink_out'
            real_empty = tmp_path / 'real_empty'
            real_empty.mkdir()
            symlink_out.symlink_to(real_empty)
            with self.assertRaises(build_tree_mod.BuildTreeError):
                build_tree_mod.build_tree(src_ok, symlink_out)
            self.assertEqual(list(real_empty.iterdir()), [])

            symlink_src = tmp_path / 'symlink_src'
            symlink_src.symlink_to(src_ok)
            with self.assertRaises(build_tree_mod.BuildTreeError):
                build_tree_mod.build_tree(symlink_src, tmp_path / 'out_symlink_src')

    def test_cli_wrapper(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / 'src'
            out = tmp_path / 'out'
            _create_synthetic_tree(src)

            stdout = io.StringIO()
            stderr = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = build_tree_mod.main([str(src), str(out)])
            self.assertEqual(code, 0)
            self.assertEqual(stderr.getvalue(), '')
            lines = stdout.getvalue().strip().splitlines()
            self.assertEqual(lines, sorted(lines))
            self.assertIn('python/llmtool/scripts/d6_worktree_lifecycle.py', lines)

            stdout_err = io.StringIO()
            stderr_err = io.StringIO()
            with redirect_stdout(stdout_err), redirect_stderr(stderr_err):
                bad_code = build_tree_mod.main([str(src), str(out)])
            self.assertEqual(bad_code, 1)
            self.assertEqual(stdout_err.getvalue(), '')
            self.assertIn('error:', stderr_err.getvalue())


if __name__ == '__main__':
    unittest.main()

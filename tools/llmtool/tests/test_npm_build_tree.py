"""Tests for tools/llmtool/npm/build_tree.py."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from llmtool import resource_locator


TOOLS = Path(__file__).resolve().parents[1]
BUILD_TREE_PATH = TOOLS / 'npm' / 'build_tree.py'
_GUIDE_PAGES = (
    'ai-pm-for-your-project.md',
    'a13-first-project-task.md',
    'a13-project-refusals.md',
    'a13-github-checks.md',
    'optional-user-settings.md',
    'ai-program-sign-in.md',
    'install-guide.md',
)


def _load_build_tree():
    spec = importlib.util.spec_from_file_location('npm_build_tree', BUILD_TREE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_tree_mod = _load_build_tree()

_BUILT_TREE_CHILD = (
    'import importlib.util\n'
    'import os\n'
    'from pathlib import Path\n'
    'import subprocess\n'
    'import sys\n'
    'python_dir = Path(sys.argv[1]).resolve()\n'
    'work_dir = Path(sys.argv[2]).resolve()\n'
    'sys.path[0:0] = [str(python_dir)]\n'
    'script = (python_dir / "llmtool" / "scripts" /\n'
    '          "d6_worktree_lifecycle.py")\n'
    'spec = importlib.util.spec_from_file_location(\n'
    '    "packed_lifecycle", script)\n'
    'lifecycle = importlib.util.module_from_spec(spec)\n'
    'spec.loader.exec_module(lifecycle)\n'
    'root = Path(lifecycle.OWN_TREEGUARD_ROOT).resolve()\n'
    'if root != (python_dir / "treeguard").resolve():\n'
    '    raise SystemExit(f"unexpected OWN_TREEGUARD_ROOT: {root}")\n'
    'if not (root / "treeguard" / "__init__.py").is_file():\n'
    '    raise SystemExit("TreeGuard __init__.py missing")\n'
    'if not (root / "treeguard" / "__main__.py").is_file():\n'
    '    raise SystemExit("TreeGuard __main__.py missing")\n'
    'runner = (\n'
    '    "import sys\\n"\n'
    '    "sys.path[0:0] = [sys.argv[1]]\\n"\n'
    '    "sys.argv = [\'treeguard\', \'--help\']\\n"\n'
    '    "from treeguard.cli import main\\n"\n'
    '    "raise SystemExit(main())\\n"\n'
    ')\n'
    'env = {key: value for key, value in os.environ.items()\n'
    '       if key != "PYTHONPATH"}\n'
    'proc = subprocess.run(\n'
    '    [sys.executable, "-I", "-S", "-c", runner, str(root)],\n'
    '    cwd=str(work_dir), env=env, capture_output=True, text=True,\n'
    '    check=False,\n'
    ')\n'
    'if proc.returncode != 0 or "usage: treeguard" not in proc.stdout.lower():\n'
    '    print(proc.stdout)\n'
    '    print(proc.stderr, file=sys.stderr)\n'
    '    raise SystemExit(1)\n'
    'print(root)\n'
)


def _write_file(path, content, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    os.chmod(path, mode)


def _create_synthetic_tree(root):
    _write_file(root / 'llmtool' / '__init__.py', '"""Synthetic package."""\n')
    _write_file(root / 'llmtool' / 'core.py', 'VALUE = 1\n')
    _write_file(root / 'llmtool' / 'subpkg' / '__init__.py', '')
    _write_file(root / 'llmtool' / 'subpkg' / 'helper.py', 'def ping():\n    return "ok"\n')
    _write_file(root / 'llmtool' / 'project_cards' / 'common-core.md', '# Common core\n')
    _write_file(root / 'llmtool' / 'project_cards' / 'developer.md', '# Developer\n')
    _write_file(root / 'llmtool' / 'project_cards' / 'reviewer.md', '# Reviewer\n')
    _write_file(root / 'llmtool' / 'project_cards' / 'formal-verdict.md', '# Formal verdict\n')
    _write_file(root / 'llmtool' / 'project_cards' / 'debug.md', '# Debug\n')
    _write_file(root / 'llmtool' / 'project_cards' / 'debug-report.md', '# Debug report\n')
    _write_file(root / 'llmtool' / 'project_cards' / 'notes.txt', 'ignore me\n')
    _write_file(root / 'llmtool' / 'project_cards' / 'nested' / 'extra.md', '# Nested\n')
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
    _write_file(root / 'policy.json', '{"schema_version": 1}\n')
    _write_file(root / 'pyproject.toml', '[project]\nname = "llmtool"\nversion = "0.1.0"\n')
    _write_file(root / 'other.json', '{}\n')
    _write_file(root / 'README.md', '# readme\n')

    guides_dir = root.parents[1] / 'docs' / 'guides'
    for name in _GUIDE_PAGES:
        _write_file(guides_dir / name, f'# Synthetic {name}\n\nGuide body for {name}.\n')
    # The old page stays in the source folder as a pointer and is not packed.
    _write_file(guides_dir / 'a13-install-guide-draft.md', '# Synthetic pointer\n')

    treeguard_root = root.parent / 'treeguard'
    treeguard_package = treeguard_root / 'treeguard'
    _write_file(treeguard_package / '__init__.py', '"""Synthetic TreeGuard."""\n')
    _write_file(
        treeguard_package / '__main__.py',
        'import sys\nsys.exit(0)\n',
    )
    _write_file(treeguard_package / 'helper.py', 'VALUE = 1\n')
    _write_file(treeguard_package / 'notes.txt', 'ignore me\n')
    _write_file(
        treeguard_package / '__pycache__' / 'helper.cpython-311.pyc',
        'compiled',
    )
    _write_file(treeguard_root / 'tests' / 'test_treeguard.py', 'assert True\n')
    _write_file(treeguard_root / 'README.md', '# TreeGuard\n')
    _write_file(
        treeguard_root / 'pyproject.toml',
        '[project]\nname = "treeguard"\nversion = "0.1.0"\n',
    )


def _run_git(repo, *args, input_bytes=None):
    proc = subprocess.run(
        ['git', '-C', str(repo), *args],
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f'git {args[0]} failed: {proc.stderr.decode("utf-8", "replace")}'
        )
    return proc.stdout


def _commit(repo, message):
    return _run_git(
        repo,
        '-c', 'user.name=Build Tree Test',
        '-c', 'user.email=build-tree-test@example.invalid',
        '-c', 'commit.gpgsign=false',
        'commit', '-q', '-m', message,
    )


def _create_git_repo(tmp_path):
    repo = tmp_path / 'repo'
    src = repo / 'tools' / 'llmtool'
    _create_synthetic_tree(src)
    _run_git(repo, 'init', '-q')
    _run_git(repo, 'add', '-A')
    _commit(repo, 'synthetic commit')
    commit = _run_git(repo, 'rev-parse', 'HEAD').decode('ascii').strip()
    return repo, src, commit


def _ambiguous_object_prefix(repo):
    """Return a 4-hex prefix that matches two distinct loose blob objects."""
    object_format = _run_git(
        repo, 'rev-parse', '--show-object-format'
    ).decode('ascii').strip()
    digest = hashlib.sha256 if object_format == 'sha256' else hashlib.sha1
    seen = {}
    counter = 0
    while True:
        payload = f'ambiguity-probe-{counter}\n'.encode('ascii')
        header = f'blob {len(payload)}\0'.encode('ascii')
        oid = digest(header + payload).hexdigest()
        prefix = oid[:4]
        if prefix in seen and seen[prefix][0] != oid:
            for other_payload in (seen[prefix][1], payload):
                _run_git(repo, 'hash-object', '-w', '--stdin', input_bytes=other_payload)
            return prefix
        seen[prefix] = (oid, payload)
        counter += 1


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
            src = tmp_path / 'repo' / 'tools' / 'llmtool'
            out = tmp_path / 'out'
            _create_synthetic_tree(src)

            written = build_tree_mod.build_tree(src, out)

            expected = [
                'python/llmtool/__init__.py',
                'python/llmtool/core.py',
                'python/llmtool/guides/a13-first-project-task.md',
                'python/llmtool/guides/a13-github-checks.md',
                'python/llmtool/guides/a13-project-refusals.md',
                'python/llmtool/guides/ai-pm-for-your-project.md',
                'python/llmtool/guides/ai-program-sign-in.md',
                'python/llmtool/guides/install-guide.md',
                'python/llmtool/guides/optional-user-settings.md',
                'python/llmtool/project_cards/common-core.md',
                'python/llmtool/project_cards/debug-report.md',
                'python/llmtool/project_cards/debug.md',
                'python/llmtool/project_cards/developer.md',
                'python/llmtool/project_cards/formal-verdict.md',
                'python/llmtool/project_cards/reviewer.md',
                'python/llmtool/scripts/claude_bg_dispatch.py',
                'python/llmtool/scripts/d6_worktree_lifecycle.py',
                'python/llmtool/skills/alpha/SKILL.md',
                'python/llmtool/subpkg/__init__.py',
                'python/llmtool/subpkg/helper.py',
                'python/policy.json',
                'python/pyproject.toml',
                'python/treeguard/treeguard/__init__.py',
                'python/treeguard/treeguard/__main__.py',
                'python/treeguard/treeguard/helper.py',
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
            self.assertIn('python/llmtool/project_cards/common-core.md', written_a)
            self.assertIn('python/llmtool/project_cards/developer.md', written_a)
            self.assertIn('python/llmtool/project_cards/reviewer.md', written_a)
            self.assertIn('python/llmtool/project_cards/formal-verdict.md', written_a)
            self.assertIn('python/llmtool/project_cards/debug.md', written_a)
            self.assertIn('python/llmtool/project_cards/debug-report.md', written_a)
            self.assertIn('python/llmtool/scripts/d6_worktree_lifecycle.py', written_a)
            self.assertIn('python/llmtool/scripts/claude_bg_dispatch.py', written_a)
            self.assertIn('python/policy.json', written_a)
            self.assertIn('python/pyproject.toml', written_a)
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

    def test_commit_build_matches_clean_worktree_and_is_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _, src, commit = _create_git_repo(tmp_path)
            out_a = tmp_path / 'out_commit_a'
            out_b = tmp_path / 'out_commit_b'
            out_work = tmp_path / 'out_work'

            written_a = build_tree_mod.build_tree(src, out_a, commit=commit)
            written_b = build_tree_mod.build_tree(src, out_b, commit=commit)
            written_work = build_tree_mod.build_tree(src, out_work)

            self.assertEqual(written_a, written_b)
            self.assertEqual(written_a, written_work)
            snap_a = _snapshot_tree(out_a)
            self.assertEqual(snap_a, _snapshot_tree(out_b))
            self.assertEqual(snap_a, _snapshot_tree(out_work))
            for rel, (_, mode) in snap_a.items():
                self.assertEqual(mode, 0o644, rel)
            self.assertIn('python/llmtool/core.py', written_a)
            self.assertIn('python/policy.json', written_a)
            self.assertIn('python/pyproject.toml', written_a)
            self.assertNotIn('python/llmtool/stale.pyc', written_a)

    def test_commit_build_ignores_later_working_tree_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _, src, commit = _create_git_repo(tmp_path)
            baseline_out = tmp_path / 'baseline'
            written_baseline = build_tree_mod.build_tree(src, baseline_out, commit=commit)
            baseline = _snapshot_tree(baseline_out)

            _write_file(src / 'llmtool' / 'core.py', 'VALUE = 2\n')
            _write_file(src / 'llmtool' / 'extra.py', 'EXTRA = 1\n')

            work_out = tmp_path / 'work'
            written_work = build_tree_mod.build_tree(src, work_out)
            self.assertIn('python/llmtool/extra.py', written_work)
            self.assertNotEqual(_snapshot_tree(work_out), baseline)

            commit_out = tmp_path / 'commit'
            written_commit = build_tree_mod.build_tree(src, commit_out, commit=commit)
            self.assertEqual(written_commit, written_baseline)
            self.assertEqual(_snapshot_tree(commit_out), baseline)

    def test_refuses_inexact_unknown_and_non_regular_commits(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo, src, commit = _create_git_repo(tmp_path)
            ambiguous = _ambiguous_object_prefix(repo)
            matches = _run_git(
                repo, 'rev-parse', f'--disambiguate={ambiguous}'
            ).decode('ascii').split()
            self.assertGreaterEqual(len(matches), 2)

            bad_commits = (
                ('abbreviated', commit[:12]),
                ('ambiguous', ambiguous),
                ('unknown', '0' * len(commit)),
            )
            for name, bad in bad_commits:
                with self.subTest(case=name):
                    out = tmp_path / f'out_{name}'
                    with self.assertRaises(build_tree_mod.CommitBuildError) as caught:
                        build_tree_mod.build_tree(src, out, commit=bad)
                    self.assertEqual(
                        caught.exception.code, build_tree_mod.COMMIT_REFUSED_CODE
                    )
                    self.assertFalse(out.exists() and any(out.iterdir()))

            link = src / 'llmtool' / 'link.py'
            link.symlink_to('core.py')
            _run_git(repo, 'add', '-A')
            _commit(repo, 'add symlink')
            link_commit = _run_git(repo, 'rev-parse', 'HEAD').decode('ascii').strip()
            link_out = tmp_path / 'out_symlink'
            with self.assertRaises(build_tree_mod.CommitBuildError) as caught:
                build_tree_mod.build_tree(src, link_out, commit=link_commit)
            self.assertEqual(caught.exception.code, build_tree_mod.COMMIT_REFUSED_CODE)
            self.assertFalse(link_out.exists() and any(link_out.iterdir()))

            link.unlink()
            _run_git(repo, 'add', '-A')
            _commit(repo, 'remove symlink')
            _run_git(
                repo, 'update-index', '--add', '--cacheinfo',
                f'160000,{commit},tools/llmtool/llmtool/vendor_module',
            )
            _commit(repo, 'add gitlink')
            gitlink_commit = _run_git(repo, 'rev-parse', 'HEAD').decode('ascii').strip()
            gitlink_out = tmp_path / 'out_gitlink'
            with self.assertRaises(build_tree_mod.CommitBuildError) as caught:
                build_tree_mod.build_tree(src, gitlink_out, commit=gitlink_commit)
            self.assertEqual(caught.exception.code, build_tree_mod.COMMIT_REFUSED_CODE)
            self.assertFalse(gitlink_out.exists() and any(gitlink_out.iterdir()))

    def test_cli_commit_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _, src, commit = _create_git_repo(tmp_path)
            out = tmp_path / 'out'

            stdout = io.StringIO()
            stderr = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = build_tree_mod.main([str(src), str(out), '--commit', commit])
            self.assertEqual(code, 0)
            self.assertEqual(stderr.getvalue(), '')
            self.assertIn('python/llmtool/core.py', stdout.getvalue().splitlines())

            bad_out = tmp_path / 'bad_out'
            stdout_err = io.StringIO()
            stderr_err = io.StringIO()
            with redirect_stdout(stdout_err), redirect_stderr(stderr_err):
                bad_code = build_tree_mod.main(
                    [str(src), str(bad_out), '--commit', commit[:12]]
                )
            self.assertEqual(bad_code, 1)
            self.assertEqual(stdout_err.getvalue(), '')
            self.assertIn('error:', stderr_err.getvalue())
            self.assertFalse(bad_out.exists())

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
            src = tmp_path / 'repo' / 'tools' / 'llmtool'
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
                    src = tmp_path / f'repo_{name}' / 'tools' / 'llmtool'
                    out = tmp_path / f'out_{name}'
                    _create_synthetic_tree(src)
                    mutate(src)
                    with self.assertRaises(build_tree_mod.BuildTreeError):
                        build_tree_mod.build_tree(src, out)
                    self.assertFalse(out.exists())

            src_ok = tmp_path / 'repo_ok' / 'tools' / 'llmtool'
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
            src = tmp_path / 'repo' / 'tools' / 'llmtool'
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

    def test_built_tree_package_reports_pyproject_version(self):
        pyproject_bytes = (TOOLS / 'pyproject.toml').read_bytes()
        match = re.search(
            rb"(?ms)^\[project\]\s*$.*?^version\s*=\s*['\"]([^'\"]+)['\"]",
            pyproject_bytes,
        )
        self.assertIsNotNone(match)
        expected_version = match.group(1).decode('ascii')
        self.assertNotEqual(expected_version, 'unknown')

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp).resolve()
            out = tmp_path / 'out'
            written = build_tree_mod.build_tree(TOOLS, out)
            self.assertIn('python/policy.json', written)
            self.assertIn('python/pyproject.toml', written)
            self.assertTrue((out / 'python' / 'policy.json').is_file())
            self.assertTrue((out / 'python' / 'pyproject.toml').is_file())

            proc = subprocess.run(
                [
                    sys.executable,
                    '-I',
                    '-S',
                    '-c',
                    'import sys; sys.path.insert(0, sys.argv[1]); import llmtool; print(llmtool.__version__)',
                    str(out / 'python'),
                ],
                cwd=str(tmp_path),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            reported = proc.stdout.strip()
            self.assertNotEqual(reported, 'unknown')
            self.assertEqual(reported, expected_version)

    def test_packs_treeguard_package_only_python_files_at_packed_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp).resolve()
            src = tmp_path / 'repo' / 'tools' / 'llmtool'
            out = tmp_path / 'out'
            _create_synthetic_tree(src)

            written = build_tree_mod.build_tree(src, out)

            treeguard_files = [
                rel for rel in written if rel.startswith('python/treeguard/')
            ]
            self.assertEqual(
                treeguard_files,
                [
                    'python/treeguard/treeguard/__init__.py',
                    'python/treeguard/treeguard/__main__.py',
                    'python/treeguard/treeguard/helper.py',
                ],
            )
            snapshot = _snapshot_tree(out)
            for rel in treeguard_files:
                self.assertEqual(snapshot[rel][1], 0o644, rel)

    def test_commit_build_takes_treeguard_from_that_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp).resolve()
            repo, src, commit_one = _create_git_repo(tmp_path)
            baseline_out = tmp_path / 'baseline'
            written_baseline = build_tree_mod.build_tree(
                src, baseline_out, commit=commit_one
            )
            baseline = _snapshot_tree(baseline_out)
            self.assertIn('python/treeguard/treeguard/helper.py', written_baseline)

            treeguard_package = src.parent / 'treeguard' / 'treeguard'
            _write_file(treeguard_package / 'helper.py', 'VALUE = 2\n')
            _write_file(treeguard_package / 'extra.py', 'EXTRA = 1\n')
            work_out = tmp_path / 'work'
            written_work = build_tree_mod.build_tree(src, work_out)
            work_snapshot = _snapshot_tree(work_out)
            self.assertNotEqual(work_snapshot, baseline)
            self.assertIn('python/treeguard/treeguard/extra.py', written_work)
            self.assertEqual(
                (work_out / 'python' / 'treeguard' / 'treeguard' /
                 'helper.py').read_text(encoding='utf-8'),
                'VALUE = 2\n',
            )

            first_out = tmp_path / 'first'
            build_tree_mod.build_tree(src, first_out, commit=commit_one)
            self.assertEqual(_snapshot_tree(first_out), baseline)
            self.assertEqual(
                (first_out / 'python' / 'treeguard' / 'treeguard' /
                 'helper.py').read_text(encoding='utf-8'),
                'VALUE = 1\n',
            )
            self.assertFalse(
                (first_out / 'python' / 'treeguard' / 'treeguard' /
                 'extra.py').exists()
            )

            _run_git(repo, 'add', '-A')
            _commit(repo, 'change treeguard')
            commit_two = _run_git(
                repo, 'rev-parse', 'HEAD'
            ).decode('ascii').strip()
            self.assertNotEqual(commit_one, commit_two)
            second_out = tmp_path / 'second'
            build_tree_mod.build_tree(src, second_out, commit=commit_two)
            self.assertEqual(_snapshot_tree(second_out), work_snapshot)

    def test_missing_treeguard_or_required_files_refuse_before_write(self):
        for name in ('missing_dir', 'missing_init', 'missing_main'):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp).resolve()
                src = tmp_path / 'repo' / 'tools' / 'llmtool'
                out = tmp_path / 'out'
                _create_synthetic_tree(src)
                treeguard_root = src.parent / 'treeguard'
                if name == 'missing_dir':
                    shutil.rmtree(treeguard_root)
                elif name == 'missing_init':
                    (treeguard_root / 'treeguard' / '__init__.py').unlink()
                else:
                    (treeguard_root / 'treeguard' / '__main__.py').unlink()
                with self.assertRaises(build_tree_mod.BuildTreeError):
                    build_tree_mod.build_tree(src, out)
                self.assertFalse(out.exists())

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp).resolve()
            repo, src, _ = _create_git_repo(tmp_path)
            shutil.rmtree(src.parent / 'treeguard')
            _run_git(repo, 'add', '-A')
            _commit(repo, 'remove treeguard')
            removed_commit = _run_git(
                repo, 'rev-parse', 'HEAD'
            ).decode('ascii').strip()
            out = tmp_path / 'commit_out'
            with self.assertRaises(build_tree_mod.BuildTreeError):
                build_tree_mod.build_tree(src, out, commit=removed_commit)
            self.assertFalse(out.exists())

    def test_refuses_treeguard_symlink_before_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp).resolve()
            src = tmp_path / 'case' / 'tools' / 'llmtool'
            out = tmp_path / 'out'
            _create_synthetic_tree(src)
            target = tmp_path / 'target.py'
            _write_file(target, 'X = 1\n')
            link = src.parent / 'treeguard' / 'treeguard' / 'linked.py'
            link.symlink_to(target)

            with self.assertRaises(build_tree_mod.BuildTreeError):
                build_tree_mod.build_tree(src, out)
            self.assertFalse(out.exists())

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp).resolve()
            repo, src, _ = _create_git_repo(tmp_path)
            link = src.parent / 'treeguard' / 'treeguard' / 'linked.py'
            link.symlink_to('helper.py')
            _run_git(repo, 'add', '-A')
            _commit(repo, 'add treeguard symlink')
            link_commit = _run_git(
                repo, 'rev-parse', 'HEAD'
            ).decode('ascii').strip()
            out = tmp_path / 'commit_out'
            with self.assertRaises(build_tree_mod.CommitBuildError):
                build_tree_mod.build_tree(src, out, commit=link_commit)
            self.assertFalse(out.exists())

    def test_real_repository_treeguard_help_runs_from_built_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp).resolve()
            out = tmp_path / 'tree'
            home = tmp_path / 'home'
            home.mkdir()
            work = tmp_path / 'work'
            work.mkdir()

            build_tree_mod.build_tree(TOOLS, out)

            env = os.environ.copy()
            env['HOME'] = str(home)
            env.pop('XDG_CONFIG_HOME', None)
            env.pop('XDG_STATE_HOME', None)
            env.pop('PYTHONPATH', None)
            proc = subprocess.run(
                [sys.executable, '-I', '-S', '-c', _BUILT_TREE_CHILD,
                 str(out / 'python'), str(work)],
                cwd=str(work),
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=300,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(
                Path(proc.stdout.strip()).resolve(),
                (out / 'python' / 'treeguard').resolve(),
            )

    def test_missing_project_card_refuses_before_write(self):
        for card_name in (
            'common-core.md',
            'developer.md',
            'reviewer.md',
            'formal-verdict.md',
            'debug.md',
            'debug-report.md',
        ):
            with self.subTest(card=card_name), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp).resolve()
                src = tmp_path / 'repo' / 'tools' / 'llmtool'
                out = tmp_path / 'out'
                _create_synthetic_tree(src)
                (src / 'llmtool' / 'project_cards' / card_name).unlink()
                with self.assertRaises(build_tree_mod.BuildTreeError):
                    build_tree_mod.build_tree(src, out)
                self.assertFalse(out.exists())

        for card_name in ('developer.md', 'reviewer.md'):
            with self.subTest(commit_card=card_name), tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp).resolve()
                repo, src, _ = _create_git_repo(tmp_path)
                (src / 'llmtool' / 'project_cards' / card_name).unlink()
                _run_git(repo, 'add', '-A')
                _commit(repo, f'remove {card_name} project card')
                removed_commit = _run_git(
                    repo, 'rev-parse', 'HEAD'
                ).decode('ascii').strip()
                out = tmp_path / 'commit_out'
                with self.assertRaises(build_tree_mod.BuildTreeError):
                    build_tree_mod.build_tree(src, out, commit=removed_commit)
                self.assertFalse(out.exists())


if __name__ == '__main__':
    unittest.main()

"""Tests for tools/llmtool/npm/export_source.py (#2793)."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock


NPM = Path(__file__).resolve().parents[1] / 'npm'


def _load_export_source():
    spec = importlib.util.spec_from_file_location(
        'npm_export_source', NPM / 'export_source.py'
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


export_mod = _load_export_source()
build_tree_mod = export_mod.build_tree

# The export module above puts the npm folder on the import path.
import pack_manifest  # noqa: E402
import release_preflight  # noqa: E402

_PREFIX = 'tools/llmtool/'
_NPM_FILES = tuple(
    _PREFIX + 'npm/' + name
    for name in ('build_tree.py', 'vendor_yaml.py', 'pack_manifest.py',
                 'release_preflight.py', 'python_bootstrap.py',
                 'package.json', 'bin/llmtool.js', 'LICENSE', 'README.md')
)
# Export path of each copy at the top -> the stored file it holds.
_TOP_COPIES = {
    'LICENSE': 'tools/llmtool/npm/LICENSE',
    'README.md': 'tools/llmtool/npm/README.md',
}
# The helper refuses unless the commit holds the files it runs with.
_RUNNING = {
    'tools/llmtool/npm/export_source.py': NPM / 'export_source.py',
    'tools/llmtool/npm/build_tree.py': NPM / 'build_tree.py',
    'tools/llmtool/llmtool/artifact_manifest.py':
        NPM.parent / 'llmtool' / 'artifact_manifest.py',
}
_LEFT_OUT = (
    'README.md',
    'docs/guides/internal-page.md',
    'tools/llmtool/ROADMAP.md',
    'tools/llmtool/llmtool/notes.txt',
    'tools/llmtool/llmtool/tests/test_inner.py',
    'tools/llmtool/npm/export_source.py',
    'tools/llmtool/npm/other_helper.py',
    'tools/llmtool/scripts/internal_script.py',
    'tools/llmtool/tests/test_outer.py',
    'tools/treeguard/tests/test_guard.py',
)


def _place(rel):
    """Return the literal repository place of one required source file."""
    if rel.startswith('docs/'):
        return rel
    if rel.startswith('treeguard/'):
        return 'tools/' + rel
    return _PREFIX + rel


_PRODUCT = tuple(_place(rel) for rel in build_tree_mod._REQUIRED_FILES) + (
    'tools/llmtool/llmtool/artifact_manifest.py',
    'tools/llmtool/llmtool/skills/alpha/SKILL.md',
    'tools/llmtool/llmtool/subpkg/helper.py',
)


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _git(repo, *args):
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    ).stdout.decode('ascii').strip()


def _commit(repo):
    _git(repo, 'add', '-A')
    _git(repo, '-c', 'user.name=Export Test',
         '-c', 'user.email=export-test@example.invalid',
         '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'synthetic')
    return _git(repo, 'rev-parse', 'HEAD')


def _snapshot(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob('*') if not path.is_dir()
    }


class ExportSourceTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name).resolve()
        self.repo = self.tmp / 'repo'
        self.src = self.repo / 'tools' / 'llmtool'
        for rel in (*_PRODUCT, *_NPM_FILES, *_LEFT_OUT):
            # Mixed line ends and a non-text byte show that bytes are kept.
            _write(self.repo / rel, f'{rel}\r\nend\n'.encode('ascii') + b'\xff')
        for rel, running in _RUNNING.items():
            _write(self.repo / rel, running.read_bytes())
        _git(self.repo, 'init', '-q')
        _git(self.repo, 'config', 'core.autocrlf', 'false')
        self.commit = _commit(self.repo)

    def assertRefused(self, commit, out=None, source=None):
        target = self.tmp / 'refused' if out is None else out
        with self.assertRaises(build_tree_mod.BuildTreeError) as caught:
            export_mod.export_source(source or self.src, commit, target)
        if out is None:
            self.assertFalse(target.exists())
        return str(caught.exception)

    def test_package_tree_from_export_equals_tree_from_commit(self):
        out = self.tmp / 'export'
        paths, _ = export_mod.export_source(self.src, self.commit, out)

        expected = sorted((*_PRODUCT, *_NPM_FILES, *_TOP_COPIES))
        self.assertEqual(paths, expected)
        self.assertEqual(
            _snapshot(out),
            {rel: (self.repo / _TOP_COPIES.get(rel, rel)).read_bytes()
             for rel in expected},
        )

        from_commit = self.tmp / 'tree_commit'
        from_export = self.tmp / 'tree_export'
        build_tree_mod.build_tree(self.src, from_commit, commit=self.commit)
        build_tree_mod.build_tree(out / 'tools' / 'llmtool', from_export)
        self.assertEqual(_snapshot(from_export), _snapshot(from_commit))

    def test_working_folder_changes_nothing_and_cli_prints_digest_last(self):
        first = self.tmp / 'first'
        paths, digest = export_mod.export_source(self.src, self.commit, first)
        entries = [
            {'path': rel, 'sha256': hashlib.sha256(data).hexdigest(),
             'size': len(data)}
            for rel, data in sorted(_snapshot(first).items())
        ]
        canonical = json.dumps(entries, sort_keys=True, separators=(',', ':'))
        self.assertEqual(
            digest, hashlib.sha256(canonical.encode('ascii')).hexdigest())

        _write(self.src / 'llmtool' / '__init__.py', b'changed\n')
        _write(self.src / 'llmtool' / 'untracked.py', b'new\n')
        (self.src / 'npm' / 'package.json').unlink()
        _git(self.repo, 'add', '-A')

        second = self.tmp / 'second'
        second.mkdir()
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = export_mod.main([str(self.src), self.commit, str(second)])
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue().splitlines(), [*paths, digest])
        self.assertEqual(_snapshot(second), _snapshot(first))

    def test_file_that_build_tree_takes_in_later_is_exported(self):
        patterns = (*build_tree_mod.ALLOWLIST_PATTERNS,
                    'scripts/internal_script.py')
        with mock.patch.object(build_tree_mod, 'ALLOWLIST_PATTERNS', patterns):
            paths, _ = export_mod.export_source(
                self.src, self.commit, self.tmp / 'export')
        self.assertIn('tools/llmtool/scripts/internal_script.py', paths)

    def test_inexact_commit_is_refused(self):
        for bad in (self.commit[:12], 'HEAD', None, '0' * len(self.commit),
                    _git(self.repo, 'rev-parse', 'HEAD^{tree}')):
            with self.subTest(commit=bad):
                self.assertRefused(bad)

        stderr = io.StringIO()
        out = self.tmp / 'refused'
        with redirect_stderr(stderr):
            code = export_mod.main([str(self.src), 'HEAD', str(out)])
        self.assertEqual(code, 1)
        self.assertTrue(stderr.getvalue().startswith('error: '))
        self.assertFalse(out.exists())

    def test_link_or_missing_file_is_refused(self):
        for rel in ('tools/llmtool/llmtool/subpkg/helper.py',
                    'tools/llmtool/npm/vendor_yaml.py',
                    *_TOP_COPIES.values()):
            with self.subTest(link=rel):
                path = self.repo / rel
                data = path.read_bytes()
                path.unlink()
                path.symlink_to('elsewhere.py')
                self.assertRefused(_commit(self.repo))
                path.unlink()
                path.write_bytes(data)
        for rel in ('tools/llmtool/policy.json', *_NPM_FILES):
            with self.subTest(missing=rel):
                path = self.repo / rel
                data = path.read_bytes()
                path.unlink()
                self.assertRefused(_commit(self.repo))
                path.write_bytes(data)

    def test_running_file_unlike_the_one_in_the_commit_is_refused(self):
        def change(path):
            path.write_bytes(path.read_bytes() + b'# changed\n')

        def link(path):
            path.unlink()
            path.symlink_to('elsewhere.py')

        for rel in _RUNNING:
            for alter in (change, Path.unlink, link):
                with self.subTest(file=rel, alter=alter.__name__):
                    path = self.repo / rel
                    data = path.read_bytes()
                    alter(path)
                    message = self.assertRefused(_commit(self.repo))
                    self.assertIn(rel, message)
                    self.assertIn('clean checkout of that commit', message)
                    # The named commit counts, not HEAD or the source folder.
                    out = self.tmp / f'{path.stem}-{alter.__name__}'
                    export_mod.export_source(self.src, self.commit, out)
                    if path.is_symlink():
                        path.unlink()
                    path.write_bytes(data)

    def test_unsuitable_output_folder_is_refused(self):
        inside = self.repo / 'out'
        self.assertRefused(self.commit, out=inside)
        self.assertFalse(inside.exists())

        full = self.tmp / 'full'
        _write(full / 'keep.txt', b'keep\n')
        self.assertRefused(self.commit, out=full)
        self.assertEqual(_snapshot(full), {'keep.txt': b'keep\n'})

        empty = self.tmp / 'empty'
        empty.mkdir()
        link = self.tmp / 'link'
        link.symlink_to(empty)
        self.assertRefused(self.commit, out=link)
        self.assertEqual(list(empty.iterdir()), [])



class PackageFolderTests(unittest.TestCase):
    def test_finished_folder_has_only_the_private_finding(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        tree = Path(holder.name).resolve() / 'tree'
        # The steps and their order are those of the release build page.
        build_tree_mod.build_tree(NPM.parent, tree)
        for name in ('__init__.py', 'LICENSE'):
            _write(tree / 'python' / '_vendor' / 'yaml' / name, b'# made up\n')
        for name in ('package.json', 'LICENSE', 'README.md',
                     'python_bootstrap.py'):
            shutil.copyfile(NPM / name, tree / name)
        shutil.copytree(NPM / 'bin', tree / 'bin')
        self.assertRegex(pack_manifest.write_manifest(tree), r'\A[0-9a-f]{64}\Z')
        self.assertEqual(release_preflight.preflight(tree),
                         [release_preflight.PRIVATE_TRUE])


if __name__ == '__main__':
    unittest.main()

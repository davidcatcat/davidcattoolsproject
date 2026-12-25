"""#2793: the npm launcher starts the packed Python core.

Each test copies the three package files into a temporary package root with a
fake minimal core and runs node on the launcher. Nothing is installed, packed
or published, and no network is used.
"""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_FOUND_NODE = shutil.which('node')
if _FOUND_NODE is None:
    raise unittest.SkipTest('node is not installed; the npm launcher tests need it')
if os.name != 'posix':
    raise unittest.SkipTest('the npm launcher tests use POSIX shell stub interpreters')

_NPM = Path(__file__).resolve().parents[1] / 'npm'
_PACKAGE_FILES = ('package.json', 'bin/llmtool.js', 'python_bootstrap.py')

_FAKE_ENTRYPOINT = '''\
import json
import os
import signal
import sys

import fake_vendored


def main(argv=None):
    print(json.dumps({
        'args': sys.argv[1:] if argv is None else argv,
        'prog': sys.argv[0],
        'isolated': sys.flags.isolated,
        'search_path': sys.path[:2],
        'vendored': fake_vendored.MARKER,
        'stdin': sys.stdin.read(),
    }), flush=True)
    print('fake core stderr', file=sys.stderr, flush=True)
    if os.environ.get('FAKE_CORE_SIGNAL') == 'TERM':
        os.kill(os.getpid(), signal.SIGTERM)
    return int(os.environ.get('FAKE_CORE_EXIT', '0'))
'''

_INVALID = ('LLMTOOL_PYTHON_INVALID: Set LLMTOOL_PYTHON to the absolute path of '
            'Python 3.9 or newer, or unset it.\n')
_NOT_FOUND = 'LLMTOOL_PYTHON_NOT_FOUND: Install Python 3.9 or newer.\n'
_CORE_MISSING = 'LLMTOOL_CORE_MISSING: Reinstall the llmtool package.\n'


def _node_executable():
    """The node binary itself, so a PATH-dependent shim is not run under test."""
    result = subprocess.run(
        [_FOUND_NODE, '-p', 'process.execPath'],
        capture_output=True, text=True, timeout=60, check=True)
    return result.stdout.strip()


class _LauncherCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = _node_executable()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(os.path.realpath(temporary.name))
        self.root = self.base / 'package'
        for name in _PACKAGE_FILES:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(_NPM / name), str(target))
        self.launcher = self.root / 'bin' / 'llmtool.js'
        self.core = self.root / 'python'
        self._write(self.core / 'llmtool' / '__init__.py', '')
        self._write(self.core / 'llmtool' / 'entrypoint.py', _FAKE_ENTRYPOINT)
        self._write(self.core / '_vendor' / 'fake_vendored.py', "MARKER = 'vendored'\n")
        self.work = self.base / 'work'
        self.work.mkdir()

    def _write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def _executable(self, path, body):
        self._write(path, '#!/bin/sh\n' + body)
        path.chmod(0o755)
        return path

    def _real_python(self, path):
        return self._executable(path, 'exec %s "$@"\n' % shlex.quote(sys.executable))

    def _version_stub(self, path, version, run_exit=97):
        """Answers the isolated probe with version; any other run exits run_exit."""
        return self._executable(path, (
            'if [ "$1" = "-I" ] && [ "$2" = "-c" ]; then echo "%s"; exit 0; fi\n'
            'exit %d\n') % (version, run_exit))

    def _run(self, args=(), path='', override=None, stdin='', launcher=None, extra=None):
        env = {key: value for key, value in os.environ.items()
               if key not in ('LLMTOOL_PYTHON', 'FAKE_CORE_EXIT', 'FAKE_CORE_SIGNAL')}
        env['PATH'] = str(path)
        if override is not None:
            env['LLMTOOL_PYTHON'] = str(override)
        env.update(extra or {})
        return subprocess.run(
            [self.node, str(launcher or self.launcher), *args],
            cwd=str(self.work), env=env, input=stdin,
            capture_output=True, text=True, timeout=60, check=False)

    def assertCoreRan(self, result, code=0):
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertEqual(result.stderr, 'fake core stderr\n')
        return json.loads(result.stdout)

    def assertRefused(self, result, message):
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (1, '', message))


class PassThroughTests(_LauncherCase):
    def test_arguments_streams_and_exit_code_pass_through(self):
        args = ['task', '--flag=two words', '', '"quoted"', '$HOME;*', '--', '-I', '--help']
        for code in (0, 7):
            with self.subTest(code=code):
                result = self._run(args, override=sys.executable, stdin='line one\nline two\n',
                                   extra={'FAKE_CORE_EXIT': str(code)})
                seen = self.assertCoreRan(result, code)
                self.assertEqual(seen['args'], args)
                self.assertEqual(seen['stdin'], 'line one\nline two\n')
                self.assertEqual(seen['prog'], 'llmtool')
                self.assertEqual(seen['isolated'], 1)

    def test_core_ended_by_a_signal_ends_the_launcher_the_same_way(self):
        result = self._run(override=sys.executable, extra={'FAKE_CORE_SIGNAL': 'TERM'})
        self.assertEqual(result.returncode, -signal.SIGTERM)

    def test_packed_core_and_vendored_modules_are_first_on_the_search_path(self):
        seen = self.assertCoreRan(self._run(override=sys.executable))
        self.assertEqual(seen['search_path'], [str(self.core), str(self.core / '_vendor')])
        self.assertEqual(seen['vendored'], 'vendored')

    def test_package_root_comes_from_the_real_path_not_the_working_directory(self):
        # A decoy core in the working directory and beside the link is never used.
        for parent in (self.work, self.base):
            self._write(parent / 'python' / 'llmtool' / '__init__.py', '')
            self._write(parent / 'python' / 'llmtool' / 'entrypoint.py',
                        'def main(argv=None):\n    return 96\n')
        link = self.base / 'links' / 'llmtool'
        link.parent.mkdir()
        link.symlink_to(self.launcher)
        seen = self.assertCoreRan(self._run(['x'], override=sys.executable, launcher=link))
        self.assertEqual(seen['args'], ['x'])
        self.assertEqual(seen['search_path'][0], str(self.core))


class OverrideTests(_LauncherCase):
    def setUp(self):
        super().setUp()
        # A qualifying python3 on PATH shows whether the launcher falls back.
        self.path = self.base / 'path'
        self._real_python(self.path / 'python3')

    def test_valid_override_wins_over_path(self):
        self._version_stub(self.path / 'python3', '3 12', run_exit=95)
        override = self._real_python(self.base / 'chosen' / 'interpreter')
        self.assertCoreRan(self._run(path=self.path, override=override))

    def test_invalid_override_is_refused_without_fallback(self):
        not_executable = self._write(self.base / 'plain-file', 'not a program\n')
        cases = {
            'empty': '',
            'missing': self.base / 'absent',
            'directory': self.base,
            'not executable': not_executable,
            'old version': self._version_stub(self.base / 'old', '3 8'),
            'other output': self._version_stub(self.base / 'noise', 'hello'),
            'failing probe': self._executable(self.base / 'fails', 'echo "3 12"\nexit 1\n'),
        }
        for name, override in cases.items():
            with self.subTest(case=name):
                self.assertRefused(self._run(path=self.path, override=override), _INVALID)

    def test_relative_override_is_refused_even_when_it_would_run(self):
        self._real_python(self.work / 'python3')
        for override in ('python3', './python3', '../path/python3'):
            with self.subTest(override=override):
                self.assertRefused(self._run(path=self.path, override=override), _INVALID)


class PathDiscoveryTests(_LauncherCase):
    def setUp(self):
        super().setUp()
        self.path = self.base / 'path'
        self.path.mkdir()

    def test_python3_is_chosen_before_python(self):
        self._real_python(self.path / 'python3')
        self._version_stub(self.path / 'python', '3 12', run_exit=95)
        self.assertCoreRan(self._run(path=self.path))

    def test_python_is_used_when_python3_does_not_qualify(self):
        self._version_stub(self.path / 'python3', '3 8')
        self._real_python(self.path / 'python')
        self.assertCoreRan(self._run(path=self.path))

    def test_minimum_and_newer_versions_qualify(self):
        for version in ('3 9', '3 99', '4 0'):
            with self.subTest(version=version):
                self._version_stub(self.path / 'python3', version, run_exit=23)
                result = self._run(path=self.path)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (23, '', ''))

    def test_no_qualifying_python_is_refused(self):
        self.assertRefused(self._run(path=self.path), _NOT_FOUND)
        self._version_stub(self.path / 'python3', '3 8')
        self._version_stub(self.path / 'python', '3 8')
        self.assertRefused(self._run(path=self.path), _NOT_FOUND)

    def test_relative_and_empty_path_entries_are_ignored(self):
        self._real_python(self.work / 'python3')
        for path in ('', '.', os.pathsep, '../work'):
            with self.subTest(path=path):
                self.assertRefused(self._run(path=path), _NOT_FOUND)


class MissingCoreTests(_LauncherCase):
    def test_missing_python_directory_is_refused(self):
        shutil.rmtree(str(self.core))
        self.assertRefused(self._run(override=sys.executable), _CORE_MISSING)

    def test_incomplete_core_is_refused(self):
        for missing in (self.core / 'llmtool' / 'entrypoint.py',
                        self.core / 'llmtool' / '__init__.py',
                        self.root / 'python_bootstrap.py'):
            with self.subTest(missing=missing.name):
                content = missing.read_bytes()
                missing.unlink()
                self.assertRefused(self._run(override=sys.executable), _CORE_MISSING)
                missing.write_bytes(content)


class PackageMetadataTests(unittest.TestCase):
    def test_package_json_names_the_release_and_may_be_published(self):
        package = json.loads((_NPM / 'package.json').read_text(encoding='utf-8'))
        self.assertEqual(package['name'], '@davidcatcat/llmtool')
        self.assertEqual(package['version'], '0.1.0')
        self.assertNotIn('placeholder', package['description'].lower())
        self.assertEqual(package['license'], 'MIT')
        self.assertEqual(package['repository'], {
            'type': 'git', 'url': 'git+https://github.com/davidcatcat/llmtool.git'})
        self.assertEqual(package['publishConfig'], {'access': 'public'})
        # Taken out after the Owner's release GO of 2026-12-26 (#2793).
        self.assertNotIn('private', package)
        self.assertEqual(package['engines'], {'node': '>=20'})
        self.assertEqual(package['os'], ['darwin', 'linux'])
        self.assertEqual(package['bin'], {'llmtool': 'bin/llmtool.js'})
        self.assertEqual(package['files'], ['bin', 'python_bootstrap.py', 'python',
                                            'artifact-manifest.json'])
        for key in ('scripts', 'dependencies', 'devDependencies', 'optionalDependencies',
                    'peerDependencies'):
            self.assertNotIn(key, package)

    def test_licence_text_is_mit_with_the_copyright_line(self):
        lines = (_NPM / 'LICENSE').read_text(encoding='utf-8').splitlines()
        self.assertEqual(lines[0], 'MIT License')
        self.assertEqual(lines[2], 'Copyright (c) 2026 davidcatcat')

    def test_readme_names_the_package_and_has_no_placeholder(self):
        text = (_NPM / 'README.md').read_text(encoding='utf-8')
        self.assertNotRegex(text, r'(?i)placeholder|PACKAGE_NAME')
        commands = re.findall(r'^ *npm (?:un)?install .*$', text, re.MULTILINE)
        self.assertEqual(len(commands), 4)
        for command in commands:
            self.assertRegex(command, r" '@davidcatcat/llmtool(?:@<[a-z-]+>)?'$")
        # npm shows the text away from the repository, so no link is relative.
        self.assertNotRegex(text, r'\]\((?!https://)')
        self.assertIn('`llmtool guide install-guide`', text)
        self.assertNotIn('a13-install-guide-draft', text)
        self.assertIn('https://github.com/davidcatcat/llmtool/issues', text)


if __name__ == '__main__':
    unittest.main()

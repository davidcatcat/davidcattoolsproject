"""Tests for treeguard.lease (#2787 "L1 - Lease"). Standard library only."""

import ast
import importlib.util
import json
import os
import py_compile
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_TEMP_DIR = '/private/tmp' if sys.platform == 'darwin' else None
_TESTS_DIR = Path(__file__).resolve().parent
ROOT = _TESTS_DIR.parent
_SOURCE_PATH = ROOT / 'treeguard' / 'lease.py'
_WORKSPACE = None
lease = None


def setUpModule():
    # Import the module under test from a copy inside a temporary workspace so
    # any bytecode cache the interpreter writes lands there, never in the
    # source tree.  No interpreter bytecode switch is set.
    global _WORKSPACE, lease
    _WORKSPACE = tempfile.mkdtemp(prefix='treeguard-lease-test-', dir=_TEMP_DIR)
    module_path = Path(_WORKSPACE) / 'lease.py'
    shutil.copyfile(_SOURCE_PATH, module_path)
    spec = importlib.util.spec_from_file_location('lease_under_test', module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    lease = module


def tearDownModule():
    if _WORKSPACE is not None:
        shutil.rmtree(_WORKSPACE, ignore_errors=True)


CHILD = r'''
import importlib.util
import json
import sys
import time

spec = importlib.util.spec_from_file_location('lease_under_test', sys.argv[1])
lease = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lease)

directory = sys.argv[2]
name = sys.argv[3]
holder = sys.argv[4]
ttl = float(sys.argv[5])
start = float(sys.argv[6])
delay = start - time.time()
if delay > 0:
    time.sleep(delay)
try:
    got = lease.acquire(directory, name, holder=holder, ttl_seconds=ttl)
except lease.LeaseError as exc:
    print(json.dumps({'ok': False, 'reason': exc.reason}))
else:
    print(json.dumps({'ok': True, 'owner': got.owner, 'generation': got.generation}))
'''


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self._children = []
        location = '/private/tmp' if sys.platform == 'darwin' else None
        self._tmp = tempfile.TemporaryDirectory(dir=location)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self._stop_children)
        self.directory = Path(self._tmp.name)

    def _stop_children(self):
        for process in self._children:
            if process.poll() is None:
                process.kill()
            process.wait()
            for stream in (process.stdout, process.stderr):
                if stream is not None and not stream.closed:
                    stream.close()

    def path(self, name):
        return self.directory / (name + lease.SUFFIX)

    def assert_reason(self, reason, call):
        with self.assertRaises(lease.LeaseError) as caught:
            call()
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception

    def _corrupt_number(self, name, field, value):
        record = json.loads(self.path(name).read_text(encoding='utf-8'))
        record[field] = value
        self.path(name).write_text(json.dumps(record), encoding='utf-8')

    def test_acquire_uses_caller_directory_name_ttl_and_holder(self):
        started = time.time()
        first = lease.acquire(self.directory, 'one', holder='holder one', ttl_seconds=30)
        second = lease.acquire(self.directory, 'two', holder='holder two', ttl_seconds=45)
        self.assertIsInstance(first.owner, str)
        self.assertEqual(first.generation, 1)
        self.assertEqual(first.holder, 'holder one')
        self.assertFalse(first.expired)
        self.assertAlmostEqual(first.expires_at - started, 30, delta=2)
        self.assertNotEqual(first.owner, second.owner)
        self.assertEqual(second.generation, 1)
        self.assertEqual(second.holder, 'holder two')
        self.assertTrue(self.path('one').is_file())
        self.assertTrue(self.path('two').is_file())

    def test_active_lease_refuses_a_second_acquire(self):
        lease.acquire(self.directory, 'active', holder='first', ttl_seconds=30)
        refused = self.assert_reason(
            lease.LEASE_HELD,
            lambda: lease.acquire(self.directory, 'active', holder='second', ttl_seconds=30),
        )
        self.assertEqual(refused.holder, 'first')

    def test_renew_and_release_require_current_token_and_generation(self):
        first = lease.acquire(self.directory, 'stale', holder='first', ttl_seconds=30)
        self.assert_reason(
            lease.LEASE_STALE_TOKEN,
            lambda: lease.renew(self.directory, 'stale', owner='not-the-owner',
                                generation=first.generation, ttl_seconds=30),
        )
        self.assert_reason(
            lease.LEASE_STALE_GENERATION,
            lambda: lease.renew(self.directory, 'stale', owner=first.owner,
                                generation=first.generation + 1, ttl_seconds=30),
        )
        renewed = lease.renew(self.directory, 'stale', owner=first.owner,
                              generation=first.generation, ttl_seconds=30)
        self.assertEqual(renewed.owner, first.owner)
        self.assertEqual(renewed.generation, first.generation + 1)
        self.assert_reason(
            lease.LEASE_STALE_GENERATION,
            lambda: lease.release(self.directory, 'stale', owner=first.owner,
                                  generation=first.generation),
        )
        self.assert_reason(
            lease.LEASE_STALE_TOKEN,
            lambda: lease.release(self.directory, 'stale', owner='not-the-owner',
                                  generation=renewed.generation),
        )
        lease.release(self.directory, 'stale', owner=renewed.owner,
                      generation=renewed.generation)
        self.assert_reason(lease.LEASE_NOT_HELD, lambda: lease.status(self.directory, 'stale'))
        self.assert_reason(
            lease.LEASE_NOT_HELD,
            lambda: lease.release(self.directory, 'stale', owner=renewed.owner,
                                  generation=renewed.generation),
        )
        second = lease.acquire(self.directory, 'stale', holder='second', ttl_seconds=30)
        self.assertNotEqual(second.owner, first.owner)

    def test_two_real_processes_exactly_one_acquires(self):
        start = time.time() + 0.75
        for holder in ('process-a', 'process-b'):
            process = subprocess.Popen(
                [sys.executable, '-c', CHILD, str(Path(_WORKSPACE) / 'lease.py'),
                 str(self.directory), 'race', holder, '60', repr(start)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self._children.append(process)
        results = []
        for process in self._children:
            output, error = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, error)
            results.append(json.loads(output.strip().splitlines()[-1]))
        winners = [result for result in results if result['ok']]
        losers = [result for result in results if not result['ok']]
        self.assertEqual(len(winners), 1, results)
        self.assertEqual(winners[0]['generation'], 1)
        self.assertEqual(len(losers), 1, results)
        self.assertEqual(losers[0]['reason'], lease.LEASE_HELD)

    def test_expired_lease_is_reported_and_never_taken_over(self):
        first = lease.acquire(self.directory, 'expired', holder='first', ttl_seconds=0.05)
        time.sleep(0.2)
        current = lease.status(self.directory, 'expired')
        self.assertTrue(current.expired)
        self.assertEqual(current.holder, 'first')
        self.assertEqual(current.owner, first.owner)
        self.assertEqual(current.generation, first.generation)
        refused = self.assert_reason(
            lease.LEASE_EXPIRED,
            lambda: lease.acquire(self.directory, 'expired', holder='second', ttl_seconds=30),
        )
        self.assertEqual(refused.holder, 'first')
        current = lease.status(self.directory, 'expired')
        self.assertTrue(current.expired)
        self.assertEqual(current.holder, 'first')
        self.assertEqual(current.owner, first.owner)
        self.assert_reason(
            lease.LEASE_EXPIRED,
            lambda: lease.renew(self.directory, 'expired', owner=first.owner,
                                generation=first.generation, ttl_seconds=30),
        )
        lease.release(self.directory, 'expired', owner=first.owner,
                      generation=first.generation)
        self.assert_reason(lease.LEASE_NOT_HELD, lambda: lease.status(self.directory, 'expired'))
        second = lease.acquire(self.directory, 'expired', holder='second', ttl_seconds=30)
        self.assertEqual(second.holder, 'second')

    def test_release_refuses_when_active_owner_cannot_be_ruled_out(self):
        first = lease.acquire(self.directory, 'guarded', holder='first', ttl_seconds=30)
        self.assert_reason(
            lease.LEASE_STALE_TOKEN,
            lambda: lease.release(self.directory, 'guarded', owner='not-the-owner',
                                  generation=first.generation),
        )
        self.assert_reason(
            lease.LEASE_STALE_GENERATION,
            lambda: lease.release(self.directory, 'guarded', owner=first.owner,
                                  generation=first.generation + 1),
        )
        current = lease.status(self.directory, 'guarded')
        self.assertFalse(current.expired)
        self.assertEqual(current.owner, first.owner)
        self.path('guarded').write_text('{not json', encoding='utf-8')
        self.assert_reason(
            lease.LEASE_CORRUPT,
            lambda: lease.release(self.directory, 'guarded', owner=first.owner,
                                  generation=first.generation),
        )
        self.assertTrue(self.path('guarded').exists())

    def test_lease_file_is_atomic_owner_only_and_leaves_no_temporary(self):
        first = lease.acquire(self.directory, 'atomic', holder='first', ttl_seconds=30)
        path = self.path('atomic')
        info = os.lstat(path)
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode) & 0o077, 0)
        record = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(record['magic'], lease.MAGIC)
        self.assertEqual(record['version'], lease.VERSION)
        self.assertEqual(record['owner'], first.owner)
        self.assertEqual(record['generation'], first.generation)
        self.assertEqual(
            sorted(entry.name for entry in self.directory.iterdir()),
            ['atomic.lease', 'atomic.lease.lock'],
        )

    def test_symlink_foreign_and_malformed_lease_files_are_refused(self):
        path = self.path('unsafe')
        target = self.directory / 'target.json'
        now = time.time()
        target.write_text(json.dumps({
            'magic': lease.MAGIC,
            'version': lease.VERSION,
            'owner': 'not-the-owner',
            'generation': 1,
            'holder': 'target',
            'acquired_at': now,
            'expires_at': now + 3600,
        }), encoding='utf-8')
        target_before = target.read_bytes()
        path.symlink_to(target)
        self.assert_reason(
            lease.LEASE_FOREIGN,
            lambda: lease.acquire(self.directory, 'unsafe', holder='first', ttl_seconds=30),
        )
        self.assertTrue(path.is_symlink())
        self.assertEqual(target.read_bytes(), target_before)
        path.unlink()
        path.write_text('not json', encoding='utf-8')
        self.assert_reason(
            lease.LEASE_CORRUPT,
            lambda: lease.acquire(self.directory, 'unsafe', holder='first', ttl_seconds=30),
        )
        path.write_text(json.dumps({'magic': 'other-lease', 'version': lease.VERSION}),
                        encoding='utf-8')
        self.assert_reason(
            lease.LEASE_FOREIGN,
            lambda: lease.acquire(self.directory, 'unsafe', holder='first', ttl_seconds=30),
        )
        path.write_text(json.dumps({
            'magic': lease.MAGIC,
            'version': lease.VERSION,
            'owner': 'not-the-owner',
        }), encoding='utf-8')
        self.assert_reason(
            lease.LEASE_CORRUPT,
            lambda: lease.acquire(self.directory, 'unsafe', holder='first', ttl_seconds=30),
        )
        # Deeply nested JSON exhausts the decoder recursion limit rather than
        # raising the usual JSONDecodeError, and must still be refused as corrupt.
        nesting = '[' * (sys.getrecursionlimit() + 100)
        path.write_text(nesting, encoding='utf-8')
        self.assert_reason(
            lease.LEASE_CORRUPT,
            lambda: lease.acquire(self.directory, 'unsafe', holder='first', ttl_seconds=30),
        )

    def test_unrepresentable_numeric_fields_are_corrupt(self):
        for field in ('acquired_at', 'expires_at'):
            with self.subTest(field=field):
                name = 'huge-' + field.replace('_', '-')
                first = lease.acquire(self.directory, name, holder='first', ttl_seconds=30)
                self._corrupt_number(name, field, 10 ** 400)
                for operation in (
                        lambda: lease.status(self.directory, name),
                        lambda: lease.renew(self.directory, name, owner=first.owner,
                                            generation=first.generation, ttl_seconds=30),
                        lambda: lease.release(self.directory, name, owner=first.owner,
                                              generation=first.generation),
                        lambda: lease.acquire(self.directory, name, holder='second',
                                              ttl_seconds=30)):
                    self.assert_reason(lease.LEASE_CORRUPT, operation)

    def test_module_imports_only_the_standard_library(self):
        source = _SOURCE_PATH.read_text(encoding='utf-8')
        tree = ast.parse(source, filename='lease.py')
        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split('.')[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    roots.add(node.module.split('.')[0])
        allowed = {
            'contextlib', 'dataclasses', 'errno', 'fcntl', 'hmac', 'json',
            'math', 'os', 'secrets', 'stat', 'tempfile', 'time',
        }
        self.assertEqual(roots - allowed, set())
        self.assertNotIn('treeguard', roots)
        self.assertNotIn('llmtool', roots)

    def test_modules_do_not_change_bytecode_writing(self):
        needles = (
            'dont_write_' + 'bytecode',
            'PYTHONDONT' + 'WRITEBYTECODE',
            'pycache_' + 'prefix',
            'PYTHONPYCACHE' + 'PREFIX',
        )
        for target in (_SOURCE_PATH, Path(__file__)):
            source = target.read_text(encoding='utf-8')
            for needle in needles:
                self.assertNotIn(needle, source)

    def _run_python(self, arguments):
        return subprocess.run(
            [sys.executable] + arguments,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )

    def _copy_lease_fixture(self, directory):
        # Minimal fixture holding the two required files, never a repo clone.
        root = Path(directory)
        tests = root / 'tests'
        package = root / 'treeguard'
        tests.mkdir()
        package.mkdir()
        shutil.copyfile(Path(__file__), tests / 'test_lease.py')
        shutil.copyfile(_SOURCE_PATH, package / 'lease.py')
        return tests

    def test_supported_launch_writes_nothing_into_the_source_fixture(self):
        # Bytecode writing is disabled before discovery imports any module, so
        # importing this test module leaves the fixture's sources untouched.
        with tempfile.TemporaryDirectory(dir=_TEMP_DIR) as fixture:
            tests = self._copy_lease_fixture(fixture)
            root = Path(fixture)
            before = sorted(str(path.relative_to(root)) for path in root.rglob('*'))
            result = self._run_python([
                '-B', '-m', 'unittest', 'discover', '-s', str(tests), '-t', str(tests),
                '-k', 'test_test_directory_needs_no_package_marker',
            ])
            self.assertEqual(result.returncode, 0, result.stderr)
            after = sorted(str(path.relative_to(root)) for path in root.rglob('*'))
            self.assertEqual(after, before)

    def test_existing_valid_bytecode_cache_is_not_deleted_or_replaced(self):
        with tempfile.TemporaryDirectory(dir=_TEMP_DIR) as fixture:
            tests = self._copy_lease_fixture(fixture)
            cache = Path(py_compile.compile(str(tests / 'test_lease.py'), doraise=True))
            self.assertTrue(cache.is_file())
            contents = cache.read_bytes()
            modified = cache.stat().st_mtime_ns
            result = self._run_python([
                '-m', 'unittest', 'discover', '-s', str(tests), '-t', str(tests),
                '-k', 'no_test_matches_this_filter',
            ])
            # Python 3.12+ exits 5 when the filter selects no tests; discovery
            # still completed and imported the module, which is what we check.
            self.assertIn(result.returncode, (0, 5), result.stderr)
            self.assertTrue(cache.is_file())
            self.assertEqual(cache.read_bytes(), contents)
            self.assertEqual(cache.stat().st_mtime_ns, modified)

    def test_failed_discovery_keeps_cleanup_inside_its_own_temporary_directory(self):
        fixture = tempfile.mkdtemp(prefix='treeguard-lease-failure-', dir=_TEMP_DIR)
        try:
            root = Path(fixture)
            (root / 'test_failing.py').write_text(
                'import tempfile\n'
                'import unittest\n\n\n'
                'class FailingTests(unittest.TestCase):\n'
                '    def test_fails_after_creating_a_temporary_directory(self):\n'
                '        with tempfile.TemporaryDirectory() as scratch:\n'
                '            self.assertTrue(scratch)\n'
                '            self.fail("expected failure")\n',
                encoding='utf-8',
            )
            result = self._run_python([
                '-B', '-m', 'unittest', 'discover', '-s', str(root), '-t', str(root),
            ])
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(sorted(path.name for path in root.iterdir()),
                             ['test_failing.py'])
        finally:
            shutil.rmtree(fixture, ignore_errors=True)

    def test_module_is_imported_from_a_temporary_directory(self):
        workspace = Path(_WORKSPACE).resolve()
        module_file = Path(lease.__file__).resolve()
        self.assertTrue(module_file.is_relative_to(workspace))
        self.assertFalse(module_file.is_relative_to(Path(ROOT).resolve()))
        self.assertTrue(workspace.is_relative_to(
            Path(_TEMP_DIR or tempfile.gettempdir()).resolve()))
        self.assertNotEqual(workspace, Path.home())

    def test_test_directory_needs_no_package_marker(self):
        self.assertFalse((Path(__file__).resolve().parent / '__init__.py').exists())

    def test_workspace_is_not_the_source_tree_or_home(self):
        self.assertTrue(self.directory.is_dir())
        self.assertFalse(str(self.directory).startswith(str(ROOT)))
        self.assertNotEqual(self.directory, Path.home())


if __name__ == '__main__':
    unittest.main()

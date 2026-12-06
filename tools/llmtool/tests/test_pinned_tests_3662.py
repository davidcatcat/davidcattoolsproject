"""#3662: pinned-test discovery and exact-head admission tests."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import pinned_tests, read_scope_advice, remote_test

try:
    from tests import test_remote_test as remote_fixtures
except ImportError:
    import test_remote_test as remote_fixtures

BASE = '1' * 40
HEAD = '2' * 40
PR = 3662


class MemoryReader:
    """Pure in-memory two-revision repository reader for unit tests."""

    def __init__(self, base_files, head_files, changed=None):
        self._revs = {BASE: dict(base_files), HEAD: dict(head_files)}
        self._changed = changed

    def list_files(self, rev):
        return tuple(sorted(self._revs[rev]))

    def read_file(self, rev, path):
        return self._revs[rev].get(path)

    def changed_paths(self, base, head):
        if self._changed is not None:
            return tuple(self._changed)
        return tuple(sorted(set(self._revs[base]) | set(self._revs[head])))


class PinnedTestsDiscoveryTests(unittest.TestCase):
    def test_changed_function_type_value_and_identical_definitions(self):
        base = {
            'tools/llmtool/llmtool/__init__.py': '',
            'tools/llmtool/llmtool/sample.py': (
                'CONST_A = 1\n'
                'CONST_B = 2\n\n'
                'def fn_changed():\n    return 1\n\n'
                'def fn_same():\n    return 2\n\n'
                'class TypeChanged:\n    X = 1\n\n'
                'class TypeSame:\n    Y = 2\n'
            ),
            'tools/llmtool/tests/test_fn.py': (
                'import unittest\nfrom llmtool.sample import fn_changed\n'
            ),
            'tools/llmtool/tests/test_val.py': (
                'import unittest\nimport llmtool.sample as s\n'
                'class T(unittest.TestCase):\n'
                '    def test_v(self): return s.CONST_A\n'
            ),
            'tools/llmtool/tests/test_type.py': (
                'import unittest\nfrom llmtool.sample import TypeChanged\n'
            ),
            'tools/llmtool/tests/test_unchanged.py': (
                'import unittest\n'
                'from llmtool.sample import CONST_B, fn_same, TypeSame\n'
            ),
        }
        head = dict(base)
        head['tools/llmtool/llmtool/sample.py'] = (
            'CONST_A = 99\n'
            'CONST_B = 2\n\n'
            '# shifted comment\n\n'
            'def fn_changed():\n    return 42\n\n'
            'def fn_same():\n    return 2\n\n'
            'class TypeChanged:\n    X = 2\n\n'
            'class TypeSame:\n    Y = 2\n'
        )
        result = pinned_tests.find_pinned_tests(MemoryReader(base, head), BASE, HEAD)
        self.assertTrue(result.complete)
        self.assertIsNone(result.code)
        self.assertEqual(result.modules, ('test_fn', 'test_type', 'test_val'))

    def test_added_and_removed_names(self):
        base = {
            'tools/llmtool/llmtool/__init__.py': '',
            'tools/llmtool/llmtool/sample.py': (
                'def removed_fn():\n    return 1\n'
            ),
            'tools/llmtool/tests/test_removed_ref.py': (
                'from llmtool.sample import removed_fn\n'
            ),
            'tools/llmtool/tests/test_added_ref.py': (
                'from llmtool.sample import added_fn\n'
            ),
        }
        head = dict(base)
        head['tools/llmtool/llmtool/sample.py'] = (
            'def added_fn():\n    return 2\n'
        )
        result = pinned_tests.find_pinned_tests(MemoryReader(base, head), BASE, HEAD)
        self.assertTrue(result.complete)
        self.assertEqual(result.modules, ('test_added_ref', 'test_removed_ref'))

    def test_f1_method_matching_binds_to_type_or_instance_only(self):
        base = {
            'tools/llmtool/llmtool/__init__.py': '',
            'tools/llmtool/llmtool/widget.py': (
                'class Widget:\n'
                '    def render(self):\n        return "old"\n'
                '    def untouched(self):\n        return "same"\n'
            ),
            'tools/llmtool/tests/test_unrelated_obj.py': (
                'import unittest\n'
                'from llmtool.widget import Widget\n\n'
                'class Other:\n'
                '    def render(self):\n        return "other"\n\n'
                'class UnrelatedTests(unittest.TestCase):\n'
                '    def test_other(self):\n'
                '        other = Other()\n'
                '        self.assertEqual(other.render(), "other")\n'
            ),
            'tools/llmtool/tests/test_untouched_method.py': (
                'import unittest\n'
                'from llmtool.widget import Widget\n\n'
                'class UntouchedTests(unittest.TestCase):\n'
                '    def test_same(self):\n'
                '        w = Widget()\n'
                '        self.assertEqual(w.untouched(), "same")\n'
            ),
            'tools/llmtool/tests/test_instance_call.py': (
                'import unittest\n'
                'from llmtool.widget import Widget\n\n'
                'class InstanceTests(unittest.TestCase):\n'
                '    def setUp(self):\n'
                '        self.w = Widget()\n'
                '    def test_render(self):\n'
                '        self.assertEqual(self.w.render(), "new")\n'
            ),
            'tools/llmtool/tests/test_type_call.py': (
                'import unittest\n'
                'from llmtool.widget import Widget\n\n'
                'class TypeTests(unittest.TestCase):\n'
                '    def test_render(self):\n'
                '        Widget.render(None)\n'
            ),
        }
        head = dict(base)
        head['tools/llmtool/llmtool/widget.py'] = (
            'class Widget:\n'
            '    def render(self):\n        return "new"\n'
            '    def untouched(self):\n        return "same"\n'
        )
        result = pinned_tests.find_pinned_tests(MemoryReader(base, head), BASE, HEAD)
        self.assertTrue(result.complete)
        self.assertEqual(result.modules, ('test_instance_call', 'test_type_call'))

    def test_unparseable_production_module_yields_incomplete(self):
        base = {
            'tools/llmtool/llmtool/__init__.py': '',
            'tools/llmtool/llmtool/broken.py': 'def ok():\n    return 1\n',
            'tools/llmtool/tests/test_ok.py': 'from llmtool.broken import ok\n',
        }
        head = dict(base)
        head['tools/llmtool/llmtool/broken.py'] = 'def ok(:\n'
        result = pinned_tests.find_pinned_tests(MemoryReader(base, head), BASE, HEAD)
        self.assertFalse(result.complete)
        self.assertEqual(result.code, pinned_tests.PINNED_TESTS_INCOMPLETE)

    def test_f2_unparseable_result_head_test_yields_incomplete(self):
        base = {
            'tools/llmtool/llmtool/__init__.py': '',
            'tools/llmtool/llmtool/mod.py': 'VAL = 1\n',
            'tools/llmtool/tests/test_bad_syntax.py': 'from llmtool.mod import VAL\n',
        }
        head = dict(base)
        head['tools/llmtool/llmtool/mod.py'] = 'VAL = 2\n'
        head['tools/llmtool/tests/test_bad_syntax.py'] = 'def broken(:\n'
        result = pinned_tests.find_pinned_tests(MemoryReader(base, head), BASE, HEAD)
        self.assertFalse(result.complete)
        self.assertEqual(result.code, pinned_tests.PINNED_TESTS_INCOMPLETE)

    def test_only_head_unittest_modules_are_admitted(self):
        base = {
            'tools/llmtool/llmtool/__init__.py': '',
            'tools/llmtool/llmtool/mod.py': 'VAL = 1\n',
            'tools/llmtool/tests/test_removed.py': 'from llmtool.mod import VAL\n',
            'scripts/test_script_pin.py': 'from llmtool.mod import VAL\n',
            'outside/test_outside.py': 'from llmtool.mod import VAL\n',
        }
        head = {
            'tools/llmtool/llmtool/__init__.py': '',
            'tools/llmtool/llmtool/mod.py': 'VAL = 2\n',
            'scripts/test_script_pin.py': 'from llmtool.mod import VAL\n',
            'outside/test_outside.py': 'from llmtool.mod import VAL\n',
            'tools/llmtool/tests/test_present.py': 'from llmtool.mod import VAL\n',
        }
        result = pinned_tests.find_pinned_tests(MemoryReader(base, head), BASE, HEAD)
        self.assertTrue(result.complete)
        self.assertEqual(result.modules, ('test_present',))

    def test_f3_deadline_and_per_git_command_remaining_timeout(self):
        timeouts = []
        clock = [100.0]

        def fake_monotonic():
            return clock[0]

        def fake_run(argv, **kwargs):
            timeouts.append(kwargs.get('timeout'))
            clock[0] += 1.0
            if 'ls-tree' in argv:
                return SimpleNamespace(
                    returncode=0,
                    stdout=b'tools/llmtool/llmtool/__init__.py\x00'
                           b'tools/llmtool/llmtool/mod.py\x00'
                           b'tools/llmtool/tests/test_pin.py\x00',
                )
            if 'diff' in argv:
                return SimpleNamespace(
                    returncode=0,
                    stdout=b'tools/llmtool/llmtool/mod.py\x00',
                )
            return SimpleNamespace(returncode=0, stdout=b'VAL = 1\n')

        deadline = 100.0 + read_scope_advice.PRECISE_SEARCH_MAX_SECONDS
        reader = pinned_tests.GitRepoReader(
            '/repo',
            deadline=deadline,
            monotonic=fake_monotonic,
            runner=fake_run,
        )
        result = pinned_tests.find_pinned_tests(
            reader, BASE, HEAD, deadline=deadline, monotonic=fake_monotonic)
        self.assertTrue(result.complete)
        self.assertGreater(len(timeouts), 0)
        # First call gets full remaining (15.0 < 20), subsequent calls strictly shrink.
        self.assertEqual(timeouts[0], read_scope_advice.PRECISE_SEARCH_MAX_SECONDS)
        for earlier, later in zip(timeouts, timeouts[1:]):
            self.assertLess(later, earlier)

    def test_reaching_deadline_yields_incomplete(self):
        clock = [10.0]

        def fake_monotonic():
            val = clock[0]
            clock[0] += 20.0
            return val

        base = {
            'tools/llmtool/llmtool/__init__.py': '',
            'tools/llmtool/llmtool/mod.py': 'VAL = 1\n',
            'tools/llmtool/tests/test_pin.py': 'from llmtool.mod import VAL\n',
        }
        head = dict(base)
        head['tools/llmtool/llmtool/mod.py'] = 'VAL = 2\n'
        result = pinned_tests.find_pinned_tests(
            MemoryReader(base, head), BASE, HEAD, monotonic=fake_monotonic)
        self.assertFalse(result.complete)
        self.assertEqual(result.code, pinned_tests.PINNED_TESTS_INCOMPLETE)


class ExactHeadPinnedAdmissionReplayTests(unittest.TestCase):
    def test_exact_head_test_admits_pinned_test_outside_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / 'tools' / 'llmtool' / 'llmtool'
            tests_dir = root / 'tools' / 'llmtool' / 'tests'
            pkg.mkdir(parents=True)
            tests_dir.mkdir(parents=True)
            (pkg / '__init__.py').write_text('', encoding='utf-8')
            (pkg / 'calc.py').write_text('def add_one(x):\n    return x + 1\n', encoding='utf-8')
            (tests_dir / 'test_declared_3662.py').write_text(
                'import unittest\nclass DeclaredTests(unittest.TestCase):\n'
                '    def test_ok(self): pass\n', encoding='utf-8')
            (tests_dir / 'test_pinned_outside_3662.py').write_text(
                'import unittest\nfrom llmtool.calc import add_one\n'
                'class PinnedTests(unittest.TestCase):\n'
                '    def test_add(self): self.assertEqual(add_one(1), 2)\n', encoding='utf-8')

            env = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.com',
                   'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.com'}
            subprocess.run(['git', 'init'], cwd=root, check=True, capture_output=True)
            subprocess.run(['git', 'add', '.'], cwd=root, check=True, capture_output=True)
            subprocess.run(['git', 'commit', '-m', 'base'], cwd=root, env=env,
                           check=True, capture_output=True)
            base_sha = subprocess.check_output(
                ['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()

            (pkg / 'calc.py').write_text('def add_one(x):\n    return x + 2\n', encoding='utf-8')
            subprocess.run(['git', 'add', '.'], cwd=root, check=True, capture_output=True)
            subprocess.run(['git', 'commit', '-m', 'head'], cwd=root, env=env,
                           check=True, capture_output=True)
            head_sha = subprocess.check_output(
                ['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()

            cfg = root / 'remote-test.json'
            cfg.write_text(json.dumps({
                'host': 'ec2.example.org', 'user': 'runner',
                'repo_path': '/home/runner/project', 'python': '/usr/bin/python3',
            }), encoding='utf-8')
            cfg.chmod(0o600)

            store = remote_fixtures.Store()
            store.task['completion']['evidence']['result']['result_head'] = head_sha
            store.task['developer']['read_paths'] = [
                'tools/llmtool/tests/test_declared_3662.py',
            ]
            store.task['developer']['write_paths'] = ['tools/llmtool/llmtool/calc.py']
            store.task['developer']['direct_result_callback']['evidence']['result']['result_head'] = head_sha

            executed = []

            def transport(argv, _script, _timeout):
                modules = argv[14:]
                executed.append(modules)
                receipt = {
                    'result': 'PASS', 'exit_code': 0, 'source_sha': head_sha,
                    'tree': 'c' * 40, 'fetch_head': head_sha, 'modules': list(modules),
                    'identity': {'uid': 65534},
                    'started_at': '2026-12-06T00:00:00Z', 'ended_at': '2026-12-06T00:00:01Z',
                    'elapsed_s': 1.0, 'ran_total': len(modules),
                    'final': ['OK'] * len(modules), 'failures': [],
                    'log_bytes': 0, 'log_sha256': 'd' * 64,
                    'remote_log_path': '/tmp/llmtool-remote-log.Abc123/remote-test.log',
                    'module_results': [
                        {'module': m, 'ran': 1, 'skipped': 0, 'final': 'OK'}
                        for m in modules
                    ],
                }
                return SimpleNamespace(
                    stdout=json.dumps(receipt, separators=(',', ':')).encode(),
                    stderr=b'', returncode=0,
                )

            def github_get(path):
                if path == f'pulls/{PR}':
                    return {
                        'number': PR,
                        'base': {'sha': base_sha},
                        'head': {'sha': head_sha},
                        'state': 'open', 'merged': False, 'changed_files': 1,
                    }
                if path.startswith(f'pulls/{PR}/files?per_page='):
                    return [{'filename': 'tools/llmtool/llmtool/calc.py', 'status': 'modified'}]
                return []

            with patch.object(remote_test, '_REPO_ROOT', root), \
                    patch.object(remote_test, 'read_d6_registration',
                                 return_value=SimpleNamespace(result_sha=head_sha)), \
                    patch.object(remote_test, '_github_get', github_get):
                res = remote_test.run_remote_test(
                    store.task['task_id'], executor_task='d6-task', sha=head_sha,
                    ref=f'refs/pull/{PR}/head', pr=PR, store=store,
                    config_path=cfg, transport=transport)

            self.assertEqual(res['result'], 'PASS')
            self.assertEqual(executed, [['test_declared_3662', 'test_pinned_outside_3662']])
            self.assertEqual(res['modules'], ['test_declared_3662', 'test_pinned_outside_3662'])


if __name__ == '__main__':
    unittest.main()

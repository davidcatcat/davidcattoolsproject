"""#3662: pinned-test discovery and exact-head test admission."""

import base64
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import pinned_tests, read_scope_advice, remote_test
from llmtool.test_profile import TestProfile

try:
    from tests import test_remote_test as remote_fixtures
except ImportError:
    import test_remote_test as remote_fixtures


BASE_SHA = '0' * 40
HEAD_SHA = 'a' * 40
PR = 425

PROFILE = TestProfile((
    (re.compile(r'tools/llmtool/tests/test_[A-Za-z0-9_]+\.py\Z'), 'unittest'),
    (re.compile(r'scripts/test_[A-Za-z0-9_]+\.py\Z'), 'script'),
))


class PinnedTestDiscoveryTests(unittest.TestCase):
    def _run(self, base_files, head_files, *, profile=PROFILE, clock=None, timeout_seconds=None):
        reader = pinned_tests.DictRepoReader({BASE_SHA: base_files, HEAD_SHA: head_files})
        kwargs = {'reader': reader, 'profile': profile}
        if clock is not None:
            kwargs['clock'] = clock
        if timeout_seconds is not None:
            kwargs['timeout_seconds'] = timeout_seconds
        return pinned_tests.pinned_test_modules(BASE_SHA, HEAD_SHA, **kwargs)

    def test_changed_function_method_type_and_value_return_exact_referencing_tests(self):
        base_prod = (
            'CONST_VAL = 1\n'
            'UNCHANGED_VAL = 99\n\n'
            'def unchanged_fn(x):\n'
            '    return x + 1\n\n'
            'def changed_fn(x):\n'
            '    return x * 2\n\n'
            'class ChangedType:\n'
            '    ATTR = 1\n'
            '    def unchanged_method(self):\n'
            '        return 1\n'
            '    def changed_method(self):\n'
            '        return 2\n'
        )
        head_prod = (
            '# leading comment shifts line numbers\n'
            'CONST_VAL = 2\n'
            'UNCHANGED_VAL = 99\n\n'
            'def unchanged_fn(x):\n'
            '    return x + 1\n\n'
            'def changed_fn(x):\n'
            '    return x * 3\n\n'
            'class ChangedType(object):\n'
            '    ATTR = 1\n'
            '    def unchanged_method(self):\n'
            '        return 1\n'
            '    def changed_method(self):\n'
            '        return 4\n'
        )
        tests = {
            'tools/llmtool/tests/test_fn.py': 'from prod import changed_fn\nchanged_fn(1)\n',
            'tools/llmtool/tests/test_method.py': 'obj.changed_method()\n',
            'tools/llmtool/tests/test_type.py': 'from prod import ChangedType\nChangedType()\n',
            'tools/llmtool/tests/test_val.py': 'from prod import CONST_VAL\nx = CONST_VAL\n',
            'tools/llmtool/tests/test_unchanged.py': (
                'from prod import unchanged_fn, UNCHANGED_VAL\n'
                'unchanged_fn(UNCHANGED_VAL)\n'
                'obj.unchanged_method()\n'
            ),
        }
        base_files = {'tools/llmtool/llmtool/prod.py': base_prod, **tests}
        head_files = {'tools/llmtool/llmtool/prod.py': head_prod, **tests}

        res = self._run(base_files, head_files)
        self.assertTrue(res.complete)
        self.assertIsNone(res.incomplete_code)
        self.assertEqual(res.modules, ('test_fn', 'test_method', 'test_type', 'test_val'))
        self.assertEqual(
            res.paths,
            (
                'tools/llmtool/tests/test_fn.py',
                'tools/llmtool/tests/test_method.py',
                'tools/llmtool/tests/test_type.py',
                'tools/llmtool/tests/test_val.py',
            ),
        )

    def test_identical_definitions_shifted_by_whitespace_return_nothing(self):
        base_prod = 'def stable():\n    return 1\n'
        head_prod = '\n\n# comment\ndef stable():\n    return 1\n'
        tests = {'tools/llmtool/tests/test_stable.py': 'stable()\n'}
        res = self._run(
            {'tools/llmtool/llmtool/prod.py': base_prod, **tests},
            {'tools/llmtool/llmtool/prod.py': head_prod, **tests},
        )
        self.assertTrue(res.complete)
        self.assertEqual(res.modules, ())
        self.assertEqual(res.paths, ())

    def test_added_and_removed_names_are_handled(self):
        base_prod = 'def old_fn():\n    return 1\n'
        head_prod = 'def new_fn():\n    return 2\n'
        tests = {
            'tools/llmtool/tests/test_old.py': 'old_fn()\n',
            'tools/llmtool/tests/test_new.py': 'new_fn()\n',
        }
        res = self._run(
            {'tools/llmtool/llmtool/prod.py': base_prod, **tests},
            {'tools/llmtool/llmtool/prod.py': head_prod, **tests},
        )
        self.assertTrue(res.complete)
        self.assertEqual(res.modules, ('test_new', 'test_old'))

    def test_unparseable_production_module_yields_incomplete_mark(self):
        base_files = {
            'tools/llmtool/llmtool/good.py': 'def ok():\n    return 1\n',
            'tools/llmtool/llmtool/bad.py': 'def broken():\n    return 1\n',
            'tools/llmtool/tests/test_ok.py': 'ok()\n',
        }
        head_files = {
            'tools/llmtool/llmtool/good.py': 'def ok():\n    return 2\n',
            'tools/llmtool/llmtool/bad.py': 'def broken(:\n    pass\n',
            'tools/llmtool/tests/test_ok.py': 'ok()\n',
        }
        res = self._run(base_files, head_files)
        self.assertFalse(res.complete)
        self.assertEqual(res.incomplete_code, pinned_tests.PINNED_TESTS_INCOMPLETE)
        self.assertEqual(res.modules, ())
        self.assertEqual(res.paths, ())

    def test_deadline_uses_read_scope_advice_constant_and_marks_incomplete(self):
        self.assertEqual(
            pinned_tests.DEFAULT_SEARCH_DEADLINE_SECONDS,
            read_scope_advice.PRECISE_SEARCH_MAX_SECONDS,
        )
        ticks = iter([0.0, 1.0, read_scope_advice.PRECISE_SEARCH_MAX_SECONDS + 1.0])
        base_files = {
            'tools/llmtool/llmtool/prod.py': 'def f():\n    return 1\n',
            'tools/llmtool/tests/test_f.py': 'f()\n',
        }
        head_files = {
            'tools/llmtool/llmtool/prod.py': 'def f():\n    return 2\n',
            'tools/llmtool/tests/test_f.py': 'f()\n',
        }
        res = self._run(base_files, head_files, clock=lambda: next(ticks))
        self.assertFalse(res.complete)
        self.assertEqual(res.incomplete_code, pinned_tests.PINNED_TESTS_INCOMPLETE)
        self.assertEqual(res.modules, ())

    def test_only_present_unittest_profile_paths_are_admitted_and_unbounded(self):
        base_files = {'tools/llmtool/llmtool/prod.py': 'def target():\n    return 1\n'}
        head_files = {'tools/llmtool/llmtool/prod.py': 'def target():\n    return 2\n'}
        # 20 pinned test modules (> 16): none may be silently dropped.
        expected = []
        for idx in range(20):
            stem = f'test_pin_{idx:02d}'
            expected.append(stem)
            path = f'tools/llmtool/tests/{stem}.py'
            base_files[path] = 'target()\n'
            head_files[path] = 'target()\n'
        # Removed test module at head must not be admitted.
        base_files['tools/llmtool/tests/test_removed_at_head.py'] = 'target()\n'
        # Script and non-test paths must never be admitted.
        head_files['scripts/test_script_pin.py'] = 'target()\n'
        head_files['docs/test_outside_dir.py'] = 'target()\n'
        head_files['tools/llmtool/llmtool/other_prod.py'] = 'target()\n'

        res = self._run(base_files, head_files)
        self.assertTrue(res.complete)
        self.assertEqual(res.modules, tuple(sorted(expected)))


class ExactHeadPinnedAdmissionReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name) / 'remote-test.json'
        self.config.write_text(json.dumps({
            'host': 'ec2.example.org',
            'user': 'runner',
            'repo_path': '/home/runner/project',
            'python': '/usr/bin/python3',
        }))
        self.config.chmod(0o600)
        self.store = remote_fixtures.Store()
        # Task only declares test_declared_3662 and edits prod.py; test_pinned_3662 sits outside.
        self.store.task['developer']['read_paths'] = [
            'tools/llmtool/tests/test_declared_3662.py',
        ]
        self.store.task['developer']['write_paths'] = [
            'tools/llmtool/llmtool/prod.py',
        ]
        self.executed = []

    def _receipt_bytes(self, modules):
        return json.dumps({
            'result': 'PASS',
            'exit_code': 0,
            'source_sha': HEAD_SHA,
            'tree': 'c' * 40,
            'fetch_head': HEAD_SHA,
            'modules': list(modules),
            'identity': {'uid': 65534},
            'started_at': '2026-12-06T00:00:00Z',
            'ended_at': '2026-12-06T00:00:01Z',
            'elapsed_s': 1.0,
            'ran_total': len(modules),
            'final': ['OK'] * len(modules),
            'failures': [],
            'log_bytes': 0,
            'log_sha256': 'd' * 64,
            'remote_log_path': '/tmp/llmtool-remote-log.Abc123/remote-test.log',
            'module_results': [
                {'module': m, 'ran': 1, 'skipped': 0, 'final': 'OK'}
                for m in modules
            ],
        }, separators=(',', ':')).encode()

    def test_replay_admits_pinned_test_outside_task_and_keeps_receipt_shape(self):
        revisions = {
            BASE_SHA: {
                'tools/llmtool/llmtool/prod.py': 'def compute():\n    return 1\n',
                'tools/llmtool/tests/test_declared_3662.py': 'def test_ok():\n    pass\n',
                'tools/llmtool/tests/test_pinned_3662.py': (
                    'from llmtool.prod import compute\nassert compute() == 1\n'
                ),
            },
            HEAD_SHA: {
                'tools/llmtool/llmtool/prod.py': 'def compute():\n    return 2\n',
                'tools/llmtool/tests/test_declared_3662.py': 'def test_ok():\n    pass\n',
                'tools/llmtool/tests/test_pinned_3662.py': (
                    'from llmtool.prod import compute\nassert compute() == 1\n'
                ),
                'docs/test_not_a_test.py': 'compute()\n',
            },
        }

        def github_get(path):
            if path == f'pulls/{PR}':
                return {
                    'number': PR,
                    'base': {'sha': BASE_SHA},
                    'head': {'sha': HEAD_SHA},
                    'state': 'open',
                    'merged': False,
                    'changed_files': 1,
                }
            if path.startswith(f'pulls/{PR}/files?per_page='):
                return [{'filename': 'tools/llmtool/llmtool/prod.py', 'status': 'modified'}]
            if path == f'git/trees/{HEAD_SHA}?recursive=1':
                return {
                    'truncated': False,
                    'tree': [
                        {'path': p, 'type': 'blob'}
                        for p in sorted(revisions[HEAD_SHA])
                    ],
                }
            if path.startswith('contents/') and '?ref=' in path:
                file_path, rev = path[len('contents/'):].split('?ref=', 1)
                text = revisions.get(rev, {}).get(file_path)
                if text is None:
                    return {}
                return {
                    'encoding': 'base64',
                    'content': base64.b64encode(text.encode('utf-8')).decode('ascii'),
                }
            return []

        def transport(argv, _script, _timeout):
            modules = argv[14:]
            self.executed.append(modules)
            return SimpleNamespace(
                stdout=self._receipt_bytes(modules),
                stderr=b'',
                returncode=0,
            )

        with patch.object(remote_test, 'read_d6_registration',
                          return_value=SimpleNamespace(result_sha=HEAD_SHA)), \
                patch.object(remote_test, '_github_get', side_effect=github_get), \
                patch.object(remote_test, '_fresh_pr_head', return_value=HEAD_SHA):
            result = remote_test.run_remote_test(
                self.store.task['task_id'],
                executor_task='d6-task',
                sha=HEAD_SHA,
                ref=f'refs/pull/{PR}/head',
                pr=PR,
                store=self.store,
                config_path=self.config,
                transport=transport,
            )

        self.assertEqual(result['result'], 'PASS')
        self.assertEqual(self.executed, [['test_declared_3662', 'test_pinned_3662']])
        self.assertEqual(result['modules'], ['test_declared_3662', 'test_pinned_3662'])
        self.assertNotIn('docs/test_not_a_test.py', result['modules'])


if __name__ == '__main__':
    unittest.main()

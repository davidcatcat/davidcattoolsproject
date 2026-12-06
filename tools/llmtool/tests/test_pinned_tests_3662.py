"""#3662: tests for pinned-test discovery and exact-head admission."""

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import pinned_tests, read_scope_advice, remote_test, test_profile
from llmtool.test_profile import TestProfile

try:
    from tests import test_remote_test as remote_fixtures
except ImportError:
    import test_remote_test as remote_fixtures


class MappingReader:
    """In-memory two-revision repository reader for pure unit tests."""

    def __init__(self, revisions):
        self.revisions = revisions

    def list_files(self, rev):
        return sorted(self.revisions[rev])

    def read_file(self, rev, path):
        return self.revisions[rev].get(path)


class FindPinnedTestsTests(unittest.TestCase):
    BASE = '1' * 40
    HEAD = '2' * 40

    def _run(self, base_files, head_files, *, profile=None, deadline=None, now=None):
        reader = MappingReader({self.BASE: base_files, self.HEAD: head_files})
        return pinned_tests.find_pinned_tests(
            self.BASE,
            self.HEAD,
            reader,
            profile=profile,
            deadline=deadline,
            now=now,
        )

    def test_changed_function_method_type_and_value_return_exact_tests(self):
        base_prod = (
            'CONST_CHANGED = 1\n'
            'CONST_SAME = 10\n\n'
            'def unchanged_fn():\n'
            '    return 1\n\n'
            'def changed_fn():\n'
            '    return 1\n\n'
            'class Widget:\n'
            '    def unchanged_method(self):\n'
            '        return 1\n'
            '    def changed_method(self):\n'
            '        return 1\n\n'
            'class BaseType:\n'
            '    pass\n\n'
            'class DerivedType(BaseType):\n'
            '    pass\n'
        )
        head_prod = (
            '# shifted line numbers and comment\n'
            'CONST_CHANGED = 2\n'
            'CONST_SAME = 10\n\n'
            'def unchanged_fn():\n'
            '    return 1\n\n'
            'def changed_fn():\n'
            '    return 2\n\n'
            'class Widget:\n'
            '    def unchanged_method(self):\n'
            '        return 1\n'
            '    def changed_method(self):\n'
            '        return 2\n\n'
            'class BaseType:\n'
            '    pass\n\n'
            'class DerivedType:\n'
            '    pass\n'
        )
        tests = {
            'tools/llmtool/tests/test_fn.py': (
                'from llmtool.prod import changed_fn\n'
                'def test_a():\n    changed_fn()\n'
            ),
            'tools/llmtool/tests/test_method.py': (
                'from llmtool.prod import Widget\n'
                'def test_b():\n    Widget().changed_method()\n'
            ),
            'tools/llmtool/tests/test_type.py': (
                'from llmtool.prod import DerivedType\n'
                'def test_c():\n    DerivedType()\n'
            ),
            'tools/llmtool/tests/test_val.py': (
                'from llmtool.prod import CONST_CHANGED\n'
                'def test_d():\n    return CONST_CHANGED\n'
            ),
            'tools/llmtool/tests/test_unchanged.py': (
                'from llmtool.prod import CONST_SAME, Widget, unchanged_fn\n'
                'def test_e():\n'
                '    unchanged_fn()\n'
                '    Widget().unchanged_method()\n'
                '    return CONST_SAME\n'
            ),
        }
        base_files = {'tools/llmtool/llmtool/prod.py': base_prod, **tests}
        head_files = {'tools/llmtool/llmtool/prod.py': head_prod, **tests}

        result = self._run(base_files, head_files)
        self.assertTrue(result.complete)
        self.assertIsNone(result.code)
        self.assertEqual(
            result.modules,
            ('test_fn', 'test_method', 'test_type', 'test_val'),
        )

    def test_identical_definitions_return_nothing(self):
        base_prod = 'VAL = 1\ndef fn():\n    return VAL\n'
        head_prod = '# comment only\n\nVAL = 1\n\ndef fn():\n    return VAL\n'
        tests = {
            'tools/llmtool/tests/test_fn.py': (
                'from llmtool.prod import fn\n'
                'def test_a():\n    fn()\n'
            ),
        }
        result = self._run(
            {'tools/llmtool/llmtool/prod.py': base_prod, **tests},
            {'tools/llmtool/llmtool/prod.py': head_prod, **tests},
        )
        self.assertTrue(result.complete)
        self.assertIsNone(result.code)
        self.assertEqual(result.modules, ())

    def test_added_and_removed_names_are_handled(self):
        base_prod = 'def removed_fn():\n    return 1\n'
        head_prod = 'def added_fn():\n    return 2\n'
        tests = {
            'tools/llmtool/tests/test_uses_removed.py': (
                'from llmtool.prod import removed_fn\n'
                'def test_r():\n    removed_fn()\n'
            ),
            'tools/llmtool/tests/test_uses_added.py': (
                'from llmtool.prod import added_fn\n'
                'def test_a():\n    added_fn()\n'
            ),
        }
        result = self._run(
            {'tools/llmtool/llmtool/prod.py': base_prod, **tests},
            {'tools/llmtool/llmtool/prod.py': head_prod, **tests},
        )
        self.assertTrue(result.complete)
        self.assertEqual(result.modules, ('test_uses_added', 'test_uses_removed'))

    def test_unparseable_changed_production_module_returns_incomplete_without_partial(self):
        base_files = {
            'tools/llmtool/llmtool/good.py': 'def good_fn():\n    return 1\n',
            'tools/llmtool/llmtool/bad.py': 'def bad_fn():\n    return 1\n',
            'tools/llmtool/tests/test_good.py': (
                'from llmtool.good import good_fn\n'
                'def test_g():\n    good_fn()\n'
            ),
        }
        head_files = {
            'tools/llmtool/llmtool/good.py': 'def good_fn():\n    return 2\n',
            'tools/llmtool/llmtool/bad.py': 'def bad_fn(:\n    return 2\n',
            'tools/llmtool/tests/test_good.py': (
                'from llmtool.good import good_fn\n'
                'def test_g():\n    good_fn()\n'
            ),
        }
        result = self._run(base_files, head_files)
        self.assertFalse(result.complete)
        self.assertEqual(result.code, pinned_tests.PINNED_TESTS_INCOMPLETE)
        self.assertEqual(result.modules, ())
        self.assertEqual(result.paths, ())

    def test_deadline_uses_read_scope_advice_constant_and_marks_incomplete(self):
        self.assertEqual(
            pinned_tests.DEFAULT_SEARCH_DEADLINE_SECONDS,
            read_scope_advice.PRECISE_SEARCH_MAX_SECONDS,
        )
        ticks = iter([0.0, 5.0, 16.0])
        result = self._run(
            {
                'tools/llmtool/llmtool/prod.py': 'def fn():\n    return 1\n',
                'tools/llmtool/tests/test_fn.py': (
                    'from llmtool.prod import fn\n'
                    'def test_f():\n    fn()\n'
                ),
            },
            {
                'tools/llmtool/llmtool/prod.py': 'def fn():\n    return 2\n',
                'tools/llmtool/tests/test_fn.py': (
                    'from llmtool.prod import fn\n'
                    'def test_f():\n    fn()\n'
                ),
            },
            now=lambda: next(ticks, 16.0),
        )
        self.assertFalse(result.complete)
        self.assertEqual(result.code, pinned_tests.PINNED_TESTS_INCOMPLETE)
        self.assertEqual(result.modules, ())

    def test_only_result_head_unittest_paths_are_admitted(self):
        base_files = {
            'tools/llmtool/llmtool/prod.py': 'def fn():\n    return 1\n',
            'tools/llmtool/tests/test_removed_at_head.py': (
                'from llmtool.prod import fn\n'
                'def test_old():\n    fn()\n'
            ),
            'tools/llmtool/tests/test_present.py': (
                'from llmtool.prod import fn\n'
                'def test_new():\n    fn()\n'
            ),
            'scripts/test_script_3662.py': 'from llmtool.prod import fn\ndef test_s():\n    fn()\n',
            'docs/test_doc_3662.py': 'from llmtool.prod import fn\nfn()\n',
            'tools/llmtool/llmtool/helper_3662.py': 'from llmtool.prod import fn\nfn()\n',
        }
        head_files = {
            'tools/llmtool/llmtool/prod.py': 'def fn():\n    return 2\n',
            'tools/llmtool/tests/test_present.py': (
                'from llmtool.prod import fn\n'
                'def test_new():\n    fn()\n'
            ),
            'scripts/test_script_3662.py': 'from llmtool.prod import fn\ndef test_s():\n    fn()\n',
            'docs/test_doc_3662.py': 'from llmtool.prod import fn\nfn()\n',
            'tools/llmtool/llmtool/helper_3662.py': 'from llmtool.prod import fn\nfn()\n',
        }
        result = self._run(base_files, head_files)
        self.assertTrue(result.complete)
        self.assertEqual(result.modules, ('test_present',))
        self.assertEqual(result.paths, ('tools/llmtool/tests/test_present.py',))

        custom = TestProfile(((re.compile(r'custom/tests/test_[a-z0-9_]+\.py\Z'), 'unittest'),))
        custom_result = self._run(
            {'custom/prod.py': 'def fn():\n    return 1\n'},
            {
                'custom/prod.py': 'def fn():\n    return 2\n',
                'custom/tests/test_custom_3662.py': 'from custom.prod import fn\nfn()\n',
                'tools/llmtool/tests/test_present.py': 'from custom.prod import fn\nfn()\n',
            },
            profile=custom,
        )
        self.assertTrue(custom_result.complete)
        self.assertEqual(custom_result.modules, ('test_custom_3662',))

    def test_no_count_cap_on_changed_names_or_tests(self):
        count = 25
        base_prod = '\n'.join(f'def fn_{i}():\n    return {i}' for i in range(count)) + '\n'
        head_prod = '\n'.join(f'def fn_{i}():\n    return {i + 1}' for i in range(count)) + '\n'
        tests = {
            f'tools/llmtool/tests/test_m_{i:02d}.py': (
                f'from llmtool.prod import fn_{i}\n'
                f'def test_x():\n    fn_{i}()\n'
            )
            for i in range(count)
        }
        result = self._run(
            {'tools/llmtool/llmtool/prod.py': base_prod, **tests},
            {'tools/llmtool/llmtool/prod.py': head_prod, **tests},
        )
        self.assertTrue(result.complete)
        self.assertEqual(len(result.modules), count)

    def test_module_level_subscript_attribute_if_and_with_mutations_detected(self):
        base_prod = (
            'CONFIG = {"a": 1}\n'
            'CONFIG["a"] = 1\n'
            'FLAG_A = True\n'
            'FLAG_B = False\n'
            'if FLAG_A:\n'
            '    COND_VAL = 1\n'
            'ITEMS = []\n'
            'ITEMS.append(1)\n'
        )
        head_prod = (
            'CONFIG = {"a": 1}\n'
            'CONFIG["a"] = 2\n'
            'FLAG_A = True\n'
            'FLAG_B = False\n'
            'if FLAG_B:\n'
            '    COND_VAL = 1\n'
            'ITEMS = []\n'
            'ITEMS.append(2)\n'
        )
        tests = {
            'tools/llmtool/tests/test_cfg.py': 'from llmtool.prod import CONFIG\ndef test_c():\n    return CONFIG\n',
            'tools/llmtool/tests/test_cond.py': 'from llmtool.prod import COND_VAL\ndef test_d():\n    return COND_VAL\n',
            'tools/llmtool/tests/test_items.py': 'from llmtool.prod import ITEMS\ndef test_i():\n    return ITEMS\n',
        }
        result = self._run(
            {'tools/llmtool/llmtool/prod.py': base_prod, **tests},
            {'tools/llmtool/llmtool/prod.py': head_prod, **tests},
        )
        self.assertTrue(result.complete)
        self.assertEqual(result.modules, ('test_cfg', 'test_cond', 'test_items'))

    def test_exact_reference_ignores_comments_strings_and_other_modules(self):
        base_files = {
            'tools/llmtool/llmtool/prod.py': 'def target_fn():\n    return 1\n',
            'tools/llmtool/llmtool/other.py': 'def target_fn():\n    return 9\n',
        }
        head_files = {
            'tools/llmtool/llmtool/prod.py': 'def target_fn():\n    return 2\n',
            'tools/llmtool/llmtool/other.py': 'def target_fn():\n    return 9\n',
        }
        tests = {
            'tools/llmtool/tests/test_comment_only.py': (
                '# target_fn mentioned in comment\n'
                'def test_x():\n    return "target_fn"\n'
            ),
            'tools/llmtool/tests/test_other_mod.py': (
                'from llmtool.other import target_fn\n'
                'def test_o():\n    return target_fn()\n'
            ),
            'tools/llmtool/tests/test_local_def.py': (
                'def target_fn():\n    return 0\n'
                'def test_l():\n    return target_fn()\n'
            ),
            'tools/llmtool/tests/test_alias.py': (
                'from llmtool.prod import target_fn as renamed_fn\n'
                'def test_a():\n    return renamed_fn()\n'
            ),
            'tools/llmtool/tests/test_mod_alias.py': (
                'import llmtool.prod as p\n'
                'def test_m():\n    return p.target_fn()\n'
            ),
            'tools/llmtool/tests/test_patch.py': (
                'from unittest.mock import patch\n'
                'def test_p():\n    with patch("llmtool.prod.target_fn"):\n        pass\n'
            ),
        }
        result = self._run({**base_files, **tests}, {**head_files, **tests})
        self.assertTrue(result.complete)
        self.assertEqual(result.modules, ('test_alias', 'test_mod_alias', 'test_patch'))

    def test_deadline_reached_on_last_test_file_still_marks_incomplete(self):
        base_files = {
            'tools/llmtool/llmtool/prod.py': 'def fn():\n    return 1\n',
            'tools/llmtool/tests/test_fn.py': 'from llmtool.prod import fn\ndef test_f():\n    fn()\n',
        }
        head_files = {
            'tools/llmtool/llmtool/prod.py': 'def fn():\n    return 2\n',
            'tools/llmtool/tests/test_fn.py': 'from llmtool.prod import fn\ndef test_f():\n    fn()\n',
        }
        current = [0.0]

        class AdvancingReader(MappingReader):
            def read_file(self, rev, path):
                if path == 'tools/llmtool/tests/test_fn.py':
                    current[0] = 20.0
                return super().read_file(rev, path)

        result = pinned_tests.find_pinned_tests(
            self.BASE,
            self.HEAD,
            AdvancingReader({self.BASE: base_files, self.HEAD: head_files}),
            deadline=15.0,
            now=lambda: current[0],
        )
        self.assertFalse(result.complete)
        self.assertEqual(result.code, pinned_tests.PINNED_TESTS_INCOMPLETE)
        self.assertEqual(result.modules, ())


class ExactHeadReplayTests(unittest.TestCase):
    """Replay exact-head test admission with a pinned test outside the Task."""

    def _git(self, repo, *args):
        res = subprocess.run(
            ['git', '-C', str(repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.com', *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        return res.stdout.strip()

    def test_pinned_test_outside_task_is_admitted_and_recorded_in_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / 'repo'
            repo.mkdir()
            self._git(repo, 'init')

            prod = repo / 'tools/llmtool/llmtool/sample_prod.py'
            in_task = repo / 'tools/llmtool/tests/test_in_task.py'
            outside_task = repo / 'tools/llmtool/tests/test_pinned_outside_task.py'
            prod.parent.mkdir(parents=True)
            in_task.parent.mkdir(parents=True)

            prod.write_text('def compute_value():\n    return 1\n', encoding='utf-8')
            in_task.write_text('def test_ok():\n    assert True\n', encoding='utf-8')
            outside_task.write_text(
                'from llmtool.sample_prod import compute_value\n\n'
                'def test_pinned():\n    assert compute_value() == 1\n',
                encoding='utf-8',
            )
            self._git(repo, 'add', '.')
            self._git(repo, 'commit', '-m', 'base')
            base_sha = self._git(repo, 'rev-parse', 'HEAD')

            prod.write_text('def compute_value():\n    return 2\n', encoding='utf-8')
            self._git(repo, 'add', '.')
            self._git(repo, 'commit', '-m', 'head')
            head_sha = self._git(repo, 'rev-parse', 'HEAD')

            config = tmp_path / 'remote-test.json'
            config.write_text(json.dumps({
                'host': 'ec2.example.org',
                'user': 'runner',
                'repo_path': '/home/runner/project',
                'python': '/usr/bin/python3',
            }))
            config.chmod(0o600)

            store = remote_fixtures.Store()
            store.task['completion']['evidence']['result']['result_head'] = head_sha
            store.task['developer'] = {
                'read_paths': [
                    'tools/llmtool/llmtool/sample_prod.py',
                    'tools/llmtool/tests/test_in_task.py',
                ],
                'write_paths': ['tools/llmtool/llmtool/sample_prod.py'],
            }

            executed = []

            def transport(argv, _script, _timeout):
                modules = argv[14:]
                executed.append(modules)
                receipt = {
                    'result': 'PASS',
                    'exit_code': 0,
                    'source_sha': head_sha,
                    'tree': 'c' * 40,
                    'fetch_head': head_sha,
                    'modules': modules,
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
                        {'module': mod, 'ran': 1, 'skipped': 0, 'final': 'OK'}
                        for mod in modules
                    ],
                }
                return SimpleNamespace(
                    stdout=json.dumps(receipt, separators=(',', ':')).encode(),
                    stderr=b'',
                    returncode=0,
                )

            pr = 425

            def github_get(path):
                if path == f'pulls/{pr}':
                    return {
                        'number': pr,
                        'base': {'sha': base_sha},
                        'head': {'sha': head_sha},
                        'state': 'open',
                        'merged': False,
                        'changed_files': 1,
                    }
                if path.startswith(f'pulls/{pr}/files?per_page='):
                    return [{'filename': 'tools/llmtool/llmtool/sample_prod.py', 'status': 'modified'}]
                return []

            with patch.object(remote_test, 'read_d6_registration',
                              return_value=SimpleNamespace(result_sha=head_sha)), \
                    patch.object(remote_test, '_github_get', github_get), \
                    patch.object(pinned_tests, '_DEFAULT_REPO_ROOT', repo), \
                    patch.object(test_profile, 'default_profile',
                                 return_value=test_profile._DEFAULT_PROFILE):
                result = remote_test.run_remote_test(
                    store.task['task_id'],
                    executor_task='d6-task',
                    sha=head_sha,
                    ref=f'refs/pull/{pr}/head',
                    modules=(),
                    pr=pr,
                    store=store,
                    config_path=config,
                    transport=transport,
                )

            self.assertEqual(result['result'], 'PASS')
            self.assertEqual(executed, [['test_in_task', 'test_pinned_outside_task']])
            self.assertEqual(result['modules'], ['test_in_task', 'test_pinned_outside_task'])

            # Admission never narrows when pinned_tests reports incomplete.
            with patch.object(remote_test, 'read_d6_registration',
                              return_value=SimpleNamespace(result_sha=head_sha)), \
                    patch.object(remote_test, '_github_get', github_get), \
                    patch.object(pinned_tests, 'pinned_tests_for_repo',
                                 return_value=pinned_tests._incomplete()), \
                    patch.object(test_profile, 'default_profile',
                                 return_value=test_profile._DEFAULT_PROFILE):
                extra = remote_test._pr_changed_test_modules_for_admission(pr, head_sha)
            self.assertEqual(extra, ())
            self.assertEqual(
                remote_test.remote_required_modules(store.task, extra),
                ('test_in_task',),
            )


if __name__ == '__main__':
    unittest.main()

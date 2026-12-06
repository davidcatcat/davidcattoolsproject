"""#3662 item 6: pinned tests of a change run with it in exact-head tests."""

import hashlib
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from llmtool import pinned_tests, remote_test, task_advance, test_profile
from llmtool.read_scope_advice import PRECISE_SEARCH_MAX_SECONDS
from llmtool.task_store import _json_bytes

try:
    from tests import test_ec2_changed_tests_2491 as changed_fixtures
except ImportError:
    import test_ec2_changed_tests_2491 as changed_fixtures

BASE_SHA = '1' * 40
HEAD_SHA = 'a' * 40
TASK_ID = '2' * 32
RUN_ID = '3' * 32
PR = 42
DECLARED = 'test_declared_3662'
PINNED = 'test_pinned_3662'
UNCHANGED = 'test_unchanged_3662'


def _memory_repo(revisions):
    def list_files(rev):
        return sorted(revisions[rev].keys())

    def read_file(rev, path):
        return revisions[rev].get(path)

    return list_files, read_file


def _git(cwd, *args):
    proc = subprocess.run(
        ['git', *args], cwd=cwd, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f'git {args} failed: {proc.stderr}')
    return proc.stdout.strip()


def _commit_files(repo, files, message):
    for rel, content in files.items():
        path = Path(repo) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
    _git(repo, 'add', '.')
    _git(repo, 'commit', '-m', message)
    return _git(repo, 'rev-parse', 'HEAD')


def _ci_ok_get(base_sha, head_sha, changed_entries, pr_number=PR):
    def get(path):
        if path == f'pulls/{pr_number}':
            return {
                'number': pr_number,
                'base': {'sha': base_sha},
                'head': {'sha': head_sha},
                'state': 'open',
                'merged': False,
                'changed_files': len(changed_entries),
            }
        if path.startswith(f'pulls/{pr_number}/files?per_page='):
            return list(changed_entries)
        if path.startswith('commits/') and path.endswith('/check-runs?per_page=100'):
            return {'total_count': 1, 'check_runs': [{
                'id': 1, 'name': task_advance._default_ci_profile().linux_code_check,
                'head_sha': head_sha, 'status': 'completed', 'conclusion': 'success'}]}
        return []
    return get


class PinnedTestsPureTests(unittest.TestCase):
    def test_changed_function_method_type_value_and_identical_definitions(self):
        base_prod = (
            '# comment\n'
            'MAX_RETRIES = 3\n'
            'UNCHANGED_VAL = 10\n\n'
            'class Widget:\n'
            '    def render(self):\n'
            '        return 1\n\n'
            '    def untouched(self):\n'
            '        return 2\n\n'
            'class Config:\n'
            '    mode = "a"\n\n'
            'def compute(x):\n'
            '    return x + 1\n\n'
            'def same_fn(y):\n'
            '    return y\n'
        )
        head_prod = (
            '# moved down by extra lines\n\n'
            'MAX_RETRIES = 5\n'
            'UNCHANGED_VAL = 10\n\n'
            'class Widget:\n'
            '    def render(self):\n'
            '        return 99\n\n'
            '    def untouched(self):\n'
            '        return 2\n\n'
            'class Config(dict):\n'
            '    mode = "b"\n\n'
            'def compute(x):\n'
            '    return x + 2\n\n'
            'def same_fn(y):\n'
            '    return y\n'
        )
        common_tests = {
            'tools/llmtool/tests/test_fn_3662.py': 'from llmtool.mod import compute\ncompute(1)\n',
            'tools/llmtool/tests/test_method_3662.py': 'Widget().render()\n',
            'tools/llmtool/tests/test_untouched_3662.py': 'Widget().untouched()\n',
            'tools/llmtool/tests/test_type_3662.py': 'c = Config()\n',
            'tools/llmtool/tests/test_val_3662.py': 'x = MAX_RETRIES\n',
            'tools/llmtool/tests/test_same_3662.py': 'same_fn(UNCHANGED_VAL)\n',
            'scripts/test_script_3662.py': 'compute(1)\n',
            'tools/llmtool/llmtool/helper.py': 'compute(1)\n',
        }
        revs = {
            BASE_SHA: {'tools/llmtool/llmtool/mod.py': base_prod, **common_tests},
            HEAD_SHA: {'tools/llmtool/llmtool/mod.py': head_prod, **common_tests},
        }
        list_files, read_file = _memory_repo(revs)
        modules, code = pinned_tests.pinned_test_modules(
            base_sha=BASE_SHA, head_sha=HEAD_SHA,
            changed_paths=['tools/llmtool/llmtool/mod.py'],
            read_file=read_file, list_files=list_files)
        self.assertIsNone(code)
        self.assertEqual(modules, (
            'test_fn_3662', 'test_method_3662', 'test_type_3662', 'test_val_3662'))

    def test_added_and_removed_names_return_referencing_tests(self):
        base_prod = 'def removed_fn():\n    return 1\n'
        head_prod = 'def added_fn():\n    return 2\n'
        tests = {
            'tools/llmtool/tests/test_removed_3662.py': 'removed_fn()\n',
            'tools/llmtool/tests/test_added_3662.py': 'added_fn()\n',
            'tools/llmtool/tests/test_absent_3662.py': 'other()\n',
        }
        revs = {
            BASE_SHA: {'tools/llmtool/llmtool/mod.py': base_prod, **tests},
            HEAD_SHA: {
                'tools/llmtool/llmtool/mod.py': head_prod,
                'tools/llmtool/tests/test_removed_3662.py': tests['tools/llmtool/tests/test_removed_3662.py'],
                'tools/llmtool/tests/test_added_3662.py': tests['tools/llmtool/tests/test_added_3662.py'],
            },
        }
        list_files, read_file = _memory_repo(revs)
        modules, code = pinned_tests.pinned_test_modules(
            base_sha=BASE_SHA, head_sha=HEAD_SHA,
            changed_paths=['tools/llmtool/llmtool/mod.py'],
            read_file=read_file, list_files=list_files)
        self.assertIsNone(code)
        self.assertEqual(modules, ('test_added_3662', 'test_removed_3662'))

    def test_unparseable_production_module_yields_incomplete_never_partial(self):
        revs = {
            BASE_SHA: {
                'tools/llmtool/llmtool/a.py': 'def ok():\n    return 1\n',
                'tools/llmtool/llmtool/b.py': 'def broken():\n    return 1\n',
                'tools/llmtool/tests/test_ok_3662.py': 'ok()\n',
            },
            HEAD_SHA: {
                'tools/llmtool/llmtool/a.py': 'def ok():\n    return 2\n',
                'tools/llmtool/llmtool/b.py': 'def broken(:\n',
                'tools/llmtool/tests/test_ok_3662.py': 'ok()\n',
            },
        }
        list_files, read_file = _memory_repo(revs)
        modules, code = pinned_tests.pinned_test_modules(
            base_sha=BASE_SHA, head_sha=HEAD_SHA,
            changed_paths=['tools/llmtool/llmtool/a.py', 'tools/llmtool/llmtool/b.py'],
            read_file=read_file, list_files=list_files)
        self.assertIsNone(modules)
        self.assertEqual(code, pinned_tests.PINNED_TESTS_INCOMPLETE)

    def test_reaching_read_scope_advice_deadline_yields_incomplete(self):
        revs = {
            BASE_SHA: {
                'tools/llmtool/llmtool/mod.py': 'def fn():\n    return 1\n',
                'tools/llmtool/tests/test_fn_3662.py': 'fn()\n',
            },
            HEAD_SHA: {
                'tools/llmtool/llmtool/mod.py': 'def fn():\n    return 2\n',
                'tools/llmtool/tests/test_fn_3662.py': 'fn()\n',
            },
        }
        list_files, read_file = _memory_repo(revs)
        ticks = iter([100.0, 100.0, 100.0 + PRECISE_SEARCH_MAX_SECONDS])
        modules, code = pinned_tests.pinned_test_modules(
            base_sha=BASE_SHA, head_sha=HEAD_SHA,
            changed_paths=['tools/llmtool/llmtool/mod.py'],
            read_file=read_file, list_files=list_files,
            monotonic=lambda: next(ticks))
        self.assertIsNone(modules)
        self.assertEqual(code, pinned_tests.PINNED_TESTS_INCOMPLETE)

    def test_only_present_profile_unittest_modules_are_returned(self):
        revs = {
            BASE_SHA: {
                'tools/llmtool/llmtool/mod.py': 'def fn():\n    return 1\n',
                'tools/llmtool/tests/test_only_base_3662.py': 'fn()\n',
            },
            HEAD_SHA: {
                'tools/llmtool/llmtool/mod.py': 'def fn():\n    return 2\n',
                'tools/llmtool/tests/test_present_3662.py': 'fn()\n',
                'outside/test_outside_3662.py': 'fn()\n',
            },
        }
        list_files, read_file = _memory_repo(revs)
        modules, code = pinned_tests.pinned_test_modules(
            base_sha=BASE_SHA, head_sha=HEAD_SHA,
            changed_paths=['tools/llmtool/llmtool/mod.py'],
            read_file=read_file, list_files=list_files)
        self.assertIsNone(code)
        self.assertEqual(modules, ('test_present_3662',))


class PinnedTestsAdvanceAndAdmissionTests(unittest.TestCase):
    def _make_git_fixture(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = tmp.name
        _git(repo, 'init')
        _git(repo, 'config', 'user.email', 'test@example.invalid')
        _git(repo, 'config', 'user.name', 'Test User')
        base_sha = _commit_files(repo, {
            'tools/llmtool/llmtool/prod_mod.py': 'def target_api():\n    return 1\n',
            f'tools/llmtool/tests/{DECLARED}.py': 'def test_declared():\n    assert True\n',
            f'tools/llmtool/tests/{PINNED}.py': (
                'from llmtool.prod_mod import target_api\n'
                'def test_pinned():\n    assert target_api() == 1\n'),
            f'tools/llmtool/tests/{UNCHANGED}.py': 'def test_other():\n    assert True\n',
        }, 'base')
        head_sha = _commit_files(repo, {
            'tools/llmtool/llmtool/prod_mod.py': 'def target_api():\n    return 2\n',
        }, 'change prod_mod')
        return repo, base_sha, head_sha

    def _task_record(self, head_sha, receipts=()):
        return {
            'task_id': TASK_ID, 'run_id': RUN_ID, 'pm_session_id': 'pm-' + '4' * 32,
            'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
            'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
            'developer': {
                'state': 'DEVELOPER_RESPONDED',
                'read_paths': [f'tools/llmtool/tests/{DECLARED}.py'],
                'write_paths': ['tools/llmtool/llmtool/prod_mod.py'],
            },
            'completion': {
                'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                'evidence': {'common_dir': '/repo/.git',
                             'result': {'result_head': head_sha}},
            },
            'review_dispatch_claim': [], 'review_repair_claims': [],
            'completion_events': [], 'remote_test_outcomes': [],
            'completion_event_tombstones': [],
            'remote_test_receipts': list(receipts), 'published_pr': None,
        }

    def _pass_receipt_record(self, head_sha, modules):
        value = {
            'task_id': TASK_ID, 'run_id': RUN_ID, 'executor_task': 'executor-1',
            'source_sha': head_sha, 'result': 'PASS', 'modules': list(modules),
            'ran_total': len(modules), 'elapsed_s': 0.01,
            'final': ['OK'] * len(modules), 'failures': [],
            'module_results': [{'module': name, 'ran': 1, 'skipped': 0, 'final': 'OK'}
                               for name in modules],
        }
        value['receipt_digest'] = hashlib.sha256(_json_bytes(value)).hexdigest()
        return value

    def _pass_receipt_bytes(self, head_sha, modules):
        payload = {
            'result': 'PASS', 'exit_code': 0, 'source_sha': head_sha, 'tree': 'c' * 40,
            'fetch_head': head_sha, 'modules': list(modules), 'identity': {'uid': 65534},
            'started_at': '2026-12-06T00:00:00Z', 'ended_at': '2026-12-06T00:00:01Z',
            'elapsed_s': 1.0, 'ran_total': len(modules),
            'final': ['OK'] * len(modules), 'failures': [],
            'log_bytes': 0, 'log_sha256': 'd' * 64, 'remote_log_path': None,
            'module_results': [{'module': name, 'ran': 1, 'skipped': 0, 'final': 'OK'}
                               for name in modules],
        }
        return json.dumps(payload, separators=(',', ':')).encode()

    def test_replay_pinned_module_outside_task_is_requested_admitted_and_run(self):
        repo, base_sha, head_sha = self._make_git_fixture()
        record = self._task_record(
            head_sha, receipts=[self._pass_receipt_record(head_sha, (DECLARED,))])
        store = changed_fixtures.FakeStore(record)
        get = _ci_ok_get(base_sha, head_sha, [
            {'filename': 'tools/llmtool/llmtool/prod_mod.py', 'status': 'modified'}])
        d6 = {
            'root': repo, 'base_sha': base_sha, 'task_id': 'executor-1',
            'branch': 'feat/3662', 'result_head': head_sha,
            'recorded_result_head': head_sha, 'dirty': False, 'state': 'CLEAN',
        }
        pr = get(f'pulls/{PR}')
        dispatch = Mock(return_value={'state': 'DISPATCHED'})
        sent = []

        def transport(argv, _script, _timeout):
            sent.extend(argv[12:])
            return SimpleNamespace(
                stdout=self._pass_receipt_bytes(head_sha, (DECLARED, PINNED)),
                stderr=b'', returncode=0)

        with patch.object(task_advance, '_d6_snapshot', return_value=d6), \
                patch.object(task_advance, '_pr_snapshot', return_value=pr), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(remote_test, 'read_d6_registration',
                             return_value=SimpleNamespace(result_sha=head_sha)), \
                patch.object(remote_test, '_github_get', side_effect=get), \
                patch.object(remote_test, '_pinned_repo_root', return_value=repo), \
                patch.object(remote_test, '_config', return_value={
                    'host': 'ec2.example.org', 'user': 'runner',
                    'repo_path': '/home/runner/project',
                    'python': '/usr/bin/python3'}), \
                patch.object(remote_test, '_ssh_timeout', return_value=1800), \
                patch('llmtool.remote_test._ssh_transport', side_effect=transport):
            result = task_advance.advance(
                task_id=TASK_ID, store=store, pr_number=PR,
                github_get=get, dispatch_review_call=dispatch,
                publish_gh_runner=lambda *_args: SimpleNamespace(returncode=0))

        self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
        dispatch.assert_not_called()
        self.assertEqual(sent, [DECLARED, PINNED])
        self.assertEqual(
            record['remote_test_receipts'][-1]['modules'], [DECLARED, PINNED])

    def test_declared_pass_without_pinned_module_runs_pinned_instead_of_review(self):
        repo, base_sha, head_sha = self._make_git_fixture()
        record = self._task_record(
            head_sha, receipts=[self._pass_receipt_record(head_sha, (DECLARED,))])
        get = _ci_ok_get(base_sha, head_sha, [
            {'filename': 'tools/llmtool/llmtool/prod_mod.py', 'status': 'modified'}])
        d6 = {
            'root': repo, 'base_sha': base_sha, 'task_id': 'executor-1',
            'branch': 'feat/3662', 'result_head': head_sha,
            'recorded_result_head': head_sha, 'dirty': False, 'state': 'CLEAN',
        }
        pr = get(f'pulls/{PR}')
        dispatch = Mock(return_value={'state': 'DISPATCHED'})
        with patch.object(task_advance, '_d6_snapshot', return_value=d6), \
                patch.object(task_advance, '_pr_snapshot', return_value=pr), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance, '_run_remote_test',
                             return_value={'code': None}) as run_mock:
            result = task_advance.advance(
                task_id=TASK_ID, store=changed_fixtures.FakeStore(record),
                pr_number=PR, github_get=get, dispatch_review_call=dispatch,
                publish_gh_runner=lambda *_args: SimpleNamespace(returncode=0))
        self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
        dispatch.assert_not_called()
        run_mock.assert_called_once()
        self.assertEqual(run_mock.call_args.kwargs.get('modules'), [DECLARED, PINNED])

    def test_incomplete_pinned_stops_advance_without_running_or_reviewing(self):
        for initial_receipts in ((), (self._pass_receipt_record(HEAD_SHA, (DECLARED,)),)):
            record = self._task_record(HEAD_SHA, receipts=initial_receipts)
            get = _ci_ok_get(BASE_SHA, HEAD_SHA, [
                {'filename': 'tools/llmtool/llmtool/prod_mod.py', 'status': 'modified'}])
            d6 = {
                'root': '/nonexistent-repo', 'base_sha': BASE_SHA,
                'task_id': 'executor-1', 'branch': 'feat/3662',
                'result_head': HEAD_SHA, 'recorded_result_head': HEAD_SHA,
                'dirty': False, 'state': 'CLEAN',
            }
            pr = get(f'pulls/{PR}')
            dispatch = Mock(return_value={'state': 'DISPATCHED'})
            with self.subTest(has_receipt=bool(initial_receipts)), \
                    patch.object(task_advance, '_d6_snapshot', return_value=d6), \
                    patch.object(task_advance, '_pr_snapshot', return_value=pr), \
                    patch.object(task_advance, '_review_outcomes', return_value=[]), \
                    patch.object(task_advance, '_run_remote_test') as run_mock:
                result = task_advance.advance(
                    task_id=TASK_ID, store=changed_fixtures.FakeStore(record),
                    pr_number=PR, github_get=get, dispatch_review_call=dispatch,
                    publish_gh_runner=lambda *_args: SimpleNamespace(returncode=0))
            self.assertEqual(result['step'], pinned_tests.PINNED_TESTS_INCOMPLETE)
            self.assertEqual(result['codes'], [pinned_tests.PINNED_TESTS_INCOMPLETE])
            run_mock.assert_not_called()
            dispatch.assert_not_called()

    def test_darwin_only_pinned_module_leaves_it_to_mac_gate(self):
        darwin_mod = 'test_darwin_pinned_3662'
        with tempfile.TemporaryDirectory() as tmp:
            repo = tmp
            _git(repo, 'init')
            _git(repo, 'config', 'user.email', 'test@example.invalid')
            _git(repo, 'config', 'user.name', 'Test User')
            tests_dir = Path(repo) / 'tools' / 'llmtool' / 'tests'
            manifest = Path(repo) / 'mac-modules.txt'
            manifest.write_text(f'{darwin_mod}.DarwinTests\n', encoding='utf-8')
            base_sha = _commit_files(repo, {
                'tools/llmtool/llmtool/prod_mod.py': 'def target_api():\n    return 1\n',
                f'tools/llmtool/tests/{DECLARED}.py': 'def test_declared():\n    assert True\n',
                f'tools/llmtool/tests/{darwin_mod}.py': (
                    'import sys, unittest\n'
                    'from llmtool.prod_mod import target_api\n'
                    '@unittest.skipUnless(sys.platform == "darwin", "mac only")\n'
                    'class DarwinTests(unittest.TestCase):\n'
                    '    def test_it(self):\n'
                    '        self.assertEqual(target_api(), 1)\n'),
            }, 'base')
            head_sha = _commit_files(repo, {
                'tools/llmtool/llmtool/prod_mod.py': 'def target_api():\n    return 2\n',
            }, 'change prod_mod')
            record = self._task_record(
                head_sha, receipts=[self._pass_receipt_record(head_sha, (DECLARED,))])
            get = _ci_ok_get(base_sha, head_sha, [
                {'filename': 'tools/llmtool/llmtool/prod_mod.py', 'status': 'modified'}])
            d6 = {
                'root': repo, 'base_sha': base_sha, 'task_id': 'executor-1',
                'branch': 'feat/3662', 'result_head': head_sha,
                'recorded_result_head': head_sha, 'dirty': False, 'state': 'CLEAN',
            }
            pr = get(f'pulls/{PR}')
            dispatch = Mock(return_value={'state': 'DISPATCHED'})
            with patch.object(remote_test, '_MAC_MANIFEST', manifest), \
                    patch.object(remote_test, '_TESTS_DIR', tests_dir), \
                    patch.object(task_advance, '_d6_snapshot', return_value=d6), \
                    patch.object(task_advance, '_pr_snapshot', return_value=pr), \
                    patch.object(task_advance, '_review_outcomes', return_value=[]), \
                    patch.object(task_advance, '_run_remote_test') as run_mock:
                result = task_advance.advance(
                    task_id=TASK_ID, store=changed_fixtures.FakeStore(record),
                    pr_number=PR, github_get=get, dispatch_review_call=dispatch,
                    publish_gh_runner=lambda *_args: SimpleNamespace(returncode=0))
            self.assertEqual(result['step'], 'DISPATCH_REVIEW')
            run_mock.assert_not_called()
            dispatch.assert_called_once()


if __name__ == '__main__':
    unittest.main()

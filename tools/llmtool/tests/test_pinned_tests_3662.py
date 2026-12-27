"""#3662: test modules that pin a changed production definition are run with it.

The pinned search is pure and takes a fixture reader built in this test.  The
admission and receipt tests use the real TestProfile and a fake Task record;
no Git, network, EC2 or Reviewer process runs.
"""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from llmtool import pinned_scan_once, pinned_tests, remote_test, task_advance
from llmtool.test_profile import TestProfile
from llmtool.task_store import _json_bytes


_temp_home_dir = None
_temp_home_env = None


def setUpModule():
    global _temp_home_dir, _temp_home_env
    _temp_home_dir = tempfile.TemporaryDirectory()
    try:
        home = Path(_temp_home_dir.name).resolve()
        state_home = home / 'state'
        config_home = home / 'config'
        state_home.mkdir(mode=0o700)
        config_home.mkdir(mode=0o700)
        _temp_home_env = mock.patch.dict(
            os.environ,
            {
                'HOME': str(home),
                'XDG_STATE_HOME': str(state_home),
                'XDG_CONFIG_HOME': str(config_home),
            },
        )
        _temp_home_env.start()
    except BaseException:
        _temp_home_dir.cleanup()
        _temp_home_dir = None
        raise


def tearDownModule():
    global _temp_home_dir, _temp_home_env
    try:
        if _temp_home_env is not None:
            _temp_home_env.stop()
            _temp_home_env = None
    finally:
        if _temp_home_dir is not None:
            _temp_home_dir.cleanup()
            _temp_home_dir = None

BASE = 'a' * 40
HEAD = 'b' * 40
MODULE = 'tools/llmtool/llmtool/alpha_3662.py'
DECLARED = 'test_declared_3662'
PINNED = 'test_pinned_3662'
OTHER_PINNED = 'test_pinned_other_3662'


def source(*, changed_function=False, changed_method=False, changed_type=False,
           changed_value=False, removed=False, added=False):
    return ''.join([
        'def changed_function(value):\n',
        '    return value + (2 if %r else 1)\n\n' % changed_function,
        'def stable_function(value):\n',
        '    return value\n\n',
        'class MethodHolder:\n',
        '    def changed_method(self):\n',
        '        return %d\n\n' % (3 if changed_method else 1),
        '    def stable_method(self):\n',
        '        return 2\n\n',
        'class TypeHolder:\n',
        ('    extra = 1\n' if changed_type else '    pass\n'),
        '\n',
        'class StableHolder:\n',
        '    pass\n\n',
        'CHANGED_VALUE = %d\n' % (4 if changed_value else 1),
        'STABLE_VALUE = 2\n',
        ('ADDED_NAME = 5\n' if added else ''),
        ('REMOVED_NAME = 3\n' if not removed else ''),
    ])


def fixture_files():
    base = {
        MODULE: source(),
        'tools/llmtool/tests/test_3662_at_base_only.py':
            'from llmtool.alpha_3662 import changed_function\n'
            'changed_function(1)\n',
    }
    head = {
        MODULE: source(changed_function=True, changed_method=True,
                       changed_type=True, changed_value=True, removed=True,
                       added=True),
        'tools/llmtool/tests/test_3662_pins_function.py':
            'from llmtool.alpha_3662 import changed_function\n'
            'changed_function(1)\n',
        'tools/llmtool/tests/test_3662_pins_method.py':
            'from llmtool.alpha_3662 import MethodHolder\n'
            'MethodHolder().changed_method()\n',
        'tools/llmtool/tests/test_3662_pins_type.py':
            'from llmtool.alpha_3662 import TypeHolder\n'
            'TypeHolder()\n',
        'tools/llmtool/tests/test_3662_pins_value.py':
            'from llmtool.alpha_3662 import CHANGED_VALUE\n'
            'assert CHANGED_VALUE\n',
        'tools/llmtool/tests/test_3662_pins_removed.py':
            'from llmtool.alpha_3662 import REMOVED_NAME\n'
            'assert REMOVED_NAME\n',
        'tools/llmtool/tests/test_3662_pins_added.py':
            'from llmtool.alpha_3662 import ADDED_NAME\n'
            'assert ADDED_NAME\n',
        'tools/llmtool/tests/test_3662_stable.py':
            'from llmtool.alpha_3662 import (stable_function, STABLE_VALUE,\n'
            '    StableHolder, MethodHolder)\n'
            'stable_function(1)\nSTABLE_VALUE\nStableHolder()\n'
            'MethodHolder().stable_method()\n',
        'scripts/test_3662_script.py':
            'from llmtool.alpha_3662 import changed_function\n'
            'changed_function(1)\n',
    }
    return {BASE: base, HEAD: head}


class Reader:
    def __init__(self, files):
        self.files = files

    def read(self, revision, path):
        return self.files.get(revision, {}).get(path)

    def list_files(self, revision):
        return list(self.files.get(revision, {}))


def test_module(path):
    if not path.startswith('tools/llmtool/tests/') or not path.endswith('.py'):
        return None
    stem = path.rsplit('/', 1)[-1][:-3]
    return stem if stem.startswith('test_') else None


def is_test_path(path):
    return path.startswith('tools/llmtool/tests/')


FILES = fixture_files()
READER = Reader(FILES)


def pinned(**changes):
    options = {
        'base': BASE, 'head': HEAD, 'list_files': READER.list_files,
        'read': READER.read, 'test_module': test_module,
        'is_test_path': is_test_path, 'changed_paths': [MODULE],
    }
    options.update(changes)
    return pinned_tests.pinned_test_modules(**options)


class PinnedDefinitionTests(unittest.TestCase):
    def test_changed_function_method_type_and_value_pin_their_referencing_tests(self):
        modules, code = pinned()
        self.assertIsNone(code)
        self.assertEqual(modules, (
            'test_3662_pins_added',
            'test_3662_pins_function',
            'test_3662_pins_method',
            'test_3662_pins_removed',
            'test_3662_pins_type',
            'test_3662_pins_value',
        ))

    def test_identical_definitions_pin_nothing(self):
        same = {revision: dict(files) for revision, files in FILES.items()}
        same[HEAD][MODULE] = same[BASE][MODULE]
        modules, code = pinned_tests.pinned_test_modules(
            base=BASE, head=HEAD, list_files=Reader(same).list_files,
            read=Reader(same).read, test_module=test_module,
            is_test_path=is_test_path, changed_paths=[MODULE])
        self.assertEqual((modules, code), ((), None))

    def test_only_result_head_test_modules_are_returned(self):
        modules, code = pinned()
        self.assertNotIn('test_3662_at_base_only', modules)
        # A script is not a unittest test module the remote run admits.
        self.assertNotIn('test_3662_script', modules)

    def test_unparseable_changed_production_module_is_incomplete(self):
        files = {BASE: dict(FILES[BASE]), HEAD: dict(FILES[HEAD])}
        files[BASE][MODULE] = 'def broken(:\n'
        files[HEAD][MODULE] = 'def broken(: changed\n'
        modules, code = pinned_tests.pinned_test_modules(
            base=BASE, head=HEAD, list_files=Reader(files).list_files,
            read=Reader(files).read, test_module=test_module,
            is_test_path=is_test_path, changed_paths=[MODULE])
        self.assertEqual((modules, code), (None, pinned_tests.INCOMPLETE))

    def test_unparseable_test_module_is_incomplete(self):
        files = {BASE: dict(FILES[BASE]), HEAD: dict(FILES[HEAD])}
        files[HEAD]['tools/llmtool/tests/test_3662_pins_function.py'] = (
            'import alpha_3662\nchanged_function\ndef bad(:\n')
        modules, code = pinned_tests.pinned_test_modules(
            base=BASE, head=HEAD, list_files=Reader(files).list_files,
            read=Reader(files).read, test_module=test_module,
            is_test_path=is_test_path, changed_paths=[MODULE])
        self.assertEqual((modules, code), (None, pinned_tests.INCOMPLETE))

    def test_unparseable_test_module_without_a_changed_name_cannot_pin(self):
        whole, code = pinned()
        self.assertIsNone(code)
        files = {BASE: dict(FILES[BASE]), HEAD: dict(FILES[HEAD])}
        files[HEAD]['tools/llmtool/tests/test_3662_stable.py'] = 'def bad(:\n'
        modules, code = pinned_tests.pinned_test_modules(
            base=BASE, head=HEAD, list_files=Reader(files).list_files,
            read=Reader(files).read, test_module=test_module,
            is_test_path=is_test_path, changed_paths=[MODULE])
        self.assertEqual((modules, code), (whole, None))

    def test_a_changed_name_inside_a_longer_word_cannot_pin(self):
        whole, code = pinned()
        self.assertIsNone(code)
        files = {BASE: dict(FILES[BASE]), HEAD: dict(FILES[HEAD])}
        files[HEAD]['tools/llmtool/tests/test_3662_stable.py'] = (
            'xchanged_function = changed_function_2 = 1\ndef bad(:\n')
        modules, code = pinned_tests.pinned_test_modules(
            base=BASE, head=HEAD, list_files=Reader(files).list_files,
            read=Reader(files).read, test_module=test_module,
            is_test_path=is_test_path, changed_paths=[MODULE])
        self.assertEqual((modules, code), (whole, None))

    def test_non_ascii_test_module_is_still_parsed(self):
        files = {BASE: dict(FILES[BASE]), HEAD: dict(FILES[HEAD])}
        files[HEAD]['tools/llmtool/tests/test_3662_stable.py'] = (
            '# caf\u00e9 alpha_3662\ndef bad(:\n')
        modules, code = pinned_tests.pinned_test_modules(
            base=BASE, head=HEAD, list_files=Reader(files).list_files,
            read=Reader(files).read, test_module=test_module,
            is_test_path=is_test_path, changed_paths=[MODULE])
        self.assertEqual((modules, code), (None, pinned_tests.INCOMPLETE))

    def test_reaching_the_deadline_is_incomplete(self):
        modules, code = pinned(clock=lambda: 1000, deadline=10)
        self.assertEqual((modules, code), (None, pinned_tests.INCOMPLETE))

    def test_deadline_after_comparison_is_incomplete(self):
        same = {revision: dict(files) for revision, files in FILES.items()}
        # A comment changes the text but no definition, so the comparison runs
        # and then the empty result must still check the deadline.
        same[HEAD][MODULE] = same[BASE][MODULE] + '# comment\n'
        reader = Reader(same)
        calls = iter((0, 0, 11))
        modules, code = pinned_tests.pinned_test_modules(
            base=BASE, head=HEAD, list_files=reader.list_files, read=reader.read,
            test_module=test_module, is_test_path=is_test_path,
            changed_paths=[MODULE], deadline=10, clock=lambda: next(calls))
        self.assertEqual((modules, code), (None, pinned_tests.INCOMPLETE))

    def test_deadline_after_last_test_module_is_incomplete(self):
        def list_files(revision):
            return [] if revision == HEAD else READER.list_files(revision)

        calls = iter((0, 0, 0, 11))
        modules, code = pinned_tests.pinned_test_modules(
            base=BASE, head=HEAD, list_files=list_files, read=READER.read,
            test_module=test_module, is_test_path=is_test_path,
            changed_paths=[MODULE], deadline=10, clock=lambda: next(calls))
        self.assertEqual((modules, code), (None, pinned_tests.INCOMPLETE))

    def test_unreadable_named_revision_is_incomplete(self):
        completed = SimpleNamespace(returncode=1, stdout=b'', stderr=b'')
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(os.path.join(root, '.git'))
            with mock.patch.object(task_advance.subprocess, 'run',
                                   return_value=completed):
                self.assertEqual(
                    task_advance._pinned_test_modules_for_repo(root, BASE, HEAD),
                    (None, task_advance.PINNED_TESTS_INCOMPLETE))

    def test_no_base_to_compare_is_complete_and_empty(self):
        modules, code = pinned_tests.pinned_test_modules(
            base=None, head=HEAD, list_files=READER.list_files,
            read=READER.read, test_module=test_module)
        self.assertEqual((modules, code), ((), None))


def record(declared=(DECLARED,)):
    return {
        'task_id': '1' * 32, 'run_id': '2' * 32,
        'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME',
                          'provider_invoked': False},
        'developer': {
            'state': 'DEVELOPER_RESPONDED',
            'read_paths': [f'tools/llmtool/tests/{name}.py' for name in declared],
            'write_paths': [],
        },
        'completion': {'executor_task_id': 'executor-1',
                       'evidence': {'result': {'result_head': HEAD}}},
        'remote_test_receipts': [], 'remote_test_outcomes': [],
        'review_dispatch_claim': [], 'review_repair_claims': [],
        'completion_events': [],
    }


def d6():
    return {'root': '/repo/task', 'task_id': 'executor-1', 'base_sha': BASE,
            'result_head': HEAD, 'recorded_result_head': HEAD, 'dirty': False,
            'state': 'CLEAN'}


def receipt(modules):
    value = {
        'task_id': '1' * 32, 'run_id': '2' * 32, 'executor_task': 'executor-1',
        'source_sha': HEAD, 'result': 'PASS', 'modules': list(modules),
        'ran_total': len(modules), 'elapsed_s': 0.01,
        'final': ['OK'] * len(modules), 'failures': [],
        'module_results': [{'module': name, 'ran': 1, 'skipped': 0,
                            'final': 'OK'} for name in modules],
    }
    value['receipt_digest'] = hashlib.sha256(_json_bytes(value)).hexdigest()
    return value


class AdmissionTests(unittest.TestCase):
    def test_pinned_modules_are_admitted_in_addition_to_changed_and_declared(self):
        required = remote_test.remote_required_modules(
            record(), extra_modules=(OTHER_PINNED,), pinned_modules=(PINNED,))
        self.assertEqual(required, (DECLARED, PINNED, OTHER_PINNED))

    def test_darwin_only_pinned_module_is_left_to_the_mac_gate(self):
        value = record()
        with mock.patch.object(remote_test, '_darwin_candidates',
                               wraps=remote_test._darwin_candidates) as candidates, \
                mock.patch.object(remote_test, '_darwin_only_modules',
                                  return_value=frozenset({PINNED})):
            required = remote_test.remote_required_modules(
                value, pinned_modules=(PINNED,))
        self.assertNotIn(PINNED, required)
        self.assertIn(PINNED, candidates.call_args.args[3])

    def test_pass_without_the_pinned_module_is_not_ready_for_review(self):
        value = record()
        value['remote_test_receipts'] = [receipt((DECLARED,))]
        action = task_advance._pre_review_action(
            value, d6(), {'number': 17, 'head': {'sha': HEAD}, 'state': 'open',
                          'merged': False}, {}, HEAD,
            extra_modules=(PINNED,))
        self.assertEqual(action, 'RUN_REMOTE_TEST')

        value['remote_test_receipts'] = [receipt((DECLARED, PINNED))]
        action = task_advance._pre_review_action(
            value, d6(), {'number': 17, 'head': {'sha': HEAD}, 'state': 'open',
                          'merged': False}, {}, HEAD,
            extra_modules=(PINNED,))
        self.assertEqual(action, 'DISPATCH_REVIEW')

    def test_advance_stops_on_an_incomplete_pinned_set(self):
        value = record()

        class Store:
            def get(self, task_id):
                return value

            def task_ids(self):
                return [value['task_id']]

        store = Store()
        remote = mock.Mock(return_value={'code': None})
        dispatch = mock.Mock(return_value={'state': 'DISPATCHED'})
        with mock.patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                mock.patch.object(task_advance, '_pr_snapshot',
                                  return_value={'number': 17,
                                                'head': {'sha': HEAD},
                                                'state': 'open', 'merged': False,
                                                'changed_files': 0}), \
                mock.patch.object(task_advance, '_review_outcomes', return_value=[]), \
                mock.patch.object(task_advance, '_repair_chain_refusal',
                                  return_value=None), \
                mock.patch.object(task_advance, '_pinned_test_modules',
                                  return_value=(None,
                                                task_advance.PINNED_TESTS_INCOMPLETE)), \
                mock.patch.object(task_advance, '_run_remote_test', remote):
            result = task_advance.advance(
                task_id=value['task_id'], store=store, pr_number=17,
                github_get=lambda path: [], dispatch_review_call=dispatch)
        self.assertEqual((result['step'], result['codes']),
                         ('STOPPED', [task_advance.PINNED_TESTS_INCOMPLETE]))
        remote.assert_not_called()
        dispatch.assert_not_called()

    def test_d6_without_a_base_is_complete_and_empty(self):
        value = d6()
        value.pop('base_sha')
        self.assertEqual(task_advance._pinned_test_modules(value), ((), None))

    def test_unreadable_d6_registration_is_incomplete(self):
        value = record()
        with tempfile.TemporaryDirectory() as root:
            value['completion']['evidence']['common_dir'] = root
            with mock.patch.object(remote_test, 'read_d6_registration',
                                   side_effect=OSError('unreadable')):
                self.assertIsNone(remote_test._pinned_module_names(
                    value, remote_test._remote_test_profile()))
                self.assertIsNone(remote_test.remote_required_modules(value))

    def test_bound_d6_without_a_result_head_is_incomplete(self):
        value = record()
        with tempfile.TemporaryDirectory() as root:
            value['completion']['evidence']['common_dir'] = root
            value['completion']['evidence']['result'] = {}
            self.assertIsNone(remote_test._pinned_module_names(
                value, remote_test._remote_test_profile()))

    def test_run_request_names_the_pinned_module_outside_the_task(self):
        value = record()
        value['pm_session_id'] = 'pm-' + '3' * 32
        value['successive_failures'] = 0

        class Store:
            def __init__(self):
                self.receipts = []
                self.events = []
                self.published = None

            def get(self, task_id):
                return value

            def append_remote_test_receipt(self, task_id, saved):
                self.receipts.append(saved)
                return saved

            def record_completion_event(self, task_id, **event):
                self.events.append(dict(event, task_id=task_id))
                return {'event': self.events[-1], 'created': True}

            def record_published_pr(self, task_id, pr, head_sha):
                self.published = {'pr': pr, 'head_sha': head_sha}
                return self.published

        store = Store()
        sent = []

        def transport(argv, _script, _timeout):
            sent.extend(argv[-2:])
            payload = {
                'result': 'PASS', 'exit_code': 0, 'source_sha': HEAD,
                'tree': 'c' * 40, 'fetch_head': HEAD,
                'modules': [DECLARED, PINNED], 'identity': {'uid': 65534},
                'started_at': '2026-12-06T00:00:00Z',
                'ended_at': '2026-12-06T00:00:01Z', 'elapsed_s': 1.0,
                'ran_total': 2, 'final': ['OK', 'OK'], 'failures': [],
                'log_bytes': 0, 'log_sha256': 'd' * 64, 'remote_log_path': None,
                'module_results': [
                    {'module': DECLARED, 'ran': 1, 'skipped': 0, 'final': 'OK'},
                    {'module': PINNED, 'ran': 1, 'skipped': 0, 'final': 'OK'},
                ],
            }
            return SimpleNamespace(
                stdout=json.dumps(payload, separators=(',', ':')).encode(),
                stderr=b'', returncode=0)

        with mock.patch.object(remote_test, 'read_d6_registration',
                               return_value=SimpleNamespace(result_sha=HEAD)), \
                mock.patch.object(remote_test, '_fresh_pr_head',
                                  return_value=HEAD), \
                mock.patch.object(remote_test, '_pinned_module_names',
                                  return_value=(PINNED,)), \
                mock.patch.object(remote_test,
                                  '_pr_changed_test_modules_for_admission',
                                  return_value=()), \
                mock.patch.object(remote_test, '_select_host', return_value=('ec2-1', {
                    'host': 'ec2.example.org', 'user': 'runner',
                    'repo_path': '/home/runner/project',
                    'python': '/usr/bin/python3'})), \
                mock.patch.object(remote_test, '_ssh_timeout',
                                  return_value=1800):
            result = remote_test.run_remote_test(
                value['task_id'], executor_task='d6-task', sha=HEAD,
                ref='refs/pull/17/head', modules=(), pr=17, store=store,
                transport=transport)
        self.assertEqual(result['result'], 'PASS')
        self.assertEqual(sent, [DECLARED, PINNED])


class PendingCompletionPinnedTests(unittest.TestCase):
    """#3662: the registered D6 head derives the pinned set before completion."""

    PINNED = 'test_3662_pending_pin'
    TEST = f'tools/llmtool/tests/{PINNED}.py'
    REPAIR_PINNED = 'test_3662_pending_repair'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = os.path.join(os.path.realpath(self.temp.name), 'repo')
        os.mkdir(self.root, 0o700)
        self.common = os.path.join(self.root, '.git')
        self._git('init', '-b', 'main')
        self._git('config', 'user.name', 'Pinned Fixture')
        self._git('config', 'user.email', 'pinned@example.invalid')
        self._write({'tools/llmtool/llmtool/alpha_3662_pending.py':
                     'def changed_function():\n    return 1\n',
                     self.TEST:
                     'from llmtool.alpha_3662_pending import changed_function\n'
                     'changed_function(1)\n'})
        self._git('add', '.')
        self._git('commit', '-m', 'base')
        self.base = self._git('rev-parse', 'HEAD')
        self._write({'tools/llmtool/llmtool/alpha_3662_pending.py':
                     'def changed_function():\n    return 2\n'})
        self._git('add', '.')
        self._git('commit', '-m', 'result')
        self.head = self._git('rev-parse', 'HEAD')
        self._write_registration()

    def _git(self, *args):
        return subprocess.check_output(
            ['/usr/bin/git', '-c', 'commit.gpgSign=false',
             '-c', 'core.hooksPath=/dev/null', *args],
            cwd=self.root, text=True, stderr=subprocess.DEVNULL).strip()

    def _write(self, files):
        for path, text in files.items():
            target = os.path.join(self.root, path)
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            with open(target, 'w', encoding='utf-8') as stream:
                stream.write(text)

    def _write_registration(self, *, include_head=True, head=None):
        registry = os.path.join(self.common, 'llmtool-worktrees')
        os.makedirs(registry, mode=0o700, exist_ok=True)
        info = os.stat(self.root)
        value = {
            'schema_version': 1, 'task_id': 'executor-1',
            'trusted_agent_id': 'executor-agent-1', 'session_ref': 'Executor Session 1',
            'root_realpath': self.root,
            'physical_identity': {'device': info.st_dev, 'inode': info.st_ino,
                                  'uid': info.st_uid, 'mode': '0o700'},
            'git_common_dir': self.common, 'branch': 'main',
            'base_sha': self.base,
            'state': 'ACTIVE', 'lock_state': 'LOCKED',
        }
        if include_head:
            value['head_sha'] = self.head if head is None else head
        path = os.path.join(registry, 'executor-1.json')
        with open(path, 'w', encoding='utf-8') as stream:
            json.dump(value, stream)
        os.chmod(path, 0o600)

    def _task(self, *, claude_result=None):
        developer = {'state': 'DEVELOPER_RESPONDED',
                     'provider_profile': 'claude',
                     'read_paths': [], 'write_paths': []}
        if claude_result is not None:
            developer['claude_result'] = claude_result
        return {
            'task_id': '1' * 32, 'run_id': '2' * 32,
            'pm_session_id': 'pm-' + '3' * 32,
            'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
            'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME',
                              'provider_invoked': False},
            'developer': developer,
            'completion': {'executor_task_id': 'executor-1',
                           'evidence': {'common_dir': self.common}},
            'remote_test_receipts': [], 'remote_test_outcomes': [],
            'completion_events': [],
        }

    def test_pending_completion_derives_pinned_modules(self):
        profile = remote_test._remote_test_profile()
        self.assertIsNotNone(profile)
        before = self._task()
        after = self._task(claude_result={'executor_task_id': 'executor-1',
                                          'head_sha': self.head})
        for task in (before, after):
            with self.subTest(claude_result=task['developer'].get('claude_result')):
                self.assertEqual(
                    remote_test._pinned_module_names(task, profile), (self.PINNED,))
                self.assertEqual(
                    remote_test.remote_required_modules(task), (self.PINNED,))

    def test_registered_repair_head_derives_pins_not_older_evidence_head(self):
        older_head = self.head
        self._write({
            'tools/llmtool/llmtool/beta_3662_pending.py':
                'def repair_function():\n    return 1\n',
            f'tools/llmtool/tests/{self.REPAIR_PINNED}.py':
                'from llmtool.beta_3662_pending import repair_function\n'
                'repair_function()\n',
        })
        self._git('add', '.')
        self._git('commit', '-m', 'repair result')
        registered_head = self._git('rev-parse', 'HEAD')
        self.assertNotEqual(registered_head, older_head)
        self._write_registration(head=registered_head)
        profile = remote_test._remote_test_profile()
        self.assertIsNotNone(profile)
        older_modules, older_code = task_advance._pinned_test_modules_for_repo(
            self.root, self.base, older_head, profile=profile)
        repair_modules, repair_code = task_advance._pinned_test_modules_for_repo(
            self.root, self.base, registered_head, profile=profile)
        self.assertEqual((older_code, repair_code), (None, None))
        self.assertEqual(older_modules, (self.PINNED,))
        self.assertEqual(repair_modules, (self.PINNED, self.REPAIR_PINNED))
        self.assertNotEqual(older_modules, repair_modules)
        task = self._task()
        task['completion']['evidence']['result'] = {'result_head': older_head}
        self.assertEqual(
            remote_test._pinned_module_names(task, profile), repair_modules)

    def test_registration_without_a_result_sha_is_refused(self):
        self._write_registration(include_head=False)
        profile = remote_test._remote_test_profile()
        self.assertIsNotNone(profile)
        self.assertIsNone(
            remote_test._pinned_module_names(self._task(), profile))
        self.assertIsNone(remote_test.remote_required_modules(self._task()))

    def test_a_missing_registered_result_commit_is_incomplete(self):
        self._write_registration(head='f' * 40)
        profile = remote_test._remote_test_profile()
        self.assertIsNotNone(profile)
        self.assertIsNone(
            remote_test._pinned_module_names(self._task(), profile))
        # An incomplete search never becomes a complete empty set.
        self.assertIsNone(remote_test.remote_required_modules(self._task()))

    def test_unadmitted_module_is_denied_before_transport(self):
        task = self._task()
        sent = []

        def transport(argv, _script, _timeout):
            sent.append(argv)
            raise AssertionError('transport must not run')

        class Store:
            def __init__(self):
                self.published = None
                self.outcomes = []

            def get(self, _task_id):
                return task

            def record_published_pr(self, _task_id, pr, head):
                self.published = (pr, head)

            def append_remote_test_outcome(self, _task_id, outcome):
                self.outcomes.append(dict(outcome))
                return {'outcome': dict(outcome), 'counter': len(self.outcomes) - 1}

            def record_completion_event(self, task_id, **event):
                return {'event': dict(event, task_id=task_id), 'created': True}

        store = Store()
        with mock.patch.object(remote_test, '_fresh_pr_head', return_value=self.head), \
                mock.patch.object(remote_test,
                                  '_pr_changed_test_modules_for_admission',
                                  return_value=()):
            result = remote_test.run_remote_test(
                task['task_id'], executor_task='executor-1', sha=self.head,
                ref='refs/pull/17/head', modules=('test_3662_not_admitted',),
                pr=17, store=store, transport=transport)
        self.assertEqual(result['result'], 'ADMISSION_DENIED')
        self.assertEqual(result['code'], 'MODULE_NOT_ADMITTED')
        self.assertEqual(sent, [])


class PinnedScanOnceTests(unittest.TestCase):
    """Per-scan reuse of complete pinned searches via remote_required_modules."""

    def _task_with_common(self, common_dir, *, task_id='1' * 32, executor='executor-1'):
        value = record()
        value['task_id'] = task_id
        value['completion'] = {
            'executor_task_id': executor,
            'evidence': {'common_dir': common_dir},
        }
        return value

    def _reg(self, root='/repo/task', base=BASE, head=HEAD):
        return SimpleNamespace(root=root, source_sha=base, result_sha=head)

    def test_same_root_base_head_and_profile_searches_once_per_scan(self):
        with tempfile.TemporaryDirectory() as common_dir:
            task1 = self._task_with_common(common_dir, task_id='1' * 32)
            task2 = self._task_with_common(common_dir, task_id='2' * 32)
            other_head = 'c' * 40
            profile1 = TestProfile((
                (re.compile(r'tools/llmtool/tests/test_[A-Za-z0-9_]+\.py\Z'), 'unittest'),
            ))
            profile2 = TestProfile((
                (re.compile(r'tools/llmtool/tests/test_other_[A-Za-z0-9_]+\.py\Z'), 'unittest'),
            ))
            calls = []

            def search(root, base, head, *, profile=None):
                calls.append((root, base, head, profile))
                return (PINNED,), None

            with mock.patch.object(remote_test, 'read_d6_registration',
                                   return_value=self._reg()), \
                    mock.patch.object(task_advance, '_pinned_test_modules_for_repo',
                                      side_effect=search), \
                    mock.patch.object(remote_test, '_remote_test_profile',
                                      return_value=profile1):
                with pinned_scan_once.scan():
                    first = remote_test.remote_required_modules(task1)
                    second = remote_test.remote_required_modules(task2)
                    self.assertEqual(first, second)
                    self.assertEqual(first, (DECLARED, PINNED))
                    self.assertEqual(len(calls), 1)

                    # A different head or profile in the same scan searches again.
                    with mock.patch.object(remote_test, 'read_d6_registration',
                                           return_value=self._reg(head=other_head)):
                        remote_test.remote_required_modules(task1)
                    self.assertEqual(len(calls), 2)

                    with mock.patch.object(remote_test, '_remote_test_profile',
                                           return_value=profile2):
                        remote_test.remote_required_modules(task1)
                    self.assertEqual(len(calls), 3)

    def test_incomplete_and_unknown_answers_are_never_kept(self):
        with tempfile.TemporaryDirectory() as common_dir:
            task = self._task_with_common(common_dir)
            answers = iter([
                (None, task_advance.PINNED_TESTS_INCOMPLETE),
                (None, None),
                ((PINNED,), None),
            ])
            calls = []

            def search(root, base, head, *, profile=None):
                calls.append((root, base, head))
                return next(answers)

            with mock.patch.object(remote_test, 'read_d6_registration',
                                   return_value=self._reg()), \
                    mock.patch.object(task_advance, '_pinned_test_modules_for_repo',
                                      side_effect=search):
                with pinned_scan_once.scan():
                    self.assertIsNone(remote_test.remote_required_modules(task))
                    self.assertIsNone(remote_test.remote_required_modules(task))
                    self.assertEqual(remote_test.remote_required_modules(task),
                                     (DECLARED, PINNED))
                    self.assertEqual(remote_test.remote_required_modules(task),
                                     (DECLARED, PINNED))
            self.assertEqual(len(calls), 3)

    def test_nothing_kept_outside_scan_or_after_scan_ends(self):
        with tempfile.TemporaryDirectory() as common_dir:
            task = self._task_with_common(common_dir)
            calls = []

            def search(root, base, head, *, profile=None):
                calls.append((root, base, head))
                return (PINNED,), None

            with mock.patch.object(remote_test, 'read_d6_registration',
                                   return_value=self._reg()), \
                    mock.patch.object(task_advance, '_pinned_test_modules_for_repo',
                                      side_effect=search):
                # Outside any scan, every call searches.
                remote_test.remote_required_modules(task)
                remote_test.remote_required_modules(task)
                self.assertEqual(len(calls), 2)

                # Inside a scan, the second call reuses the first.
                with pinned_scan_once.scan():
                    remote_test.remote_required_modules(task)
                    remote_test.remote_required_modules(task)
                self.assertEqual(len(calls), 3)

                # After the scan ends normally, the next call searches again.
                remote_test.remote_required_modules(task)
                self.assertEqual(len(calls), 4)

                # After a scan ends by an error, nothing is kept either.
                with self.assertRaises(RuntimeError):
                    with pinned_scan_once.scan():
                        remote_test.remote_required_modules(task)
                        raise RuntimeError('synthetic scan error')
                self.assertEqual(len(calls), 5)

                remote_test.remote_required_modules(task)
                self.assertEqual(len(calls), 6)


if __name__ == '__main__':
    unittest.main()

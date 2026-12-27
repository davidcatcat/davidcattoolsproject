"""#3989: a test file the Task's own change removes is not a required module.

A declared test module whose file is tracked at the D6 base and absent at the
registered head is left out of the required set, so the remote-test request
does not ask for it and a receipt covering the remaining modules satisfies the
exact-head gate.  A file absent at both revisions, a file present at the head
and an unreadable revision keep the module required.

The D6 registration, the tracked-file lists and the transport are injected; the
real TestProfile, admission, receipt validation and gate run.  No Git, network
or EC2 process runs, and no test contains a credential-shaped string.
"""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from llmtool import read_scope_advice, remote_test, task_advance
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
TESTS = 'tools/llmtool/tests/'
REMOVED = 'test_removed_3989'
KEPT = 'test_kept_3989'
NEVER = 'test_never_3989'
ROOT = 'd6-root-3989'


def _path(stem):
    return TESTS + stem + '.py'


TREES = {BASE: [_path(REMOVED), _path(KEPT)], HEAD: [_path(KEPT)]}


def _record(common_dir, declared=(REMOVED, KEPT)):
    return {
        'task_id': '1' * 32, 'run_id': '2' * 32,
        'pm_session_id': 'pm-' + '3' * 32, 'successive_failures': 0,
        # The live PM runtime the receipt event is delivered to.
        'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
        'developer': {'state': 'DEVELOPER_RESPONDED', 'read_paths': [],
                      'write_paths': [_path(name) for name in declared]},
        'completion': {'executor_task_id': 'executor-3989',
                       'evidence': {'common_dir': common_dir,
                                    'result': {'result_head': HEAD}}},
        'remote_test_receipts': [], 'remote_test_outcomes': [],
        'completion_events': [], 'completion_event_tombstones': [],
    }


def _receipt(modules):
    value = {
        'task_id': '1' * 32, 'run_id': '2' * 32, 'executor_task': 'executor-3989',
        'source_sha': HEAD, 'result': 'PASS', 'modules': list(modules),
        'ran_total': len(modules), 'elapsed_s': 0.01,
        'final': ['OK'] * len(modules), 'failures': [],
        'module_results': [{'module': name, 'ran': 1, 'skipped': 0, 'final': 'OK'}
                           for name in modules],
    }
    value['receipt_digest'] = hashlib.sha256(_json_bytes(value)).hexdigest()
    return value


class _Store:
    def __init__(self, task):
        self.task = task
        self.receipts = []

    def get(self, task_id):
        return self.task

    def append_remote_test_receipt(self, task_id, saved):
        self.receipts.append(saved)
        return saved

    def append_remote_test_outcome(self, task_id, outcome):
        # A refused or failed attempt is recorded, so the test fails on it.
        self.task['remote_test_outcomes'].append(outcome)
        return {'outcome': outcome,
                'counter': len(self.task['remote_test_outcomes']) - 1,
                'created': True}

    def record_completion_event(self, task_id, **event):
        return {'event': dict(event, task_id=task_id), 'created': True}

    def record_published_pr(self, task_id, pr, head_sha):
        return {'pr': pr, 'head_sha': head_sha}


class RemovedTestModuleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.common_dir = directory.name
        self.tree_reads = []
        self.trees = dict(TREES)
        patches = [
            mock.patch.object(remote_test, 'read_d6_registration',
                              return_value=SimpleNamespace(
                                  root=ROOT, source_sha=BASE, result_sha=HEAD)),
            mock.patch.object(remote_test, '_pinned_module_names', return_value=()),
            mock.patch.object(read_scope_advice, 'git_tracked_files', self._tracked),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def _tracked(self, root, commit):
        self.tree_reads.append((root, commit))
        if commit not in self.trees:
            raise OSError('revision unreadable')
        return list(self.trees[commit])

    def test_removed_module_is_not_required_requested_or_needed_by_the_gate(self):
        # A1: required set, the EC2 and hosted requests, and the receipt gate.
        record = _record(self.common_dir)
        self.assertEqual(remote_test.remote_required_modules(record), (KEPT,))
        self.assertEqual(self.tree_reads, [(ROOT, HEAD), (ROOT, BASE)])

        sent = []

        def transport(argv, _script, _timeout):
            # sha, ref, repo path, python and the session budget precede the modules.
            sent.extend(argv[argv.index(HEAD) + 5:])
            payload = {
                'result': 'PASS', 'exit_code': 0, 'source_sha': HEAD,
                'tree': 'c' * 40, 'fetch_head': HEAD, 'modules': [KEPT],
                'identity': {'uid': 65534}, 'started_at': '2026-12-14T00:00:00Z',
                'ended_at': '2026-12-14T00:00:01Z', 'elapsed_s': 1.0,
                'ran_total': 1, 'final': ['OK'], 'failures': [], 'log_bytes': 0,
                'log_sha256': 'd' * 64, 'remote_log_path': None,
                'module_results': [{'module': KEPT, 'ran': 1, 'skipped': 0,
                                    'final': 'OK'}],
            }
            return SimpleNamespace(stdout=json.dumps(payload).encode(), stderr=b'',
                                   returncode=0)

        hosted = []
        store = _Store(record)
        with mock.patch.object(remote_test, '_fresh_pr_head', return_value=HEAD), \
                mock.patch.object(remote_test, '_pr_changed_test_modules_for_admission',
                                  return_value=()), \
                mock.patch.object(remote_test, '_select_host', return_value=('ec2-1', {
                    'host': 'ec2.example.org', 'user': 'runner',
                    'repo_path': '/home/runner/project', 'python': '/usr/bin/python3'})), \
                mock.patch.object(remote_test, '_ssh_timeout', return_value=1800), \
                mock.patch.object(remote_test, '_run_hosted',
                                  lambda *args, **kwargs: hosted.append(kwargs['modules'])):
            result = remote_test.run_remote_test(
                record['task_id'], executor_task='executor-3989', sha=HEAD,
                ref='refs/pull/17/head', modules=(), pr=17, store=store,
                transport=transport)
            remote_test.run_remote_test(
                record['task_id'], executor_task='executor-3989', sha=HEAD,
                ref='refs/pull/17/head', modules=(), pr=17, store=store, hosted=True)
        self.assertEqual(result['result'], 'PASS')
        self.assertEqual(sent, [KEPT])
        self.assertEqual(hosted, [(KEPT,)])

        record['remote_test_receipts'] = [_receipt((KEPT,))]
        state, _excerpt, receipt = task_advance._remote_test_status(
            record, {'result_head': HEAD})
        self.assertEqual((state, receipt), ('PASS', record['remote_test_receipts'][0]))

    def test_file_absent_at_base_and_head_stays_required(self):
        # A2: never created by the Task, so #4106 still answers for it.
        record = _record(self.common_dir, declared=(NEVER, KEPT))
        self.assertEqual(remote_test.remote_required_modules(record), (KEPT, NEVER))

    def test_file_present_at_head_stays_required(self):
        # A3: only absent-at-head paths are compared with the base.
        self.trees[HEAD] = list(TREES[BASE])
        record = _record(self.common_dir)
        self.assertEqual(remote_test.remote_required_modules(record), (KEPT, REMOVED))
        self.assertEqual(self.tree_reads, [(ROOT, HEAD)])

    def test_unreadable_base_or_head_keeps_the_module_required(self):
        # A4: an unknown answer never drops a module.
        for missing in (BASE, HEAD):
            with self.subTest(unreadable=missing):
                self.trees = dict(TREES)
                del self.trees[missing]
                record = _record(self.common_dir)
                self.assertEqual(remote_test.remote_required_modules(record),
                                 (KEPT, REMOVED))


if __name__ == '__main__':
    unittest.main()

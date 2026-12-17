"""#2793: the Mac label is a value of the CI profile.

The label put on a pull request to ask for the Mac check is read from the CI
profile at every place that looks for it or adds it: the merge step and the
label step of advance, and the merge train. Its default is the value main has
('mac-ci'), and a profile built without naming it has that default. Each place
is pinned here with a profile that names another label.

All GitHub reads and gh commands are fakes; nothing reaches GitHub.
"""

from __future__ import annotations

import contextlib
import copy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import (  # noqa: E402
    ci_profile,
    mac_full_suite,
    merge_train,
    merge_train_ops,
    merge_train_store,
    task_advance,
    task_completion,
)
from llmtool.ci_profile import CiProfile, default_profile  # noqa: E402

MAIN_LABEL = 'mac-ci'
ALT_LABEL = 'alt-mac-label'

_ALT_NAMES = dict(
    linux_code_check='alt-linux-check',
    docs_check='alt-docs-check',
    gateway_check='alt-gateway-check',
    ai_loop_check='alt-ai-loop-check',
    macos_check='alt-macos-check',
    linux_workflow_file='alt-linux-ci.yml',
    macos_workflow_file='alt-mac-ci.yml',
)
ALT_PROFILE = CiProfile(mac_label=ALT_LABEL, **_ALT_NAMES)

HEAD = 'a' * 40
MAIN_SHA = 'e' * 40
PR_NUMBER = 17
TASK = '1' * 32


def _gh_result(returncode=0):
    return SimpleNamespace(returncode=returncode, stdout='', stderr='')


def _label_edit(number, label):
    return ['pr', 'edit', str(number), '--add-label', label]


class ProfileDefaultTests(unittest.TestCase):
    def test_default_profile_has_the_main_label(self):
        self.assertEqual(default_profile().mac_label, MAIN_LABEL)

    def test_profile_built_without_the_label_has_the_default(self):
        self.assertEqual(CiProfile(**_ALT_NAMES).mac_label, MAIN_LABEL)

    def test_profile_naming_another_label_keeps_it(self):
        self.assertEqual(ALT_PROFILE.mac_label, ALT_LABEL)


class MergeStepTests(unittest.TestCase):
    """_merge_once looks for and adds the label of the profile it resolves."""

    def _merge(self, labels, profile=task_advance._UNSET):
        review = {'pr': PR_NUMBER, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        record = {'task_id': TASK, 'record_sha256': 'f' * 64,
                  'review_dispatch_claim': [review]}
        pr = {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'mergeable': True,
              'labels': [{'name': name} for name in labels]}
        calls = []

        def github_get(path):
            if path == 'branches/main':
                return {'commit': {'sha': MAIN_SHA}}
            if path == f'compare/{MAIN_SHA}...{HEAD}':
                return {'status': 'ahead'}
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'tools/llmtool/llmtool/module.py'}]
            if path.startswith('pulls/'):
                return pr
            return []

        def gh_runner(_root, args):
            calls.append(list(args))
            return _gh_result()

        kwargs = {} if profile is task_advance._UNSET else {'profile': profile}
        with mock.patch.object(task_advance, '_merge_checks',
                               return_value='MERGE_MACOS_CHECK_MISSING'):
            result = task_advance._merge_once(
                store=SimpleNamespace(), record=record, number=PR_NUMBER, head=HEAD,
                pr=pr, events=[event], github_get=github_get, gh_runner=gh_runner,
                root='/repo', **kwargs)
        return result, calls

    def test_default_profile_adds_the_main_label(self):
        result, calls = self._merge(labels=())
        self.assertEqual(result['step'], 'WAITING_CI', result)
        self.assertEqual(calls, [_label_edit(PR_NUMBER, MAIN_LABEL)])

    def test_profile_label_is_added_and_the_main_label_is_not_its_label(self):
        for labels in ((), (MAIN_LABEL,)):
            with self.subTest(labels=labels):
                result, calls = self._merge(labels=labels, profile=ALT_PROFILE)
                self.assertEqual(result['step'], 'WAITING_CI', result)
                self.assertEqual(calls, [_label_edit(PR_NUMBER, ALT_LABEL)])

    def test_profile_label_present_is_not_added_again(self):
        result, calls = self._merge(labels=(ALT_LABEL,), profile=ALT_PROFILE)
        self.assertEqual(result['codes'], ['MERGE_REQUIRED_CHECK_MISSING'])
        self.assertEqual(calls, [])


class _LabelStore:
    def get(self, task_id):
        if task_id != TASK:
            raise KeyError(task_id)
        return {'task_id': TASK, 'completion': {'executor_task_id': 'executor-1'}}

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        return None


class LabelStepTests(unittest.TestCase):
    """label_mac_ci_for_skipped_check reads the label from its profile."""

    def _label(self, labels, events=(), **extra):
        pr = {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open',
              'merged': False, 'mergeable': True,
              'labels': [{'name': name} for name in labels]}
        d6 = {'root': '/repo/task', 'task_id': 'executor-1', 'result_head': HEAD,
              'recorded_result_head': HEAD, 'dirty': False, 'state': 'CLEAN'}
        calls = []

        def github_get(path):
            if path == f'pulls/{PR_NUMBER}':
                return pr
            if path == f'issues/{PR_NUMBER}/events?per_page=100':
                return [{'event': 'labeled', 'label': {'name': name},
                         'created_at': '2026-01-01T00:00:00Z'} for name in events]
            if path.startswith('actions/runs?'):
                return {'workflow_runs': []}
            return []

        def runner(_root, args):
            calls.append(list(args))
            return _gh_result()

        with mock.patch.object(task_advance, '_d6_snapshot', return_value=d6), \
                mock.patch.object(task_advance, '_pr_snapshot', return_value=pr), \
                mock.patch.object(task_advance, '_merge_checks',
                                  return_value='MERGE_MACOS_CHECK_SKIPPED'):
            result = task_advance.label_mac_ci_for_skipped_check(
                task_id=TASK, store=_LabelStore(), pr_number=PR_NUMBER,
                github_get=github_get, merge_gh_runner=runner, cwd='/repo', **extra)
        return result, calls

    def test_default_profile_adds_the_main_label(self):
        result, calls = self._label(labels=())
        self.assertEqual(result['step'], 'WAITING_CI', result)
        self.assertEqual(calls, [_label_edit(PR_NUMBER, MAIN_LABEL)])

    def test_profile_label_is_added_and_the_main_label_is_not_its_label(self):
        for labels in ((), (MAIN_LABEL,)):
            with self.subTest(labels=labels):
                result, calls = self._label(labels=labels, profile=ALT_PROFILE)
                self.assertEqual(result['step'], 'WAITING_CI', result)
                self.assertEqual(calls, [_label_edit(PR_NUMBER, ALT_LABEL)])

    def test_labeled_events_of_the_profile_label_decide_the_no_run_stop(self):
        # Long past the policy wait with no Mac run: only the profile label's event stops.
        result, calls = self._label(labels=(ALT_LABEL,), events=(ALT_LABEL,),
                                    profile=ALT_PROFILE)
        self.assertEqual(result['codes'], [task_advance.MAC_CI_LABEL_NO_RUN])
        self.assertEqual(calls, [])
        result, calls = self._label(labels=(ALT_LABEL,), events=(MAIN_LABEL,),
                                    profile=ALT_PROFILE)
        self.assertEqual((result['step'], result['codes']), ('WAITING_CI', []))
        self.assertEqual(calls, [])


def _git(root, *args):
    env = {
        'PATH': os.environ.get('PATH') or '/usr/bin:/bin', 'HOME': str(root), 'LC_ALL': 'C',
        'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
        'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid',
        'GIT_AUTHOR_DATE': '2026-12-01T00:00:00Z',
        'GIT_COMMITTER_DATE': '2026-12-01T00:00:00Z',
    }
    completed = subprocess.run(['git', *args], cwd=str(root), env=env, check=True,
                               capture_output=True, text=True)
    return completed.stdout.strip()


TRAIN_ID = 'train-mac-label-2793'
TRAIN_PR = 902
TASK_A = 'a' * 32
TASK_B = 'b' * 32
PR_A = 101
PR_B = 102


def _pull(number, head, labels=()):
    return {'number': number, 'state': 'open', 'merged': False, 'mergeable': True,
            'head': {'sha': head}, 'labels': [{'name': name} for name in labels]}


def _task(task_id, pr, head):
    return {
        'task_id': task_id, 'run_id': 'e' * 32, 'merge_attempt': None,
        'review_dispatch_claim': [{
            'pr': pr, 'head_sha': head, 'state': 'COMPLETED', 'version': 1,
            'review_result': {'verdict': 'PASS'}}],
        'completion_events': [{
            'source': 'REVIEWER', 'source_sha': head, 'version': 1,
            'outcome': 'REVIEW_PASS'}],
    }


def _member(task_id, pr, head):
    return {'task_id': task_id, 'pr': pr, 'head': head,
            'executor_task': 'train-mac-label-2793-20261201',
            'review_version': 1, 'linux_check_run_id': None, 'macos_check_run_id': None,
            'remote_test_receipt_digest': 'abcdef12'}


class _TrainGitHub:
    def __init__(self):
        self.pulls, self.files, self.checks = {}, {}, {}

    def __call__(self, path):
        parts = path.split('/')
        if parts[0] == 'pulls' and path.endswith('/files?per_page=100'):
            return copy.deepcopy(self.files[int(parts[1])])
        if parts[0] == 'pulls' and len(parts) == 2:
            return copy.deepcopy(self.pulls[int(parts[1])])
        if parts[0] == 'commits' and path.endswith('/check-runs?per_page=100'):
            runs = self.checks[parts[1]]
            return {'total_count': len(runs), 'check_runs': copy.deepcopy(runs)}
        if parts[0] == 'issues' and path.endswith('/comments?per_page=100'):
            return []
        raise LookupError(path)


class _TrainStore:
    def __init__(self, records):
        self.records = records

    def get(self, task_id):
        return copy.deepcopy(self.records[task_id])


class MergeTrainTests(unittest.TestCase):
    """The train resolves no profile: its label comes from the default profile."""

    @classmethod
    def setUpClass(cls):
        if shutil.which('git') is None:
            raise unittest.SkipTest('git is required')
        cls._repo_dir = tempfile.TemporaryDirectory(prefix='merge-train-mac-label-')
        root = Path(cls._repo_dir.name) / 'repo'
        root.mkdir()
        _git(root, 'init', '-q')
        _git(root, 'symbolic-ref', 'HEAD', 'refs/heads/main')
        (root / 'base.txt').write_text('base\n', encoding='utf-8')
        _git(root, 'add', 'base.txt')
        _git(root, 'commit', '-q', '-m', 'base')
        main = _git(root, 'rev-parse', 'HEAD')
        heads = []
        for name in ('a', 'b'):
            _git(root, 'checkout', '-q', '-b', 'member-' + name, main)
            (root / (name + '.txt')).write_text(name + '\n', encoding='utf-8')
            _git(root, 'add', name + '.txt')
            _git(root, 'commit', '-q', '-m', 'member ' + name)
            heads.append(_git(root, 'rev-parse', 'HEAD'))
        _git(root, 'checkout', '-q', 'main')
        built = merge_train.build_candidate(
            str(root), main, [(TASK_A, heads[0]), (TASK_B, heads[1])])
        if built['head'] is None:
            raise AssertionError(built)
        cls.root = str(root)
        cls.main = main
        cls.head_a, cls.head_b = heads
        cls.train_head = built['head']

    @classmethod
    def tearDownClass(cls):
        cls._repo_dir.cleanup()

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='merge-train-mac-label-root-')
        self.addCleanup(directory.cleanup)
        self.train_root = str(Path(directory.name) / 'tasks')
        self.store = _TrainStore({TASK_A: _task(TASK_A, PR_A, self.head_a),
                                  TASK_B: _task(TASK_B, PR_B, self.head_b)})
        patcher = mock.patch.object(task_completion, 'read_authenticated_main_sha',
                                    return_value=self.main)
        patcher.start()
        self.addCleanup(patcher.stop)
        suite_patcher = mock.patch(
            'llmtool.mac_full_due.request_train_full',
            return_value=mac_full_suite.MAC_FULL_SUITE_DISPATCHED)
        suite_patcher.start()
        self.addCleanup(suite_patcher.stop)
        merge_train_store.create({
            'schema_version': 1, 'train_id': TRAIN_ID, 'main_sha': self.main,
            'members': [_member(TASK_A, PR_A, self.head_a),
                        _member(TASK_B, PR_B, self.head_b)],
            'excluded': [], 'train_branch': 'llmtool/train-' + TRAIN_ID,
            'train_head': self.train_head, 'train_pr': TRAIN_PR, 'state': 'BUILT',
            'merge_attempt': None, 'merge_sha': None,
            'created_at': '2026-12-01T00:00:00Z'}, root=self.train_root)

    def _merge(self, profile, train_labels):
        github = _TrainGitHub()
        github.pulls[PR_A] = _pull(PR_A, self.head_a)
        github.pulls[PR_B] = _pull(PR_B, self.head_b)
        github.pulls[TRAIN_PR] = _pull(TRAIN_PR, self.train_head, train_labels)
        github.files[TRAIN_PR] = [{'filename': 'tools/llmtool/llmtool/example.py'}]
        # Only the Linux check: the Mac check is missing at the train head.
        github.checks[self.train_head] = [{
            'name': profile.linux_code_check, 'head_sha': self.train_head,
            'status': 'completed', 'conclusion': 'success'}]
        calls = []

        def gh_runner(_root, args):
            calls.append(list(args))
            return _gh_result()

        with mock.patch.object(ci_profile, 'default_profile', return_value=profile):
            result = merge_train_ops.merge_train(
                TRAIN_ID, store=self.store, github_get=github, gh_runner=gh_runner,
                root=self.root, train_root=self.train_root)
        return result, calls

    def test_default_profile_adds_the_main_label(self):
        result, calls = self._merge(default_profile(), ())
        self.assertEqual(result['step'], 'WAITING_CI', result)
        self.assertEqual(calls, [_label_edit(TRAIN_PR, MAIN_LABEL)])

    def test_profile_label_is_added_and_the_main_label_is_not_its_label(self):
        for labels in ((), (MAIN_LABEL,)):
            with self.subTest(labels=labels):
                result, calls = self._merge(ALT_PROFILE, labels)
                self.assertEqual(result['step'], 'WAITING_CI', result)
                self.assertEqual(calls, [_label_edit(TRAIN_PR, ALT_LABEL)])

    def test_profile_label_present_is_not_added_again(self):
        result, calls = self._merge(ALT_PROFILE, (ALT_LABEL,))
        self.assertEqual(result['codes'], ['MERGE_REQUIRED_CHECK_MISSING'])
        self.assertEqual(calls, [])


if __name__ == '__main__':
    unittest.main()

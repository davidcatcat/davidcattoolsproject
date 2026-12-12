"""#4139: the user-level formal review setting, and task advance / merge with it off.

Source: Owner decision of 2026-12-12 (#4139, relay c7648178479, decision 3, a
relayed record). The setting is injected (patched) in the advance and merge
tests; the reader itself is tested with files in a temporary place.
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import formal_review_setting, task_advance

import test_task_advance as advance_fixture

HEAD = advance_fixture.HEAD


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


class SettingFileTests(unittest.TestCase):
    """Acceptance 6: read fresh from the user-level file; any doubt keeps it required."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='formal-review-setting-')
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.path = formal_review_setting.setting_path(self.home)
        self.path.parent.mkdir(parents=True)

    def write(self, data):
        self.path.write_bytes(data if type(data) is bytes else json.dumps(data).encode('utf-8'))

    def test_path_is_beside_the_other_user_settings(self):
        self.assertEqual(self.path, self.home / '.config' / 'llmtool' / 'formal-review.json')

    def test_absent_file_keeps_formal_pass_required(self):
        self.assertTrue(formal_review_setting.required(self.path))

    def test_exact_values(self):
        self.write({'formal_review': 'not_required'})
        self.assertFalse(formal_review_setting.required(self.path))
        self.write({'formal_review': 'required'})
        self.assertTrue(formal_review_setting.required(self.path))

    def test_read_fresh_on_each_use(self):
        self.write({'formal_review': 'not_required'})
        self.assertFalse(formal_review_setting.required(self.path))
        self.path.unlink()
        self.assertTrue(formal_review_setting.required(self.path))
        self.write({'formal_review': 'not_required'})
        self.assertFalse(formal_review_setting.required(self.path))

    def test_other_value_keeps_formal_pass_required(self):
        for value in ('off', 'NOT_REQUIRED', 'not_required ', False, None, 0, ['not_required']):
            with self.subTest(value=value):
                self.write({'formal_review': value})
                self.assertTrue(formal_review_setting.required(self.path))

    def test_other_shape_keeps_formal_pass_required(self):
        for data in ([{'formal_review': 'not_required'}], 'not_required',
                     {'formal_review': 'not_required', 'extra': 1}, {},
                     b'not json', b'\xff\xfe', b''):
            with self.subTest(data=data):
                self.write(data)
                self.assertTrue(formal_review_setting.required(self.path))

    def test_unreadable_place_keeps_formal_pass_required(self):
        # A directory at the path and a symlink to a valid file are never read.
        self.path.mkdir()
        self.assertTrue(formal_review_setting.required(self.path))
        self.path.rmdir()
        target = self.home / 'target.json'
        target.write_text(json.dumps({'formal_review': 'not_required'}), encoding='utf-8')
        os.symlink(target, self.path)
        self.assertTrue(formal_review_setting.required(self.path))

    def test_default_path_reads_the_home_setting(self):
        self.write({'formal_review': 'not_required'})
        with patch.object(Path, 'home', return_value=self.home):
            self.assertFalse(formal_review_setting.required())


def _ready_completion():
    """A completion made with no formal review, ready at HEAD."""
    return {'executor_task_id': 'executor-1', 'state': 'PM_EVIDENCE_READY',
            'evidence': {'result': {'result_head': HEAD},
                         'review_pr_ci': {'pr_number': 17, 'head_sha': HEAD,
                                          'formal_review_state': 'NOT_REQUIRED'}},
            'missing_gates': []}


class AdvanceWithoutFormalReviewTests(unittest.TestCase):
    """Acceptance 2 and 3 for task advance, the setting off (injected)."""

    def advance(self, record, *, security_code=None):
        store = advance_fixture.CiGateStore(record)
        dispatched, completed, calls = [], [], []
        reply = ({'total_count': 1, 'check_runs': [advance_fixture.check_run()]},
                 [{'filename': 'src/app.py'}])

        def complete(args, *, store):
            completed.append(args)
            store.record['completion'] = _ready_completion()
            return 0

        gh_runner = lambda *_args: subprocess.CompletedProcess([], 0)
        with patch('llmtool.formal_review_setting.required', return_value=False), \
             patch('llmtool.formal_review_setting.security_gate_code',
                   return_value=security_code) as gate, \
             patch.object(task_advance, '_d6_snapshot', return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=record['task_id'], store=store, pr_number=17,
                github_get=advance_fixture.ci_github_get(reply, calls),
                dispatch_review_call=lambda **kw: dispatched.append(kw) or {'sent': True},
                repair_review_call=lambda **kw: {'repair': 'sent'},
                run_task_complete_call=complete,
                publish_gh_runner=gh_runner, merge_gh_runner=gh_runner)
        return result, dispatched, completed, gate

    def test_passing_tests_and_checks_go_to_completion_then_ready_to_merge(self):
        record = advance_fixture.base_record()
        result, dispatched, completed, gate = self.advance(record)
        self.assertEqual(result['step'], 'RUN_TASK_COMPLETE', result)
        self.assertEqual(dispatched, [])
        self.assertEqual(len(completed), 1)
        self.assertIsNone(completed[0].reviewer_task)
        self.assertEqual(completed[0].pr, 17)
        self.assertEqual(gate.call_args.args[1:], (17, HEAD))
        # The next advance finds the completion ready at the exact head.
        result, dispatched, completed, _ = self.advance(record)
        self.assertEqual(result['step'], 'READY_FOR_INTEGRATION', result)
        self.assertEqual((dispatched, completed), ([], []))

    def test_pr_needing_security_review_is_refused(self):
        record = advance_fixture.base_record()
        result, dispatched, completed, _ = self.advance(
            record, security_code='SECURITY_REVIEW_REQUIRED')
        self.assertEqual((result['step'], result['codes']),
                         ('REFUSED', ['SECURITY_REVIEW_REQUIRED']))
        self.assertEqual((dispatched, completed), ([], []))


class MergeStepWithoutFormalReviewTests(unittest.TestCase):
    """Acceptance 2, 3 and 4 for the merge step, the setting off (injected)."""

    LINUX = advance_fixture.TaskAdvanceMergeCurrentMainTests.LINUX
    MACOS = advance_fixture.TaskAdvanceMergeCurrentMainTests.MACOS

    def merge(self, *, completion=None, check_runs=None, labels=('mac-ci',),
              security_code=None, required=False):
        check_runs = [self.LINUX, self.MACOS] if check_runs is None else check_runs
        record = advance_fixture.base_record(
            record_sha256='r' * 64,
            completion=_ready_completion() if completion is None else completion)
        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
              'mergeable': True, 'mergeable_state': 'clean',
              'labels': [{'name': name} for name in labels]}
        calls, claims = [], []

        class Store:
            def get(self, _task_id):
                return record

            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                claims.append(dict(merge_attempt))

        def github_get(path):
            if path == 'branches/main':
                return {'commit': {'sha': advance_fixture.MAIN_SHA}}
            if path.startswith('compare/'):
                return {'status': 'ahead'}
            if path.startswith('commits/'):
                return {'total_count': len(check_runs), 'check_runs': check_runs}
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'tools/llmtool/llmtool/module.py'}]
            if path == 'pulls/17':
                return pr
            return []

        def gh_runner(_root, args):
            calls.append(args)
            return type('R', (), {'returncode': 0})()

        with patch('llmtool.formal_review_setting.required', return_value=required), \
             patch('llmtool.formal_review_setting.security_gate_code',
                   return_value=security_code) as gate, \
             patch('llmtool.mac_full_suite.request_full_suite',
                   return_value='MAC_FULL_SUITE_DISPATCHED'), \
             patch.object(task_advance, '_d6_snapshot', return_value=advance_fixture.d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=record['task_id'], store=Store(), pr_number=17, merge=True,
                github_get=github_get, merge_gh_runner=gh_runner)
        return result, calls, claims, gate

    def assert_refused(self, outcome, code=None):
        result, calls, claims, _ = outcome
        self.assertEqual(result['step'], 'MERGE_REFUSED', result)
        if code is not None:
            self.assertEqual(result['codes'], [code])
        self.assertFalse(any(len(call) > 1 and call[1] == 'merge' for call in calls))
        self.assertEqual(claims, [])

    def test_ready_pr_merges_without_formal_review(self):
        result, calls, claims, gate = self.merge()
        self.assertEqual(result['step'], 'MERGED', result)
        self.assertEqual(calls[0], ['pr', 'merge', '17', '--squash', '--match-head-commit', HEAD])
        self.assertEqual([claim['state'] for claim in claims], ['CLAIMED', 'MERGED'])
        self.assertEqual(gate.call_args.args[1:], (17, HEAD))
        comment = next(call for call in calls if call[1] == 'comment')
        self.assertIn('formal_review=not_required', comment[-1])

    def test_pr_needing_security_review_is_refused(self):
        self.assert_refused(self.merge(security_code='SECURITY_REVIEW_REQUIRED'),
                            'SECURITY_REVIEW_REQUIRED')

    def test_completion_not_ready_at_head_is_refused(self):
        completion = dict(_ready_completion(), state='WAITING_REVIEW')
        self.assert_refused(self.merge(completion=completion),
                            task_advance.MERGE_COMPLETION_NOT_READY)

    def test_missing_or_failed_required_check_still_refuses(self):
        failed_linux = dict(self.LINUX, conclusion='failure')
        for check_runs in ([self.MACOS], [failed_linux, self.MACOS]):
            with self.subTest(check_runs=check_runs):
                self.assert_refused(self.merge(check_runs=check_runs))

    def test_mac_label_added_when_otherwise_ready(self):
        result, calls, claims, _ = self.merge(check_runs=[self.LINUX], labels=())
        self.assertEqual(result['step'], 'WAITING_CI', result)
        self.assertEqual(calls, [['pr', 'edit', '17', '--add-label', 'mac-ci']])
        self.assertEqual(claims, [])

    def test_setting_on_still_needs_formal_pass(self):
        # Acceptance 5: with the formal PASS required, no formal PASS refuses.
        self.assert_refused(self.merge(required=True))


if __name__ == '__main__':
    unittest.main()

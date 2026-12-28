"""Project publish runs checks on the recorded commit before any push (#2793)."""

import concurrent.futures
import contextlib
import copy
import dataclasses
import json
from pathlib import Path
import subprocess
import threading
import unittest
from unittest import mock

from llmtool import local_check_runner, project_check_step, project_check_store as decisions
from llmtool import project_checks, review_repair, task_advance
from llmtool.errors import LLMToolError
import test_project_publish_advance_2793 as base
import test_task_advance


class PublishChecksTests(base._Base):
    def setUp(self):
        super().setUp()
        self.project.permissions.update(branch_push=True, pull_request_write=True)
        self.project.declared_checks = task_advance._declared_checks({'checks': [
            {'name': name, 'mode': 'local', 'command': ['make', name]}
            for name in ('unit', 'lint')]})
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        self.events = []
        self.mode = 'pass'
        # In mode 'move': the event after which, and the HEAD read at which, it moves.
        self.move_at = ('lint', 2)  # Movement inside the push adapter.
        self.pull = None

    def store(self, record):
        store = super().store(record)
        store.record_published_pr = mock.Mock()
        return store

    def record_result(self, **kwargs):
        head = super().record_result(**kwargs)
        self.events.append(('record', head))
        return None if self.mode == 'missing' else head

    def local_check(self, argv, directory, timeout, limit, env):
        path = Path(directory) / 'notes.txt'
        self.events.append((argv[-1], self.fx.registered_head(), path.read_text()))
        path.write_text('modified in copy')
        result = super().local_check(argv, directory, timeout, limit, env)
        if self.mode == 'fail':
            return dataclasses.replace(result, exit_code=1)
        if self.mode == 'timeout':
            return dataclasses.replace(result, status=local_check_runner.STATUS_TIMEOUT,
                                       exit_code=None)
        if self.mode == 'refuse' or (
                self.mode == 'refuse_lint' and argv[-1] == 'lint'):
            raise OSError
        if self.mode == 'trust':
            self.project = copy.copy(self.project)
            self.project.trust_digest = 'b' * 64
        return result

    def push(self, root, common, slug, origins, head, branch):
        record = decisions.load_project_check_record(
            base.KEY, base.TASK_ID, head, self.project.trust_digest)
        self.events.append(('push', head, record.decision, record.checks)
                           if record else ('push', head, None, ()))
        self.remote[branch] = head

    def gh(self, root, args):
        self.events.append(('pr', args[3]))
        if args[3] == 'GET':
            response = [] if self.pull is None else [self.pull]
        else:
            repo = {'full_name': base.SLUG}
            self.pull = response = {
                'number': 17, 'state': 'open', 'base': {'ref': 'main', 'repo': repo},
                'head': {'ref': 'task', 'repo': repo, 'sha': self.remote['task']}}
        return subprocess.CompletedProcess(args, 0, json.dumps(response))

    @contextlib.contextmanager
    def stand_ins(self, selected=base.KEY):
        original = base.runner.run_project_git
        reads = 0

        def git(root, common, args, **kwargs):
            nonlocal reads
            if (self.mode == 'move' and self.events and self.events[-1][0] == self.move_at[0]
                    and args == ['rev-parse', '--verify', 'HEAD']):
                reads += 1
                if reads == self.move_at[1]:
                    return base.runner.ProjectGitResult((self.fx.start + '\n').encode(), 0)
            return original(root, common, args, **kwargs)

        with super().stand_ins(selected), \
                mock.patch.object(base.runner, 'run_project_git', side_effect=git), \
                mock.patch.object(base.network, 'push_commit', side_effect=self.push), \
                mock.patch.object(task_advance, '_project_publish_gh', side_effect=self.gh):
            yield

    def resume(self):
        self.registration = dataclasses.replace(
            self.registration, result_sha=self.fx.registered_head())
        return self.advance(self.task())

    def test_order_and_reuse_on_matching_remote(self):
        first = self.advance(self.task())
        head = self.fx.registered_head()
        self.assertEqual(first['codes'], [])
        self.assertEqual(first['pr'], 17)
        self.assertEqual(self.events, [
            ('record', head), ('unit', head, 'plain notes\n'), ('lint', head, 'plain notes\n'),
            ('push', head, decisions.DECISION_PASSED, ('unit', 'lint')),
            ('pr', 'GET'), ('pr', 'POST')])
        self.events.clear()
        self.assertEqual(self.resume()['pr'], 17)
        self.assertEqual(self.events, [('pr', 'GET')])
        self.assert_nothing_unprotected()

    def assert_stop(self, mode, *codes):
        self.mode = mode
        first = self.advance(self.task())
        self.assertEqual(first['codes'], list(codes))
        self.assertEqual(first['check'], 'unit')
        self.assertEqual(self.resume()['codes'], list(codes))
        self.assertEqual([event[0] for event in self.events], ['record', 'unit'])

    def test_failure(self):
        # The repair after a failure (#5112) has its own module; its start is refused here.
        with mock.patch.object(review_repair, 'repair_project_check',
                               side_effect=LLMToolError('REPAIR_STAND_IN')):
            self.assert_stop('fail', 'PROJECT_CHECK_FAILED', 'REPAIR_STAND_IN')

    def test_timeout(self):
        self.assert_stop('timeout', 'PROJECT_CHECK_NOT_FINISHED')

    def test_runner_refusal(self):
        self.mode = 'refuse'
        first = self.advance(self.task())
        self.assertEqual(first['codes'], ['PROJECT_DECLARED_CHECKS_REFUSED'])
        self.assertEqual(first['check'], 'unit')
        head = self.fx.registered_head()
        self.mode = 'pass'
        resumed = self.resume()
        self.assertEqual(resumed['codes'], [])
        self.assertEqual(resumed['pr'], 17)
        self.assertEqual(self.events, [
            ('record', head), ('unit', head, 'plain notes\n'),
            ('unit', head, 'plain notes\n'), ('lint', head, 'plain notes\n'),
            ('push', head, decisions.DECISION_PASSED, ('unit', 'lint')),
            ('pr', 'GET'), ('pr', 'POST')])

    def test_refused_second_check_reruns_all_checks_then_reuses_pass(self):
        self.mode = 'refuse_lint'
        first = self.advance(self.task())
        head = self.fx.registered_head()
        self.assertEqual(first['codes'], ['PROJECT_DECLARED_CHECKS_REFUSED'])
        self.assertEqual(first['check'], 'lint')
        self.assertEqual(self.events, [
            ('record', head), ('unit', head, 'plain notes\n'),
            ('lint', head, 'plain notes\n')])

        self.mode = 'pass'
        self.events.clear()
        second = self.resume()
        self.assertEqual((second['codes'], second['pr'], second['head']),
                         ([], 17, head))
        self.assertEqual(self.events, [
            ('unit', head, 'plain notes\n'), ('lint', head, 'plain notes\n'),
            ('push', head, decisions.DECISION_PASSED, ('unit', 'lint')),
            ('pr', 'GET'), ('pr', 'POST')])
        with self.stand_ins():
            record = decisions.load_project_check_record(
                base.KEY, base.TASK_ID, head, self.project.trust_digest)
        self.assertEqual(record.decision, decisions.DECISION_PASSED)
        self.assertEqual(
            [(entry.check, entry.outcome) for entry in record.entries],
            [('unit', decisions.OUTCOME_PASS), ('lint', decisions.OUTCOME_PASS)])

        self.events.clear()
        third = self.resume()
        self.assertEqual((third['codes'], third['pr'], third['head']),
                         ([], 17, head))
        self.assertEqual(self.events, [('pr', 'GET')])
        with self.stand_ins():
            record = decisions.load_project_check_record(
                base.KEY, base.TASK_ID, head, self.project.trust_digest)
            self.assertEqual(record.decision, decisions.DECISION_PASSED)
            self.assertEqual(decisions.claim_project_check_record(
                base.KEY, base.TASK_ID, head, self.project.trust_digest,
                ('unit', 'lint')),
                decisions.ProjectCheckClaim(decisions.CLAIM_REUSE,
                                           decisions.DECISION_PASSED))

    def test_two_calls_at_the_same_time_run_the_checks_once(self):
        self.mode = 'refuse'
        self.assertEqual(self.advance(self.task())['codes'],
                         ['PROJECT_DECLARED_CHECKS_REFUSED'])
        head = self.fx.registered_head()
        export_dir = self.fx.base / 'export'
        export_dir.mkdir()
        (export_dir / 'notes.txt').write_text('plain notes\n', encoding='utf-8')

        @contextlib.contextmanager
        def export(_head):
            yield export_dir

        started = threading.Event()
        release = threading.Event()
        runs = []
        original = self.local_check

        def blocking(argv, directory, timeout, limit, env):
            runs.append(argv[-1])
            started.set()
            if not release.wait(5):
                raise AssertionError('local check was not released')
            return original(argv, directory, timeout, limit, env)

        barrier = threading.Barrier(2)

        def call():
            barrier.wait(timeout=5)
            return project_check_step.publish_checks(
                base.KEY, base.TASK_ID, head, self.project.trust_digest,
                self.project.declared_checks.checks, export)

        self.mode = 'pass'
        with self.stand_ins(), mock.patch.object(
                local_check_runner, 'run_local_check', side_effect=blocking), \
                concurrent.futures.ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(call) for _ in range(2)]
            self.assertTrue(started.wait(5))
            release.set()
            answers = [future.result(timeout=10) for future in calls]
            record = decisions.load_project_check_record(
                base.KEY, base.TASK_ID, head, self.project.trust_digest)
        self.assertEqual(answers, [(decisions.DECISION_PASSED, None)] * 2)
        self.assertEqual(runs, ['unit', 'lint'])
        self.assertEqual(record.decision, decisions.DECISION_PASSED)
        self.assertEqual(
            [entry.check for entry in record.entries], ['unit', 'lint'])

    def test_partial_record_blocks_reentry(self):
        with mock.patch.object(decisions, 'save_project_check_decision', side_effect=OSError):
            first = self.advance(self.task())
        self.assertEqual(first['codes'], ['PROJECT_DECLARED_CHECKS_REFUSED'])
        self.assertEqual(self.resume()['codes'], first['codes'])
        self.assertEqual([event[0] for event in self.events], ['record', 'unit', 'lint'])

    def test_remote_only_publishes_without_a_local_record(self):
        self.project.declared_checks = task_advance._declared_checks({'checks': [
            {'name': 'device', 'mode': 'remote', 'command': ['make', 'device']}]})
        first = self.advance(self.task())
        head = self.fx.registered_head()
        self.assertEqual((first['codes'], first['pr'], first['head']), ([], 17, head))
        self.assertEqual(self.events, [
            ('record', head), ('push', head, None, ()), ('pr', 'GET'), ('pr', 'POST')])
        self.assertIsNone(decisions.load_project_check_record(
            base.KEY, base.TASK_ID, head, self.project.trust_digest))
        self.assertIsNone(decisions.load_project_remote_check_record(
            base.KEY, base.TASK_ID, head, self.project.trust_digest))
        self.assert_nothing_unprotected()

    def test_remote_is_not_run_or_stored_with_local_checks_at_publish(self):
        self.project.declared_checks = task_advance._declared_checks({'checks': [
            {'name': 'unit', 'mode': 'local', 'command': ['make', 'unit']},
            {'name': 'device', 'mode': 'remote', 'command': ['make', 'device']}]})
        first = self.advance(self.task())
        head = self.fx.registered_head()
        self.assertEqual((first['codes'], first['pr'], first['head']), ([], 17, head))
        self.assertEqual(self.events, [
            ('record', head), ('unit', head, 'plain notes\n'),
            ('push', head, decisions.DECISION_PASSED, ('unit',)),
            ('pr', 'GET'), ('pr', 'POST')])
        self.assertIsNone(decisions.load_project_remote_check_record(
            base.KEY, base.TASK_ID, head, self.project.trust_digest))
        self.assert_nothing_unprotected()

    def test_empty_list_publishes_without_a_check_record(self):
        self.project.declared_checks = task_advance._declared_checks({'checks': []})
        first = self.advance(self.task())
        head = self.fx.registered_head()
        self.assertEqual((first['codes'], first['pr'], first['head']), ([], 17, head))
        self.assertEqual(self.events, [
            ('record', head), ('push', head, None, ()), ('pr', 'GET'), ('pr', 'POST')])
        self.assert_nothing_unprotected()

    def test_empty_list_keeps_the_trust_check(self):
        self.project.declared_checks = task_advance._declared_checks({'checks': []})
        original = task_advance._require_project_checks

        def change_trust(*args):
            original(*args)
            self.project = copy.copy(self.project)
            self.project.trust_digest = 'b' * 64

        with mock.patch.object(task_advance, '_require_project_checks',
                               side_effect=change_trust):
            self.assertEqual(self.advance(self.task())['codes'],
                             ['PROJECT_DECLARED_CHECKS_REFUSED'])
        self.assertEqual([event[0] for event in self.events], ['record'])

    def test_empty_list_keeps_the_head_check(self):
        self.project.declared_checks = task_advance._declared_checks({'checks': []})
        self.mode, self.move_at = 'move', ('record', 1)
        self.assertEqual(self.advance(self.task())['codes'], ['PUBLISH_HEAD_MOVED'])
        self.assertEqual([event[0] for event in self.events], ['record'])

    def test_invalid_and_github_only(self):
        self.project.declared_checks = None
        self.assertEqual(self.advance(self.task())['codes'],
                         ['PROJECT_DECLARED_CHECKS_REFUSED'])
        self.assertEqual([event[0] for event in self.events], ['record'])
        self.events.clear()
        self.registration = dataclasses.replace(
            self.registration, result_sha=self.fx.registered_head())
        github = project_checks.ProjectCheck('ci', 'github', github_check='ci')
        self.project.declared_checks = project_checks.ProjectChecksResult(
            project_checks.CONFIGURED, (github,))
        first = self.advance(self.task())
        head = self.fx.registered_head()
        self.assertEqual((first['codes'], first['pr'], first['head']), ([], 17, head))
        self.assertEqual(self.events, [
            ('push', head, None, ()), ('pr', 'GET'), ('pr', 'POST')])
        self.assertIsNone(decisions.load_project_check_record(
            base.KEY, base.TASK_ID, head, self.project.trust_digest))

    def test_missing_record_reply(self):
        self.mode = 'missing'
        self.assertEqual(self.advance(self.task())['codes'], ['PUBLISH_RESULT_RECORD_FAILED'])
        self.assertEqual([event[0] for event in self.events], ['record'])

    def test_changed_trust(self):
        self.mode = 'trust'
        self.assertEqual(self.advance(self.task())['codes'], ['PROJECT_DECLARED_CHECKS_REFUSED'])
        self.assertEqual([event[0] for event in self.events], ['record', 'unit', 'lint'])

    def test_moved_head_at_push(self):
        self.mode = 'move'
        self.assertEqual(self.advance(self.task())['codes'], ['PUBLISH_HEAD_MOVED'])
        self.assertEqual([event[0] for event in self.events], ['record', 'unit', 'lint'])


class OwnPublishTests(unittest.TestCase):
    def test_own_publish_skips_project_checks(self):
        fixture = test_task_advance.TaskAdvancePublishTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.change_file()
        with mock.patch.object(task_advance, '_require_project_checks') as gate:
            self.assertEqual(fixture.publish()['pr'], 23)
            gate.assert_not_called()
        self.assertEqual(fixture.pushed_head(), fixture.head())

"""#2793 tests for llmtool.project_remote_checks.

The setting reader and the remote runner are stand-ins.  No SSH process is
started by the tests; the only subprocess holds a store lock and is killed to
pin that a dead call releases the lock for a later one.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from llmtool import project_check_store as store
from llmtool import project_remote_checks as remote
from llmtool import remote_check_runner, remote_check_setting
from llmtool.local_check_runner import (
    MAX_OUTPUT_BYTES,
    MAX_TIMEOUT_SECONDS,
    STATUS_EXITED,
    STATUS_TIMEOUT,
    LocalCheckResult,
    StreamDigest,
)
from llmtool.project_checks import ProjectCheck

PROJECT = 'sample-project'
TASK = 'a' * 32
HEAD = 'c' * 40
OTHER_HEAD = 'd' * 40
TRUST = 'e' * 64
USER = 'builder'
HOST = 'build-host.example'
REPO_PATH = '/srv/example-project'
PLACE = {'id': 'build-one', 'user': USER, 'host': HOST}


def _digest(letter: str, seen: int = 4) -> StreamDigest:
    return StreamDigest(
        sha256=letter * 64,
        bytes_seen=seen,
        bytes_read=seen,
        bytes_truncated=0,
    )


def _result(exit_code: int | None = 0, status: str = STATUS_EXITED,
            mode: str = 'remote') -> LocalCheckResult:
    return LocalCheckResult(
        status=status,
        exit_code=exit_code,
        duration_seconds=0.25,
        stdout=_digest('a'),
        stderr=_digest('b'),
        execution_mode=mode,
    )


def _found() -> dict:
    return {
        'ok': True,
        'code': remote_check_setting.REMOTE_CHECK_SETTING_FOUND,
        'place': dict(PLACE),
        'repo_path': REPO_PATH,
    }


def _remote_checks(*names: str) -> tuple[ProjectCheck, ...]:
    return tuple(
        ProjectCheck(
            name=name,
            mode='remote',
            command=('run', name),
            required=True,
        )
        for name in names
    )


class SettingStandIn:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def __call__(self, project):
        self.calls.append(project)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


class RunnerStandIn:
    def __init__(self, outcomes):
        self.outcomes = outcomes
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(dict(kwargs))
        name = kwargs['argv'][-1]
        value = self.outcomes[name]
        if callable(value):
            return value(**kwargs)
        if isinstance(value, BaseException):
            raise value
        return value

    def names(self):
        return [call['argv'][-1] for call in self.calls]


class ProjectRemoteChecksTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(
            prefix='llmtool-project-remote-home-'
        )
        self.addCleanup(self._tmpdir.cleanup)
        self.home = Path(self._tmpdir.name)
        self.env = {'HOME': str(self.home)}

    def _run(self, checks, setting, runner, head=HEAD):
        return remote.run_project_remote_checks(
            PROJECT,
            TASK,
            head,
            TRUST,
            checks,
            read_setting=setting,
            run=runner,
            env=self.env,
            home=self.home,
        )

    def _local_record(self):
        store.claim_project_check_record(
            PROJECT, TASK, HEAD, TRUST, ['local-one'], env=self.env, home=self.home
        )
        store.save_project_check_result(
            PROJECT,
            TASK,
            HEAD,
            TRUST,
            'local-one',
            _result(mode='local'),
            env=self.env,
            home=self.home,
        )
        store.save_project_check_decision(
            PROJECT,
            TASK,
            HEAD,
            TRUST,
            store.DECISION_PASSED,
            env=self.env,
            home=self.home,
        )
        return store.load_project_check_record(
            PROJECT, TASK, HEAD, TRUST, env=self.env, home=self.home
        )

    def test_order_exact_commit_final_reuse_and_separate_local_record(self):
        local_before = self._local_record()
        local_path = store.project_check_record_path(
            PROJECT, TASK, HEAD, TRUST, env=self.env, home=self.home
        )
        local_bytes = local_path.read_bytes()
        checks = (
            ProjectCheck(name='local-one', mode='local', command=('run', 'local-one')),
            *(_remote_checks('remote-a', 'remote-b')),
            ProjectCheck(name='ci-one', mode='github', github_check='ci-one'),
        )
        setting = SettingStandIn(_found())
        runner = RunnerStandIn({
            'remote-a': _result(),
            'remote-b': _result(),
        })

        result = self._run(checks, setting, runner)

        self.assertEqual(result, (store.DECISION_PASSED, None))
        self.assertIsNone(result.refusal_code)
        self.assertEqual(result.decision, store.DECISION_PASSED)
        self.assertEqual(setting.calls, [PROJECT])
        self.assertEqual(runner.names(), ['remote-a', 'remote-b'])
        for call, name in zip(runner.calls, ('remote-a', 'remote-b')):
            self.assertEqual(call, {
                'user': USER,
                'host': HOST,
                'repo_path': REPO_PATH,
                'sha': HEAD,
                'argv': ['run', name],
                'timeout_seconds': MAX_TIMEOUT_SECONDS,
                'max_output_bytes': MAX_OUTPUT_BYTES,
            })

        remote_path = store.project_remote_check_record_path(
            PROJECT, TASK, HEAD, TRUST, env=self.env, home=self.home
        )
        self.assertEqual(remote_path.parent, local_path.parent)
        self.assertNotEqual(remote_path, local_path)
        self.assertEqual(local_path.read_bytes(), local_bytes)
        self.assertEqual(
            store.load_project_check_record(
                PROJECT, TASK, HEAD, TRUST, env=self.env, home=self.home
            ),
            local_before,
        )

        record = store.load_project_remote_check_record(
            PROJECT, TASK, HEAD, TRUST, env=self.env, home=self.home
        )
        self.assertEqual(record.checks, ('remote-a', 'remote-b'))
        self.assertEqual(
            [(entry.check, entry.outcome, entry.refusal) for entry in record.entries],
            [('remote-a', store.OUTCOME_PASS, None),
             ('remote-b', store.OUTCOME_PASS, None)],
        )
        self.assertEqual(record.decision, store.DECISION_PASSED)
        raw = remote_path.read_bytes().decode('utf-8')
        for forbidden in (USER, HOST, REPO_PATH, str(self.home)):
            self.assertNotIn(forbidden, raw)
            self.assertNotIn(forbidden, str(result))
            self.assertNotIn(forbidden, result.refusal_code or '')

        again = self._run(checks, setting, runner)
        self.assertEqual(again, (store.DECISION_PASSED, None))
        self.assertEqual(runner.names(), ['remote-a', 'remote-b'])
        self.assertEqual(setting.calls, [PROJECT])

    def test_first_non_pass_stops_row_and_failure_or_timeout_is_final(self):
        checks = _remote_checks('remote-a', 'remote-b', 'remote-c')
        setting = SettingStandIn(_found())
        runner = RunnerStandIn({
            'remote-a': _result(),
            'remote-b': _result(exit_code=1),
            'remote-c': _result(),
        })

        first = self._run(checks, setting, runner)
        self.assertEqual(first, (store.DECISION_FAILED, 'remote-b'))
        self.assertEqual(runner.names(), ['remote-a', 'remote-b'])
        second = self._run(checks, setting, runner)
        self.assertEqual(second, (store.DECISION_FAILED, 'remote-b'))
        self.assertEqual(runner.names(), ['remote-a', 'remote-b'])
        self.assertEqual(setting.calls, [PROJECT])

        timeout_runner = RunnerStandIn({
            'remote-a': _result(),
            'remote-b': _result(exit_code=None, status=STATUS_TIMEOUT),
            'remote-c': _result(),
        })
        timeout_setting = SettingStandIn(_found())
        timed = self._run(checks, timeout_setting, timeout_runner, head=OTHER_HEAD)
        self.assertEqual(timed, (store.DECISION_NOT_FINISHED, 'remote-b'))
        self.assertEqual(timeout_runner.names(), ['remote-a', 'remote-b'])
        again = self._run(
            checks, timeout_setting, timeout_runner, head=OTHER_HEAD
        )
        self.assertEqual(again, (store.DECISION_NOT_FINISHED, 'remote-b'))
        self.assertEqual(timeout_runner.names(), ['remote-a', 'remote-b'])
        self.assertEqual(timeout_setting.calls, [PROJECT])

    def test_missing_setting_refuses_counts_nothing_and_later_call_retries(self):
        checks = _remote_checks('remote-a', 'remote-b')
        missing = SettingStandIn({
            'ok': True,
            'code': remote_check_setting.REMOTE_CHECK_SETTING_NOT_SET,
            'place': None,
            'repo_path': None,
        })
        runner = RunnerStandIn({
            'remote-a': _result(),
            'remote-b': _result(),
        })

        refused = self._run(checks, missing, runner)

        self.assertEqual(
            refused,
            (
                store.DECISION_REFUSED,
                'remote-a',
                remote_check_setting.REMOTE_CHECK_SETTING_NOT_SET,
            ),
        )
        self.assertEqual(runner.calls, [])
        record = store.load_project_remote_check_record(
            PROJECT, TASK, HEAD, TRUST, env=self.env, home=self.home
        )
        self.assertEqual(record.decision, store.DECISION_REFUSED)
        self.assertEqual(len(record.entries), 1)
        self.assertEqual(record.entries[0].outcome, store.OUTCOME_REFUSED)
        self.assertEqual(
            record.entries[0].refusal,
            remote_check_setting.REMOTE_CHECK_SETTING_NOT_SET,
        )

        found = SettingStandIn(_found())
        passed = self._run(checks, found, runner)
        self.assertEqual(passed, (store.DECISION_PASSED, None))
        self.assertEqual(runner.names(), ['remote-a', 'remote-b'])
        self.assertEqual(missing.calls, [PROJECT])
        self.assertEqual(found.calls, [PROJECT])

    def test_host_refusal_keeps_prior_pass_and_retries_only_the_refused_check(self):
        checks = _remote_checks('remote-a', 'remote-b')
        setting = SettingStandIn(_found())
        runner = RunnerStandIn({
            'remote-a': _result(),
            'remote-b': remote_check_runner.RemoteCheckError(
                remote_check_runner.REMOTE_CHECK_HOST_UNREACHABLE
            ),
        })

        refused = self._run(checks, setting, runner)

        self.assertEqual(
            refused,
            (
                store.DECISION_REFUSED,
                'remote-b',
                remote_check_runner.REMOTE_CHECK_HOST_UNREACHABLE,
            ),
        )
        self.assertEqual(runner.names(), ['remote-a', 'remote-b'])
        for call in runner.calls:
            self.assertEqual(call['user'], USER)
            self.assertEqual(call['host'], HOST)
            self.assertEqual(call['repo_path'], REPO_PATH)
        record = store.load_project_remote_check_record(
            PROJECT, TASK, HEAD, TRUST, env=self.env, home=self.home
        )
        self.assertEqual(
            [entry.outcome for entry in record.entries],
            [store.OUTCOME_PASS, store.OUTCOME_REFUSED],
        )
        self.assertEqual(record.decision, store.DECISION_REFUSED)

        runner.outcomes['remote-b'] = _result()
        retried = self._run(checks, setting, runner)
        self.assertEqual(retried, (store.DECISION_PASSED, None))
        self.assertEqual(runner.names(), ['remote-a', 'remote-b', 'remote-b'])
        self.assertEqual(setting.calls, [PROJECT, PROJECT])

    def test_unusable_setting_and_runner_answer_refuse_with_fixed_codes(self):
        checks = _remote_checks('remote-a')
        runner = RunnerStandIn({'remote-a': _result()})

        bad_setting = SettingStandIn({
            'ok': True,
            'code': remote_check_setting.REMOTE_CHECK_SETTING_FOUND,
            'place': {'id': 'build-one', 'user': USER},
            'repo_path': REPO_PATH,
        })
        result = self._run(checks, bad_setting, runner)
        self.assertEqual(
            result,
            (
                store.DECISION_REFUSED,
                'remote-a',
                remote.PROJECT_REMOTE_CHECKS_SETTING_REFUSED,
            ),
        )
        self.assertEqual(runner.calls, [])

        refused_setting = SettingStandIn({
            'ok': False,
            'code': remote_check_setting.REMOTE_CHECK_SETTING_JSON_INVALID,
            'place': None,
            'repo_path': None,
        })
        result = self._run(checks, refused_setting, runner, head=OTHER_HEAD)
        self.assertEqual(
            result,
            (
                store.DECISION_REFUSED,
                'remote-a',
                remote_check_setting.REMOTE_CHECK_SETTING_JSON_INVALID,
            ),
        )
        self.assertEqual(runner.calls, [])

        bad_runner = RunnerStandIn({
            'remote-a': remote_check_runner.RemoteCheckError(
                remote_check_runner.REMOTE_CHECK_ANSWER_INVALID
            ),
        })
        third_head = 'f' * 40
        result = self._run(
            checks, SettingStandIn(_found()), bad_runner, head=third_head
        )
        self.assertEqual(
            result,
            (
                store.DECISION_REFUSED,
                'remote-a',
                remote_check_runner.REMOTE_CHECK_ANSWER_INVALID,
            ),
        )

    def test_no_remote_check_returns_nothing_to_do_and_reads_no_setting(self):
        checks = (
            ProjectCheck(name='local-one', mode='local', command=('run', 'local-one')),
            ProjectCheck(name='ci-one', mode='github', github_check='ci-one'),
        )

        def forbidden(*_args, **_kwargs):
            raise AssertionError('must not be called')

        result = self._run(checks, forbidden, forbidden)

        self.assertTrue(result.nothing_to_do)
        self.assertEqual(result, (None, None))
        self.assertIsNone(result.decision)
        self.assertIsNone(result.stopped)
        self.assertIsNone(result.refusal_code)
        self.assertFalse((self.home / '.config').exists())

    def test_invalid_inputs_raise_one_fixed_code_without_reading_setting(self):
        checks = _remote_checks('remote-a')

        def forbidden(*_args, **_kwargs):
            raise AssertionError('must not be called')

        cases = (
            ('bad_project', 'Bad_Project', TASK, HEAD, TRUST, checks),
            ('bad_task', PROJECT, 'bad/task', HEAD, TRUST, checks),
            ('bad_head', PROJECT, TASK, 'C' * 40, TRUST, checks),
            ('bad_trust', PROJECT, TASK, HEAD, 'E' * 64, checks),
            ('bad_checks', PROJECT, TASK, HEAD, TRUST, 'not checks'),
        )
        for label, project, task, head, trust, declared in cases:
            with self.subTest(case=label):
                with self.assertRaises(remote.ProjectRemoteChecksError) as raised:
                    remote.run_project_remote_checks(
                        project,
                        task,
                        head,
                        trust,
                        declared,
                        read_setting=forbidden,
                        run=forbidden,
                        env=self.env,
                        home=self.home,
                    )
                exc = raised.exception
                self.assertEqual(exc.code, remote.PROJECT_REMOTE_CHECKS_INVALID)
                self.assertEqual(str(exc), remote.PROJECT_REMOTE_CHECKS_INVALID)
                self.assertEqual(exc.args, (remote.PROJECT_REMOTE_CHECKS_INVALID,))
        self.assertFalse((self.home / '.config').exists())

    def test_two_calls_at_once_run_checks_once_and_return_same_decision(self):
        checks = _remote_checks('remote-a', 'remote-b')
        setting = SettingStandIn(_found())
        entered = threading.Event()
        release = threading.Event()
        second_at_lock = threading.Event()
        lock_calls = []

        def run(**kwargs):
            self.assertIn('argv', kwargs)
            entered.set()
            if not release.wait(5):
                raise AssertionError('release timed out')
            return _result()

        runner = RunnerStandIn({
            'remote-a': run,
            'remote-b': run,
        })
        original_lock = store.lock_project_remote_check_record

        @contextmanager
        def observed_lock(*args, **kwargs):
            if lock_calls:
                second_at_lock.set()
            lock_calls.append(1)
            with original_lock(*args, **kwargs):
                yield

        results = []
        errors = []

        def call():
            try:
                results.append(self._run(checks, setting, runner))
            except BaseException as exc:  # pragma: no cover - failure detail
                errors.append(exc)

        with mock.patch.object(
            store, 'lock_project_remote_check_record', observed_lock
        ):
            first = threading.Thread(target=call)
            first.start()
            self.assertTrue(entered.wait(5), 'first call did not reach the runner')
            second = threading.Thread(target=call)
            second.start()
            self.assertTrue(
                second_at_lock.wait(5), 'second call did not reach the lock'
            )
            release.set()
            first.join(5)
            second.join(5)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(
            results,
            [
                remote.ProjectRemoteChecksResult(store.DECISION_PASSED, None),
                remote.ProjectRemoteChecksResult(store.DECISION_PASSED, None),
            ],
        )
        self.assertEqual(runner.names(), ['remote-a', 'remote-b'])
        self.assertEqual(setting.calls, [PROJECT])
        self.assertEqual(len(lock_calls), 2)

    def test_killed_call_releases_lock_for_later_call(self):
        package_parent = str(Path(store.__file__).resolve().parent.parent)
        child_env = dict(os.environ)
        existing = child_env.get('PYTHONPATH')
        child_env['PYTHONPATH'] = (
            package_parent
            if not existing
            else package_parent + os.pathsep + existing
        )
        script = (
            'import time\n'
            'from llmtool import project_check_store as store\n'
            f'cm = store.lock_project_remote_check_record('
            f'{PROJECT!r}, {TASK!r}, {HEAD!r}, {TRUST!r}, '
            f'env={{"HOME": {str(self.home)!r}}}, home={str(self.home)!r})\n'
            'cm.__enter__()\n'
            'print("READY", flush=True)\n'
            'time.sleep(60)\n'
        )
        child = subprocess.Popen(
            [sys.executable, '-c', script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=child_env,
        )
        try:
            line = child.stdout.readline().strip()
            if line != 'READY':
                stderr = child.stderr.read()
                self.fail(f'lock child failed: {line!r} {stderr!r}')
            child.kill()
            child.wait(timeout=5)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdout.close()
            child.stderr.close()

        checks = _remote_checks('remote-a')
        setting = SettingStandIn(_found())
        runner = RunnerStandIn({'remote-a': _result()})
        result = self._run(checks, setting, runner)
        self.assertEqual(result, (store.DECISION_PASSED, None))
        self.assertEqual(runner.names(), ['remote-a'])

    def test_remote_record_rejects_local_results_and_keeps_file_care(self):
        with self.assertRaises(store.ProjectCheckStoreError) as raised:
            store.save_project_remote_check_result(
                PROJECT,
                TASK,
                HEAD,
                TRUST,
                'remote-a',
                _result(mode='local'),
                env=self.env,
                home=self.home,
            )
        self.assertEqual(raised.exception.code, store.PROJECT_CHECK_OUTCOME_INVALID)
        self.assertFalse((self.home / '.config').exists())

        store.claim_project_remote_check_record(
            PROJECT, TASK, HEAD, TRUST, ['remote-a'], env=self.env, home=self.home
        )
        store.save_project_remote_check_result(
            PROJECT,
            TASK,
            HEAD,
            TRUST,
            'remote-a',
            _result(),
            env=self.env,
            home=self.home,
        )
        store.save_project_remote_check_decision(
            PROJECT,
            TASK,
            HEAD,
            TRUST,
            store.DECISION_PASSED,
            env=self.env,
            home=self.home,
        )
        target = store.project_remote_check_record_path(
            PROJECT, TASK, HEAD, TRUST, env=self.env, home=self.home
        )
        self.assertEqual(target.name, store.PROJECT_REMOTE_CHECK_RECORD_FILENAME)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)

        target.chmod(0o644)
        try:
            with self.assertRaises(store.ProjectCheckStoreError) as raised:
                store.load_project_remote_check_record(
                    PROJECT, TASK, HEAD, TRUST, env=self.env, home=self.home
                )
            self.assertEqual(raised.exception.code, store.PROJECT_CHECK_FILE_UNSAFE)
        finally:
            target.chmod(0o600)
        target.write_bytes(b'{not json')
        target.chmod(0o600)
        with self.assertRaises(store.ProjectCheckStoreError) as raised:
            store.load_project_remote_check_record(
                PROJECT, TASK, HEAD, TRUST, env=self.env, home=self.home
            )
        self.assertEqual(raised.exception.code, store.PROJECT_CHECK_MALFORMED)

        self.assertEqual(
            store.remote_outcome_from_result(_result()),
            store.OUTCOME_PASS,
        )
        with self.assertRaises(store.ProjectCheckStoreError) as raised:
            store.remote_outcome_from_result(_result(mode='local'))
        self.assertEqual(raised.exception.code, store.PROJECT_CHECK_OUTCOME_INVALID)


if __name__ == '__main__':
    unittest.main()

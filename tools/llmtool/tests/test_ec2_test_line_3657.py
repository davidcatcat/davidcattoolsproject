"""#3657: the EC2 test line (``llmtool.ec2_test_line``) and its two call sites.

Every test uses a line directory inside its own temporary directory, real
threads or real child processes, and an injected transport; nothing reaches
EC2, Git or GitHub. No test value is credential-shaped.
"""

import contextlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import ec2_test_line, remote_test
from llmtool import main_incident_store as incident_store

SHA = 'a' * 40
OTHER = 'b' * 40
TASK_ID = '1' * 32
INCIDENT = 'mi-' + 'a' * 40
REF = 'refs/pull/1/head'
MODULES = ('test_example',)
CONFIG = {'host': 'ec2.example', 'user': 'runner', 'repo_path': '/srv/repo',
          'python': '/usr/bin/python3'}
PACKAGE_ROOT = str(Path(ec2_test_line.__file__).resolve().parents[1])
STAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z\Z')

# A child process that takes a place and, once first, holds it until killed.
CHILD = textwrap.dedent('''
    import sys, time
    from llmtool import ec2_test_line
    line = ec2_test_line.Line(sys.argv[1], poll_seconds=0.02)
    def transport(argv, script, timeout):
        time.sleep(600)
    ec2_test_line.call(transport, ['ssh'], 'script', 1800, task=sys.argv[2],
                       head=sys.argv[3], line=line)
''')


def answer(returncode=0, stdout=b'{}'):
    return SimpleNamespace(stdout=stdout, stderr=b'', returncode=returncode)


BUSY = answer(75, b'')


def wait_for(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class Store:
    def __init__(self):
        self.task = {
            'task_id': TASK_ID, 'run_id': '2' * 32, 'pm_session_id': 'pm-' + '3' * 32,
            'developer': {'read_paths': ['tools/llmtool/tests/test_example.py'],
                          'write_paths': []},
            'completion': {'evidence': {'common_dir': '/repo/.git',
                                        'result': {'result_head': SHA}}},
            'remote_test_receipts': [],
        }

    def get(self, task_id):
        if task_id != TASK_ID:
            raise KeyError(task_id)
        return self.task


class LineCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.directory = self.base / 'state' / ec2_test_line.LINE_DIRNAME
        self.line = self.make_line()

    def make_line(self, **options):
        options.setdefault('poll_seconds', 0.01)
        return ec2_test_line.Line(self.directory, **options)

    def tasks(self):
        return [row['task'] for row in self.line.snapshot()]

    def wait_places(self, count):
        self.assertTrue(wait_for(lambda: len(self.line.snapshot()) == count))

    def start(self, name, transport, *, line=None, timeout=1800):
        out = {}

        def run():
            try:
                out['value'] = ec2_test_line.call(
                    transport, ['ssh', name], 'script', timeout, task=name, head=SHA,
                    line=line or self.line)
            except BaseException as exc:  # recorded for the test to check
                out['error'] = exc
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        return thread, out

    def holder(self, name='holder'):
        """Start a call that holds the line until the returned event is set."""
        release, entered = threading.Event(), threading.Event()

        def transport(argv, script, timeout):
            entered.set()
            release.wait(30)
            return answer()
        thread, out = self.start(name, transport)
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(10))
        return release, thread, out

    def child(self, name):
        env = dict(os.environ)
        env['PYTHONPATH'] = os.pathsep.join(
            item for item in (PACKAGE_ROOT, env.get('PYTHONPATH')) if item)
        process = subprocess.Popen(
            [sys.executable, '-c', CHILD, str(self.directory), name, SHA], env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop():
            if process.poll() is None:
                process.kill()
            process.wait(10)
        self.addCleanup(stop)
        return process


class InvariantTests(LineCase):
    def test_at_most_one_call_is_past_the_line(self):
        guard = threading.Lock()
        state = {'inside': 0, 'most': 0, 'runs': 0}

        def transport(argv, script, timeout):
            with guard:
                state['inside'] += 1
                state['most'] = max(state['most'], state['inside'])
            time.sleep(0.02)
            with guard:
                state['inside'] -= 1
                state['runs'] += 1
            return answer()
        threads = [self.start('w%d' % index, transport)[0] for index in range(8)]
        for thread in threads:
            thread.join(30)
        self.assertEqual(state['runs'], 8)
        self.assertEqual(state['most'], 1)
        self.assertEqual(self.line.snapshot(), [])

    def test_a_dead_place_stops_counting_without_any_cleanup_command(self):
        holding = self.child('holding')
        self.assertTrue(wait_for(lambda: [row['pid'] for row in self.line.snapshot()]
                                 == [holding.pid]))
        waiting = self.child('waiting')
        self.assertTrue(wait_for(lambda: [row['pid'] for row in self.line.snapshot()]
                                 == [holding.pid, waiting.pid]))
        entered = threading.Event()

        def transport(argv, script, timeout):
            entered.set()
            return answer()
        thread, out = self.start('third', transport)
        self.wait_places(3)

        waiting.kill()  # a waiting process dies
        waiting.wait(10)
        rows = self.line.snapshot()
        self.assertEqual([(row['task'], row['state']) for row in rows],
                         [('holding', 'HOLDING'), ('third', 'WAITING')])
        self.assertFalse(entered.wait(0.3))

        holding.kill()  # the holding process dies
        holding.wait(10)
        self.assertTrue(entered.wait(10))
        thread.join(10)
        self.assertEqual(out['value'].returncode, 0)
        self.assertEqual(self.line.snapshot(), [])

    def test_arrival_order_is_kept_with_four_waiters(self):
        release, _, _ = self.holder()
        order, threads = [], []
        for name in ('first', 'second', 'third', 'fourth'):
            def transport(argv, script, timeout, name=name):
                order.append(name)
                return answer()
            threads.append(self.start(name, transport)[0])
            self.wait_places(len(threads) + 1)
        self.assertEqual(self.tasks(), ['holder', 'first', 'second', 'third', 'fourth'])
        release.set()
        for thread in threads:
            thread.join(30)
        self.assertEqual(order, ['first', 'second', 'third', 'fourth'])

    def test_no_call_waits_on_a_place_that_arrived_after_it(self):
        release, _, _ = self.holder()
        earlier_ran, later_release = threading.Event(), threading.Event()

        def earlier(argv, script, timeout):
            earlier_ran.set()
            return answer()

        def later(argv, script, timeout):
            later_release.wait(30)
            return answer()
        earlier_thread, _ = self.start('earlier', earlier)
        self.wait_places(2)
        later_thread, _ = self.start('later', later)
        self.wait_places(3)
        release.set()
        # The later place is alive and waiting; the earlier call still runs and ends.
        self.assertTrue(earlier_ran.wait(10))
        earlier_thread.join(10)
        self.assertFalse(earlier_thread.is_alive())
        self.assertTrue(wait_for(lambda: self.tasks() == ['later']))
        later_release.set()
        later_thread.join(10)
        self.assertEqual(self.line.snapshot(), [])

    def test_every_way_of_ending_lets_the_next_call_start(self):
        def passed():
            return answer(0, b'{"result":"PASS"}')

        def failed():
            return answer(1, b'{"result":"FAIL"}')

        def timed_out():
            raise subprocess.TimeoutExpired('ssh', 1)

        def broke():
            raise RuntimeError('transport broke')
        for name, end in (('PASS', passed), ('FAIL', failed),
                          ('TIMEOUT', timed_out), ('EXCEPTION', broke)):
            with self.subTest(end=name):
                release, entered, next_ran = (threading.Event(), threading.Event(),
                                              threading.Event())

                def ahead(argv, script, timeout, end=end):
                    entered.set()
                    release.wait(30)
                    return end()

                def following(argv, script, timeout):
                    next_ran.set()
                    return answer()
                ahead_thread, ahead_out = self.start('ahead', ahead)
                self.assertTrue(entered.wait(10))
                next_thread, _ = self.start('next', following)
                self.wait_places(2)
                self.assertFalse(next_ran.is_set())
                release.set()
                self.assertTrue(next_ran.wait(10))
                ahead_thread.join(10)
                next_thread.join(10)
                if name == 'TIMEOUT':
                    self.assertIsInstance(ahead_out['error'], subprocess.TimeoutExpired)
                elif name == 'EXCEPTION':
                    self.assertIsInstance(ahead_out['error'], RuntimeError)
                else:
                    self.assertEqual(ahead_out['value'], end())
                self.assertEqual(self.line.snapshot(), [])

    def test_an_interrupt_while_waiting_releases_the_place(self):
        release, _, _ = self.holder()

        def interrupt(seconds):
            raise KeyboardInterrupt
        interrupted = self.make_line(sleep=interrupt)
        with self.assertRaises(KeyboardInterrupt):
            ec2_test_line.call(lambda *args: self.fail('transport called'), ['ssh'],
                               'script', 1800, task='interrupted', head=SHA,
                               line=interrupted)
        # This process is still alive, so only the release can have freed the place.
        self.assertEqual(len(list(self.directory.glob('place-*.json'))), 1)
        self.assertEqual(self.tasks(), ['holder'])
        release.set()


class RouteCase(LineCase):
    def fake_time(self):
        clock = [0.0]
        return self.make_line(sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
                              clock=lambda: clock[0]), clock

    @contextlib.contextmanager
    def task_route(self, line, *, ssh_timeout=1800, registration=None):
        recorded = []

        def record(store, task_id, task, **fields):
            recorded.append(fields)
            return dict(fields)
        with patch.object(ec2_test_line, 'default_line', return_value=line), \
                patch.object(remote_test, '_ssh_timeout', return_value=ssh_timeout), \
                patch.object(remote_test, '_remote_test_timeouts', return_value=(180, 540)), \
                patch.object(remote_test, '_config', return_value=CONFIG), \
                patch.object(remote_test, 'read_d6_registration',
                             return_value=registration or SimpleNamespace(result_sha=SHA)), \
                patch.object(remote_test, '_record_outcome', side_effect=record), \
                patch.object(remote_test, 'record_remote_test_event'):
            yield recorded

    @staticmethod
    def run_task(store, transport, **options):
        return remote_test.run_remote_test(
            TASK_ID, executor_task='d6-task', sha=SHA, ref=REF, modules=MODULES,
            store=store, transport=transport, **options)


class BusyTests(RouteCase):
    def test_a_busy_first_call_retries_and_keeps_its_place(self):
        line, clock = self.fake_time()
        answers = [BUSY, BUSY, BUSY, answer(0, b'{"result":"PASS"}')]
        seen, second_ran = [], threading.Event()

        def second(argv, script, timeout):
            second_ran.set()
            return answer()

        def first(argv, script, timeout):
            if not seen:
                self.start('second', second)
                self.wait_places(2)
            seen.append(self.tasks())
            return answers[len(seen) - 1]
        result = ec2_test_line.call(first, ['ssh'], 'script', 1800, task='first',
                                    head=SHA, line=line)
        self.assertIs(result, answers[-1])
        self.assertEqual(seen, [['first', 'second']] * 4)
        self.assertEqual(clock[0], 3 * ec2_test_line.BUSY_RETRY_SECONDS)
        self.assertTrue(second_ran.wait(10))

    def test_the_busy_bound_is_the_ssh_timeout_and_the_outcome_is_unchanged(self):
        for ssh_timeout in (1800, 900):
            with self.subTest(ssh_timeout=ssh_timeout):
                line, clock = self.fake_time()
                started = []

                def transport(argv, script, timeout):
                    started.append((clock[0], timeout))
                    return BUSY
                with self.task_route(line, ssh_timeout=ssh_timeout) as recorded:
                    result = self.run_task(Store(), transport)
                step = ec2_test_line.BUSY_RETRY_SECONDS
                self.assertEqual(len(started), int(ssh_timeout // step))
                # The first attempt gets the whole SSH timeout, as on main; every
                # retry gets only what is left, so no attempt can end after it.
                self.assertEqual(started[0], (0.0, ssh_timeout))
                self.assertTrue(all(at < ssh_timeout and at + timeout == ssh_timeout
                                    for at, timeout in started))
                self.assertGreaterEqual(started[-1][0] + step, ssh_timeout)
                # The same outcome main records for one busy answer.
                expected = {'result': 'UNAVAILABLE', 'code': 'REMOTE_BUSY',
                            'executor_task': 'd6-task', 'sha': SHA, 'modules': MODULES}
                self.assertEqual(recorded, [expected])
                self.assertEqual(result, expected)
                self.assertEqual(line.snapshot(), [])

    def test_other_outcomes_are_never_retried_by_the_line(self):
        def raises(error):
            def transport(argv, script, timeout):
                calls.append(1)
                raise error
            return transport

        def returns(value):
            def transport(argv, script, timeout):
                calls.append(1)
                return value
            return transport
        cases = (
            (raises(subprocess.TimeoutExpired('ssh', 1)), 'SSH_TIMEOUT'),
            (raises(OSError('unreachable')), 'SSH_UNAVAILABLE'),
            (returns(answer(76, b'')), 'REMOTE_LOCK_UNSAFE'),
            (returns(answer(255, b'')), 'SSH_FAILED'),
            (returns(answer(75, b'not json')), 'RECEIPT_INVALID'),
        )
        for transport, code in cases:
            with self.subTest(code=code):
                calls = []
                line, _ = self.fake_time()
                with self.task_route(line) as recorded:
                    self.run_task(Store(), transport)
                self.assertEqual(len(calls), 1)
                self.assertEqual(recorded[0]['code'], code)

    def test_the_incident_route_has_the_same_busy_bound(self):
        line, clock = self.fake_time()
        started = []

        def transport(argv, script, timeout):
            started.append(clock[0])
            return BUSY
        with incident_route(line, ssh_timeout=900):
            result = remote_test.run_incident_remote_test(
                INCIDENT, sha=SHA, modules=MODULES, transport=transport)
        self.assertEqual((result['result'], result['code']), ('UNAVAILABLE', 'REMOTE_BUSY'))
        self.assertEqual(len(started), int(900 // ec2_test_line.BUSY_RETRY_SECONDS))
        self.assertTrue(all(at < 900 for at in started))

    def test_slow_busy_attempts_together_stay_within_one_budget(self):
        # Review finding F1 of #3657: each retry is bounded by what is left of
        # the SSH timeout, not given the whole timeout again.
        line, clock = self.fake_time()
        attempts = []

        def transport(argv, script, timeout):
            attempts.append((clock[0], timeout))
            if len(attempts) < 3:
                clock[0] += 100.0  # a slow busy answer
                return BUSY
            clock[0] += timeout  # the third attempt runs until its own timeout
            raise subprocess.TimeoutExpired('ssh', timeout)
        with self.assertRaises(subprocess.TimeoutExpired):
            ec2_test_line.call(transport, ['ssh'], 'script', 900, task='slow',
                               head=SHA, line=line)
        step = ec2_test_line.BUSY_RETRY_SECONDS
        self.assertEqual(attempts, [(0.0, 900),
                                    (100.0 + step, 900 - (100.0 + step)),
                                    (230.0 + step, 900 - (230.0 + step))])
        self.assertEqual(clock[0], 900)
        self.assertEqual(line.snapshot(), [])

    def test_slow_busy_answers_end_with_the_main_outcome_inside_the_budget(self):
        line, clock = self.fake_time()
        attempts = []

        def transport(argv, script, timeout):
            attempts.append((clock[0], timeout))
            clock[0] += min(100.0, timeout)
            return BUSY
        with self.task_route(line, ssh_timeout=900) as recorded:
            result = self.run_task(Store(), transport)
        self.assertEqual((result['result'], result['code']), ('UNAVAILABLE', 'REMOTE_BUSY'))
        self.assertEqual(len(recorded), 1)
        self.assertTrue(all(at + timeout == 900 for at, timeout in attempts))
        self.assertLessEqual(clock[0], 900)


@contextlib.contextmanager
def incident_route(line, *, ssh_timeout=1800, record=None):
    record = record or {'outcome': incident_store.OPEN, 'record_sha256': 'f' * 64}
    with patch.object(ec2_test_line, 'default_line', return_value=line), \
            patch.object(incident_store, 'get', return_value=record), \
            patch.object(incident_store, 'admitted_shas', return_value={SHA}), \
            patch.object(incident_store, 'failing_modules', return_value=set(MODULES)), \
            patch.object(incident_store, 'append_remote_test',
                         return_value={'record_sha256': 'e' * 64}), \
            patch.object(remote_test, '_config', return_value=CONFIG), \
            patch.object(remote_test, '_ssh_timeout', return_value=ssh_timeout), \
            patch.object(remote_test, '_remote_test_timeouts', return_value=(180, 540)):
        yield record


class CallSiteTests(RouteCase):
    def test_the_task_route_holds_a_place_during_its_ec2_call(self):
        seen = []

        def transport(argv, script, timeout):
            seen.append(self.line.snapshot())
            return answer(255, b'')
        with self.task_route(self.line) as recorded:
            self.run_task(Store(), transport)
        [[row]] = seen
        self.assertEqual((row['task'], row['head'], row['pid'], row['state']),
                         (TASK_ID, SHA, os.getpid(), 'HOLDING'))
        self.assertEqual(recorded[0]['code'], 'SSH_FAILED')
        self.assertEqual(self.line.snapshot(), [])

    def test_the_incident_route_holds_a_place_during_its_ec2_call(self):
        seen = []

        def transport(argv, script, timeout):
            seen.append(self.line.snapshot())
            return answer(255, b'')
        with incident_route(self.line):
            result = remote_test.run_incident_remote_test(
                INCIDENT, sha=SHA, modules=MODULES, transport=transport)
        [[row]] = seen
        self.assertEqual((row['task'], row['head'], row['state']), (INCIDENT, SHA, 'HOLDING'))
        self.assertEqual(result['code'], 'SSH_FAILED')

    def test_hosted_and_local_runs_do_not_use_the_line(self):
        def refuse(*args, **kwargs):
            raise AssertionError('the EC2 line was used')
        for option, target in (('hosted', '_run_hosted'), ('local', '_run_local')):
            with self.subTest(option=option):
                with self.task_route(self.line), \
                        patch.object(ec2_test_line, 'default_line', side_effect=refuse), \
                        patch.object(ec2_test_line, 'call', side_effect=refuse), \
                        patch.object(remote_test, target,
                                     return_value={'result': 'PASS'}) as backend:
                    result = self.run_task(Store(), refuse, **{option: True})
                self.assertEqual(result, {'result': 'PASS'})
                backend.assert_called_once()
        self.assertFalse(self.directory.exists())

    def queued_task_call(self, store, registration, transport, **options):
        """Run the Task route in a thread that waits behind a holder."""
        release, _, _ = self.holder()
        out = {}
        with self.task_route(self.line, registration=registration) as recorded:
            thread = threading.Thread(
                target=lambda: out.update(value=self.run_task(store, transport, **options)),
                daemon=True)
            thread.start()
            self.wait_places(2)
            yield
            release.set()
            thread.join(10)
        out['recorded'] = recorded
        yield out

    def test_a_waiter_whose_head_moved_leaves_without_an_ec2_call(self):
        registration = SimpleNamespace(result_sha=SHA)
        steps = self.queued_task_call(Store(), registration,
                                      lambda *args: self.fail('transport called'))
        next(steps)
        registration.result_sha = OTHER
        out = next(steps)
        self.assertEqual((out['value']['result'], out['value']['code']),
                         ('ADMISSION_DENIED', 'RECEIPT_HEAD_MISMATCH'))
        self.assertEqual(self.line.snapshot(), [])

    @staticmethod
    def pr_store():
        store = Store()
        store.published = []
        store.record_published_pr = lambda task_id, pr, head: store.published.append(
            (pr, head))
        return store

    @staticmethod
    def github(heads):
        """An injected GitHub reader whose PR head is ``heads[0]``."""
        return lambda path: {'number': 7, 'head': {'sha': heads[0]}}

    def test_a_waiter_whose_pr_head_moved_leaves_without_an_ec2_call(self):
        # Review finding F2 of #3657: the existing PR-head check runs again.
        heads = [SHA]
        with patch.object(remote_test, '_github_get',
                          side_effect=self.github(heads)) as get:
            steps = self.queued_task_call(self.pr_store(), SimpleNamespace(result_sha=SHA),
                                          lambda *args: self.fail('transport called'), pr=7)
            next(steps)
            heads[0] = OTHER
            out = next(steps)
        self.assertEqual(get.call_count, 2)
        self.assertEqual((out['value']['result'], out['value']['code']),
                         ('ADMISSION_DENIED', 'RECEIPT_HEAD_MISMATCH'))
        self.assertEqual(self.line.snapshot(), [])

    def test_a_waiter_whose_pr_head_became_unreadable_leaves_without_an_ec2_call(self):
        heads = [SHA]

        def get(path):
            if heads[0] is None:
                raise OSError('unavailable')
            return {'number': 7, 'head': {'sha': heads[0]}}
        with patch.object(remote_test, '_github_get', side_effect=get):
            steps = self.queued_task_call(self.pr_store(), SimpleNamespace(result_sha=SHA),
                                          lambda *args: self.fail('transport called'), pr=7)
            next(steps)
            heads[0] = None
            out = next(steps)
        self.assertEqual((out['value']['result'], out['value']['code']),
                         ('ADMISSION_DENIED', 'RECEIPT_HEAD_UNRECORDED'))

    def test_a_waiter_whose_pr_head_did_not_move_makes_its_ec2_call(self):
        ran = []

        def transport(argv, script, timeout):
            ran.append(argv)
            return answer(255, b'')
        with patch.object(remote_test, '_github_get',
                          side_effect=self.github([SHA])) as get:
            steps = self.queued_task_call(self.pr_store(), SimpleNamespace(result_sha=SHA),
                                          transport, pr=7)
            next(steps)
            out = next(steps)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(len(ran), 1)
        self.assertEqual(out['recorded'][0]['code'], 'SSH_FAILED')

    def test_a_call_that_did_not_wait_reads_the_pr_head_once(self):
        with patch.object(remote_test, '_github_get',
                          side_effect=self.github([SHA])) as get, \
                self.task_route(self.line) as recorded:
            self.run_task(self.pr_store(), lambda *args: answer(255, b''), pr=7)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(recorded[0]['code'], 'SSH_FAILED')

    def test_a_waiter_whose_receipt_now_exists_leaves_without_an_ec2_call(self):
        store = Store()
        steps = self.queued_task_call(store, SimpleNamespace(result_sha=SHA),
                                      lambda *args: self.fail('transport called'))
        next(steps)
        known = {
            'result': 'PASS', 'executor_task': 'd6-task', 'source_sha': SHA,
            'modules': list(MODULES), 'final': ['OK'], 'failures': [], 'ran_total': 1,
            'command_digest': remote_test._command_digest(
                remote_test._ssh_argv(CONFIG, SHA, REF, MODULES, 180, 540)),
        }
        store.task['remote_test_receipts'].append(known)
        out = next(steps)
        self.assertIs(out['value'], known)
        self.assertEqual(out['recorded'], [])

    def test_a_waiter_whose_incident_closed_leaves_without_an_ec2_call(self):
        release, _, _ = self.holder()
        out = {}
        with incident_route(self.line) as record:
            thread = threading.Thread(target=lambda: out.update(
                value=remote_test.run_incident_remote_test(
                    INCIDENT, sha=SHA, modules=MODULES,
                    transport=lambda *args: self.fail('transport called'))),
                daemon=True)
            thread.start()
            self.wait_places(2)
            record['outcome'] = 'CLOSED_FOR_THIS_TEST'
            release.set()
            thread.join(10)
        self.assertEqual((out['value']['result'], out['value']['code']),
                         ('ADMISSION_DENIED', remote_test.INCIDENT_NOT_OPEN))
        self.assertFalse(out['value']['persisted'])

    def test_an_unsafe_line_refuses_both_routes_before_any_ec2_call(self):
        real = self.base / 'real'
        real.mkdir(mode=0o700)
        link = self.base / 'link'
        link.symlink_to(real)
        unsafe = ec2_test_line.Line(link)
        never = lambda *args: self.fail('transport called')  # noqa: E731
        with self.task_route(unsafe) as recorded:
            result = self.run_task(Store(), never)
        self.assertEqual((result['result'], result['code']),
                         ('UNAVAILABLE', ec2_test_line.EC2_LINE_UNSAFE))
        self.assertEqual(len(recorded), 1)
        with incident_route(unsafe):
            result = remote_test.run_incident_remote_test(
                INCIDENT, sha=SHA, modules=MODULES, transport=never)
        self.assertEqual((result['result'], result['code']),
                         ('UNAVAILABLE', ec2_test_line.EC2_LINE_UNSAFE))


class RecordAndSafetyTests(LineCase):
    def test_places_record_who_holds_and_who_waits_with_private_files(self):
        release, _, _ = self.holder('holder-task')
        waiting_thread, _ = self.start('waiting-task', lambda *args: answer())
        self.wait_places(2)
        rows = self.line.snapshot()
        for row, (task, state) in zip(rows, (('holder-task', 'HOLDING'),
                                             ('waiting-task', 'WAITING'))):
            self.assertEqual(set(row), {'place', 'state', 'task', 'head', 'pid', 'arrived_at'})
            self.assertEqual((row['task'], row['state'], row['head'], row['pid']),
                             (task, state, SHA, os.getpid()))
            self.assertRegex(row['arrived_at'], STAMP)
        self.assertLess(rows[0]['place'], rows[1]['place'])
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        places = sorted(self.directory.glob('place-*.json'))
        self.assertEqual(len(places), 2)
        for path in self.directory.iterdir():
            self.assertEqual(stat.S_IMODE(path.lstat().st_mode) & 0o077, 0, path.name)
        for path in places:
            self.assertEqual(set(json.loads(path.read_text())),
                             {'task', 'head', 'pid', 'arrived_at'})
        release.set()
        waiting_thread.join(10)

    def test_unknown_shapes_are_not_written_into_a_place(self):
        with self.line.place(task='not a task id', head='not-a-sha'):
            [row] = self.line.snapshot()
        self.assertEqual((row['task'], row['head']), (None, None))

    def test_a_symlinked_line_directory_is_refused(self):
        real = self.base / 'real'
        real.mkdir(mode=0o700)
        link = self.base / 'link'
        link.symlink_to(real)
        line = ec2_test_line.Line(link)
        with self.assertRaises(ec2_test_line.LineUnsafe):
            line.snapshot()
        with self.assertRaises(ec2_test_line.LineUnsafe):
            ec2_test_line.call(lambda *args: self.fail('transport called'), ['ssh'],
                               'script', 1800, task='t', head=SHA, line=line)
        self.assertEqual(list(real.iterdir()), [])

    def test_a_foreign_owned_line_directory_is_refused(self):
        self.assertEqual(self.line.snapshot(), [])
        with patch.object(ec2_test_line.os, 'geteuid', return_value=os.geteuid() + 1):
            with self.assertRaises(ec2_test_line.LineUnsafe):
                self.line.snapshot()

    def test_a_group_or_other_accessible_line_directory_is_refused(self):
        self.assertEqual(self.line.snapshot(), [])
        os.chmod(self.directory, 0o750)
        with self.assertRaises(ec2_test_line.LineUnsafe):
            self.line.snapshot()

    def test_a_symlinked_lock_file_is_refused(self):
        self.directory.mkdir(parents=True, mode=0o700)
        target = self.base / 'elsewhere'
        target.write_text('')
        (self.directory / 'line.lock').symlink_to(target)
        with self.assertRaises(ec2_test_line.LineUnsafe):
            self.line.snapshot()

    def test_the_line_lives_in_the_per_user_state_directory(self):
        self.assertEqual(ec2_test_line.line_dir({'XDG_STATE_HOME': '/state'}, '/home/u'),
                         '/state/ec2-test-line')
        self.assertEqual(ec2_test_line.line_dir({}, '/home/u'),
                         '/home/u/.local/state/llmtool/ec2-test-line')
        with self.assertRaises(ec2_test_line.LineUnsafe):
            ec2_test_line.line_dir({'XDG_STATE_HOME': 'relative'}, '/home/u')


if __name__ == '__main__':
    unittest.main()

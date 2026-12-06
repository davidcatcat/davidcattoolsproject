"""Tests for the per-user FCFS EC2 waiting line (#3657)."""

import json
import multiprocessing
import os
import signal
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import ec2_test_line, main_incident as mi, main_incident_store as incident_store, remote_test

SHA = 'a' * 40
OTHER_SHA = 'b' * 40
TASK_ID = '1' * 32
RUN_ID = '2' * 32
PM_SESSION_ID = 'pm-' + '3' * 32


def _mp_worker_concurrency(line_dir, task_id, active_val, max_active_val, runs_val, lock):
    with ec2_test_line.enter_ec2_test_line(task_id=task_id, head=SHA, line_dir=line_dir, poll_interval=0.005):
        with lock:
            active_val.value += 1
            if active_val.value > max_active_val.value:
                max_active_val.value = active_val.value
            runs_val.value += 1
        time.sleep(0.02)
        with lock:
            active_val.value -= 1


def _mp_holder_forever(line_dir, task_id, entered_evt):
    with ec2_test_line.enter_ec2_test_line(task_id=task_id, head=SHA, line_dir=line_dir, poll_interval=0.005):
        entered_evt.set()
        while True:
            time.sleep(1.0)


def _mp_waiter_forever(line_dir, task_id):
    with ec2_test_line.enter_ec2_test_line(task_id=task_id, head=SHA, line_dir=line_dir, poll_interval=0.005):
        while True:
            time.sleep(1.0)


def _mp_waiter_record(line_dir, task_id, done_evt):
    with ec2_test_line.enter_ec2_test_line(task_id=task_id, head=SHA, line_dir=line_dir, poll_interval=0.005):
        done_evt.set()


class _TaskStore:
    def __init__(self):
        self.task = {
            'task_id': TASK_ID,
            'run_id': RUN_ID,
            'pm_session_id': PM_SESSION_ID,
            'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
            'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
            'completion': {'evidence': {
                'common_dir': '/repo/.git',
                'result': {'result_head': SHA},
            }},
            'developer': {
                'read_paths': ['tools/llmtool/tests/test_remote_test.py'],
                'write_paths': [],
                'direct_result_callback': {
                    'state': 'PM_EVIDENCE_READY',
                    'evidence': {
                        'common_dir': '/repo/.git',
                        'result': {'result_head': SHA},
                        'tests': [{'path': 'tools/llmtool/tests/test_remote_test.py'}],
                    },
                },
            },
            'remote_test_receipts': [],
            'completion_events': [],
            'completion_event_tombstones': [],
            'remote_test_outcomes': [],
            'published_pr': None,
        }
        self._lock = threading.Lock()

    def get(self, task_id):
        with self._lock:
            if task_id != self.task['task_id']:
                raise KeyError(task_id)
            return json.loads(json.dumps(self.task))

    def append_remote_test_receipt(self, task_id, receipt):
        with self._lock:
            self.task['remote_test_receipts'].append(receipt)
            return receipt

    def record_published_pr(self, task_id, pr, head_sha):
        return {'pr': pr, 'head_sha': head_sha}

    def append_remote_test_outcome(self, task_id, outcome):
        with self._lock:
            counter = len(self.task['remote_test_outcomes'])
            self.task['remote_test_outcomes'].append(outcome)
            return {'outcome': outcome, 'counter': counter, 'created': True}

    def record_completion_event(self, task_id, **event):
        with self._lock:
            saved = dict(event, task_id=task_id, pm_session_id=self.task['pm_session_id'],
                         state='PENDING')
            self.task['completion_events'].append(saved)
            return {'event': saved, 'created': True}


def _pass_receipt_bytes(sha=SHA, modules=('test_remote_test',)):
    receipt = {
        'result': 'PASS',
        'exit_code': 0,
        'source_sha': sha,
        'tree': 'c' * 40,
        'fetch_head': sha,
        'modules': list(modules),
        'identity': {'uid': 65534},
        'started_at': '2026-12-06T00:00:00Z',
        'ended_at': '2026-12-06T00:00:01Z',
        'elapsed_s': 1.0,
        'ran_total': 1,
        'final': ['OK'] * len(modules),
        'failures': [],
        'log_bytes': 10,
        'log_sha256': 'd' * 64,
        'remote_log_path': '/tmp/llmtool-remote-log.Abc123/remote-test.log',
    }
    return json.dumps(receipt, separators=(',', ':')).encode('utf-8')


class Ec2TestLineInvariantTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.line_dir = self.base / 'state' / 'ec2-test-line'
        self.config = self.base / 'remote-test.json'
        self.config.write_text(json.dumps({
            'host': 'ec2.example.org',
            'user': 'runner',
            'repo_path': '/srv/repo',
            'python': '/usr/bin/python3',
        }), encoding='utf-8')
        self.config.chmod(0o600)

    def test_eight_concurrent_processes_run_once_each_and_never_overlap(self):
        ctx = multiprocessing.get_context('spawn')
        active = ctx.Value('i', 0)
        max_active = ctx.Value('i', 0)
        runs = ctx.Value('i', 0)
        lock = ctx.Lock()
        procs = [
            ctx.Process(
                target=_mp_worker_concurrency,
                args=(str(self.line_dir), f'task-{i}', active, max_active, runs, lock),
            )
            for i in range(8)
        ]
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(timeout=30)
            self.assertEqual(proc.exitcode, 0)
        self.assertEqual(max_active.value, 1)
        self.assertEqual(runs.value, 8)
        self.assertEqual(ec2_test_line.read_line_status(self.line_dir), [])

    def test_eight_concurrent_threads_via_remote_test_run_once_each_and_never_overlap(self):
        store = _TaskStore()
        state_lock = threading.Lock()
        active = 0
        max_active = 0
        runs = 0
        errors = []

        def transport(argv, script, timeout):
            nonlocal active, max_active, runs
            with state_lock:
                active += 1
                if active > max_active:
                    max_active = active
                runs += 1
            time.sleep(0.015)
            with state_lock:
                active -= 1
            # Return FAIL so each call is not deduplicated by a prior PASS receipt.
            fail_receipt = json.loads(_pass_receipt_bytes().decode('utf-8'))
            fail_receipt.update(result='FAIL', exit_code=1, final=['FAILED (failures=1)'],
                                failures=['test_remote_test'])
            return SimpleNamespace(
                stdout=json.dumps(fail_receipt, separators=(',', ':')).encode('utf-8'),
                stderr=b'',
                returncode=1,
            )

        def worker():
            try:
                res = remote_test.run_remote_test(
                    TASK_ID, executor_task='d6-task', sha=SHA,
                    ref='refs/pull/425/head', modules=('test_remote_test',),
                    store=store, config_path=self.config, transport=transport,
                )
                self.assertEqual(res['result'], 'FAIL')
            except BaseException as exc:
                errors.append(exc)

        with patch.object(remote_test, 'read_d6_registration',
                          return_value=SimpleNamespace(result_sha=SHA)), \
                patch.dict(os.environ, {'XDG_STATE_HOME': str(self.base / 'xdg')}):
            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)

        self.assertEqual(errors, [])
        self.assertEqual(max_active, 1)
        self.assertEqual(runs, 8)

    def test_dead_waiting_and_holding_processes_stop_counting_at_once(self):
        ctx = multiprocessing.get_context('spawn')
        holder_entered = ctx.Event()
        holder = ctx.Process(
            target=_mp_holder_forever,
            args=(str(self.line_dir), 'holder-task', holder_entered),
        )
        holder.start()
        try:
            self.assertTrue(holder_entered.wait(timeout=10))
            dead_waiter = ctx.Process(
                target=_mp_waiter_forever,
                args=(str(self.line_dir), 'dead-waiter-task'),
            )
            dead_waiter.start()
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    places = ec2_test_line.read_line_status(self.line_dir)
                    if len(places) == 2:
                        break
                    time.sleep(0.01)
                self.assertEqual(len(places), 2)

                done_evt = ctx.Event()
                live_waiter = ctx.Process(
                    target=_mp_waiter_record,
                    args=(str(self.line_dir), 'live-waiter-task', done_evt),
                )
                live_waiter.start()
                try:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        places = ec2_test_line.read_line_status(self.line_dir)
                        if len(places) == 3:
                            break
                        time.sleep(0.01)
                    self.assertEqual(len(places), 3)

                    # Kill the waiting process first.
                    os.kill(dead_waiter.pid, signal.SIGKILL)
                    dead_waiter.join(timeout=5)
                    self.assertFalse(done_evt.is_set())

                    # Now kill the holding process: live_waiter must proceed at once.
                    os.kill(holder.pid, signal.SIGKILL)
                    holder.join(timeout=5)
                    self.assertTrue(done_evt.wait(timeout=10))
                finally:
                    if live_waiter.is_alive():
                        live_waiter.kill()
                    live_waiter.join(timeout=5)
            finally:
                if dead_waiter.is_alive():
                    dead_waiter.kill()
                dead_waiter.join(timeout=5)
        finally:
            if holder.is_alive():
                holder.kill()
            holder.join(timeout=5)

    def test_arrival_order_kept_with_three_or_more_waiters(self):
        order = []
        order_lock = threading.Lock()
        holder_entered = threading.Event()
        release_holder = threading.Event()

        def run_holder():
            with ec2_test_line.enter_ec2_test_line(
                task_id='holder', head=SHA, line_dir=self.line_dir, poll_interval=0.005
            ):
                with order_lock:
                    order.append('holder')
                holder_entered.set()
                release_holder.wait(timeout=10)

        holder_thread = threading.Thread(target=run_holder)
        holder_thread.start()
        self.assertTrue(holder_entered.wait(timeout=10))

        waiter_threads = []
        for idx in range(4):
            name = f'waiter-{idx}'

            def run_waiter(label=name):
                with ec2_test_line.enter_ec2_test_line(
                    task_id=label, head=SHA, line_dir=self.line_dir, poll_interval=0.005
                ):
                    with order_lock:
                        order.append(label)

            t = threading.Thread(target=run_waiter)
            t.start()
            waiter_threads.append(t)
            # Wait until this waiter's place is recorded before starting the next.
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                places = ec2_test_line.read_line_status(self.line_dir)
                if any(p.get('task_id') == name for p in places):
                    break
                time.sleep(0.005)

        status = ec2_test_line.read_line_status(self.line_dir)
        self.assertEqual([p['state'] for p in status], ['HOLDING', 'WAITING', 'WAITING', 'WAITING', 'WAITING'])
        self.assertEqual([p['task_id'] for p in status], ['holder', 'waiter-0', 'waiter-1', 'waiter-2', 'waiter-3'])

        release_holder.set()
        holder_thread.join(timeout=10)
        for t in waiter_threads:
            t.join(timeout=10)

        self.assertEqual(order, ['holder', 'waiter-0', 'waiter-1', 'waiter-2', 'waiter-3'])

    def test_pass_fail_timeout_exception_and_interrupt_release_the_place(self):
        store = _TaskStore()
        outcomes = [
            lambda *a: SimpleNamespace(stdout=_pass_receipt_bytes(), stderr=b'', returncode=0),
            lambda *a: SimpleNamespace(
                stdout=json.dumps(dict(json.loads(_pass_receipt_bytes().decode()), result='FAIL', exit_code=1,
                                       final=['FAILED (failures=1)'], failures=['test_remote_test'])).encode(),
                stderr=b'', returncode=1,
            ),
            lambda *a: (_ for _ in ()).throw(subprocess.TimeoutExpired('ssh', 10)),
            lambda *a: (_ for _ in ()).throw(OSError('network down')),
        ]
        with patch.object(remote_test, 'read_d6_registration',
                          return_value=SimpleNamespace(result_sha=SHA)), \
                patch.dict(os.environ, {'XDG_STATE_HOME': str(self.base / 'xdg')}):
            for idx, transport in enumerate(outcomes):
                if idx == 1:
                    store.task['remote_test_receipts'].clear()
                res = remote_test.run_remote_test(
                    TASK_ID, executor_task='d6-task', sha=SHA,
                    ref='refs/pull/425/head', modules=('test_remote_test',),
                    store=store, config_path=self.config, transport=transport,
                )
                self.assertIn(res['result'], ('PASS', 'FAIL', 'TIMEOUT', 'UNAVAILABLE'))
                self.assertEqual(ec2_test_line.read_line_status(self.base / 'xdg' / 'ec2-test-line'), [])

        # KeyboardInterrupt during wait or hold releases the place.
        with self.assertRaises(KeyboardInterrupt):
            with ec2_test_line.enter_ec2_test_line(task_id='int-task', head=SHA, line_dir=self.line_dir):
                raise KeyboardInterrupt()
        self.assertEqual(ec2_test_line.read_line_status(self.line_dir), [])

        # Subsequent caller enters cleanly.
        entered = False
        with ec2_test_line.enter_ec2_test_line(task_id='after-int', head=SHA, line_dir=self.line_dir):
            entered = True
        self.assertTrue(entered)

    def test_both_ec2_sites_use_line_while_hosted_and_local_do_not(self):
        store = _TaskStore()
        entered_calls = []

        real_enter = ec2_test_line.enter_ec2_test_line

        def spy_enter(*, task_id, head, **kwargs):
            entered_calls.append((task_id, head))
            return real_enter(task_id=task_id, head=head, line_dir=self.line_dir, **kwargs)

        with patch.object(ec2_test_line, 'enter_ec2_test_line', side_effect=spy_enter), \
                patch.object(remote_test, 'read_d6_registration',
                             return_value=SimpleNamespace(result_sha=SHA)):
            res = remote_test.run_remote_test(
                TASK_ID, executor_task='d6-task', sha=SHA,
                ref='refs/pull/425/head', modules=('test_remote_test',),
                store=store, config_path=self.config,
                transport=lambda *a: SimpleNamespace(stdout=_pass_receipt_bytes(), stderr=b'', returncode=0),
            )
            self.assertEqual(res['result'], 'PASS')
            self.assertEqual(entered_calls, [(TASK_ID, SHA)])

            # Hosted and local do not enter the line.
            entered_calls.clear()
            with patch.object(remote_test, '_run_hosted', return_value={'result': 'PASS'}):
                remote_test.run_remote_test(
                    TASK_ID, executor_task='d6-task', sha=SHA,
                    ref='refs/pull/425/head', modules=('test_remote_test',),
                    store=store, hosted=True,
                )
            with patch.object(remote_test, '_run_local', return_value={'result': 'PASS'}):
                remote_test.run_remote_test(
                    TASK_ID, executor_task='d6-task', sha=SHA,
                    ref='refs/pull/425/head', modules=('test_remote_test',),
                    store=store, local=True,
                )
            self.assertEqual(entered_calls, [])

            # Incident EC2 test enters the line.
            inc_root = self.base / 'inc-state' / 'tasks'
            obs = {
                'observed_at': '2026-12-06T00:00:00Z',
                'signal': [mi.LINUX],
                'failing_head': SHA,
                'failing_runs': [{'kind': mi.LINUX, 'id': 1, 'conclusion': 'failure'}],
                'class': mi.CODE,
                'evidence': [{'code': 'TEST_FAILURE', 'kind': mi.LINUX, 'run': 1,
                              'tests': ['test_remote_test.Case.test_one']}],
                'range': [{'sha': SHA, 'pr': 1}],
                'candidate_rows': [{'pr': 1}],
                'attribution': {'attribution': mi.SINGLE, 'rows': [{'pr': 1}]},
                'closure_available': False,
            }
            created = incident_store.create(
                incident_store.new_record(
                    pm_session_id=PM_SESSION_ID, observation=obs,
                    last_good_head=OTHER_SHA, created_at='2026-12-06T00:00:00Z',
                ),
                inc_root,
            )
            inc_id = created['incident_id']
            inc_res = remote_test.run_incident_remote_test(
                inc_id, sha=SHA, modules=('test_remote_test',),
                root=inc_root, config_path=self.config,
                transport=lambda *a: SimpleNamespace(stdout=_pass_receipt_bytes(), stderr=b'', returncode=0),
            )
            self.assertEqual(inc_res['result'], 'PASS')
            self.assertEqual(entered_calls, [(inc_id, SHA)])

    def test_busy_retry_keeps_place_and_bounds_by_remote_test_timeouts(self):
        store = _TaskStore()
        calls = []

        def transport(argv, script, timeout):
            calls.append(len(calls))
            if len(calls) < 3:
                return SimpleNamespace(stdout=b'', stderr=b'', returncode=75)
            return SimpleNamespace(stdout=_pass_receipt_bytes(), stderr=b'', returncode=0)

        with patch.object(remote_test, 'read_d6_registration',
                          return_value=SimpleNamespace(result_sha=SHA)), \
                patch.object(remote_test, '_remote_test_timeouts', return_value=(60, 120)), \
                patch.object(ec2_test_line.time, 'sleep', return_value=None), \
                patch.dict(os.environ, {'XDG_STATE_HOME': str(self.base / 'xdg')}):
            res = remote_test.run_remote_test(
                TASK_ID, executor_task='d6-task', sha=SHA,
                ref='refs/pull/425/head', modules=('test_remote_test',),
                store=store, config_path=self.config, transport=transport,
            )
        self.assertEqual(res['result'], 'PASS')
        self.assertEqual(len(calls), 3)

        # Exhausting the budget returns UNAVAILABLE / REMOTE_BUSY, and budget comes from total_timeout.
        observed_budgets = []
        now_t = [100.0]

        def fake_monotonic():
            return now_t[0]

        def fake_sleep(seconds):
            now_t[0] += seconds

        def always_busy(argv, script, timeout):
            return SimpleNamespace(stdout=b'', stderr=b'', returncode=75)

        real_retry = ec2_test_line.run_with_busy_retry

        def spy_retry(call, *, busy_budget_seconds, **kwargs):
            observed_budgets.append(busy_budget_seconds)
            return real_retry(call, busy_budget_seconds=busy_budget_seconds,
                              monotonic=fake_monotonic, sleep=fake_sleep, poll_interval=30.0)

        store2 = _TaskStore()
        with patch.object(remote_test, 'read_d6_registration',
                          return_value=SimpleNamespace(result_sha=SHA)), \
                patch.object(remote_test, '_remote_test_timeouts', return_value=(60, 120)), \
                patch.object(ec2_test_line, 'run_with_busy_retry', side_effect=spy_retry), \
                patch.dict(os.environ, {'XDG_STATE_HOME': str(self.base / 'xdg')}):
            busy_res = remote_test.run_remote_test(
                TASK_ID, executor_task='d6-task', sha=SHA,
                ref='refs/pull/425/head', modules=('test_remote_test',),
                store=store2, config_path=self.config, transport=always_busy,
            )
        self.assertEqual(observed_budgets, [120])
        self.assertEqual((busy_res['result'], busy_res['code']), ('UNAVAILABLE', 'REMOTE_BUSY'))

        # Timeout, unreachable, and unsafe-lock (76) are never retried.
        for code in (76, 255):
            attempts = []
            out = ec2_test_line.run_with_busy_retry(
                lambda: (attempts.append(1), SimpleNamespace(stdout=b'', stderr=b'', returncode=code))[1],
                busy_budget_seconds=120,
            )
            self.assertEqual(out.returncode, code)
            self.assertEqual(len(attempts), 1)

    def test_stale_waiter_leaves_without_ec2_call_when_head_moves_or_receipt_exists(self):
        store = _TaskStore()
        holder_entered = threading.Event()
        release_holder = threading.Event()
        transport_calls = []

        def hold_line():
            with ec2_test_line.enter_ec2_test_line(
                task_id='holder', head=SHA, line_dir=self.base / 'xdg' / 'ec2-test-line', poll_interval=0.005
            ):
                holder_entered.set()
                release_holder.wait(timeout=10)

        # Case 1: head moved while waiting.
        head_holder = {'sha': SHA}
        t = threading.Thread(target=hold_line)
        t.start()
        self.assertTrue(holder_entered.wait(timeout=10))

        waiter_result = {}

        def run_waiter_head_moved():
            waiter_result['res'] = remote_test.run_remote_test(
                TASK_ID, executor_task='d6-task', sha=SHA,
                ref='refs/pull/425/head', modules=('test_remote_test',),
                store=store, config_path=self.config,
                transport=lambda *a: transport_calls.append(a),
            )

        with patch.object(remote_test, 'read_d6_registration',
                          side_effect=lambda *a: SimpleNamespace(result_sha=head_holder['sha'])), \
                patch.dict(os.environ, {'XDG_STATE_HOME': str(self.base / 'xdg')}):
            w = threading.Thread(target=run_waiter_head_moved)
            w.start()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if len(ec2_test_line.read_line_status(self.base / 'xdg' / 'ec2-test-line')) >= 2:
                    break
                time.sleep(0.005)
            head_holder['sha'] = OTHER_SHA
            release_holder.set()
            t.join(timeout=10)
            w.join(timeout=10)

        self.assertEqual(transport_calls, [])
        self.assertEqual((waiter_result['res']['result'], waiter_result['res']['code']),
                         ('ADMISSION_DENIED', 'RECEIPT_HEAD_MISMATCH'))

        # Case 2: receipt for that head and module list now exists when turn comes.
        holder_entered.clear()
        release_holder.clear()
        t2 = threading.Thread(target=hold_line)
        t2.start()
        self.assertTrue(holder_entered.wait(timeout=10))

        waiter2_result = {}

        def run_waiter_receipt_exists():
            waiter2_result['res'] = remote_test.run_remote_test(
                TASK_ID, executor_task='d6-task', sha=SHA,
                ref='refs/pull/425/head', modules=('test_remote_test',),
                store=store, config_path=self.config,
                transport=lambda *a: transport_calls.append(a),
            )

        with patch.object(remote_test, 'read_d6_registration',
                          return_value=SimpleNamespace(result_sha=SHA)), \
                patch.dict(os.environ, {'XDG_STATE_HOME': str(self.base / 'xdg')}):
            w2 = threading.Thread(target=run_waiter_receipt_exists)
            w2.start()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if len(ec2_test_line.read_line_status(self.base / 'xdg' / 'ec2-test-line')) >= 2:
                    break
                time.sleep(0.005)
            # Compute exact command_digest and append a PASS receipt while w2 waits.
            cfg = remote_test._config(self.config)
            mt, tt = remote_test._remote_test_timeouts()
            cd = remote_test._command_digest(
                remote_test._ssh_argv(cfg, SHA, 'refs/pull/425/head', ('test_remote_test',), mt, tt))
            existing_receipt = dict(
                json.loads(_pass_receipt_bytes().decode('utf-8')),
                task_id=TASK_ID, run_id=RUN_ID, executor_task='d6-task',
                pm_session=PM_SESSION_ID, command_digest=cd,
            )
            store.append_remote_test_receipt(TASK_ID, existing_receipt)
            release_holder.set()
            t2.join(timeout=10)
            w2.join(timeout=10)

        self.assertEqual(transport_calls, [])
        self.assertEqual(waiter2_result['res']['result'], 'PASS')

    def test_permissions_and_symlink_or_foreign_owned_dir_refused(self):
        with ec2_test_line.enter_ec2_test_line(task_id=TASK_ID, head=SHA, line_dir=self.line_dir):
            self.assertEqual(stat.S_IMODE(os.lstat(self.line_dir).st_mode), 0o700)
            places = ec2_test_line.read_line_status(self.line_dir)
            self.assertEqual(len(places), 1)
            self.assertEqual(places[0]['task_id'], TASK_ID)
            self.assertEqual(places[0]['head'], SHA)
            self.assertEqual(places[0]['pid'], os.getpid())
            self.assertEqual(places[0]['state'], 'HOLDING')
            self.assertIn('arrived_at', places[0])
            for entry in os.scandir(self.line_dir):
                self.assertEqual(stat.S_IMODE(os.lstat(entry.path).st_mode), 0o600)

        # Symlinked line directory is refused.
        target = self.base / 'real-dir'
        target.mkdir(mode=0o700)
        symlink_dir = self.base / 'symlink-line'
        symlink_dir.symlink_to(target)
        with self.assertRaises(ec2_test_line.Ec2TestLineError):
            with ec2_test_line.enter_ec2_test_line(task_id=TASK_ID, head=SHA, line_dir=symlink_dir):
                pass

        # Group/world-accessible line directory is refused.
        bad_perm_dir = self.base / 'bad-perm-line'
        bad_perm_dir.mkdir(mode=0o755)
        bad_perm_dir.chmod(0o755)
        with self.assertRaises(ec2_test_line.Ec2TestLineError):
            with ec2_test_line.enter_ec2_test_line(task_id=TASK_ID, head=SHA, line_dir=bad_perm_dir):
                pass

        # Foreign-owned line directory is refused.
        foreign_dir = self.base / 'foreign-line'
        foreign_dir.mkdir(mode=0o700)
        real_lstat = os.lstat

        def fake_lstat(path):
            st = real_lstat(path)
            if Path(path) == foreign_dir:
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink,
                                       st.st_uid + 1, st.st_gid, st.st_size,
                                       st.st_atime, st.st_mtime, st.st_ctime))
            return st

        with patch('llmtool.ec2_test_line.os.lstat', side_effect=fake_lstat):
            with self.assertRaises(ec2_test_line.Ec2TestLineError):
                with ec2_test_line.enter_ec2_test_line(task_id=TASK_ID, head=SHA, line_dir=foreign_dir):
                    pass


if __name__ == '__main__':
    unittest.main()

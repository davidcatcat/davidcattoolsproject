"""#3657: the per-user first-come-first-served line for EC2 test calls.

Every test uses a line directory under a temporary ``XDG_STATE_HOME`` and an
injected transport; nothing reaches EC2, Git, GitHub or CI. Concurrency is
real: threads in this process and separate Python processes share the line
through the file system. No test data is credential-shaped.
"""

import contextlib
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import ec2_test_line as line
from llmtool import remote_test

SHA = 'a' * 40
OTHER = 'b' * 40
INCIDENT = 'mi-' + 'c' * 40
WAIT = 20  # seconds; a generous bound so a slow CI host never flakes
_PACKAGE_ROOT = str(Path(line.__file__).resolve().parents[1])

# A child process that takes a place and reports each step on stdout.
_CHILD = r'''
import sys, time
from llmtool import ec2_test_line as line
path, label, mode = sys.argv[1:4]
held = line._enter(path, label, "a" * 40)
print("QUEUED", flush=True)
held.wait_turn()
print("IN", flush=True)
if mode == "hold":
    time.sleep(120)
held.leave()
'''

# A child process that runs one session through the line and logs it.
_RUNNER = r'''
import os, signal, sys, time
from llmtool import ec2_test_line as line
# A runner started in the background may inherit an ignored SIGINT.
signal.signal(signal.SIGINT, signal.default_int_handler)
path, marker, log, ident = sys.argv[1:5]
def session(send):
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        overlap = True
    else:
        overlap = False
        os.close(fd)
    time.sleep(0.05)
    if not overlap:
        os.unlink(marker)
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    os.write(fd, (ident + (" OVERLAP" if overlap else "") + "\n").encode())
    os.close(fd)
    return "done-" + ident
kind, value = line.run_in_line(session, send=lambda: None, budget=0,
                               place=("child-" + ident, "a" * 40), line_dir=path)
print(kind, value, flush=True)
'''


class FakeClock:
    """A monotonic clock that only moves when the busy retry sleeps."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Store:
    """In-memory Task store with the remote-test methods run_remote_test uses."""

    def __init__(self, task_id='1' * 32):
        self.task = {
            'task_id': task_id, 'run_id': '2' * 32, 'pm_session_id': 'pm-' + '3' * 32,
            'backend_session_semantics': 'ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
            'pm_provenance': {'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False},
            'completion': {'evidence': {
                'common_dir': '/repo/.git', 'result': {'result_head': SHA}}},
            'developer': {
                'read_paths': ['tools/llmtool/tests/test_remote_test.py'],
                'write_paths': [],
                'direct_result_callback': {
                    'state': 'PM_EVIDENCE_READY',
                    'evidence': {'common_dir': '/repo/.git',
                                 'result': {'result_head': SHA},
                                 'tests': [{'path': 'tools/llmtool/tests/test_remote_test.py'}]},
                }},
            'remote_test_receipts': [], 'completion_events': [],
            'completion_event_tombstones': [], 'remote_test_outcomes': [],
            'published_pr': None,
        }
        self.lock = threading.Lock()

    def get(self, task_id):
        if task_id != self.task['task_id']:
            raise KeyError(task_id)
        return self.task

    def append_remote_test_receipt(self, task_id, receipt):
        with self.lock:
            self.task['remote_test_receipts'].append(receipt)
        return receipt

    def record_published_pr(self, task_id, pr, head_sha):
        self.task['published_pr'] = {'pr': pr, 'head_sha': head_sha,
                                     'recorded_at': '2026-12-06T00:00:00Z'}
        return self.task['published_pr']

    def append_remote_test_outcome(self, task_id, outcome):
        with self.lock:
            outcomes = self.task['remote_test_outcomes']
            if outcome in outcomes:
                return {'outcome': outcome, 'counter': outcomes.index(outcome),
                        'created': False}
            outcomes.append(outcome)
            return {'outcome': outcome, 'counter': len(outcomes) - 1, 'created': True}

    def record_completion_event(self, task_id, **event):
        saved = dict(event, task_id=task_id, pm_session_id=self.task['pm_session_id'],
                     state='PENDING')
        with self.lock:
            self.task['completion_events'].append(saved)
        return {'event': saved, 'created': True}


def receipt_bytes(result='PASS'):
    receipt = {
        'result': result, 'exit_code': 0 if result == 'PASS' else 1, 'source_sha': SHA,
        'tree': 'c' * 40, 'fetch_head': SHA, 'modules': ['test_remote_test'],
        'identity': {'uid': 65534}, 'started_at': '2026-12-06T00:00:00Z',
        'ended_at': '2026-12-06T00:00:01Z', 'elapsed_s': 1.0,
        'ran_total': 1, 'final': ['OK'] if result == 'PASS' else ['FAILED (failures=1)'],
        'failures': [] if result == 'PASS' else ['test_remote_test'],
        'log_bytes': 0, 'log_sha256': 'd' * 64,
        'remote_log_path': '/tmp/llmtool-remote-log.Abc123/remote-test.log',
    }
    return json.dumps(receipt, separators=(',', ':')).encode()


def reply(stdout=b'', returncode=0):
    return SimpleNamespace(stdout=stdout, stderr=b'', returncode=returncode)


class LineCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.state = self.base / 'state'
        self.dir = str(self.state / line.LINE_DIRNAME)
        env = patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        poll = patch.object(line, 'POLL_SECONDS', 0.01)
        poll.start()
        self.addCleanup(poll.stop)
        self.children = []
        self.addCleanup(self.reap_children)
        self.errors = []

    # helpers -------------------------------------------------------------

    def reap_children(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=WAIT)
            for stream in (child.stdout, child.stderr):
                if stream:
                    stream.close()

    def spawn(self, source, *args):
        env = dict(os.environ, PYTHONPATH=_PACKAGE_ROOT)
        child = subprocess.Popen([sys.executable, '-c', source, *args], env=env,
                                 cwd=str(self.base), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        self.children.append(child)
        return child

    def expect_line(self, child, text):
        got = child.stdout.readline().strip()
        if got != text:
            child.kill()
            child.wait(WAIT)
            self.fail(f'child said {got!r}, stderr: {child.stderr.read()[-2000:]}')

    def wait_for(self, predicate, what):
        deadline = time.monotonic() + WAIT
        while not predicate():
            if time.monotonic() > deadline:
                self.fail('timed out waiting for ' + what)
            time.sleep(0.01)

    def wait_for_places(self, count):
        self.wait_for(lambda: len(line.places(self.dir)) == count, f'{count} places')

    def thread(self, target, *args):
        def run():
            try:
                target(*args)
            except BaseException as exc:  # reported by join_all
                self.errors.append(exc)
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        return worker

    def join_all(self, workers):
        for worker in workers:
            worker.join(WAIT)
            self.assertFalse(worker.is_alive(), 'a line call never finished')
        if self.errors:
            raise self.errors[0]

    def hold(self, label='holder'):
        held = line._enter(self.dir, label, SHA)
        self.addCleanup(held.leave)
        held.wait_turn()
        return held

    def run_session(self, name, order, *, pause=0.0):
        def session(send):
            order.append(name)
            time.sleep(pause)
            return name
        return line.run_in_line(session, send=lambda: None, budget=0,
                                place=(name, SHA), line_dir=self.dir)


class LineInvariantTests(LineCase):
    # invariant 1 and exactly once -----------------------------------------

    def test_threads_run_one_at_a_time_and_each_exactly_once(self):
        count = 8
        inside = []
        peak = []
        runs = []
        guard = threading.Lock()
        barrier = threading.Barrier(count)

        def session_for(ident):
            def session(send):
                with guard:
                    inside.append(ident)
                    peak.append(len(inside))
                time.sleep(0.02)
                with guard:
                    inside.remove(ident)
                    runs.append(ident)
                return ident
            return session

        results = {}
        refusals = io.StringIO()

        def call(ident):
            barrier.wait(WAIT)
            results[ident] = line.run_in_line(
                session_for(ident), send=lambda: None, budget=0,
                place=(f'thread-{ident}', SHA))

        with contextlib.redirect_stderr(refusals):
            self.join_all([self.thread(call, ident) for ident in range(count)])
        # Every check carries every caller's answer; a refusal carries its cause.
        evidence = (results, refusals.getvalue())
        self.assertEqual(results, {ident: (line.RAN, ident) for ident in range(count)},
                         evidence)
        self.assertEqual(sorted(runs), list(range(count)), evidence)  # none lost or doubled
        self.assertEqual(max(peak), 1, evidence)                     # never two past the line
        self.assertEqual(line.places(self.dir), [], evidence)

    def test_processes_run_one_at_a_time_and_each_exactly_once(self):
        count = 6
        marker = str(self.base / 'inside')
        log = self.base / 'runs.log'
        children = [self.spawn(_RUNNER, self.dir, marker, str(log), str(ident))
                    for ident in range(count)]
        answers = {}
        for ident, child in enumerate(children):
            out, err = child.communicate(timeout=WAIT * 3)
            answers[ident] = (child.returncode, out.strip(), err[-2000:])
        # Every check carries every child's answer, so a child that refused or
        # did not run shows what every caller got back, its refusal cause too.
        self.assertEqual(
            {ident: (code, out) for ident, (code, out, _) in answers.items()},
            {ident: (0, f'RAN done-{ident}') for ident in range(count)},
            answers)
        entries = log.read_text().split()
        self.assertNotIn('OVERLAP', entries, answers)
        self.assertEqual(sorted(entries, key=int), [str(i) for i in range(count)], answers)
        self.assertEqual(line.places(self.dir), [], answers)

    # invariant 3 and arrival order ----------------------------------------

    def test_arrival_order_is_kept_with_four_waiters(self):
        holder = self.hold()
        order = []
        workers = []
        for index in range(4):
            workers.append(self.thread(self.run_session, f'w{index}', order))
            self.wait_for_places(index + 2)  # the holder plus every waiter so far
        waiting = line.places(self.dir)
        self.assertEqual([item['state'] for item in waiting],
                         ['HOLDING'] + ['WAITING'] * 4)
        self.assertEqual([item['task'] for item in waiting],
                         ['holder', 'w0', 'w1', 'w2', 'w3'])
        time.sleep(0.1)
        self.assertEqual(order, [])  # nobody passes a held earlier place
        holder.leave()
        self.join_all(workers)
        self.assertEqual(order, ['w0', 'w1', 'w2', 'w3'])

    def test_no_call_waits_on_a_place_that_arrived_after_it(self):
        first = line._enter(self.dir, 'first', SHA)
        self.addCleanup(first.leave)
        later = line._enter(self.dir, 'later', SHA)
        self.addCleanup(later.leave)
        done = threading.Event()
        worker = self.thread(lambda: (later.wait_turn(), done.set()))
        first.wait_turn()  # returns at once although the later place is held
        self.assertFalse(done.wait(0.2))  # the later one still waits on the first
        first.leave()
        self.join_all([worker])
        self.assertTrue(done.is_set())

    # a place that has left while another call waits -----------------------

    def test_a_transient_absence_opening_the_place_is_looked_at_again(self):
        # A place name that is briefly absent (or already taken) is looked at
        # again within the caller's wait, by a stand-in, not by timing.
        real_open_file = line._open_file
        looks = []
        runs = []

        def open_file(dir_fd, name, flags):
            if name.startswith('place-'):
                looks.append(name)
                if len(looks) == 1:
                    raise line.LineUnsafe(
                        FileNotFoundError(2, 'gone', name), step=line.STEP_OPEN_FILE)
            return real_open_file(dir_fd, name, flags)

        with patch.object(line, '_open_file', side_effect=open_file), \
                patch.object(line, '_wait', lambda seconds: None), \
                contextlib.redirect_stderr(io.StringIO()):
            result = line.run_in_line(
                lambda send: runs.append(1) or 'ran', send=lambda: None, budget=0,
                place=('retry', SHA), line_dir=self.dir)
        self.assertEqual(len(looks), 2)
        self.assertEqual(result, (line.RAN, 'ran'))
        self.assertEqual(runs, [1])
        self.assertEqual(line.places(self.dir), [])

    def test_a_lasting_absence_opening_the_place_still_refuses(self):
        real_open_file = line._open_file
        runs = []

        def open_file(dir_fd, name, flags):
            if name.startswith('place-'):
                raise line.LineUnsafe(
                    FileNotFoundError(2, 'gone', '/private/state/place.json'),
                    step=line.STEP_OPEN_FILE)
            return real_open_file(dir_fd, name, flags)

        errors = io.StringIO()
        with patch.object(line, '_open_file', side_effect=open_file), \
                patch.object(line, '_wait', lambda seconds: None), \
                contextlib.redirect_stderr(errors):
            result = line.run_in_line(
                lambda send: runs.append(1) or 'ran', send=lambda: None, budget=0,
                place=('retry', SHA), line_dir=self.dir)
        self.assertEqual(result, (line.REFUSED, line.LINE_UNSAFE))
        self.assertEqual(runs, [])
        self.assertEqual(errors.getvalue().splitlines(),
                         ['ec2-test-line refused: open-file: FileNotFoundError'])
        self.assertNotIn('/private/state', errors.getvalue())
        self.assertEqual(line.places(self.dir), [])

    def test_a_place_that_left_after_the_listing_does_not_refuse_the_next(self):
        gone = line._enter(self.dir, 'gone', SHA)
        real_names = line._names
        removed = []

        def list_then_leave(dir_fd, path):
            found = real_names(dir_fd, path)
            # The caller leaves after this listing and before the look at the
            # names just returned; no timing is involved.
            if len(found) > 1 and not removed:
                removed.append(True)
                gone.leave()
            return found

        runs = []
        with patch.object(line, '_names', side_effect=list_then_leave), \
                contextlib.redirect_stderr(io.StringIO()):
            result = line.run_in_line(
                lambda send: runs.append(1) or 'ran', send=lambda: None, budget=0,
                place=('next', SHA), line_dir=self.dir)
        self.assertTrue(removed)
        self.assertEqual(result, (line.RAN, 'ran'))
        self.assertEqual(runs, [1])
        self.assertEqual(line.places(self.dir), [])

    def test_own_place_going_while_waiting_is_refused(self):
        holder = self.hold()
        removed = []

        def leave_own(seconds):
            names = sorted(name for name in os.listdir(self.dir)
                           if name.startswith('place-'))
            os.unlink(os.path.join(self.dir, names[-1]))
            removed.append(names[-1])

        runs = []
        with patch.object(line, '_wait', side_effect=leave_own), \
                contextlib.redirect_stderr(io.StringIO()):
            result = line.run_in_line(
                lambda send: runs.append(1) or 'ran', send=lambda: None, budget=0,
                place=('mine', SHA), line_dir=self.dir)
        self.assertEqual(len(removed), 1)
        self.assertEqual(result, (line.REFUSED, line.LINE_UNSAFE))
        self.assertEqual(runs, [])
        holder.leave()
        self.assertEqual(line.places(self.dir), [])

    # invariant 2: a dead process stops counting at once --------------------

    def test_a_killed_holding_process_stops_counting_at_once(self):
        child = self.spawn(_CHILD, self.dir, 'child-hold', 'hold')
        self.expect_line(child, 'QUEUED')
        self.expect_line(child, 'IN')
        order = []
        worker = self.thread(self.run_session, 'next', order)
        self.wait_for_places(2)
        time.sleep(0.1)
        self.assertEqual(order, [])
        child.send_signal(signal.SIGKILL)
        child.wait(WAIT)
        self.join_all([worker])  # no cleanup command was run
        self.assertEqual(order, ['next'])
        self.assertEqual(line.places(self.dir), [])

    def test_a_killed_waiting_process_stops_counting_at_once(self):
        holder = self.hold()
        child = self.spawn(_CHILD, self.dir, 'child-wait', 'wait')
        self.expect_line(child, 'QUEUED')
        order = []
        worker = self.thread(self.run_session, 'after-child', order)
        self.wait_for_places(3)
        self.assertEqual([item['task'] for item in line.places(self.dir)],
                         ['holder', 'child-wait', 'after-child'])
        child.send_signal(signal.SIGKILL)
        child.wait(WAIT)
        holder.leave()
        self.join_all([worker])
        self.assertEqual(order, ['after-child'])
        self.assertEqual(child.stdout.read(), '')  # the killed waiter never went in

    # invariant 4: leaving by any path releases the place --------------------

    def test_every_ending_of_the_call_ahead_lets_the_next_start(self):
        endings = {
            'pass': lambda: {'result': 'PASS'},
            'fail': lambda: {'result': 'FAIL'},
            'timeout': self.raiser(subprocess.TimeoutExpired('ssh', 1)),
            'exception': self.raiser(RuntimeError('boom')),
        }
        for name, ending in endings.items():
            with self.subTest(ending=name):
                holder = self.hold()
                entered = threading.Event()
                release = threading.Event()

                def session(send, ending=ending):
                    entered.set()
                    release.wait(WAIT)
                    return ending()

                def ahead():
                    try:
                        line.run_in_line(session, send=lambda: None, budget=0,
                                         place=('ahead', SHA), line_dir=self.dir)
                    except (subprocess.TimeoutExpired, RuntimeError):
                        pass
                first = self.thread(ahead)
                self.wait_for_places(2)
                order = []
                second = self.thread(self.run_session, 'next', order)
                self.wait_for_places(3)
                holder.leave()
                self.assertTrue(entered.wait(WAIT))
                time.sleep(0.05)
                self.assertEqual(order, [])
                release.set()
                self.join_all([first, second])
                self.assertEqual(order, ['next'])
                self.assertEqual(line.places(self.dir), [])

    @staticmethod
    def raiser(exc):
        def ending():
            raise exc
        return ending

    def test_an_interrupt_during_the_wait_releases_the_place(self):
        holder = self.hold()

        def interrupted(seconds):
            raise KeyboardInterrupt

        with patch.object(line, '_wait', interrupted):
            with self.assertRaises(KeyboardInterrupt):
                line.run_in_line(lambda send: self.fail('session ran'), send=lambda: None,
                                 budget=0, place=('interrupted', SHA), line_dir=self.dir)
        self.assertEqual([item['task'] for item in line.places(self.dir)], ['holder'])
        names = sorted(name for name in os.listdir(self.dir) if name.startswith('place-'))
        self.assertEqual(len(names), 1)  # the interrupted place file is gone
        holder.leave()

    def test_a_sigint_to_a_waiting_process_releases_its_place(self):
        holder = self.hold()
        log = self.base / 'runs.log'
        child = self.spawn(_RUNNER, self.dir, str(self.base / 'inside'), str(log), '7')
        self.wait_for_places(2)  # the child waits in run_in_line behind the holder
        child.send_signal(signal.SIGINT)
        child.wait(WAIT)
        self.assertNotEqual(child.returncode, 0)
        names = [name for name in os.listdir(self.dir) if name.startswith('place-')]
        self.assertEqual(len(names), 1)  # the child removed its own place file
        self.assertEqual([item['task'] for item in line.places(self.dir)], ['holder'])
        self.assertFalse(log.exists())  # its session never ran
        holder.leave()

    # the line's own files -------------------------------------------------

    def test_places_record_task_head_process_and_arrival_owner_only(self):
        holder = line._enter(self.dir, 'holder', SHA)
        self.addCleanup(holder.leave)
        waiter = line._enter(self.dir, 'waiter', OTHER)
        self.addCleanup(waiter.leave)
        found = line.places(self.dir)
        self.assertEqual([(item['state'], item['task'], item['head'], item['pid'])
                          for item in found],
                         [('HOLDING', 'holder', SHA, os.getpid()),
                          ('WAITING', 'waiter', OTHER, os.getpid())])
        for item in found:
            self.assertEqual(set(item),
                             {'ticket', 'task', 'head', 'pid', 'arrived_at', 'state'})
            self.assertRegex(item['arrived_at'], r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z\Z')
        self.assertLess(found[0]['ticket'], found[1]['ticket'])
        self.assertEqual(stat.S_IMODE(os.stat(self.dir).st_mode), 0o700)
        for name in os.listdir(self.dir):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, name)).st_mode),
                             0o600, name)
        self.assertEqual(line.default_line_dir(), self.dir)

    def test_symlinked_foreign_or_open_line_directory_is_refused(self):
        target = self.base / 'elsewhere'
        target.mkdir(mode=0o700)
        self.state.mkdir()
        os.symlink(str(target), self.dir)
        ran = []
        self.assertEqual(line.run_in_line(ran.append, send=lambda: None, budget=0,
                                          place=('x', SHA)),
                         (line.REFUSED, line.LINE_UNSAFE))
        os.unlink(self.dir)

        os.mkdir(self.dir, 0o700)
        os.chmod(self.dir, 0o770)
        self.assertEqual(line.run_in_line(ran.append, send=lambda: None, budget=0,
                                          place=('x', SHA)),
                         (line.REFUSED, line.LINE_UNSAFE))
        os.chmod(self.dir, 0o700)

        real_uid = os.getuid()
        with patch.object(line.os, 'getuid', return_value=real_uid + 1):
            self.assertEqual(line.run_in_line(ran.append, send=lambda: None, budget=0,
                                              place=('x', SHA)),
                             (line.REFUSED, line.LINE_UNSAFE))
        self.assertEqual(ran, [])
        self.assertEqual(os.listdir(target), [])


class PlaceDecisionTests(LineCase):
    def _place(self):
        held = line._enter(self.dir, 'mine', SHA)
        self.addCleanup(held.leave)
        return held

    def test_own_place_absent_at_one_look_and_present_at_the_next_runs(self):
        real_look = line._Place._look
        looks = []
        runs = []

        def look(place):
            looks.append(place.name)
            if len(looks) == 1:
                return None  # absent at one look, present at the next
            return real_look(place)

        with patch.object(line._Place, '_look', look):
            result = line.run_in_line(
                lambda send: runs.append(1) or 'ran', send=lambda: None, budget=0,
                place=('mine', SHA), line_dir=self.dir)
        self.assertEqual(len(looks), 2)
        self.assertEqual(result, (line.RAN, 'ran'))
        self.assertEqual(runs, [1])
        self.assertEqual(line.places(self.dir), [])

    def test_own_place_absent_for_several_looks_then_present_runs(self):
        holder = self.hold()
        real_look = line._Place._look
        looks = []
        runs = []

        def look(place):
            looks.append(place.name)
            if len(looks) <= 3:
                return None  # absent for several looks, then present again
            return real_look(place)

        with patch.object(line._Place, '_look', look):
            worker = self.thread(self.run_session, 'waiter', runs)
            self.wait_for_places(2)
            self.wait_for(lambda: len(looks) >= 3, 'three own-place looks')
            holder.leave()
            self.join_all([worker])
        self.assertGreaterEqual(len(looks), 4)
        self.assertEqual(runs, ['waiter'])
        self.assertEqual(line.places(self.dir), [])

    def test_own_place_absent_for_the_whole_wait_is_refused(self):
        runs = []
        with patch.object(line._Place, '_look', return_value=None), \
                contextlib.redirect_stderr(io.StringIO()):
            result = line.run_in_line(
                lambda send: runs.append(1) or 'ran', send=lambda: None, budget=0,
                place=('mine', SHA), line_dir=self.dir)
        self.assertEqual(result, (line.REFUSED, line.LINE_UNSAFE))
        self.assertEqual(runs, [])
        self.assertEqual(line.places(self.dir), [])

    def test_a_listed_place_absent_once_then_present_is_still_waited_for(self):
        holder = self.hold()
        real_held = line._held
        looks = []
        present = threading.Event()

        def look(dir_fd, name, *, remove):
            looks.append(name)
            if len(looks) == 1:
                raise FileNotFoundError(name)
            present.set()
            return real_held(dir_fd, name, remove=remove)

        order = []
        with patch.object(line, '_held', side_effect=look):
            worker = self.thread(self.run_session, 'waiter', order)
            self.wait_for_places(2)
            self.assertTrue(present.wait(WAIT), 'the waiter never looked again')
            self.assertEqual(order, [])  # present on the second look: still waiting
            holder.leave()
            self.join_all([worker])
        self.assertEqual(order, ['waiter'])
        self.assertEqual(line.places(self.dir), [])

    def test_other_unsafe_own_place_signs_still_refuse(self):
        held = self._place()
        real = os.fstat(held.fd)
        owner = SimpleNamespace(st_mode=real.st_mode, st_uid=real.st_uid + 1,
                                st_nlink=1, st_dev=real.st_dev, st_ino=real.st_ino)
        replaced = SimpleNamespace(st_dev=real.st_dev, st_ino=real.st_ino + 1)
        linked = SimpleNamespace(st_mode=real.st_mode, st_uid=real.st_uid,
                                 st_nlink=2, st_dev=real.st_dev, st_ino=real.st_ino)
        cases = (
            ('owner', patch.object(line.os, 'fstat', return_value=owner)),
            ('replaced', patch.object(line.os, 'stat', return_value=replaced)),
            ('link-count', patch.object(line.os, 'fstat', return_value=linked)),
        )
        for name, patcher in cases:
            with self.subTest(sign=name), patcher:
                with self.assertRaises(line.LineUnsafe) as caught:
                    held._still_placed()
                self.assertEqual((caught.exception.code, caught.exception.step),
                                 (line.LINE_UNSAFE, line.STEP_OWN_PLACE))


class BusyRetryTests(LineCase):
    def test_busy_is_retried_while_the_place_is_kept(self):
        answers = [reply(returncode=75), reply(returncode=75), reply(b'done')]
        sent = []
        order = []
        clock = FakeClock()

        def send():
            sent.append(1)
            return answers.pop(0)

        def sleep(seconds):
            clock.sleep(seconds)
            time.sleep(0.05)  # give the waiter behind a real chance to jump ahead
            order.append('retry')

        def session(send_line):
            result = send_line()
            order.append(result.stdout)  # still inside the line
            return result

        holder = self.hold()
        first = self.thread(lambda: line.run_in_line(
            session, send=send, budget=1800, place=('first', SHA), line_dir=self.dir))
        self.wait_for_places(2)
        second = self.thread(self.run_session, 'second', order)
        self.wait_for_places(3)
        with patch.object(line, '_monotonic', clock.monotonic), \
                patch.object(line, '_sleep', sleep):
            holder.leave()
            self.join_all([first, second])
        self.assertEqual(order, ['retry', 'retry', b'done', 'second'])
        self.assertEqual(len(sent), 3)
        self.assertEqual(clock.sleeps, [line.BUSY_RETRY_SECONDS] * 2)

    def test_only_the_busy_answer_is_retried(self):
        for answer in (reply(returncode=76), reply(returncode=255), reply(b'x', 75),
                       subprocess.TimeoutExpired('ssh', 1), OSError('down')):
            with self.subTest(answer=answer):
                sent = []

                def send(answer=answer):
                    sent.append(1)
                    if isinstance(answer, BaseException):
                        raise answer
                    return answer
                clock = FakeClock()
                with patch.object(line, '_monotonic', clock.monotonic), \
                        patch.object(line, '_sleep', clock.sleep):
                    try:
                        self.assertIs(line.send_until_free(send, 1800), answer)
                    except (subprocess.TimeoutExpired, OSError) as exc:
                        self.assertIs(exc, answer)
                self.assertEqual(len(sent), 1)
                self.assertEqual(clock.sleeps, [])

    def busy_sends(self, budget, *, send_takes=0.0, sleep_takes=None):
        """Run send_until_free on an always-busy EC2; return the send start times."""
        clock = FakeClock()
        starts = []

        def send():
            starts.append(clock.now)
            clock.now += send_takes  # the busy answer itself takes this long
            return reply(returncode=75)

        def sleep(seconds):
            clock.sleep(seconds if sleep_takes is None else sleep_takes)
        with patch.object(line, '_monotonic', clock.monotonic), \
                patch.object(line, '_sleep', sleep):
            result = line.send_until_free(send, budget)
        self.assertEqual((result.returncode, result.stdout), (75, b''))
        return starts, clock

    def test_no_retry_starts_at_or_after_the_budget_deadline(self):
        # #3657 review F1: a retry whose wait reaches the deadline is not made.
        starts, clock = self.busy_sends(2 * line.BUSY_RETRY_SECONDS)
        self.assertEqual(starts, [0.0, line.BUSY_RETRY_SECONDS])
        self.assertEqual(clock.sleeps, [line.BUSY_RETRY_SECONDS])
        # The time the busy answers take counts against the same budget.
        starts, _ = self.busy_sends(100, send_takes=25)
        self.assertEqual(starts, [0.0, 55.0])
        # A wait that wakes at or after the deadline sends nothing more.
        starts, clock = self.busy_sends(100, sleep_takes=50)
        self.assertEqual(starts, [0.0, 50.0])
        self.assertEqual(clock.now, 100)
        # No budget: one send, no retry, as on main.
        for budget in (0, -1, float('nan'), float('inf'), None):
            with self.subTest(budget=budget):
                starts, clock = self.busy_sends(budget)
                self.assertEqual((starts, clock.sleeps), ([0.0], []))


class RemoteTestThroughLineTests(LineCase):
    def setUp(self):
        super().setUp()
        from test_settings_migration import write_hosts
        self.config = self.base / 'places.json'
        write_hosts(self.config, {
            'host': 'ec2.example.org', 'user': 'runner',
            'repo_path': '/srv/project', 'python': '/usr/bin/python3'})
        self.head = SHA
        registration = patch.object(
            remote_test, 'read_d6_registration',
            side_effect=lambda *args, **kwargs: SimpleNamespace(result_sha=self.head))
        registration.start()
        self.addCleanup(registration.stop)

    def run_task(self, store, transport, results=None, key=None, **kwargs):
        result = remote_test.run_remote_test(
            store.task['task_id'], executor_task='d6-task', sha=SHA,
            ref='refs/pull/425/head', modules=('test_remote_test',), store=store,
            config_path=self.config, transport=transport, **kwargs)
        if results is not None:
            results[key] = result
        return result

    def counting(self, stdout=None, returncode=0, sent=None):
        sent = [] if sent is None else sent

        def transport(argv, script, timeout):
            sent.append((argv, script, timeout))
            return reply(receipt_bytes() if stdout is None else stdout, returncode)
        transport.sent = sent
        return transport

    # call sites -----------------------------------------------------------

    def test_task_exact_head_call_waits_in_the_line(self):
        holder = self.hold()
        transport = self.counting()
        results = {}
        worker = self.thread(self.run_task, Store(), transport, results, 'task')
        self.wait_for_places(2)
        self.assertEqual([item['task'] for item in line.places(self.dir)],
                         ['holder', '1' * 32])
        self.assertEqual(line.places(self.dir)[1]['head'], SHA)
        time.sleep(0.1)
        self.assertEqual(transport.sent, [])
        holder.leave()
        self.join_all([worker])
        self.assertEqual(len(transport.sent), 1)
        self.assertEqual(results['task']['result'], 'PASS')
        self.assertIn('receipt_digest', results['task'])

    def test_incident_call_waits_in_the_line(self):
        from llmtool import main_incident_store as incident_store
        record = {'outcome': incident_store.OPEN, 'record_sha256': 'f' * 64}
        sent = []

        def transport(argv, script, timeout):
            sent.append(argv)
            raise OSError('offline')

        holder = self.hold()
        results = {}
        with patch.object(incident_store, 'get', return_value=record), \
                patch.object(incident_store, 'admitted_shas', return_value={SHA}), \
                patch.object(incident_store, 'failing_modules', return_value={'test_example'}), \
                patch.object(incident_store, 'append_remote_test',
                             return_value={'record_sha256': 'e' * 64}):
            worker = self.thread(lambda: results.setdefault(
                'incident', remote_test.run_incident_remote_test(
                    INCIDENT, sha=SHA, modules=('test_example',),
                    config_path=self.config, transport=transport)))
            self.wait_for_places(2)
            self.assertEqual([item['task'] for item in line.places(self.dir)],
                             ['holder', INCIDENT])
            time.sleep(0.1)
            self.assertEqual(sent, [])
            holder.leave()
            self.join_all([worker])
        self.assertEqual(len(sent), 1)
        self.assertEqual((results['incident']['result'], results['incident']['code']),
                         ('UNAVAILABLE', 'SSH_UNAVAILABLE'))

    def test_hosted_and_local_backends_do_not_use_the_line(self):
        self.config = self.base / 'unconfigured' / 'places.json'
        self.hold()  # a held line would block any call that used it
        with patch.object(line, 'run_in_line', side_effect=AssertionError('line used')), \
                patch.object(remote_test, '_run_hosted', return_value={'result': 'HOSTED'}), \
                patch.object(remote_test, '_run_local', return_value={'result': 'LOCAL'}):
            self.assertEqual(self.run_task(Store(), self.counting(), hosted=True),
                             {'result': 'HOSTED'})
            self.assertEqual(self.run_task(Store(), self.counting(), local=True),
                             {'result': 'LOCAL'})

    def test_an_unsafe_line_is_refused_before_any_ec2_call(self):
        target = self.base / 'elsewhere'
        target.mkdir(mode=0o700)
        self.state.mkdir()
        os.symlink(str(target), self.dir)
        transport = self.counting()
        store = Store()
        result = self.run_task(store, transport)
        self.assertEqual((result['result'], result['code']),
                         ('ADMISSION_DENIED', line.LINE_UNSAFE))
        self.assertEqual(transport.sent, [])
        self.assertEqual(store.task['remote_test_receipts'], [])

    # waiters that are no longer needed, and those that are -------------------

    def test_waiter_for_a_head_and_modules_already_tested_leaves_without_ec2(self):
        holder = self.hold()
        store = Store()
        transport = self.counting()
        results = {}
        first = self.thread(self.run_task, store, transport, results, 'first')
        self.wait_for_places(2)
        second = self.thread(self.run_task, store, transport, results, 'second')
        self.wait_for_places(3)
        holder.leave()
        self.join_all([first, second])
        self.assertEqual(len(transport.sent), 1)
        self.assertEqual(results['first']['result'], 'PASS')
        # The second returns the receipt the first recorded, as the existing cache does.
        self.assertEqual(results['second']['receipt_digest'],
                         results['first']['receipt_digest'])
        self.assertEqual(len(store.task['remote_test_receipts']), 1)

    def test_waiter_whose_head_moved_leaves_without_ec2(self):
        holder = self.hold()
        store = Store()
        transport = self.counting()
        results = {}
        worker = self.thread(self.run_task, store, transport, results, 'moved')
        self.wait_for_places(2)
        self.head = OTHER  # the D6 result head moves while the call waits
        holder.leave()
        self.join_all([worker])
        self.assertEqual(transport.sent, [])
        self.assertEqual((results['moved']['result'], results['moved']['code']),
                         ('ADMISSION_DENIED', 'RECEIPT_HEAD_MISMATCH'))

    def run_waiting_pr_call(self, store, pr_head_at_turn):
        """Admit a PR call at SHA, hold it in the line, then set the PR head.

        The D6 registration stays at SHA throughout (``self.head`` is not
        changed); only the PR head that GitHub reports moves.
        """
        state = {'pr_head': SHA}
        github_calls = []

        def github_get(path):
            github_calls.append(path)
            if state['pr_head'] is None:
                raise OSError('unavailable')
            return {'number': 425, 'head': {'sha': state['pr_head']}}
        holder = self.hold()
        transport = self.counting()
        results = {}
        waiting = threading.Event()
        real_wait = line._wait

        def wait_behind_holder(seconds):
            waiting.set()
            real_wait(seconds)

        with patch.object(remote_test, '_github_get', side_effect=github_get), \
                patch.object(line, '_wait', side_effect=wait_behind_holder):
            worker = self.thread(lambda: self.run_task(store, transport, results, 'pr', pr=425))
            # Wait until wait_turn() has observed the holder and set waited=True;
            # wait_for_places(2) alone can return right after _enter() before wait_turn().
            self.assertTrue(waiting.wait(WAIT), 'PR call never waited behind holder')
            admission_calls = list(github_calls)
            state['pr_head'] = pr_head_at_turn
            holder.leave()
            self.join_all([worker])
        self.assertEqual(line.places(self.dir), [])
        return results['pr'], transport, admission_calls, github_calls

    def test_pr_waiter_whose_pr_head_moved_leaves_without_ec2(self):
        # #3657 review v4 F1: the PR head moves while the D6 registration does not.
        store = Store()
        result, transport, admission, calls = self.run_waiting_pr_call(store, OTHER)
        self.assertEqual(transport.sent, [])
        self.assertEqual((result['result'], result['code']),
                         ('ADMISSION_DENIED', 'RECEIPT_HEAD_MISMATCH'))
        self.assertEqual(admission, ['pulls/425'])
        self.assertEqual(calls, ['pulls/425', 'pulls/425'])  # read again at the turn
        self.assertEqual(store.task['remote_test_receipts'], [])

    def test_review_bound_pr_waiter_whose_pr_head_moved_leaves_without_ec2(self):
        # Admission trusts the recorded review head and reads no PR head; after
        # waiting, the turn reads the PR head on GitHub.
        store = Store()
        store.task['completion']['evidence']['review_pr_ci'] = {
            'pr_number': 425, 'head_sha': SHA}
        result, transport, admission, calls = self.run_waiting_pr_call(store, OTHER)
        self.assertEqual(transport.sent, [])
        self.assertEqual((result['result'], result['code']),
                         ('ADMISSION_DENIED', 'RECEIPT_HEAD_MISMATCH'))
        self.assertEqual(admission, [])
        self.assertEqual(calls, ['pulls/425'])

    def test_pr_waiter_whose_pr_head_is_unreadable_at_the_turn_fails_closed(self):
        store = Store()
        result, transport, _, calls = self.run_waiting_pr_call(store, None)
        self.assertEqual(transport.sent, [])
        # The same code admission gives an unreadable PR head with no older heads.
        self.assertEqual((result['result'], result['code']),
                         ('ADMISSION_DENIED', 'RECEIPT_HEAD_UNRECORDED'))
        self.assertEqual(len(calls), 2)

    def test_pr_waiter_whose_pr_head_did_not_move_runs_once(self):
        store = Store()
        result, transport, _, calls = self.run_waiting_pr_call(store, SHA)
        self.assertEqual(len(transport.sent), 1)
        self.assertEqual(result['result'], 'PASS')
        self.assertIn('receipt_digest', result)
        self.assertEqual(store.task['remote_test_receipts'], [result])
        self.assertEqual(calls, ['pulls/425', 'pulls/425'])

    def test_pr_call_that_did_not_wait_reads_the_pr_head_only_at_admission(self):
        # An empty line: the turn comes at once, so the head admission just
        # read is not read again (main's single GitHub read is unchanged).
        store = Store()
        transport = self.counting()
        with patch.object(remote_test, '_github_get',
                          return_value={'number': 425, 'head': {'sha': SHA}}) as github_get:
            result = self.run_task(store, transport, pr=425)
        self.assertEqual(result['result'], 'PASS')
        github_get.assert_called_once_with('pulls/425')
        self.assertEqual(len(transport.sent), 1)

    def test_waiters_still_needed_each_run_and_report_their_own_result(self):
        holder = self.hold()
        stores = [Store('1' * 32), Store('4' * 32), Store('5' * 32)]
        transport = self.counting()
        results = {}
        workers = []
        for index, store in enumerate(stores):
            workers.append(self.thread(self.run_task, store, transport, results, index))
            self.wait_for_places(index + 2)
        holder.leave()
        self.join_all(workers)
        self.assertEqual(len(transport.sent), 3)
        for index, store in enumerate(stores):
            result = results[index]
            self.assertEqual(result['result'], 'PASS')
            self.assertEqual(result['task_id'], store.task['task_id'])
            self.assertEqual(store.task['remote_test_receipts'], [result])
            self.assertIn('receipt_digest', result)

    def test_incident_waiter_for_a_closed_incident_leaves_without_ec2(self):
        from llmtool import main_incident_store as incident_store
        record = {'outcome': incident_store.OPEN, 'record_sha256': 'f' * 64}
        sent = []
        holder = self.hold()
        results = {}
        with patch.object(incident_store, 'get', side_effect=lambda *a: dict(record)), \
                patch.object(incident_store, 'admitted_shas', return_value={SHA}), \
                patch.object(incident_store, 'failing_modules', return_value={'test_example'}):
            worker = self.thread(lambda: results.setdefault(
                'incident', remote_test.run_incident_remote_test(
                    INCIDENT, sha=SHA, modules=('test_example',), config_path=self.config,
                    transport=lambda *args: sent.append(args))))
            self.wait_for_places(2)
            record['outcome'] = 'RESOLVED'
            holder.leave()
            self.join_all([worker])
        self.assertEqual(sent, [])
        self.assertEqual((results['incident']['result'], results['incident']['code']),
                         ('ADMISSION_DENIED', remote_test.INCIDENT_NOT_OPEN))

    def test_incident_waiter_whose_incident_became_unreadable_leaves_without_ec2(self):
        # #3657 review: the recheck fails closed, as admission does.
        from llmtool import main_incident_store as incident_store
        from llmtool.errors import LLMToolError
        record = {'outcome': incident_store.OPEN, 'record_sha256': 'f' * 64}
        state = {'readable': True}

        def get(*args):
            if not state['readable']:
                raise LLMToolError('incident record unreadable')
            return dict(record)
        sent = []
        holder = self.hold()
        results = {}
        with patch.object(incident_store, 'get', side_effect=get), \
                patch.object(incident_store, 'admitted_shas', return_value={SHA}), \
                patch.object(incident_store, 'failing_modules', return_value={'test_example'}):
            worker = self.thread(lambda: results.setdefault(
                'incident', remote_test.run_incident_remote_test(
                    INCIDENT, sha=SHA, modules=('test_example',), config_path=self.config,
                    transport=lambda *args: sent.append(args))))
            self.wait_for_places(2)
            state['readable'] = False
            holder.leave()
            self.join_all([worker])
        self.assertEqual(sent, [])
        self.assertEqual((results['incident']['result'], results['incident']['code']),
                         ('ADMISSION_DENIED', remote_test.INCIDENT_UNREADABLE))
        self.assertEqual(line.places(self.dir), [])

    def test_task_waiter_whose_task_became_unreadable_leaves_without_ec2(self):
        holder = self.hold()
        store = Store()
        transport = self.counting()
        results = {}
        worker = self.thread(self.run_task, store, transport, results, 'gone')
        self.wait_for_places(2)
        store.task['task_id'] = '9' * 32  # the Task can no longer be read by its ID
        holder.leave()
        self.join_all([worker])
        self.assertEqual(transport.sent, [])
        self.assertEqual(results['gone'], {
            'result': 'UNKNOWN', 'code': 'TASK_UNREADABLE', 'persisted': False,
            'delivery': 'NOT_DELIVERED_TASK_UNREADABLE', 'event_id': None})
        self.assertEqual(store.task['remote_test_receipts'], [])
        self.assertEqual(store.task['remote_test_outcomes'], [])

    # busy bound ---------------------------------------------------------------

    def test_busy_bound_is_one_ssh_timeout_and_the_outcome_is_unchanged(self):
        budget = 2000  # the SSH timeout of one remote test, as configured
        clock = FakeClock()
        starts = []
        busy = self.counting(stdout=b'', returncode=75)

        def transport(argv, script, timeout):
            starts.append(clock.now)
            return busy(argv, script, timeout)
        store = Store()
        with patch.object(remote_test, '_ssh_timeout', return_value=budget), \
                patch.object(line, '_monotonic', clock.monotonic), \
                patch.object(line, '_sleep', clock.sleep):
            result = self.run_task(store, transport)
        self.assertEqual(set(result), {'result', 'code', 'outcome', 'persisted', 'event_id'})
        self.assertEqual((result['result'], result['code']), ('UNAVAILABLE', 'REMOTE_BUSY'))
        self.assertTrue(result['persisted'])
        self.assertEqual(store.task['remote_test_outcomes'], [result['outcome']])
        self.assertEqual(store.task['remote_test_receipts'], [])
        # The bound is the SSH timeout the transport itself was given, unchanged.
        self.assertEqual({timeout for _, _, timeout in busy.sent}, {budget})
        # #3657 review F1: every send starts strictly before that bound ends.
        self.assertLess(max(starts), budget)
        self.assertLess(sum(clock.sleeps), budget)
        self.assertEqual(set(clock.sleeps), {line.BUSY_RETRY_SECONDS})
        retries = (budget - 1) // line.BUSY_RETRY_SECONDS  # retries at 30, 60 ... < budget
        self.assertEqual(starts, [float(line.BUSY_RETRY_SECONDS * n) for n in range(retries + 1)])

    def test_busy_then_free_runs_and_records_the_receipt(self):
        clock = FakeClock()
        answers = [reply(b'', 75), reply(b'', 75), reply(receipt_bytes())]
        sent = []

        def transport(argv, script, timeout):
            sent.append(timeout)
            return answers.pop(0)

        store = Store()
        with patch.object(line, '_monotonic', clock.monotonic), \
                patch.object(line, '_sleep', clock.sleep):
            result = self.run_task(store, transport)
        self.assertEqual(result['result'], 'PASS')
        self.assertEqual(store.task['remote_test_receipts'], [result])
        self.assertEqual(store.task['remote_test_outcomes'], [])
        self.assertEqual(len(sent), 3)

    def test_receipt_and_command_digest_are_unchanged_by_the_line(self):
        store = Store()
        transport = self.counting()
        result = self.run_task(store, transport)
        [(argv, script, timeout)] = transport.sent
        self.assertIs(script, remote_test._REMOTE_SCRIPT)
        self.assertEqual(result['command_digest'], remote_test._command_digest(argv))
        # #3920: the single-host config is host ec2-1; the receipt names it and
        # carries the local stamp it was recorded at.
        self.assertRegex(result['recorded_at'], r'\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z\Z')
        expected = dict(json.loads(receipt_bytes()), task_id=store.task['task_id'],
                        run_id=store.task['run_id'], executor_task='d6-task',
                        pm_session=store.task['pm_session_id'],
                        command_digest=result['command_digest'], host='ec2-1',
                        recorded_at=result['recorded_at'])
        self.assertEqual({key: value for key, value in result.items()
                          if key != 'receipt_digest'}, expected)


if __name__ == '__main__':
    unittest.main()

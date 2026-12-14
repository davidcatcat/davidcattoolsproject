"""Provider-specific lifecycle invariants without real signals to the test runner."""
import os
import signal
import threading
import unittest
from unittest.mock import Mock, patch

from llmtool.errors import LLMToolError
from llmtool.providers.cli_lifecycle import CLIProcessLifecycle, _Cancelled, terminate


@unittest.skipUnless(os.name == 'posix', 'requires POSIX signals')
class LifecycleStateTests(unittest.TestCase):
    @staticmethod
    def handlers():
        return {name: signal.getsignal(getattr(signal, name))
                for name in ('SIGINT', 'SIGTERM', 'SIGHUP') if hasattr(signal, name)}

    def test_normal_and_exception_restore_exact_previous_handlers(self):
        before = self.handlers()
        with CLIProcessLifecycle('claude-cli'):
            self.assertNotEqual(self.handlers(), before)
        self.assertEqual(self.handlers(), before)
        with self.assertRaisesRegex(ValueError, '^synthetic$'):
            with CLIProcessLifecycle('codex-cli'):
                raise ValueError('synthetic')
        self.assertEqual(self.handlers(), before)

    def test_repeated_signals_only_record_first_and_do_no_cleanup_in_handler(self):
        before = self.handlers()
        with patch('llmtool.providers.cli_lifecycle.terminate') as stop:
            with self.assertRaises(SystemExit) as caught:
                with CLIProcessLifecycle('codex-cli') as lifecycle:
                    process = Mock(returncode=None)
                    lifecycle.own(process)
                    lifecycle._record(signal.SIGTERM, None)
                    lifecycle._record(signal.SIGINT, None)
                    if hasattr(signal, 'SIGHUP'):
                        lifecycle._record(signal.SIGHUP, None)
                    stop.assert_not_called()
                    with self.assertRaises(_Cancelled):
                        lifecycle.check()
            self.assertEqual(caught.exception.code, 143)
            stop.assert_called_once_with(process)
        self.assertEqual(self.handlers(), before)

    def test_sigint_unwinds_as_existing_keyboard_interrupt(self):
        before = self.handlers()
        with self.assertRaises(KeyboardInterrupt):
            with CLIProcessLifecycle('claude-cli') as lifecycle:
                lifecycle._record(signal.SIGINT, None)
                lifecycle.check()
        self.assertEqual(self.handlers(), before)

    def test_reaped_process_never_signals_stale_pid_or_group(self):
        process = Mock(returncode=0, pid=os.getpid())
        with patch('llmtool.providers.cli_lifecycle.os.killpg') as kill:
            terminate(process)
            kill.assert_not_called()
        process.kill.assert_not_called()
        process.wait.assert_not_called()

    def test_unreaped_owned_process_is_killed_before_reaping_and_stop_is_idempotent(self):
        process = Mock(returncode=None, pid=12345)
        order = []
        def wait():
            order.append('wait')
            process.returncode = -signal.SIGKILL
        process.wait.side_effect = wait
        lifecycle = CLIProcessLifecycle('claude-cli')
        lifecycle.own(process)
        with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=lambda *args: order.append('kill')) as kill:
            lifecycle.stop()
            lifecycle.stop()
            kill.assert_called_once_with(process.pid, signal.SIGKILL)
        self.assertEqual(order, ['kill', 'wait'])
        process.poll.assert_not_called()

    def test_worker_thread_rejected_before_installing_handlers_or_spawning(self):
        caught = []
        def worker():
            try:
                with CLIProcessLifecycle('codex-cli'):
                    self.fail('worker lifecycle should not start')
            except LLMToolError as exc:
                caught.append(exc)
        with patch('llmtool.providers.cli_lifecycle.signal.signal') as install:
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
            install.assert_not_called()
        self.assertEqual(len(caught), 1)
        self.assertEqual(caught[0].diagnostic.code.value, 'PROVIDER_RUNTIME_ERROR')

    def test_custom_child_reaper_rejected_before_lifecycle_or_spawn(self):
        previous = signal.getsignal(signal.SIGCHLD)
        def custom(number, frame):
            pass
        try:
            signal.signal(signal.SIGCHLD, custom)
            with patch('llmtool.providers.cli_lifecycle.signal.signal') as install:
                with patch('subprocess.Popen') as spawn:
                    with self.assertRaises(LLMToolError) as caught:
                        with CLIProcessLifecycle('claude-cli'):
                            spawn()
                    spawn.assert_not_called()
                install.assert_not_called()
            self.assertEqual(caught.exception.diagnostic.code.value, 'PROVIDER_RUNTIME_ERROR')
            self.assertIs(signal.getsignal(signal.SIGCHLD), custom)
        finally:
            signal.signal(signal.SIGCHLD, previous)

    def test_ignored_termination_dispositions_are_retained_and_recorded(self):
        before = self.handlers()
        try:
            for name in before:
                signal.signal(getattr(signal, name), signal.SIG_IGN)
            with CLIProcessLifecycle('claude-cli') as lifecycle:
                for name in before:
                    number = getattr(signal, name)
                    self.assertIs(signal.getsignal(number), signal.SIG_IGN)
                    self.assertIs(lifecycle.previous[number], signal.SIG_IGN)
                lifecycle.check()
                self.assertIsNone(lifecycle.signum)
            self.assertTrue(all(handler is signal.SIG_IGN for handler in self.handlers().values()))
        finally:
            for name, handler in before.items():
                signal.signal(getattr(signal, name), handler)

    def test_default_sigchld_remains_default(self):
        previous = signal.getsignal(signal.SIGCHLD)
        try:
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            with CLIProcessLifecycle('claude-cli'):
                self.assertIs(signal.getsignal(signal.SIGCHLD), signal.SIG_DFL)
            self.assertIs(signal.getsignal(signal.SIGCHLD), signal.SIG_DFL)
        finally:
            signal.signal(signal.SIGCHLD, previous)

    def test_ignored_sigchld_scoped_default_and_exact_restore_all_exit_paths(self):
        previous = signal.getsignal(signal.SIGCHLD)
        cases = ('success', 'provider-error', 'timeout', 'popen-failure', 'cleanup-failure',
                 'SIGINT', 'SIGTERM') + (('SIGHUP',) if hasattr(signal, 'SIGHUP') else ())
        try:
            for case in cases:
                with self.subTest(case=case):
                    signal.signal(signal.SIGCHLD, signal.SIG_IGN)
                    before = self.handlers()
                    exception = (KeyboardInterrupt if case == 'SIGINT' else
                                 SystemExit if case in ('SIGTERM', 'SIGHUP') else OSError)
                    def exercise():
                        with CLIProcessLifecycle('codex-cli') as lifecycle:
                            self.assertIs(signal.getsignal(signal.SIGCHLD), signal.SIG_DFL)
                            self.assertIs(lifecycle.previous[signal.SIGCHLD], signal.SIG_IGN)
                            if case.startswith('SIG'):
                                lifecycle._record(getattr(signal, case), None)
                                lifecycle.check()
                            elif case == 'cleanup-failure':
                                lifecycle.own(Mock(returncode=None))
                            elif case == 'popen-failure':
                                import subprocess
                                with patch('subprocess.Popen', side_effect=OSError('synthetic')):
                                    subprocess.Popen(['synthetic'])
                            elif case != 'success':
                                raise OSError(case)
                    def stop(process):
                        self.assertIs(signal.getsignal(signal.SIGCHLD), signal.SIG_DFL)
                        raise OSError('synthetic cleanup')
                    with patch('llmtool.providers.cli_lifecycle.terminate', side_effect=stop):
                        if case == 'success':
                            exercise()
                        else:
                            with self.assertRaises(exception):
                                exercise()
                    self.assertIs(signal.getsignal(signal.SIGCHLD), signal.SIG_IGN)
                    self.assertEqual(self.handlers(), before)
        finally:
            signal.signal(signal.SIGCHLD, previous)

    def test_ignored_sigchld_restored_after_partial_handler_install_failure(self):
        previous = signal.getsignal(signal.SIGCHLD)
        before = self.handlers()
        original, failed = signal.signal, []
        def install(number, handler):
            if number == signal.SIGTERM and not failed:
                failed.append(True)
                raise OSError('synthetic installation')
            return original(number, handler)
        try:
            signal.signal(signal.SIGCHLD, signal.SIG_IGN)
            with patch('llmtool.providers.cli_lifecycle.signal.signal', side_effect=install):
                with self.assertRaises(LLMToolError):
                    with CLIProcessLifecycle('codex-cli'):
                        self.fail('installation failed')
            self.assertIs(signal.getsignal(signal.SIGCHLD), signal.SIG_IGN)
            self.assertEqual(self.handlers(), before)
        finally:
            signal.signal(signal.SIGCHLD, previous)

    def test_partial_handler_install_failure_restores_previous_handlers(self):
        before = self.handlers()
        original, failed = signal.signal, []
        def install(number, handler):
            if number == signal.SIGTERM and not failed:
                failed.append(True)
                raise OSError('DG1_SYNTHETIC_SECRET')
            return original(number, handler)
        with patch('llmtool.providers.cli_lifecycle.signal.signal', side_effect=install):
            with self.assertRaises(LLMToolError) as caught:
                with CLIProcessLifecycle('codex-cli'):
                    self.fail('installation failed')
        self.assertNotIn('DG1_SYNTHETIC_SECRET', str(caught.exception))
        self.assertEqual(self.handlers(), before)


class BoundedWorkerLifecycleTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'posix', 'requires POSIX process groups')
    def test_reaped_leader_with_live_descendant_keeps_cleanup_unknown(self):
        import select, subprocess, sys, time
        release_read, release_write = os.pipe()
        # Only the test holds the writer; EOF releases the descendant even if
        # assertions fail. The alarm bounds a broken fixture independently.
        descendant_script = ('import os,signal; signal.alarm(5); '
                             'os.read(%d,1)' % release_read)
        script = ('import os,signal,subprocess,sys; signal.alarm(5); '
                  'child=subprocess.Popen([sys.executable,"-B","-I","-c",'
                  + repr(descendant_script) + '],pass_fds=(' + str(release_read) + ',),'
                  'stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); '
                  'print(child.pid,flush=True); sys.stdin.buffer.read(1)')
        leader = subprocess.Popen([sys.executable, '-B', '-I', '-c', script],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            start_new_session=True, pass_fds=(release_read,))
        os.close(release_read)
        lifecycle = CLIProcessLifecycle('claude-cli', deadline=time.monotonic() + 3)
        try:
            lifecycle.own(leader)
            self.assertTrue(select.select([leader.stdout], [], [], 2)[0])
            descendant = int(leader.stdout.readline())
            leader.stdin.write(b'x'); leader.stdin.close()
            leader.wait(timeout=2)
            self.assertEqual(leader.returncode, 0)
            os.kill(descendant, 0)
            actual_killpg = os.killpg
            with patch('llmtool.providers.cli_lifecycle.os.killpg', wraps=actual_killpg) as probe:
                lifecycle.stop()
            self.assertFalse(lifecycle.cleanup_confirmed)
            self.assertTrue(leader._llmtool_cleanup_pending)
            self.assertTrue(all(call.args[1] == 0 for call in probe.call_args_list),
                            'reaped PGID must never receive a terminating signal')
        finally:
            os.close(release_write)
            for stream in (leader.stdin, leader.stdout):
                if stream is not None and not stream.closed:
                    stream.close()
            leader.wait(timeout=5)
            # Read-only probes after release; never kill an orphan by stale ID.
            until = time.monotonic() + 3
            while True:
                try:
                    os.killpg(leader.pid, 0)
                except ProcessLookupError:
                    break
                except PermissionError:
                    pass  # Present/unobservable; keep waiting through the same deadline.
                self.assertLess(time.monotonic(), until, 'fixture group still present')
                time.sleep(0.01)

    def test_reaped_group_absence_is_required_and_never_signals(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time
        for effect, expected in ((None, False), (PermissionError(), False),
                                 (OSError(), False), (ProcessLookupError(), True)):
            with self.subTest(effect=effect):
                process = Mock(returncode=0, pid=12345)
                process._llmtool_owned_pgid = 12345
                process._llmtool_owner_pid = os.getpid()
                process._llmtool_group_unconfirmed = False
                with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=effect) as probe:
                    self.assertIs(bounded_terminate(process, time.monotonic() + 0.1), expected)
                # Absence is re-observed (signal 0 only) within the cleanup deadline;
                # a reaped PGID must never receive a terminating signal.
                self.assertTrue(probe.called)
                self.assertTrue(all(call.args == (12345, 0) for call in probe.call_args_list),
                                'reaped PGID may only receive existence queries')
                process.kill.assert_not_called()
                process.wait.assert_not_called()
                self.assertIs(process._llmtool_cleanup_pending, not expected)

    def test_reaped_group_absence_is_reobserved_within_deadline_without_signals(self):
        # A leader can be reaped while a short-lived same-group descendant (or
        # Darwin's transient EPERM window on a zombie-only group) is still visible.
        # A single immediate probe would turn that benign race into a permanent
        # false UNKNOWN; a bounded, signal-0-only re-observation must confirm
        # absence before the existing cleanup deadline.
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time
        for transient in (None, PermissionError(), OSError()):
            with self.subTest(transient=transient):
                process = Mock(returncode=0, pid=12345)
                process._llmtool_owned_pgid = 12345
                process._llmtool_owner_pid = os.getpid()
                process._llmtool_group_unconfirmed = False
                effects = iter([transient, transient, ProcessLookupError()])
                probes = []
                def observe(pgid, sig):
                    self.assertEqual(sig, 0, 'reaped PGID may only receive existence queries')
                    probes.append((pgid, sig))
                    effect = next(effects)
                    if effect is not None:
                        raise effect
                with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=observe):
                    self.assertTrue(bounded_terminate(process, time.monotonic() + 1))
                self.assertEqual(probes, [(12345, 0)] * 3)
                self.assertFalse(process._llmtool_cleanup_pending)
                process.kill.assert_not_called()
                process.wait.assert_not_called()

    def test_reaped_group_persistent_absence_stays_unknown_and_stays_bounded(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate

        class Clock:
            def __init__(self):
                self.now = 1000.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        for persistent in (None, PermissionError(), OSError()):
            with self.subTest(persistent=persistent):
                clock = Clock()
                process = Mock(returncode=0, pid=12345)
                process._llmtool_owned_pgid = 12345
                process._llmtool_owner_pid = os.getpid()
                process._llmtool_group_unconfirmed = False
                deadline = clock.now + 0.2
                probes = []
                def observe(pgid, sig):
                    probes.append((pgid, sig))
                    if persistent is not None:
                        raise persistent
                with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=observe), \
                        patch('llmtool.providers.cli_lifecycle.time', clock):
                    self.assertFalse(bounded_terminate(process, deadline))
                self.assertGreaterEqual(len(probes), 2, 'must re-observe, not decide on one probe')
                self.assertTrue(all(sig == 0 for _, sig in probes))
                self.assertLessEqual(clock.now, deadline,
                                     're-observation must not extend the cleanup bound')
                self.assertTrue(process._llmtool_cleanup_pending)
                process.kill.assert_not_called()
                process.wait.assert_not_called()

    def test_reaped_group_after_expired_deadline_probes_once_without_waiting(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time
        process = Mock(returncode=0, pid=12345)
        process._llmtool_owned_pgid = 12345
        process._llmtool_owner_pid = os.getpid()
        process._llmtool_group_unconfirmed = False
        with patch('llmtool.providers.cli_lifecycle.os.killpg') as probe:
            self.assertFalse(bounded_terminate(process, time.monotonic() - 1.0))
        probe.assert_called_once_with(12345, 0)
        self.assertTrue(process._llmtool_cleanup_pending)
        process.kill.assert_not_called()
        process.wait.assert_not_called()

    def test_reaped_group_reobservation_never_consumes_a_far_cleanup_deadline(self):
        # Re-observing a reaped group must be capped to a small grace. A worker
        # cleanup deadline can be far in the future (up to the job budget); if the
        # re-observation waited the whole deadline, sibling owned processes (for
        # example a private server) would never be terminated and leak.
        from llmtool.providers.cli_lifecycle import bounded_terminate, _REOBSERVE_GRACE

        class Clock:
            def __init__(self):
                self.now = 1000.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        clock = Clock()
        process = Mock(returncode=0, pid=12345)
        process._llmtool_owned_pgid = 12345
        process._llmtool_owner_pid = os.getpid()
        process._llmtool_group_unconfirmed = False
        start = clock.now
        with patch('llmtool.providers.cli_lifecycle.os.killpg') as probe, \
                patch('llmtool.providers.cli_lifecycle.time', clock):
            # A persistently-present group observed against a ~10-minute deadline.
            self.assertFalse(bounded_terminate(process, start + 600))
        self.assertLessEqual(clock.now - start, _REOBSERVE_GRACE + 0.1,
                             're-observation must not consume the whole job deadline')
        self.assertGreaterEqual(probe.call_count, 2,
                                'must re-observe with signal 0, not decide on one probe')
        self.assertTrue(all(call.args == (12345, 0) for call in probe.call_args_list))
        self.assertTrue(process._llmtool_cleanup_pending)
        process.kill.assert_not_called()
        process.wait.assert_not_called()

    def test_kill_and_wait_do_not_confirm_remaining_group_absence(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time
        for observation in (None, PermissionError(), OSError()):
            with self.subTest(observation=observation):
                process = Mock(returncode=None, pid=12345)
                process._llmtool_owned_pgid = 12345
                process._llmtool_owner_pid = os.getpid()
                process._llmtool_group_unconfirmed = False
                def wait(*, timeout):
                    process.returncode = -signal.SIGKILL
                def signal_or_probe(pgid, sig):
                    if sig == 0 and observation is not None:
                        raise observation
                process.wait.side_effect = wait
                with patch('llmtool.providers.cli_lifecycle.os.killpg',
                           side_effect=signal_or_probe) as calls:
                    self.assertFalse(bounded_terminate(process, time.monotonic() + 0.1))
                    # One owned SIGKILL before wait; every later observation of
                    # the newly reaped group is a signal-0 existence query only.
                    observed = [call.args for call in calls.call_args_list]
                    self.assertEqual(observed[0], (12345, signal.SIGKILL))
                    self.assertTrue(observed[1:])
                    self.assertTrue(all(args == (12345, 0) for args in observed[1:]))
                    calls.reset_mock()
                    self.assertFalse(bounded_terminate(process, time.monotonic() + 0.1))
                    # The now-reaped group is re-observed until the cleanup
                    # deadline, but only ever with a signal-0 existence query.
                    self.assertTrue(calls.call_args_list)
                    self.assertTrue(all(call.args == (12345, 0) for call in calls.call_args_list))
                self.assertTrue(process._llmtool_cleanup_pending)
                process.kill.assert_not_called()

    def _assert_post_wait_transient_reobserved(self, pid, transient):
        from llmtool.providers.cli_lifecycle import bounded_terminate

        class Clock:
            def __init__(self):
                self.now = 1000.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        clock = Clock()
        process = Mock(returncode=None, pid=pid)
        process._llmtool_owned_pgid = pid
        process._llmtool_owner_pid = os.getpid()
        process._llmtool_group_unconfirmed = False
        events = []
        probes = 0

        def killpg(pgid, sig):
            nonlocal probes
            events.append((pgid, sig))
            if sig != 0:
                return
            probes += 1
            if probes == 1:
                # Cleanup must stay pending until an actual ESRCH observation.
                self.assertTrue(process._llmtool_cleanup_pending)
                if transient is None:
                    return  # Transient presence.
                raise transient
            raise ProcessLookupError()

        def wait(*, timeout):
            events.append(('wait',))
            process.returncode = -signal.SIGKILL

        process.wait.side_effect = wait
        with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=killpg), \
                patch('llmtool.providers.cli_lifecycle.time', clock):
            self.assertTrue(bounded_terminate(process, clock.now + 1.0))

        self.assertFalse(process._llmtool_cleanup_pending)
        self.assertEqual(probes, 2)
        self.assertEqual(events[0], (pid, signal.SIGKILL))
        self.assertEqual(events[1], ('wait',))
        self.assertEqual([event for event in events if event == (pid, signal.SIGKILL)],
                         [(pid, signal.SIGKILL)])
        self.assertTrue(all(sig == 0 for _, sig in events[2:]),
                        'a reaped owned group may only receive existence queries')
        process.kill.assert_not_called()

    def test_post_wait_transient_group_presence_is_reobserved_to_esrch(self):
        # A newly reaped group can briefly remain observable. One signal-zero
        # probe after wait would leave cleanup permanently UNKNOWN; the
        # post-wait path must re-observe transient presence until ESRCH.
        cases = (('server-like', 24680), ('client-like', 24681))
        self.assertEqual(len({pid for _, pid in cases}), len(cases))
        for role, pid in cases:
            with self.subTest(role=role, pid=pid):
                self._assert_post_wait_transient_reobserved(pid, None)

    def test_post_wait_transient_group_eperm_is_reobserved_to_esrch(self):
        # Darwin can transiently report EPERM for an owned zombie-only group.
        # That observation is UNKNOWN, not proof of presence; only a later
        # ESRCH may clear cleanup pending.
        cases = (('server-like', 35790), ('client-like', 35791))
        self.assertEqual(len({pid for _, pid in cases}), len(cases))
        for role, pid in cases:
            with self.subTest(role=role, pid=pid):
                self._assert_post_wait_transient_reobserved(pid, PermissionError())

    def _assert_post_wait_persistent_stays_unknown(self, pid, persistent):
        from llmtool.providers.cli_lifecycle import bounded_terminate, _REOBSERVE_GRACE

        class Clock:
            def __init__(self):
                self.now = 1000.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        clock = Clock()
        process = Mock(returncode=None, pid=pid)
        process._llmtool_owned_pgid = pid
        process._llmtool_owner_pid = os.getpid()
        process._llmtool_group_unconfirmed = False
        events = []

        def killpg(pgid, sig):
            events.append((pgid, sig))
            if sig == 0 and persistent is not None:
                raise persistent

        def wait(*, timeout):
            events.append(('wait',))
            process.returncode = -signal.SIGKILL

        process.wait.side_effect = wait
        with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=killpg), \
                patch('llmtool.providers.cli_lifecycle.time', clock):
            # Persistent presence/unobservability must stay UNKNOWN, but the
            # re-observation is capped to the grace and never consumes a far
            # job deadline that sibling cleanup still needs.
            self.assertFalse(bounded_terminate(process, clock.now + 600))

        self.assertTrue(process._llmtool_cleanup_pending)
        self.assertEqual(events[0], (pid, signal.SIGKILL))
        self.assertEqual(events[1], ('wait',))
        probes = events[2:]
        self.assertGreaterEqual(len(probes), 2,
                                'must re-observe, not decide on one probe')
        self.assertTrue(all(event == (pid, 0) for event in probes),
                        'a reaped owned group may only receive existence queries')
        self.assertLessEqual(clock.now - 1000.0, _REOBSERVE_GRACE + 0.1,
                             're-observation must not consume the far deadline')
        process.kill.assert_not_called()

    def test_post_wait_persistent_group_presence_stays_unknown_and_bounded(self):
        # The newly reaped path must not treat persistent presence (or
        # persistent EPERM/other observation failure) as absence, and must not
        # spin against a far future cleanup deadline.
        cases = (('present', 46802, None),
                 ('eperm', 46803, PermissionError()),
                 ('oserror', 46804, OSError()))
        self.assertEqual(len({pid for _, pid, _ in cases}), len(cases))
        for role, pid, persistent in cases:
            with self.subTest(role=role, pid=pid):
                self._assert_post_wait_persistent_stays_unknown(pid, persistent)

    def test_post_wait_expired_deadline_probes_once_without_waiting(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time
        process = Mock(returncode=None, pid=57913)
        process._llmtool_owned_pgid = 57913
        process._llmtool_owner_pid = os.getpid()
        process._llmtool_group_unconfirmed = False
        events = []

        def wait(*, timeout):
            events.append(('wait', timeout))
            process.returncode = -signal.SIGKILL

        def killpg(pgid, sig):
            events.append(('killpg', pgid, sig))

        process.wait.side_effect = wait
        with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=killpg):
            self.assertFalse(bounded_terminate(process, time.monotonic() - 0.5))
        # Original owned SIGKILL and zero-timeout wait remain; after reap the
        # expired deadline allows exactly one signal-0 probe and no sleeping.
        self.assertEqual(events, [('killpg', 57913, signal.SIGKILL), ('wait', 0),
                                  ('killpg', 57913, 0)])
        self.assertTrue(process._llmtool_cleanup_pending)
        process.kill.assert_not_called()

    def test_unowned_and_reaped_never_signal(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time
        process=Mock(returncode=None,pid=12345)
        with patch('llmtool.providers.cli_lifecycle.os.killpg') as kill:
            self.assertFalse(bounded_terminate(process,time.monotonic()+1))
            kill.assert_not_called();process.wait.assert_not_called()
        process.returncode=0
        with patch('llmtool.providers.cli_lifecycle.os.killpg') as kill:
            self.assertFalse(bounded_terminate(process,time.monotonic()+1))
            kill.assert_not_called()

    def test_unknown_teardown_keeps_pending_ownership_no_unbounded_wait(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time,subprocess
        process=Mock(returncode=None,pid=12345)
        process._llmtool_owned_pgid=12345
        process._llmtool_owner_pid=os.getpid()
        process.wait.side_effect=subprocess.TimeoutExpired('fake',1)
        with patch('llmtool.providers.cli_lifecycle.os.killpg') as kill:
            self.assertFalse(bounded_terminate(process,time.monotonic()+0.01))
            kill.assert_called_once_with(12345,signal.SIGKILL)
        self.assertTrue(process._llmtool_cleanup_pending)
        self.assertIsNone(process.returncode)
        self.assertGreaterEqual(process.wait.call_args.kwargs['timeout'],0)

    def test_expired_deadline_still_signals_owned_group_with_zero_wait(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import math, subprocess, sys, time
        events = []
        process = Mock(returncode=None, pid=12345)
        process._llmtool_owned_pgid = 12345
        process._llmtool_owner_pid = os.getpid()
        def wait(*, timeout=None):
            events.append(('wait', timeout))
            raise subprocess.TimeoutExpired('fake', timeout)
        process.wait.side_effect = wait
        with patch('llmtool.providers.cli_lifecycle.os.killpg',
                   side_effect=lambda pgid, sig: events.append(('killpg', pgid, sig))):
            self.assertFalse(bounded_terminate(process, time.monotonic() - 1.0))
        self.assertEqual(events, [('killpg', 12345, signal.SIGKILL), ('wait', 0)])
        self.assertTrue(process._llmtool_cleanup_pending)
        self.assertIsNone(process.returncode)

        events.clear()
        reaped = Mock(returncode=None, pid=23456)
        reaped._llmtool_owned_pgid = 23456
        reaped._llmtool_owner_pid = os.getpid()
        def wait_reaped(*, timeout=None):
            events.append(('wait', timeout))
            reaped.returncode = -signal.SIGKILL
            return reaped.returncode
        reaped.wait.side_effect = wait_reaped
        def signal_or_probe(pgid, sig):
            events.append(('killpg', pgid, sig))
            if sig == 0:
                raise ProcessLookupError()
        with patch('llmtool.providers.cli_lifecycle.os.killpg',
                   side_effect=signal_or_probe):
            self.assertTrue(bounded_terminate(reaped, time.monotonic() - 0.5))
        self.assertEqual(events, [('killpg', 23456, signal.SIGKILL), ('wait', 0),
                                  ('killpg', 23456, 0)])
        self.assertFalse(reaped._llmtool_cleanup_pending)

        for bad_deadline in (None, 'bad', math.nan, math.inf, -math.inf):
            bad = Mock(returncode=None, pid=12345)
            bad._llmtool_owned_pgid = 12345
            bad._llmtool_owner_pid = os.getpid()
            with patch('llmtool.providers.cli_lifecycle.os.killpg') as kill:
                self.assertFalse(bounded_terminate(bad, bad_deadline))
                kill.assert_not_called()
            bad.kill.assert_not_called()
            bad.wait.assert_not_called()

        if os.name == 'posix':
            child = subprocess.Popen(
                [sys.executable, '-B', '-I', '-c', 'import time; time.sleep(30)'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True)
            try:
                with CLIProcessLifecycle('claude-cli', deadline=time.monotonic() + 5) as lifecycle:
                    lifecycle.own(child)
                    lifecycle.deadline = time.monotonic() - 1.0
                child.wait(timeout=2)
                self.assertIsNotNone(child.returncode)
                self.assertNotEqual(child.returncode, 0)
            finally:
                for stream in (child.stdin, child.stdout, child.stderr):
                    if stream is not None and not stream.closed:
                        stream.close()
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=2)

    def test_group_eperm_falls_back_to_direct_kill_and_retains_pending_unknown(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time
        events = []
        process = Mock(returncode=None, pid=12345)
        process._llmtool_owned_pgid = 12345
        process._llmtool_owner_pid = os.getpid()
        process.kill.side_effect = lambda: events.append('kill')
        def wait(*, timeout=None):
            events.append(('wait', timeout))
            process.returncode = -signal.SIGKILL
            return process.returncode
        process.wait.side_effect = wait
        def fail_killpg(pgid, sig):
            events.append(('killpg', pgid, sig))
            raise PermissionError('synthetic EPERM')
        with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=fail_killpg):
            self.assertFalse(bounded_terminate(process, time.monotonic() + 0.5))
        self.assertGreaterEqual(len(events), 3)
        self.assertEqual(events[0], ('killpg', 12345, signal.SIGKILL))
        self.assertEqual(events[1], 'kill')
        self.assertEqual(events[2][0], 'wait')
        self.assertGreaterEqual(events[2][1], 0)
        self.assertLessEqual(events[2][1], 0.5)
        self.assertTrue(all(event == ('killpg', 12345, 0) for event in events[3:]),
                        'after the child is reaped only signal-zero probes are allowed')
        self.assertTrue(process._llmtool_cleanup_pending)
        self.assertEqual(process.returncode, -signal.SIGKILL)
        self.assertIsNot(getattr(process, '_llmtool_group_unconfirmed', None), True,
                         'a fresh owned-group EPERM must not become permanent UNKNOWN')

        with patch('llmtool.providers.cli_lifecycle.os.killpg',
                   side_effect=PermissionError('persistent EPERM')) as killpg:
            process.kill.reset_mock()
            process.wait.reset_mock()
            self.assertFalse(bounded_terminate(process, time.monotonic() + 0.5))
            probes = killpg.call_args_list
            self.assertTrue(probes)
            self.assertTrue(all(call.args == (12345, 0) for call in probes),
                            'an already-reaped group may only receive signal zero')
            process.kill.assert_not_called()
            process.wait.assert_not_called()
        self.assertTrue(process._llmtool_cleanup_pending)

        failing_fallback = Mock(returncode=None, pid=34567)
        failing_fallback._llmtool_owned_pgid = 34567
        failing_fallback._llmtool_owner_pid = os.getpid()
        failing_fallback.kill.side_effect = PermissionError('fallback EPERM')
        with patch('llmtool.providers.cli_lifecycle.os.killpg',
                   side_effect=PermissionError('group EPERM')):
            self.assertFalse(bounded_terminate(failing_fallback, time.monotonic() + 0.5))
        failing_fallback.kill.assert_called_once_with()
        failing_fallback.wait.assert_not_called()
        self.assertTrue(failing_fallback._llmtool_cleanup_pending)

        unowned = Mock(returncode=None, pid=45678)
        unowned._llmtool_owned_pgid = 45678
        unowned._llmtool_owner_pid = os.getpid() + 1
        with patch('llmtool.providers.cli_lifecycle.os.killpg',
                   side_effect=PermissionError('group EPERM')) as killpg:
            self.assertFalse(bounded_terminate(unowned, time.monotonic() + 0.5))
            killpg.assert_not_called()
        unowned.kill.assert_not_called()
        unowned.wait.assert_not_called()

    @unittest.skipUnless(os.name == 'posix', 'requires POSIX process groups')
    def test_own_validation_failure_cleans_up_fresh_child_without_group_kill_and_retains_unknown(self):
        import subprocess, sys, time
        for mode in ('mismatch', 'oserror'):
            with self.subTest(mode=mode):
                child = subprocess.Popen(
                    [sys.executable, '-B', '-I', '-c', 'import time; time.sleep(30)'],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    start_new_session=True)
                try:
                    side_effect = (OSError('synthetic getpgid failure')
                                   if mode == 'oserror' else (lambda pid: pid + 1))
                    with patch('llmtool.providers.cli_lifecycle.os.getpgid', side_effect=side_effect), \
                            patch('llmtool.providers.cli_lifecycle.os.killpg') as killpg:
                        with self.assertRaises(LLMToolError) as caught:
                            with CLIProcessLifecycle('claude-cli', deadline=time.monotonic() + 1.0) as lifecycle:
                                lifecycle.own(child)
                        killpg.assert_not_called()
                    self.assertEqual(caught.exception.diagnostic.code.value, 'PROVIDER_RUNTIME_ERROR')
                    self.assertIsNone(getattr(child, '_llmtool_owned_pgid', None))
                    self.assertEqual(getattr(child, '_llmtool_owned_pid', None), child.pid)
                    self.assertFalse(lifecycle.cleanup_confirmed)
                    self.assertTrue(child._llmtool_cleanup_pending)
                    child.wait(timeout=2)
                    self.assertIsNotNone(child.returncode)
                    self.assertNotEqual(child.returncode, 0)
                    with patch('llmtool.providers.cli_lifecycle.os.killpg') as killpg, \
                            patch.object(child, 'kill') as direct_kill:
                        lifecycle.stop()
                        killpg.assert_not_called()
                        direct_kill.assert_not_called()
                    self.assertFalse(lifecycle.cleanup_confirmed)
                    self.assertTrue(child._llmtool_cleanup_pending)
                finally:
                    for stream in (child.stdin, child.stdout, child.stderr):
                        if stream is not None and not stream.closed:
                            stream.close()
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=2)

        for invalid in (
            Mock(returncode=0, pid=12345),
            Mock(returncode=None, pid=1),
            Mock(returncode=None, pid=0),
            Mock(returncode=None, pid=-5),
            Mock(returncode=None, pid='12345'),
        ):
            with patch('llmtool.providers.cli_lifecycle.os.killpg') as killpg:
                with self.assertRaises(LLMToolError):
                    with CLIProcessLifecycle('claude-cli', deadline=time.monotonic() + 1.0) as lifecycle:
                        lifecycle.own(invalid)
                killpg.assert_not_called()
            invalid.kill.assert_not_called()
            invalid.wait.assert_not_called()
            self.assertIsNone(getattr(invalid, '_llmtool_owned_pid', None))
            self.assertIsNone(getattr(invalid, '_llmtool_owned_pgid', None))
            self.assertFalse(lifecycle.cleanup_confirmed)

    def test_group_kill_eperm_then_reap_then_esrch_confirms_absence(self):
        # Darwin can return EPERM for both killpg(0) and killpg(SIGKILL) on an
        # owned, unreaped zombie-only group. EPERM is not proof of absence, but
        # once the owned leader is reaped, a signal-zero ESRCH does confirm it.
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time
        pid = 61001
        events = []
        process = Mock(returncode=None, pid=pid)
        process._llmtool_owned_pgid = pid
        process._llmtool_owner_pid = os.getpid()
        process._llmtool_group_unconfirmed = False
        process.kill.side_effect = lambda: events.append(('kill',))

        def wait(*, timeout=None):
            events.append(('wait', timeout))
            process.returncode = -signal.SIGKILL

        process.wait.side_effect = wait

        def killpg(pgid, sig):
            events.append(('killpg', pgid, sig))
            if sig == signal.SIGKILL:
                raise PermissionError('synthetic Darwin zombie-only EPERM')
            raise ProcessLookupError()

        with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=killpg):
            self.assertTrue(bounded_terminate(process, time.monotonic() + 1.0))

        self.assertFalse(process._llmtool_cleanup_pending)
        killpg_events = [(index, event) for index, event in enumerate(events)
                         if event[0] == 'killpg']
        wait_indices = [index for index, event in enumerate(events)
                        if event[0] == 'wait']
        self.assertEqual(len(wait_indices), 1)
        wait_index = wait_indices[0]
        self.assertEqual(killpg_events[0][1], ('killpg', pid, signal.SIGKILL))
        self.assertTrue(all(event[2] == 0 for _, event in killpg_events[1:]),
                        'only signal-zero probes are allowed after the EPERM attempt')
        self.assertTrue(all(index > wait_index for index, _ in killpg_events[1:]),
                        'no group signal may be delivered after the leader is reaped')
        self.assertTrue(any(index > wait_index and event[2] == 0
                            for index, event in killpg_events),
                        'the reaped group must be re-observed with signal zero')
        kill_events = [index for index, event in enumerate(events)
                       if event[0] == 'kill']
        self.assertLessEqual(len(kill_events), 1)
        self.assertTrue(all(index < wait_index for index in kill_events),
                        'no destructive signal may follow the bounded reap')

    def test_group_kill_eperm_then_reap_persistent_eperm_or_presence_stays_unknown_and_bounded(self):
        # After the owned leader is reaped, persistent EPERM or persistent
        # presence is still UNKNOWN. Re-observation must stay signal-zero-only
        # and be capped by the grace, not consume a far job deadline.
        from llmtool.providers.cli_lifecycle import bounded_terminate, _REOBSERVE_GRACE
        cases = (('eperm', 61101, PermissionError()),
                 ('presence', 61102, None),
                 ('oserror', 61103, OSError()))
        for role, pid, observation in cases:
            with self.subTest(role=role):
                class Clock:
                    def __init__(self):
                        self.now = 1000.0

                    def monotonic(self):
                        return self.now

                    def sleep(self, seconds):
                        self.now += seconds

                clock = Clock()
                events = []
                process = Mock(returncode=None, pid=pid)
                process._llmtool_owned_pgid = pid
                process._llmtool_owner_pid = os.getpid()
                process._llmtool_group_unconfirmed = False

                def wait(*, timeout=None):
                    events.append(('wait', timeout))
                    process.returncode = -signal.SIGKILL

                process.wait.side_effect = wait

                def killpg(pgid, sig):
                    events.append(('killpg', pgid, sig))
                    if sig == signal.SIGKILL:
                        raise PermissionError('synthetic group EPERM')
                    if observation is not None:
                        raise observation

                start = clock.now
                with patch('llmtool.providers.cli_lifecycle.os.killpg',
                           side_effect=killpg), \
                        patch('llmtool.providers.cli_lifecycle.time', clock):
                    self.assertFalse(bounded_terminate(process, clock.now + 600))

                self.assertTrue(process._llmtool_cleanup_pending)
                wait_indices = [index for index, event in enumerate(events)
                                if event[0] == 'wait']
                self.assertEqual(len(wait_indices), 1)
                wait_index = wait_indices[0]
                probes = events[wait_index + 1:]
                self.assertGreaterEqual(len(probes), 2,
                                        'must re-observe, not decide on one probe')
                self.assertTrue(all(event == ('killpg', pid, 0) for event in probes),
                                'a reaped owned group may only receive existence queries')
                destructive = [index for index, event in enumerate(events)
                               if event[0] == 'killpg' and event[2] != 0]
                self.assertEqual(len(destructive), 1)
                self.assertLess(destructive[0], wait_index)
                self.assertLessEqual(clock.now - start, _REOBSERVE_GRACE + 0.1,
                                     're-observation must not consume the far deadline')

    def test_group_kill_eperm_then_reap_expired_deadline_probes_once_without_sleep(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate

        class Clock:
            def __init__(self):
                self.now = 1000.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        clock = Clock()
        pid = 61201
        events = []
        process = Mock(returncode=None, pid=pid)
        process._llmtool_owned_pgid = pid
        process._llmtool_owner_pid = os.getpid()
        process._llmtool_group_unconfirmed = False

        def wait(*, timeout=None):
            events.append(('wait', timeout))
            process.returncode = -signal.SIGKILL

        process.wait.side_effect = wait

        def killpg(pgid, sig):
            events.append(('killpg', pgid, sig))
            if sig == signal.SIGKILL:
                raise PermissionError('synthetic group EPERM')
            # Persistent presence after reap.

        with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=killpg), \
                patch('llmtool.providers.cli_lifecycle.time', clock):
            self.assertFalse(bounded_terminate(process, clock.now - 1.0))

        self.assertEqual(events, [('killpg', pid, signal.SIGKILL), ('wait', 0),
                                  ('killpg', pid, 0)])
        self.assertEqual(clock.now, 1000.0, 'an expired deadline must not sleep')
        self.assertTrue(process._llmtool_cleanup_pending)

    def test_foreign_and_previously_unconfirmed_groups_are_never_signalled_or_cleared(self):
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time

        # A PGID that does not match the owned leader is foreign and stale.
        foreign = Mock(returncode=None, pid=62001)
        foreign._llmtool_owned_pgid = 62002
        foreign._llmtool_owner_pid = os.getpid()
        with patch('llmtool.providers.cli_lifecycle.os.killpg') as killpg:
            self.assertFalse(bounded_terminate(foreign, time.monotonic() + 1.0))
            killpg.assert_not_called()
        foreign.kill.assert_not_called()
        foreign.wait.assert_not_called()

        foreign_owner = Mock(returncode=None, pid=62005)
        foreign_owner._llmtool_owned_pgid = 62005
        foreign_owner._llmtool_owner_pid = os.getpid() + 1
        with patch('llmtool.providers.cli_lifecycle.os.killpg') as killpg:
            self.assertFalse(bounded_terminate(foreign_owner, time.monotonic() + 1.0))
            killpg.assert_not_called()
        foreign_owner.kill.assert_not_called()
        foreign_owner.wait.assert_not_called()

        # A prior UNKNOWN ownership pin is never upgraded by a later ESRCH and
        # never receives a destructive group signal.
        unconfirmed = Mock(returncode=None, pid=62003)
        unconfirmed._llmtool_owned_pgid = 62003
        unconfirmed._llmtool_owner_pid = os.getpid()
        unconfirmed._llmtool_group_unconfirmed = True
        events = []

        def killpg_unconfirmed(pgid, sig):
            events.append((pgid, sig))
            if sig == 0:
                raise ProcessLookupError()
            raise PermissionError('prior unconfirmed ownership')

        def wait(*, timeout=None):
            events.append(('wait', timeout))
            unconfirmed.returncode = -signal.SIGKILL

        unconfirmed.wait.side_effect = wait
        with patch('llmtool.providers.cli_lifecycle.os.killpg',
                   side_effect=killpg_unconfirmed):
            self.assertFalse(bounded_terminate(unconfirmed, time.monotonic() + 1.0))
        self.assertTrue(unconfirmed._llmtool_group_unconfirmed,
                        'a prior lost/unconfirmed ownership pin must never be cleared')
        self.assertTrue(unconfirmed._llmtool_cleanup_pending)
        wait_indices = [index for index, event in enumerate(events)
                        if event[0] == 'wait']
        self.assertEqual(len(wait_indices), 1)
        self.assertTrue(all(event[1] == 0
                            for event in events[wait_indices[0] + 1:]
                            if event[0] == 'killpg'),
                        'no destructive signal may follow the reap')

        # A reaped prior UNKNOWN group is not even probed, because the stale
        # PGID could have been recycled.
        reaped = Mock(returncode=0, pid=62004)
        reaped._llmtool_owned_pgid = 62004
        reaped._llmtool_owner_pid = os.getpid()
        reaped._llmtool_group_unconfirmed = True
        with patch('llmtool.providers.cli_lifecycle.os.killpg') as killpg:
            self.assertFalse(bounded_terminate(reaped, time.monotonic() + 1.0))
            killpg.assert_not_called()
        self.assertTrue(reaped._llmtool_group_unconfirmed)
        self.assertTrue(reaped._llmtool_cleanup_pending)

    @staticmethod
    def _zombie_fixture_cleanup(child):
        for stream in (child.stdin, child.stdout, child.stderr):
            if stream is not None and not stream.closed:
                stream.close()
        if child.returncode is None:
            try:
                child.wait(timeout=2)
            except Exception:
                try:
                    child.kill()
                except Exception:
                    pass
                try:
                    child.wait(timeout=2)
                except Exception:
                    pass

    def _spawn_self_expiring_owned_child(self):
        import subprocess, sys
        child = subprocess.Popen(
            [sys.executable, '-B', '-I', '-c', 'pass'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True)
        self.addCleanup(self._zombie_fixture_cleanup, child)
        return child

    @unittest.skipUnless(
        os.name == 'posix' and hasattr(os, 'waitid') and hasattr(os, 'WNOWAIT')
        and hasattr(os, 'WEXITED') and hasattr(os, 'P_PID'),
        'requires POSIX waitid WNOWAIT')
    def test_native_zombie_only_group_eperm_then_reap_confirms_absence(self):
        # Real Darwin regression: an owned child exits but is not reaped, so its
        # zombie-only process group pins the PGID and killpg reports EPERM. The
        # bounded teardown must reap its own leader, then use only signal zero.
        from llmtool.providers.cli_lifecycle import bounded_terminate
        import time
        child = self._spawn_self_expiring_owned_child()
        deadline = time.monotonic() + 5.0
        while os.waitid(os.P_PID, child.pid,
                        os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
            self.assertLess(time.monotonic(), deadline,
                            'self-expiring child did not become observable')
            time.sleep(0.01)
        self.assertIsNone(child.returncode)
        child._llmtool_owner_pid = os.getpid()
        child._llmtool_owned_pgid = child.pid
        child._llmtool_owned_pid = child.pid
        child._llmtool_group_unconfirmed = False
        events = []
        real_killpg = os.killpg
        real_wait = child.wait

        def record_wait(*args, **kwargs):
            events.append(('wait',))
            return real_wait(*args, **kwargs)

        def record_killpg(pgid, sig):
            events.append(('killpg', pgid, sig))
            return real_killpg(pgid, sig)

        child.wait = record_wait
        try:
            with patch('llmtool.providers.cli_lifecycle.os.killpg',
                       side_effect=record_killpg):
                self.assertTrue(bounded_terminate(child, time.monotonic() + 2.0))
        finally:
            child.wait = real_wait

        self.assertFalse(child._llmtool_cleanup_pending)
        wait_indices = [index for index, event in enumerate(events)
                        if event[0] == 'wait']
        self.assertEqual(len(wait_indices), 1)
        wait_index = wait_indices[0]
        destructive = [index for index, event in enumerate(events)
                       if event[0] == 'killpg' and event[2] != 0]
        self.assertLessEqual(len(destructive), 1)
        if destructive:
            self.assertLess(destructive[0], wait_index)
        after = events[wait_index + 1:]
        self.assertTrue(after)
        self.assertTrue(all(event == ('killpg', child.pid, 0) for event in after),
                        'after reaping its own leader, only signal-zero probes are allowed')

    def test_live_descendant_after_owned_leader_reap_stays_unknown_without_post_reap_kill(self):
        # A live descendant can keep the owned group observable after the leader
        # is reaped. It must be preserved: no destructive signal after the reap,
        # and cleanup remains UNKNOWN.
        from llmtool.providers.cli_lifecycle import bounded_terminate, _REOBSERVE_GRACE

        class Clock:
            def __init__(self):
                self.now = 1000.0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        clock = Clock()
        pid = 63001
        events = []
        process = Mock(returncode=None, pid=pid)
        process._llmtool_owned_pgid = pid
        process._llmtool_owner_pid = os.getpid()
        process._llmtool_group_unconfirmed = False

        def wait(*, timeout=None):
            events.append(('wait', timeout))
            process.returncode = -signal.SIGKILL

        process.wait.side_effect = wait

        def killpg(pgid, sig):
            events.append(('killpg', pgid, sig))
            if sig == signal.SIGKILL:
                raise PermissionError('synthetic unsignalable group member')
            # The live descendant remains in the owned group: signal 0 succeeds.

        with patch('llmtool.providers.cli_lifecycle.os.killpg', side_effect=killpg), \
                patch('llmtool.providers.cli_lifecycle.time', clock):
            self.assertFalse(bounded_terminate(process, clock.now + 600))

        self.assertTrue(process._llmtool_cleanup_pending)
        wait_indices = [index for index, event in enumerate(events)
                        if event[0] == 'wait']
        self.assertEqual(len(wait_indices), 1)
        wait_index = wait_indices[0]
        after = events[wait_index + 1:]
        self.assertGreaterEqual(len(after), 2)
        self.assertTrue(all(event == ('killpg', pid, 0) for event in after),
                        'a live descendant must not be destroyed after the leader reap')
        destructive = [index for index, event in enumerate(events)
                       if event[0] == 'killpg' and event[2] != 0]
        self.assertEqual(destructive, [0])
        self.assertLessEqual(clock.now - 1000.0, _REOBSERVE_GRACE + 0.1)


if __name__ == "__main__":
    unittest.main()

"""Bounded waiting and bounded cleanup for the local test runner (#3483).

The runner in ``task_completion_part5`` starts one test module at a time. This
module holds the waits and the process cleanup it uses, so that no step waits
without a bound and only processes the runner can prove are the module's are
signalled.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

# Seconds the runner keeps reading output after the module process has exited
# (where the platform lets it see the exit without reaping). Output still held
# open after this is the existing TEST_RUNNER_TIMEOUT.
_EXIT_DRAIN_SECONDS = 5.0
# Seconds the runner waits for the kernel to finish a process it has killed.
_REAP_SECONDS = 5.0
# Seconds, in total, the runner spends ending and reaping module processes.
_CLEANUP_SECONDS = 2.0
# Scan-and-kill passes over the module's descendants; each pass can reveal new ones.
_CLEANUP_PASSES = 5
# Environment name that marks every process started by one module run. A process
# the runner adopted counts as the module's only if it still carries this mark.
_RUN_MARK_NAME = 'LLMTOOL_LOCAL_TEST_RUN'
_PROC_AVAILABLE = sys.platform.startswith('linux') and os.path.isdir('/proc/self')
_PR_SET_CHILD_SUBREAPER = 36
_PR_GET_CHILD_SUBREAPER = 37


def _stop(*args, **kwargs):
    from . import task_completion as _m
    return _m._stop(*args, **kwargs)


def _parse_proc_stat(data):
    """Return ``(ppid, start_time, state)`` from Linux ``/proc/<pid>/stat`` bytes.

    The command name sits in parentheses and may hold spaces or parentheses, so
    the fields are counted from the last closing parenthesis. Returns None when
    the text is not in that shape.
    """
    close = data.rfind(b')')
    if close < 0:
        return None
    fields = data[close + 1:].split()
    try:
        return int(fields[1]), int(fields[19]), fields[0].decode('ascii')
    except (IndexError, ValueError, UnicodeDecodeError):
        return None


def _proc_stat(pid):
    try:
        with open('/proc/%d/stat' % pid, 'rb') as handle:
            return _parse_proc_stat(handle.read())
    except OSError:
        return None


def _proc_table():
    table = {}
    try:
        names = os.listdir('/proc')
    except OSError:
        return table
    for name in names:
        if name.isdigit():
            stat_row = _proc_stat(int(name))
            if stat_row is not None:
                table[int(name)] = stat_row
    return table


def _carries_run_mark(pid, mark):
    try:
        with open('/proc/%d/environ' % pid, 'rb') as handle:
            entries = handle.read().split(b'\0')
    except OSError:
        return False
    return ('%s=%s' % (_RUN_MARK_NAME, mark)).encode() in entries


def _module_processes(leader_pid, mark, adopting):
    """Return ``{pid: start_time}`` of processes provably started by the module.

    Provable means one of: a descendant of the module process while that process
    still exists (including as an unreaped zombie), or, when the runner adopts
    orphans, a live child of the runner that carries this run's mark.
    """
    table = _proc_table()
    me = os.getpid()
    children = {}
    for pid, (ppid, _start, _state) in table.items():
        children.setdefault(ppid, []).append(pid)
    seeds = []
    if leader_pid is not None:
        seeds.append(leader_pid)
    if adopting:
        for pid in children.get(me, ()):
            if pid != leader_pid and table[pid][2] != 'Z' and _carries_run_mark(pid, mark):
                seeds.append(pid)
    found = {}
    stack = list(seeds)
    while stack:
        current = stack.pop()
        for child in children.get(current, ()):
            if child not in found and child != me:
                found[child] = table[child][1]
                stack.append(child)
    for pid in seeds:
        if pid != leader_pid and pid in table:
            found[pid] = table[pid][1]
    return {pid: start for pid, start in found.items() if pid > 1}


def _kill_if_same(pid, start):
    """SIGKILL ``pid`` only while it is still the process seen at ``start``."""
    row = _proc_stat(pid)
    if row is None or row[1] != start or pid <= 1 or pid == os.getpid():
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def _reap_known(known, deadline):
    """Reap killed module processes that became children of the runner."""
    pending = dict(known)
    me = os.getpid()
    while pending:
        for pid, start in list(pending.items()):
            row = _proc_stat(pid)
            if row is None or row[1] != start:
                del pending[pid]
            elif row[0] == me:
                try:
                    done, _status = os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    done = pid
                except OSError:
                    done = pid
                if done:
                    del pending[pid]
            elif row[2] == 'Z':
                del pending[pid]
        if not pending or time.monotonic() >= deadline:
            return
        time.sleep(0.02)


def _adopt_orphans(enable):
    """Set or restore the Linux child-subreaper flag; return the old value.

    Returns None where the platform has no such flag, so the caller knows the
    runner adopts nothing and must not signal anything it is no longer linked to.
    """
    if not _PROC_AVAILABLE:
        return None
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        current = ctypes.c_int(0)
        # prctl is variadic and reads unsigned long arguments: pass full-width values.
        word = ctypes.c_ulong
        if libc.prctl(word(_PR_GET_CHILD_SUBREAPER), ctypes.byref(current),
                      word(0), word(0), word(0)) != 0:
            return None
        if libc.prctl(word(_PR_SET_CHILD_SUBREAPER), word(int(bool(enable))),
                      word(0), word(0), word(0)) != 0:
            return None
        return bool(current.value)
    except (OSError, AttributeError, ImportError):
        return None


def _has_exited(pid):
    """True once the child has exited, without reaping it.

    False while it runs; None where the platform cannot tell without reaping.
    """
    waitid = getattr(os, 'waitid', None)
    if waitid is None:
        return None
    try:
        return waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    except OSError:
        return None


def _wait_for_exit(process, deadline, mark, adopting):
    """Return the module's exit code; end its processes before reaping it."""
    reaped_by_wait = True
    while True:
        state = _has_exited(process.pid)
        if state is None:
            break
        if state:
            _end_module_processes(process, mark, adopting)
            reaped_by_wait = False
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _stop('TEST_RUNNER_TIMEOUT')
        time.sleep(min(.02, remaining))
    timeout = (max(0, deadline - time.monotonic()) if reaped_by_wait
               else _REAP_SECONDS)
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop('TEST_RUNNER_TIMEOUT')


def _end_module_processes(process, mark, adopting):
    """End what the runner can prove is the module's, in a bounded time.

    Signalled: the runner's own child, that child's process group (only while
    the child is not yet reaped, so the group id cannot belong to anyone else),
    its descendants while linked to it, and, where the runner adopts orphans,
    the adopted processes that carry this run's mark. Nothing else.
    """
    deadline = time.monotonic() + _CLEANUP_SECONDS
    unreaped = process.returncode is None
    known = {}
    try:
        if _PROC_AVAILABLE:
            known.update(_module_processes(
                process.pid if unreaped else None, mark, adopting))
        if unreaped:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                try:
                    process.kill()
                except OSError:
                    pass
        if _PROC_AVAILABLE:
            killed = {}
            for _ in range(_CLEANUP_PASSES):
                found = dict(known)
                found.update(_module_processes(
                    process.pid if unreaped else None, mark, adopting))
                fresh = {pid: start for pid, start in found.items()
                         if killed.get(pid) != start}
                known.update(found)
                if not fresh:
                    break
                for pid, start in fresh.items():
                    _kill_if_same(pid, start)
                    killed[pid] = start
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
            _reap_known(known, deadline)
    finally:
        if process.returncode is None:
            try:
                process.wait(timeout=_REAP_SECONDS)
            except subprocess.TimeoutExpired:
                pass

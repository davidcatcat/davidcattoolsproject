"""The one way to run a local check of a user's project contained (#5117).

``ContainedCheckRunner`` stands in for ``local_check_runner.run_local_check``:
``selfdev_local_check.run_exported_local_check`` takes it as its ``runner``.
For its one run it picks the boundary module of this system, lets that module
check itself, asks it for the words fresh, and runs those words followed by the
command. ``publish_checks`` in ``project_check_step.py`` uses it.

When containment is not given, the command does not run; there is no way round.
``run_exported_local_check`` turns every error of a runner into one fixed code,
so the caller then asks ``ContainedCheckRunner.not_run`` for the reason. A
reason never holds a path or a value of the caller.

The time limit, the output limit and the kept output are those of
``run_local_check``. No program of the check outlives its run. On Linux they
end with the contained place. On macOS a program can leave the process group
that ``run_local_check`` ends, so after every run this module looks for the
programs that are under the rules of this check and ends them. That this look
finds a program is tried out before the command runs. When it cannot be shown
that all have ended, there is no result, and ``not_run`` says so.
"""

import ctypes
from dataclasses import dataclass
import errno
import os
import signal
import stat
import subprocess
import sys
import threading
import time

from . import local_check_boundary, local_check_boundary_linux, local_check_runner

__all__ = [
    'PROJECT_CHECK_CONTAINMENT_FAILED',
    'PROJECT_CHECK_CONTAINMENT_FOLDER_REFUSED',
    'PROJECT_CHECK_CONTAINMENT_INPUT_INVALID',
    'PROJECT_CHECK_CONTAINMENT_NOT_PROVEN',
    'PROJECT_CHECK_CONTAINMENT_UNAVAILABLE',
    'PROJECT_CHECK_NOT_STARTED',
    'PROJECT_CHECK_PROGRAMS_NOT_ENDED',
    'PROJECT_CHECK_PROGRAM_HIDDEN',
    'PROJECT_CHECK_PROGRAM_NOT_FOUND',
    'PROJECT_CHECK_RUNNER_USED',
    'ContainedCheckRunner',
    'NotRunReason',
    'ProjectCheckNotEndedError',
    'ProjectCheckNotRunError',
]

PROJECT_CHECK_CONTAINMENT_UNAVAILABLE = 'PROJECT_CHECK_CONTAINMENT_UNAVAILABLE'
PROJECT_CHECK_CONTAINMENT_FOLDER_REFUSED = 'PROJECT_CHECK_CONTAINMENT_FOLDER_REFUSED'
PROJECT_CHECK_CONTAINMENT_INPUT_INVALID = 'PROJECT_CHECK_CONTAINMENT_INPUT_INVALID'
PROJECT_CHECK_CONTAINMENT_NOT_PROVEN = 'PROJECT_CHECK_CONTAINMENT_NOT_PROVEN'
PROJECT_CHECK_CONTAINMENT_FAILED = 'PROJECT_CHECK_CONTAINMENT_FAILED'
PROJECT_CHECK_PROGRAM_HIDDEN = 'PROJECT_CHECK_PROGRAM_HIDDEN'
PROJECT_CHECK_PROGRAM_NOT_FOUND = 'PROJECT_CHECK_PROGRAM_NOT_FOUND'
PROJECT_CHECK_NOT_STARTED = 'PROJECT_CHECK_NOT_STARTED'
PROJECT_CHECK_PROGRAMS_NOT_ENDED = 'PROJECT_CHECK_PROGRAMS_NOT_ENDED'
PROJECT_CHECK_RUNNER_USED = 'PROJECT_CHECK_RUNNER_USED'

_OTHER_WAY = (' The check did not run. The other way is to give this check '
              'the mode github or remote.')

_WORDS = {
    PROJECT_CHECK_CONTAINMENT_UNAVAILABLE:
        'Containment of a local check is not available on this system.',
    PROJECT_CHECK_CONTAINMENT_FOLDER_REFUSED:
        'A folder of the check or a tool folder is refused.',
    PROJECT_CHECK_CONTAINMENT_INPUT_INVALID:
        'The tool folders or the choice about internet are not given in the right form.',
    PROJECT_CHECK_CONTAINMENT_NOT_PROVEN:
        'The containment of a local check was tried out here, and it could not be '
        'shown that it holds.',
    PROJECT_CHECK_CONTAINMENT_FAILED:
        'The containment of a local check could not be prepared because of an error.',
    PROJECT_CHECK_PROGRAM_HIDDEN:
        'The program of the command lies in a folder that is hidden from a contained '
        'check. Name the folder of the program as a tool folder. If the program is '
        'reached through a link, also name the folder that the link leads to.',
    PROJECT_CHECK_PROGRAM_NOT_FOUND:
        'The program of the command was not found. A check looks only in the program '
        'folders of the system; give any other program by its full path and name its '
        'folder as a tool folder.',
    PROJECT_CHECK_NOT_STARTED:
        'The contained check could not be started.',
    PROJECT_CHECK_RUNNER_USED:
        'This runner has already served its one run.',
}
_NO_BWRAP = ('Containment of a local check is not available: '
             'the program bwrap (Bubblewrap) is missing.')
_NOT_PROVEN_LINUX = (
    'The containment of a local check was tried out here, and it could not be shown '
    'that it holds. It needs a Python of the system, and a system that lets a normal '
    'user make a contained place.')
_NOT_ENDED = (
    'Programs of the check may still run: it could not be shown that all of them have '
    'ended. The check has no result. The other way is to give this check the mode '
    'github or remote.')

_MODULE_CODES = {
    local_check_boundary.LOCAL_CHECK_BOUNDARY_UNAVAILABLE:
        PROJECT_CHECK_CONTAINMENT_UNAVAILABLE,
    local_check_boundary.LOCAL_CHECK_BOUNDARY_FOLDER_REFUSED:
        PROJECT_CHECK_CONTAINMENT_FOLDER_REFUSED,
    local_check_boundary.LOCAL_CHECK_BOUNDARY_INPUT_INVALID:
        PROJECT_CHECK_CONTAINMENT_INPUT_INVALID,
    local_check_boundary_linux.BOUNDARY_NOT_AVAILABLE:
        PROJECT_CHECK_CONTAINMENT_UNAVAILABLE,
    local_check_boundary_linux.BOUNDARY_FOLDER_REFUSED:
        PROJECT_CHECK_CONTAINMENT_FOLDER_REFUSED,
    local_check_boundary_linux.BOUNDARY_INPUT_INVALID:
        PROJECT_CHECK_CONTAINMENT_INPUT_INVALID,
}


@dataclass(frozen=True)
class NotRunReason:
    """Why there is no result: a fixed code and plain words for the user."""

    code: str
    words: str


class ProjectCheckNotRunError(ValueError):
    """The command did not run. It names no path and no caller value."""

    def __init__(self, code, words=None):
        # Words of a boundary module are used only when they show no path.
        if type(words) is not str or not words or '/' in words:
            words = _WORDS[code]
        self.reason = NotRunReason(code, words + _OTHER_WAY)
        self.code = code
        super().__init__(self.reason.words)


class ProjectCheckNotEndedError(ValueError):
    """The command was handed on, and programs of the check may still run."""

    def __init__(self):
        self.code = PROJECT_CHECK_PROGRAMS_NOT_ENDED
        self.reason = NotRunReason(self.code, _NOT_ENDED)
        super().__init__(_NOT_ENDED)


def _module_refusal(refusal):
    code = _MODULE_CODES.get(refusal.code, PROJECT_CHECK_CONTAINMENT_FAILED)
    return ProjectCheckNotRunError(code, str(refusal))


def _mac_words(folders, tool_folders, internet):
    """The words on macOS, after their check of itself said yes."""
    module = local_check_boundary
    try:
        tried = module.prepare(*folders, tool_dirs=tool_folders, internet=internet)
        if tried.check_itself() is not True:
            raise ProjectCheckNotRunError(PROJECT_CHECK_CONTAINMENT_NOT_PROVEN)
        fresh = module.prepare(*folders, tool_dirs=tool_folders, internet=internet)
    except module.LocalCheckBoundaryError as refusal:
        raise _module_refusal(refusal) from None
    if fresh.prefix != tried.prefix:  # Not the rules that were tried out.
        raise ProjectCheckNotRunError(PROJECT_CHECK_CONTAINMENT_NOT_PROVEN)
    return list(fresh.prefix)


def _linux_words(folders, tool_folders, internet):
    """The words on Linux, after the check of the module itself said yes."""
    module = local_check_boundary_linux
    if module.unavailable_reason() is not None:
        raise ProjectCheckNotRunError(PROJECT_CHECK_CONTAINMENT_UNAVAILABLE, _NO_BWRAP)
    try:
        answer = module.verify_boundary(*folders, tool_folders, internet=internet)
        # Also after a no: a refused folder then says so with its own code.
        words = module.boundary_words(*folders, tool_folders, internet=internet)
    except module.LocalCheckBoundaryError as refusal:
        raise _module_refusal(refusal) from None
    if answer.contained is not True:
        raise ProjectCheckNotRunError(
            PROJECT_CHECK_CONTAINMENT_NOT_PROVEN,
            _NOT_PROVEN_LINUX if '/' in answer.reason else answer.reason)
    return list(words)


def _program_path(program, cwd, env):
    """The path that starts ``program`` in the check, or None."""
    if '/' in program:
        candidates = [os.path.join(cwd, program)]
    else:
        candidates = [os.path.join(cwd, folder, program)
                      for folder in env['PATH'].split(os.pathsep)]
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _places(path):
    """Where ``path`` leads: every link on the way, then the program itself."""
    places = []
    here = '/'
    waiting = path.split('/')[::-1]
    while waiting:
        part = waiting.pop()
        if part in ('', '.'):
            continue
        if part == '..':
            here = os.path.dirname(here)
            continue
        step = os.path.join(here, part)
        if os.path.islink(step):
            places.append(step)
            target = os.readlink(step)
            if target.startswith('/'):
                here = '/'
            waiting.extend(target.split('/')[::-1])
        else:
            here = step
    return [*places, here]


def _above(path):
    """All folders that hold ``path``, the nearest first."""
    while path != '/':
        path = os.path.dirname(path)
        yield path


def _identities(folders):
    found = set()
    for folder in folders:
        try:
            info = os.stat(folder)
        except OSError:
            continue
        found.add((info.st_dev, info.st_ino))
    return found


def _mac_hides(words):
    """Whether the rules in ``words`` hide a place on macOS.

    By identity, not text: macOS reaches one folder by names in other case and
    through the data volume too.
    """
    named = [words[at + 1].partition('=') for at, word in enumerate(words) if word == '-D']
    hidden = _identities(path for name, _, path in named if name.startswith('HIDDEN_'))
    shown = _identities(path for name, _, path in named
                        if name.startswith(('WRITE_', 'TOOL_')))

    def hides(place):
        above = _identities(_above(place))
        return bool(above & hidden) and not above & shown
    return hides


def _linux_hides(words):
    """Whether ``words`` leave a place out on Linux: only what they name is there."""
    shown = {words[at + 2] for at, word in enumerate(words)
             if word in ('--bind', '--ro-bind', '--ro-bind-try')}
    return lambda place: place not in shown and shown.isdisjoint(_above(place))


_PROC_UID_ONLY = 4  # proc_listpids: the programs of one user.
_PROC_BASIC_INFO = 3  # proc_pidinfo: PROC_PIDTBSDINFO, not given for a zombie.
_BASIC_INFO_BYTES = 136
_PATH_NO_REPORT = 0x40000001  # sandbox_check: ask about a path, log nothing.
_TRY_OUT_SECONDS = 5.0
_END_SECONDS = 10.0


def _system_library():
    return ctypes.CDLL(None, use_errno=True)


class _MacPrograms:
    """Finds and ends the programs of one check on macOS.

    A program is of the check only when its rules let it write to the copy and
    not to the folder that holds the copy. No other program is ever signalled.

    Only a program of the check can start another one of it. So none is left when
    every process of one list was judged outside the check while it was alive.
    What others start after that list does not matter.
    """

    def __init__(self, copy):
        self._copy = os.path.realpath(copy)
        self._holder = os.path.dirname(self._copy)
        library = _system_library()
        self._list = library.proc_listpids
        self._list.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        self._list.restype = ctypes.c_int
        self._ask = library.sandbox_check
        # Only the fixed arguments: the path is a variadic one.
        self._ask.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        self._ask.restype = ctypes.c_int
        self._info = library.proc_pidinfo
        self._info.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                               ctypes.c_void_p, ctypes.c_int]
        self._info.restype = ctypes.c_int
        # What the looks of this run remember, by process number.
        self._outside = set()  # Judged outside the check while alive.
        self._ended = set()  # Found ended; a zombie stays in the list for long.

    def _pids(self):
        """The other programs of this user, in the order of the system."""
        room = 4096
        while True:
            buffer = (ctypes.c_int * room)()
            size = ctypes.sizeof(buffer)
            used = self._list(_PROC_UID_ONLY, os.getuid(), buffer, size)
            if used <= 0:
                raise OSError('proc_listpids failed')
            if used < size:  # A full buffer may have left some out.
                count = used // ctypes.sizeof(ctypes.c_int)
                return [pid for pid in buffer[:count] if pid > 1 and pid != os.getpid()]
            room *= 2

    def _of_check(self, pid):
        """Whether ``pid`` is a program of the check; None when it is unclear.

        False counts only for a process that is alive after this answer: it is
        also the answer for one that has ended.
        """
        for path, wanted in ((self._copy, 0), (self._holder, 1)):
            ctypes.set_errno(0)
            answer = self._ask(pid, b'file-write-data', _PATH_NO_REPORT,
                               ctypes.c_char_p(os.fsencode(path)))
            if answer not in (0, 1):
                if ctypes.get_errno() == errno.ESRCH:
                    raise ProcessLookupError
                return None
            if answer != wanted:
                return False
        return True

    def _alive(self, pid):
        """Whether ``pid`` is running: it has not ended and is no zombie."""
        buffer = ctypes.create_string_buffer(_BASIC_INFO_BYTES)
        return self._info(pid, _PROC_BASIC_INFO, 0, buffer,
                          _BASIC_INFO_BYTES) == _BASIC_INFO_BYTES

    def _holder_state(self):
        info = os.stat(self._holder)
        return info.st_mtime_ns, info.st_ctime_ns

    def _keep_copy(self):
        """The questions need a real folder there; the check may have removed it."""
        try:
            if stat.S_ISDIR(os.lstat(self._copy).st_mode):
                return
            os.unlink(self._copy)
        except FileNotFoundError:
            pass
        os.mkdir(self._copy, 0o700)

    def _clear_look(self):
        """End every program of the check that is seen; True when none can be left.

        A program that ended before its question may have started another one
        that this list does not have, so it takes another look. A process found
        ended in an earlier look cannot have: this list was made after its end.
        A program that moves the copy away to spoil the answers changes the
        folder that holds the copy; then no answer of this look counts.
        """
        state = self._holder_state()
        try:
            self._keep_copy()
        except OSError:  # Changed at the same moment; the state shows it too.
            state = None
        pids = self._pids()
        # A number that has left the list can come back as another process.
        self._outside.intersection_update(pids)
        self._ended.intersection_update(pids)
        clear = True
        for pid in pids:
            if pid in self._outside or pid in self._ended:
                continue
            try:
                found = self._of_check(pid)
            except ProcessLookupError:
                self._ended.add(pid)
                clear = False
                continue
            if found is False and self._alive(pid):  # Asked after the answer.
                self._outside.add(pid)
                continue
            clear = False
            if found is False:
                self._ended.add(pid)
            elif found:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if self._holder_state() != state:
            self._outside.clear()
            return False
        return clear

    def end_all(self):
        """Return only when no program of the check is left; raise otherwise."""
        deadline = time.monotonic() + _END_SECONDS
        while not self._clear_look():
            if time.monotonic() >= deadline:
                raise TimeoutError

    def finds_a_program(self, words, cwd, env):
        """Whether a harmless program under ``words`` is seen as one of the check."""
        trial = subprocess.Popen([*words, '/bin/sleep', '30'], cwd=cwd, env=env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + _TRY_OUT_SECONDS
            while trial.poll() is None:
                if (trial.pid in self._pids() and self._of_check(trial.pid)
                        and self._alive(trial.pid)):
                    return True
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
            return False
        finally:
            trial.kill()
            trial.wait()


def _tried_mac_programs(words, cwd, env):
    try:
        programs = _MacPrograms(cwd)
        found = programs.finds_a_program(words, cwd, env)
    except Exception:  # Also a call that this macOS does not have.
        found = False
    if not found:
        raise ProjectCheckNotRunError(PROJECT_CHECK_CONTAINMENT_NOT_PROVEN)
    return programs


class ContainedCheckRunner:
    """Runs one check contained, or not at all.

    ``tool_folders`` is a list or tuple of folders that the user has named; the
    check can read them. ``internet`` is True or False. Call the runner as
    ``run_local_check``; ``env`` must hold ``PATH``, ``HOME`` and ``TMPDIR``.
    """

    def __init__(self, tool_folders=(), *, internet):
        self._tool_folders = (tuple(tool_folders) if type(tool_folders) is list
                              else tool_folders)
        self._internet = internet
        self._one_run = threading.Lock()  # Taken by the first call, never given back.
        self._not_run = None

    @property
    def not_run(self):
        """The ``NotRunReason`` of the last call.

        None when the command of that call started, and before any call. One
        code is for a command that may have started:
        ``PROJECT_CHECK_PROGRAMS_NOT_ENDED``, when programs may still run.
        """
        return self._not_run

    def __call__(self, argv, cwd, timeout_seconds, max_output_bytes, env):
        try:
            if not self._one_run.acquire(blocking=False):
                raise ProjectCheckNotRunError(PROJECT_CHECK_RUNNER_USED)
            try:
                command, programs = self._contained_command(argv, cwd, env)
            except ProjectCheckNotRunError:
                raise
            except Exception:
                raise ProjectCheckNotRunError(PROJECT_CHECK_CONTAINMENT_FAILED) from None
        except ProjectCheckNotRunError as refusal:
            self._not_run = refusal.reason
            raise
        self._not_run = None
        try:
            return local_check_runner.run_local_check(
                command, cwd, timeout_seconds, max_output_bytes, env)
        except local_check_runner.LocalCheckError:
            # It is raised only before the command has started.
            self._not_run = ProjectCheckNotRunError(PROJECT_CHECK_NOT_STARTED).reason
            raise
        finally:
            if programs is not None:
                self._end(programs)

    def _end(self, programs):
        try:
            programs.end_all()
        except Exception:
            error = ProjectCheckNotEndedError()
            self._not_run = error.reason
            raise error from None

    def _contained_command(self, argv, cwd, env):
        """The whole command, and on macOS what ends its programs afterwards."""
        if sys.platform == 'darwin':
            make_words, make_hides = _mac_words, _mac_hides
        elif sys.platform.startswith('linux'):
            make_words, make_hides = _linux_words, _linux_hides
        else:
            raise ProjectCheckNotRunError(PROJECT_CHECK_CONTAINMENT_UNAVAILABLE)
        words = make_words((cwd, env['HOME'], env['TMPDIR']),
                           self._tool_folders, self._internet)
        # Without this end the command could run bare or be read as an option.
        if len(words) < 2 or words[-1] != '--':
            raise ProjectCheckNotRunError(PROJECT_CHECK_CONTAINMENT_FAILED)
        path = _program_path(argv[0], cwd, env)
        if path is None:
            raise ProjectCheckNotRunError(PROJECT_CHECK_PROGRAM_NOT_FOUND)
        if any(map(make_hides(words), _places(path))):
            raise ProjectCheckNotRunError(PROJECT_CHECK_PROGRAM_HIDDEN)
        command = [*words, *argv]
        for word in command:
            os.fsencode(word)  # A word that no program can get is an error here.
        programs = _tried_mac_programs(words, cwd, env) if make_words is _mac_words else None
        return command, programs

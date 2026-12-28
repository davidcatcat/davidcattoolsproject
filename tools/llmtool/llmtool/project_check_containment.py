"""The one way to run a local check of a user's project contained (#5117).

``ContainedCheckRunner`` stands in for ``local_check_runner.run_local_check``:
``selfdev_local_check.run_exported_local_check`` takes it as its ``runner``.
For its one run it picks the boundary module of this system, lets that module
check itself, asks it for the words fresh, and runs those words followed by the
command. Nothing uses this module yet.

When containment is not given, the command does not run; there is no way round.
``run_exported_local_check`` turns every error of a runner into one fixed code,
so the caller then asks ``ContainedCheckRunner.not_run`` for the reason. A
reason never holds a path or a value of the caller.

The time limit, the output limit and the kept output are those of
``run_local_check``. At the time limit it ends the process group of the check.
On Linux every program of the check ends with it. On macOS a program that made
a session of its own is no longer in that group and is not ended, as for a
check that is not contained; the rules still hold for it.
"""

from dataclasses import dataclass
import os
import sys
import threading

from . import local_check_boundary, local_check_boundary_linux, local_check_runner

__all__ = [
    'PROJECT_CHECK_CONTAINMENT_FAILED',
    'PROJECT_CHECK_CONTAINMENT_FOLDER_REFUSED',
    'PROJECT_CHECK_CONTAINMENT_INPUT_INVALID',
    'PROJECT_CHECK_CONTAINMENT_NOT_PROVEN',
    'PROJECT_CHECK_CONTAINMENT_UNAVAILABLE',
    'PROJECT_CHECK_NOT_STARTED',
    'PROJECT_CHECK_PROGRAM_HIDDEN',
    'PROJECT_CHECK_PROGRAM_NOT_FOUND',
    'PROJECT_CHECK_RUNNER_USED',
    'ContainedCheckRunner',
    'NotRunReason',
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
    """Why a command did not run: a fixed code and plain words for the user."""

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

        None when the command of that call started, and before any call.
        """
        return self._not_run

    def __call__(self, argv, cwd, timeout_seconds, max_output_bytes, env):
        try:
            if not self._one_run.acquire(blocking=False):
                raise ProjectCheckNotRunError(PROJECT_CHECK_RUNNER_USED)
            try:
                command = self._contained_command(argv, cwd, env)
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

    def _contained_command(self, argv, cwd, env):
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
        return command

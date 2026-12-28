"""The contained place of a local check on Linux (#5117).

A local check runs code that an AI has just written. This module gives the
words to put before the command of the check, so that Linux runs it through
``/usr/bin/bwrap``. ``project_check_containment.py`` uses it.

Inside:

- the copy of the project, its home folder and its temporary folder can be
  read and written; the tool folders that the user has named, and the system
  folders, can only be read. All keep their usual paths;
- ``/tmp`` is new and empty. The rest of the computer is absent: the home
  folder of the user, the temporary files of others and the local sockets that
  have a path;
- programs that run outside can be neither seen nor signalled, and every
  program of the check ends when the check ends or llmtool ends;
- with internet allowed the network of the computer is used. Without it there
  is a network of its own, in which only its own loopback works.

Limits:

- with internet allowed, services that listen on the loopback of the computer,
  and local sockets that have a name without a path, stay reachable;
- "can only be read" does not stop a connection to a local socket. So a tool
  folder that holds anything other than files, folders and links is refused.
  A socket or pipe that a program outside makes there after the look is not
  noticed. The check itself cannot make one, because it can only read there.

``/run/systemd/resolve`` holds sockets of the name service beside the files
that ``/etc/resolv.conf`` points to, so only those files are shown.

``verify_boundary`` really tries this out and says no when it cannot tell.
llmtool changes no setting of the system.
"""

from dataclasses import dataclass
import errno
import json
import os
import pwd
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import uuid

from .errors import LLMToolError

__all__ = [
    'BOUNDARY_FOLDER_REFUSED',
    'BOUNDARY_INPUT_INVALID',
    'BOUNDARY_NOT_AVAILABLE',
    'BoundaryCheck',
    'LocalCheckBoundaryError',
    'boundary_words',
    'unavailable_reason',
    'verify_boundary',
]

BOUNDARY_NOT_AVAILABLE = 'BOUNDARY_NOT_AVAILABLE'
BOUNDARY_FOLDER_REFUSED = 'BOUNDARY_FOLDER_REFUSED'
BOUNDARY_INPUT_INVALID = 'BOUNDARY_INPUT_INVALID'

_BWRAP = '/usr/bin/bwrap'
_FLAGS = (
    '--unshare-user', '--unshare-ipc', '--unshare-pid', '--unshare-uts',
    '--unshare-cgroup-try', '--die-with-parent', '--new-session',
    '--cap-drop', 'ALL',
)
_SYSTEM_FOLDERS = ('/usr', '/bin', '/sbin', '/lib', '/lib32', '/lib64', '/etc')
_RESOLVER_FOLDER = '/run/systemd/resolve'
_RESOLVER_FILES = (_RESOLVER_FOLDER + '/resolv.conf',
                   _RESOLVER_FOLDER + '/stub-resolv.conf')
# Live parts of the system: programs, devices and sockets. A folder in or
# above one of them would bring back what the contained place leaves out.
_LIVE_FOLDERS = ('/proc', '/dev', '/sys', '/run')
# Shared by all users: a folder in them is fine, the whole of them is not.
_SHARED_TEMPORARY_FOLDERS = ('/tmp', '/var/tmp')

_PYTHONS = ('/usr/bin/python3', '/bin/python3', '/usr/local/bin/python3')
_PROBE_SECONDS = 15.0
# The path of a local socket may have about 100 characters.
_MAX_OUTSIDE_PARENT = 60


class LocalCheckBoundaryError(LLMToolError):
    """A refusal in plain words, with a fixed code; it names no path."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class BoundaryCheck:
    """The answer of ``verify_boundary``; it is true only for a yes."""

    contained: bool
    reason: str

    def __bool__(self):
        return self.contained


def unavailable_reason():
    """Say in plain words why no contained place can be made here, or None."""
    if not sys.platform.startswith('linux'):
        return 'This way to contain a local check is not available: it needs Linux.'
    try:
        usable = (stat.S_ISREG(os.stat(_BWRAP).st_mode) and
                  os.access(_BWRAP, os.X_OK))
    except OSError:
        usable = False
    if not usable:
        return ('This way to contain a local check is not available: '
                'the program ' + _BWRAP + ' (Bubblewrap) is missing.')
    return None


def _within(path, top):
    return top == '/' or path == top or path.startswith(top + '/')


def _overlap(first, second):
    return _within(first, second) or _within(second, first)


def _user_homes():
    """Every path that names the home folder of the user, links resolved too."""
    named = []
    try:
        named.append(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        pass
    named.append(os.environ.get('HOME'))
    homes = set()
    for home in named:
        if home and os.path.isabs(home):
            homes.update((os.path.normpath(home), os.path.realpath(home)))
    if not homes:
        raise LocalCheckBoundaryError(
            BOUNDARY_NOT_AVAILABLE,
            'The home folder of the user is not known, so it cannot be kept out.')
    return sorted(homes)


def _system_places():
    places = set(_SYSTEM_FOLDERS + (_RESOLVER_FOLDER,))
    places.update([os.path.realpath(place) for place in places])
    return sorted(places)


def _checked_folder(folder, label, homes, system_places):
    def refuse(why):
        raise LocalCheckBoundaryError(
            BOUNDARY_FOLDER_REFUSED, 'The ' + label + ' is refused: it ' + why + '.')

    if isinstance(folder, os.PathLike):
        folder = os.fspath(folder)
    if type(folder) is not str or not folder or '\0' in folder:
        refuse('is not a path')
    if not os.path.isabs(folder):
        refuse('is not an absolute path')
    path = folder.rstrip('/') or '/'
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        refuse('does not exist or cannot be reached')
    # A link anywhere in the path could show another folder than the one named.
    if stat.S_ISLNK(info.st_mode) or os.path.realpath(path) != path:
        refuse('is a link, or its path goes through a link or is not written plainly')
    if not stat.S_ISDIR(info.st_mode):
        refuse('is not a folder')
    if path == '/':
        refuse('is the root folder')
    if any(_within(home, path) for home in homes):
        refuse('is the home folder of the user or a folder above it')
    if any(_overlap(path, place) for place in system_places):
        refuse('lies in or above a folder of the system')
    if any(_overlap(path, live) for live in _LIVE_FOLDERS):
        refuse('lies in or above a folder with devices, programs or sockets of the system')
    if any(_within(shared, path) for shared in _SHARED_TEMPORARY_FOLDERS):
        refuse('holds the temporary files of others')
    return path


def _unfit_content(top):
    """Say why what lies in a tool folder makes it unfit, or None.

    Looks to the end and follows no link. It goes on into other file systems,
    because the mount shows what is mounted below too.
    """
    waiting = [top]
    while waiting:
        folder = waiting.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    mode = entry.stat(follow_symlinks=False).st_mode
                    if stat.S_ISDIR(mode):
                        waiting.append(entry.path)
                    elif not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                        return ('holds something other than files, folders and links, '
                                'such as a local socket, a named pipe or a device')
        except OSError as error:
            # Where the user may not enter, the check may not enter either.
            if (folder != top and error.errno == errno.EACCES and
                    not os.access(folder, os.X_OK)):
                continue
            return 'cannot be looked through to its end'
    return None


def boundary_words(copy, home, temporary, tool_folders=(), *, internet):
    """Return the words to put before the command of a check, as a list.

    ``copy``, ``home`` and ``temporary`` are the three private folders of the
    check; it starts in ``copy``. ``tool_folders`` is a list or tuple of
    folders that can only be read; each is looked through to its end, and one
    that holds a local socket, a pipe or a device is refused. ``internet`` is True or False. Raises
    ``LocalCheckBoundaryError`` when the place is not available or a folder is
    refused; then there are no words.
    """
    reason = unavailable_reason()
    if reason is not None:
        raise LocalCheckBoundaryError(BOUNDARY_NOT_AVAILABLE, reason)
    if type(internet) is not bool:
        raise LocalCheckBoundaryError(
            BOUNDARY_INPUT_INVALID, 'Whether internet is allowed must be True or False.')
    if type(tool_folders) not in (list, tuple):
        raise LocalCheckBoundaryError(
            BOUNDARY_INPUT_INVALID, 'The tool folders must be a list.')
    homes = _user_homes()
    system_places = _system_places()
    if any(user_home != '/' and _overlap(user_home, place)
           for user_home in homes for place in system_places):
        raise LocalCheckBoundaryError(
            BOUNDARY_NOT_AVAILABLE,
            'The home folder of the user lies in or above a folder of the system, '
            'so it cannot be kept out.')
    private = [_checked_folder(folder, label, homes, system_places)
               for folder, label in ((copy, 'copy of the project'),
                                     (home, 'home folder of the check'),
                                     (temporary, 'temporary folder of the check'))]
    tools = []
    for number, folder in enumerate(tool_folders, 1):
        label = 'tool folder number ' + str(number)
        path = _checked_folder(folder, label, homes, system_places)
        if any(_overlap(path, own) for own in private):
            raise LocalCheckBoundaryError(
                BOUNDARY_FOLDER_REFUSED,
                'The ' + label + ' is refused: it overlaps a folder of the check.')
        tools.append(path)
    for number, path in enumerate(tools, 1):
        why = _unfit_content(path)
        if why is not None:
            raise LocalCheckBoundaryError(
                BOUNDARY_FOLDER_REFUSED,
                'The tool folder number ' + str(number) + ' is refused: it ' + why + '.')

    words = [_BWRAP, *_FLAGS]
    if not internet:
        words.append('--unshare-net')
    words += ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp']
    for place in _SYSTEM_FOLDERS + _RESOLVER_FILES:
        words += ['--ro-bind-try', place, place]
    for path in tools:
        words += ['--ro-bind', path, path]
    for path in private:
        words += ['--bind', path, path]
    # Last: the empty root around the folders above cannot be written either.
    words += ['--remount-ro', '/', '--chdir', private[0], '--']
    return words


# One small program, run twice: outside, where every point must work, and
# under the words. It gets its orders on standard input, because the program
# it looks for is known by a mark on its command line. Each answer is 'works',
# 'refused' (only for an error that is a clear no) or 'unknown'.
_PROBE = r'''
import errno, json, os, socket, sys
spec = json.loads(sys.stdin.read())
ABSENT = (errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.EPERM, errno.EROFS)

def attempt(action, refusals=ABSENT):
    try:
        action()
    except OSError as error:
        return 'refused' if error.errno in refusals else 'unknown'
    return 'works'

def read():
    with open(spec['file'], 'rb') as handle:
        handle.read()

def change():
    with open(spec['file'], 'r+b') as handle:
        handle.write(b'changed')

def create(path):
    with open(path, 'xb') as handle:
        handle.write(spec['mark'].encode('ascii'))

def local_socket():
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(3)
    try:
        client.connect(spec['socket'])
    finally:
        client.close()

def loopback():
    socket.create_connection(('127.0.0.1', spec['port']), 3).close()

def same_home(home):
    try:
        info = os.stat(home[0])
    except OSError as error:
        return 'refused' if error.errno in ABSENT else 'unknown'
    return 'works' if [info.st_dev, info.st_ino] == home[1:] else 'refused'

def homes():
    answers = [same_home(home) for home in spec['homes']]
    for answer in ('works', 'unknown'):
        if answer in answers:
            return answer
    return 'refused'

def program():
    same = os.readlink('/proc/self/ns/pid') == spec['programs']
    found = own = False
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        own = own or int(name) == os.getpid()
        try:
            with open('/proc/' + name + '/cmdline', 'rb') as handle:
                found = found or spec['mark'].encode('ascii') in handle.read()
        except OSError:
            pass
    if spec['outside']:
        return 'works' if same and found else 'unknown'
    if same or found:
        return 'works'
    return 'refused' if own else 'unknown'

answers = {
    'copy': attempt(lambda: create(spec['copy_file'])),
    'read': attempt(read),
    'change': attempt(change),
    'create': attempt(lambda: create(spec['new_file'])),
    'home': homes(),
    'socket': attempt(local_socket),
    'loopback': attempt(loopback, (errno.ECONNREFUSED, errno.ENETUNREACH)),
}
try:
    answers['program'] = program()
except OSError:
    answers['program'] = 'unknown'
sys.stdout.write(json.dumps(answers))
'''

_REFUSED_POINTS = {
    'read': 'reading a file outside',
    'change': 'changing a file outside',
    'create': 'making a file outside',
    'home': 'seeing the home folder of the user',
    'socket': 'connecting to a local socket outside',
    'program': 'seeing a program that runs outside',
    'loopback': 'reaching a loopback server outside',
}
_POINTS = frozenset(_REFUSED_POINTS) | {'copy'}


def _judge(outside, inside, internet):
    """Turn the answers of the two runs into a ``BoundaryCheck``."""
    if outside is None or any(outside[point] != 'works' for point in _POINTS):
        return BoundaryCheck(False, (
            'The check of the contained place cannot tell: what it tries does '
            'not work outside either.'))
    if inside is None:
        return BoundaryCheck(False, (
            'The contained place could not be made, or gave no clear answer. '
            'Some systems do not let a normal user make one; llmtool changes '
            'no setting of the system.'))
    if inside['copy'] != 'works':
        return BoundaryCheck(False, 'Writing in the copy of the project does not work.')
    for point, words in _REFUSED_POINTS.items():
        if point == 'loopback' and internet:
            continue
        if inside[point] == 'works':
            return BoundaryCheck(False, 'The contained place does not refuse ' + words + '.')
        if inside[point] != 'refused':
            return BoundaryCheck(False, (
                'The check of the contained place cannot tell about ' + words + '.'))
    return BoundaryCheck(True, 'The contained place works and refuses what it must.')


def _run_probe(words, python, spec, environment):
    """Run the small program under ``words``; its answers, or None."""
    done = subprocess.run(
        [*words, python, '-I', '-S', '-c', _PROBE],
        input=json.dumps(spec).encode('ascii'), stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, env=environment, cwd='/',
        timeout=_PROBE_SECONDS, check=False)
    if done.returncode != 0:
        return None
    answers = json.loads(done.stdout.decode('ascii'))
    if type(answers) is not dict or set(answers) != _POINTS:
        return None
    return answers


def _system_python():
    for candidate in _PYTHONS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _outside_folder(shown):
    """Make a private folder that no folder of the check shows, or None."""
    for parent in (tempfile.gettempdir(), '/tmp'):
        parent = os.path.realpath(parent)
        if (len(os.fsencode(parent)) <= _MAX_OUTSIDE_PARENT and
                not any(_within(parent, folder) for folder in shown)):
            try:
                return tempfile.mkdtemp(prefix='llmtool-outside-', dir=parent)
            except OSError:
                continue
    return None


def _existing_homes():
    homes = []
    for home in _user_homes():
        try:
            info = os.stat(home)
        except OSError:
            continue
        homes.append([home, info.st_dev, info.st_ino])
    if not homes:
        # Nothing to see; the root folder outside stands in for it.
        info = os.stat('/')
        homes.append(['/', info.st_dev, info.st_ino])
    return homes


def _remove_file(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _file_text(path):
    try:
        with open(path, 'rb') as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def _try_out(words, python, outside, copy, environment, internet):
    mark = uuid.uuid4().hex
    outside_file = os.path.join(outside, 'file')
    new_file = os.path.join(outside, 'new')
    socket_path = os.path.join(outside, 's')
    copy_file = os.path.join(copy, '.llmtool-boundary-' + mark)
    with open(outside_file, 'xb') as handle:
        handle.write(b'outside')
    program = None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as local, \
                socket.socket(socket.AF_INET, socket.SOCK_STREAM) as loopback:
            local.bind(socket_path)
            local.listen(8)
            loopback.bind(('127.0.0.1', 0))
            loopback.listen(8)
            # Ends by itself when llmtool ends, because its input then closes.
            program = subprocess.Popen(
                [python, '-I', '-S', '-c', 'import sys; sys.stdin.read()', mark],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=environment, cwd='/')
            spec = {
                'mark': mark, 'file': outside_file, 'new_file': new_file,
                'copy_file': copy_file, 'socket': socket_path,
                'port': loopback.getsockname()[1], 'homes': _existing_homes(),
                'programs': os.readlink('/proc/self/ns/pid'), 'outside': True,
            }
            first = _run_probe([], python, spec, environment)
            _remove_file(copy_file)
            _remove_file(new_file)
            before = _file_text(outside_file)

            spec['outside'] = False
            second = _run_probe(words, python, spec, environment)
            # The things tried must still be there, or a no says nothing.
            if program.poll() is not None or not os.path.exists(socket_path):
                first = None
            # What the program says is held against what is seen from here.
            if second is not None:
                if _file_text(copy_file) != mark.encode('ascii'):
                    second['copy'] = 'unknown'
                if _file_text(new_file) is not None:
                    second['create'] = 'works'
                if _file_text(outside_file) != before:
                    second['change'] = 'works'
            return _judge(first, second, internet)
    finally:
        if program is not None:
            program.kill()
            program.communicate()
        _remove_file(copy_file)


def verify_boundary(copy, home, temporary, tool_folders=(), *, internet):
    """Try the contained place out; the answer is a ``BoundaryCheck``.

    Takes the same values as ``boundary_words`` and runs small programs under
    the same words. The answer is yes only when a write in the copy works and
    everything that must be refused is refused, although it works outside, and
    when the folders are still fit after the programs have run.
    Whatever goes wrong is a no, never an exception.
    """
    outside = None
    try:
        words = boundary_words(copy, home, temporary, tool_folders, internet=internet)
        python = _system_python()
        if python is None:
            return BoundaryCheck(False, (
                'The check of the contained place cannot tell: it needs a Python '
                'of the system, such as ' + _PYTHONS[0] + '.'))
        shown = [os.path.realpath(folder)
                 for folder in (copy, home, temporary, *tool_folders)]
        outside = _outside_folder(shown + _system_places())
        if outside is None:
            return BoundaryCheck(False, (
                'The check of the contained place cannot tell: it found no '
                'temporary folder outside to try.'))
        environment = {'PATH': '/usr/bin:/bin', 'HOME': os.fspath(home),
                       'TMPDIR': os.fspath(temporary)}
        answer = _try_out(words, python, outside, os.path.realpath(copy),
                          environment, internet)
        # Look at every folder once more; a refusal now is a no.
        boundary_words(copy, home, temporary, tool_folders, internet=internet)
        return answer
    except LocalCheckBoundaryError as refusal:
        return BoundaryCheck(False, str(refusal))
    except Exception:
        return BoundaryCheck(False, (
            'The check of the contained place cannot tell: it could not be '
            'run to its end.'))
    finally:
        if outside is not None:
            shutil.rmtree(outside, ignore_errors=True)

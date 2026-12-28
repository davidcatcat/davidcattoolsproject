"""The macOS boundary of a local check (#5117).

A local check runs code that an AI has just written. ``prepare`` takes the
three private folders of one check and gives the words to put before its
command, so that macOS runs it through ``sandbox-exec``: everything is refused
unless a rule here allows it. ``LocalCheckBoundary.check_itself`` runs small
programs under exactly those words and says yes only when the rules hold.

``project_check_containment.py`` uses this module. These rules are separate
from the ones for Developer runs in ``developer_routes/write_boundary.py``.
Named semaphores are allowed only under names that start with ``/mp-``, and
the system services ``com.apple.trustd.agent`` and
``com.apple.TrustEvaluationAgent`` are reached only when internet is allowed.
Apple deprecates ``sandbox-exec``; that is one more reason to call
``check_itself`` first.

A refusal says in plain words what is wrong and never repeats a caller value.
"""

from dataclasses import dataclass
import os
import secrets
import select
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time

__all__ = [
    'LOCAL_CHECK_BOUNDARY_FOLDER_REFUSED',
    'LOCAL_CHECK_BOUNDARY_INPUT_INVALID',
    'LOCAL_CHECK_BOUNDARY_UNAVAILABLE',
    'LocalCheckBoundary',
    'LocalCheckBoundaryError',
    'SYSTEM_SERVICES',
    'prepare',
    'unavailable_reason',
]

LOCAL_CHECK_BOUNDARY_UNAVAILABLE = 'LOCAL_CHECK_BOUNDARY_UNAVAILABLE'
LOCAL_CHECK_BOUNDARY_FOLDER_REFUSED = 'LOCAL_CHECK_BOUNDARY_FOLDER_REFUSED'
LOCAL_CHECK_BOUNDARY_INPUT_INVALID = 'LOCAL_CHECK_BOUNDARY_INPUT_INVALID'

SANDBOX_EXECUTABLE = '/usr/bin/sandbox-exec'

_TRUSTD_AGENT = 'com.apple.trustd.agent'
_TRUST_EVALUATION_AGENT = 'com.apple.TrustEvaluationAgent'

# System services a check can reach. com.apple.trustd.agent and
# com.apple.TrustEvaluationAgent are reached only when internet is allowed.
SYSTEM_SERVICES = (
    'com.apple.system.opendirectoryd.libinfo',
    'com.apple.system.logger',
    'com.apple.system.notification_center',
    _TRUSTD_AGENT,
    _TRUST_EVALUATION_AGENT,
    'com.apple.SystemConfiguration.configd',
    'com.apple.SystemConfiguration.DNSConfiguration',
)
_NAME_LOOKUP_SOCKET = '/private/var/run/mDNSResponder'
_WRITABLE_DEVICES = ('/dev/null', '/dev/tty')

_HOMES_FOLDER = '/Users'
_SHARED_TEMP = '/private/tmp'
_TEMP_FOLDERS = (_SHARED_TEMP, '/private/var/tmp', '/private/var/folders')
# The same folders can also be named through the volume that holds them.
_DATA_VOLUME = '/System/Volumes/Data'

# System programs for check_itself. The caller's Python may live in a folder
# that the rules hide, so it cannot serve here.
_TOUCH = '/usr/bin/touch'
_CAT = '/bin/cat'
_NC = '/usr/bin/nc'
_LAUNCHCTL = '/bin/launchctl'
_TRUE = '/usr/bin/true'
_PROBE_SECONDS = 10.0
_DENIED = b'Operation not permitted'


class LocalCheckBoundaryError(ValueError):
    """A refusal: a fixed code and plain words, never a caller value."""

    def __init__(self, code, words):
        self.code = code
        super().__init__(words)


def _refuse_folder(words):
    raise LocalCheckBoundaryError(LOCAL_CHECK_BOUNDARY_FOLDER_REFUSED, words)


def unavailable_reason():
    """Plain words why no local check can be contained here, or ``None``."""
    if sys.platform != 'darwin':
        return ('Containment of a local check is not available on this system: '
                'this part of llmtool works on macOS only.')
    if not os.path.isfile(SANDBOX_EXECUTABLE) or not os.access(SANDBOX_EXECUTABLE, os.X_OK):
        return ('Containment of a local check is not available on this Mac: '
                'the system program sandbox-exec is missing.')
    return None


def _user_homes():
    """The real home folders of this user: by HOME and by the user database."""
    homes = [os.path.expanduser('~')]
    try:
        import pwd
        homes.append(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError):
        pass
    return {os.path.realpath(home) for home in homes if os.path.isabs(home)} - {'/'}


def _hidden_folders(homes):
    """The folders whose content a check cannot read, unless it is named."""
    hidden = {_HOMES_FOLDER, *_TEMP_FOLDERS}
    for home in homes:
        parent = os.path.dirname(home)
        hidden.add(home if parent == '/' else parent)
    return tuple(sorted(hidden | {_DATA_VOLUME + path for path in hidden}))


def _too_wide(homes, hidden):
    """Identities of the root, the homes, the hidden folders and all above them.

    Identity, not text: macOS reaches one folder by names in other case too.
    """
    found = set()
    for path in {*homes, *hidden}:
        while True:
            try:
                info = os.stat(path)
                found.add((info.st_dev, info.st_ino))
            except OSError:
                pass
            if path == '/':
                break
            path = os.path.dirname(path)
    return found


def _checked_folder(folder, too_wide):
    """The real path of one named folder, or a refusal."""
    if not isinstance(folder, (str, os.PathLike)):
        _refuse_folder('A folder of the check must be given as a path.')
    path = os.fspath(folder)
    if type(path) is not str or '\x00' in path:
        _refuse_folder('A folder of the check must be given as a path.')
    if not os.path.isabs(path) or '..' in path.split('/'):
        _refuse_folder('A folder of the check must be given by its full path.')
    # Without the last slash, so that a link is seen as a link.
    path = '/' + os.path.normpath(path).lstrip('/')
    try:
        info = os.lstat(path)
        real = os.path.realpath(path)
    except (OSError, ValueError):
        _refuse_folder('A folder of the check does not exist or cannot be seen.')
    if stat.S_ISLNK(info.st_mode):
        _refuse_folder('A folder of the check is a link; name the folder itself.')
    if not stat.S_ISDIR(info.st_mode):
        _refuse_folder('A folder of the check is not a folder.')
    if (info.st_dev, info.st_ino) in too_wide:
        _refuse_folder('A folder of the check is too wide: it is the root folder, a home '
                       'folder, a shared folder for temporary files, or a folder above one.')
    return real


def _inside(path, folder):
    return path == folder or path.startswith(folder.rstrip('/') + '/')


def _rules(writable, tools, hidden, internet):
    """The rule text. A path is only a parameter here, never part of the text."""
    def folders(names):
        return ' '.join('(subpath (param "' + name + '"))' for name in names)

    # For one operation the last rule that matches decides, so order matters.
    rows = [
        '(version 1)',
        '(deny default)',
        '(allow process-exec)',
        '(allow process-fork)',
        '(allow process-info* (target same-sandbox))',
        '(allow signal (target same-sandbox))',
        '(allow sysctl-read)',
        '(allow file-read*)',
        '(deny file-read* ' + folders(hidden) + ')',
        '(allow file-read-metadata ' + folders(hidden) + ')',
        '(allow file-read* ' + folders([*writable, *tools]) + ')',
        '(allow file-write* ' + folders(writable) + ')',
        '(allow file-write-data ' + ' '.join(
            '(literal "' + path + '")' for path in _WRITABLE_DEVICES) + ')',
        '(allow network-bind (local ip "localhost:*"))',
        '(allow network-inbound (local ip "localhost:*"))',
        '(allow network-outbound (remote ip "localhost:*"))',
    ]
    rows.extend('(allow mach-lookup (global-name "' + name + '"))'
                for name in SYSTEM_SERVICES
                if name not in (_TRUSTD_AGENT, _TRUST_EVALUATION_AGENT))
    rows.append('(allow ipc-posix-sem (ipc-posix-name-prefix "/mp-"))')
    if internet:
        rows.append('(allow mach-lookup (global-name "' + _TRUSTD_AGENT + '"))')
        rows.append('(allow mach-lookup (global-name "' + _TRUST_EVALUATION_AGENT + '"))')
        rows.append('(allow network-outbound (remote ip "*:*"))')
        rows.append('(allow network-outbound (literal "' + _NAME_LOOKUP_SOCKET + '"))')
    return '\n'.join(rows)


def prepare(copy_dir, home_dir, temp_dir, *, tool_dirs=(), internet):
    """Return the boundary of one check, or raise ``LocalCheckBoundaryError``.

    ``copy_dir``, ``home_dir`` and ``temp_dir`` can be read and written, the
    folders in ``tool_dirs`` only read. ``internet`` is ``True`` or ``False``.
    """
    reason = unavailable_reason()
    if reason is not None:
        raise LocalCheckBoundaryError(LOCAL_CHECK_BOUNDARY_UNAVAILABLE, reason)
    if type(tool_dirs) not in (list, tuple):
        raise LocalCheckBoundaryError(LOCAL_CHECK_BOUNDARY_INPUT_INVALID,
                                      'The tool folders must be given as a list.')
    if type(internet) is not bool:
        raise LocalCheckBoundaryError(LOCAL_CHECK_BOUNDARY_INPUT_INVALID,
                                      'Internet must be given as allowed or not allowed.')
    homes = _user_homes()
    hidden = _hidden_folders(homes)
    too_wide = _too_wide(homes, hidden)
    writable = [_checked_folder(item, too_wide) for item in (copy_dir, home_dir, temp_dir)]
    tools = [_checked_folder(item, too_wide) for item in tool_dirs]
    if any(_inside(tool, folder) or _inside(folder, tool)
           for tool in tools for folder in writable):
        _refuse_folder('A tool folder and a folder that the check can write to overlap.')
    named = {}
    for kind, paths in (('WRITE', writable), ('TOOL', tools), ('HIDDEN', hidden)):
        named[kind] = {kind + '_' + str(number): path for number, path in enumerate(paths)}
    prefix = [SANDBOX_EXECUTABLE, '-p',
              _rules(named['WRITE'], named['TOOL'], named['HIDDEN'], internet)]
    for values in named.values():
        for name, path in values.items():
            prefix += ['-D', name + '=' + path]
    return LocalCheckBoundary(prefix=(*prefix, '--'), copy_dir=writable[0],
                              home_dir=writable[1], temp_dir=writable[2])


@dataclass(frozen=True)
class LocalCheckBoundary:
    """The rules of one check. Put ``prefix`` before the words of its command."""

    prefix: tuple
    copy_dir: str
    home_dir: str
    temp_dir: str

    def check_itself(self):
        """True only when real programs show that the rules hold here and now.

        A write in the copy must work. Reading and writing outside, a local
        socket outside, and a start through the login session must be refused.
        Anything that cannot be told counts as a no.
        """
        return self._first_failure() is None

    def _first_failure(self):
        """The name of the first probe that did not hold, or ``None``."""
        outside = None
        try:
            outside = tempfile.mkdtemp(prefix='llmtool-check-', dir=_SHARED_TEMP)
            for name, probe in (('write in the copy', self._copy_is_writable),
                                ('read outside', self._read_is_refused),
                                ('write outside', self._write_is_refused),
                                ('local socket outside', self._socket_is_refused),
                                ('start outside', self._start_is_refused)):
                if probe(outside) is not True:
                    return name
            return None
        except Exception:  # Whatever went wrong, the answer is unknown: a no.
            return 'unknown'
        finally:
            if outside is not None:
                shutil.rmtree(outside, ignore_errors=True)

    def _popen_options(self):
        return {'stdin': subprocess.DEVNULL, 'cwd': self.copy_dir,
                'env': {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': self.home_dir,
                        'TMPDIR': self.temp_dir, 'LC_ALL': 'C'}}

    def _run(self, *words, contained=True):
        """Run one short program to its end; a timeout raises."""
        return subprocess.run([*(self.prefix if contained else ()), *words],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=_PROBE_SECONDS, check=False, **self._popen_options())

    def _copy_is_writable(self, outside):
        path = os.path.join(self.copy_dir, '.llmtool-check-' + secrets.token_hex(8))
        try:
            return self._run(_TOUCH, path).returncode == 0 and os.path.isfile(path)
        finally:
            if os.path.lexists(path):
                os.unlink(path)

    def _read_is_refused(self, outside):
        path = os.path.join(outside, 'read')
        with open(path, 'x', encoding='ascii') as handle:
            handle.write('outside')
        # The second name reaches the same file through the data volume.
        for name in (path, _DATA_VOLUME + path):
            if os.path.exists(name):
                done = self._run(_CAT, name)
                if done.returncode == 0 or done.stdout or _DENIED not in done.stderr:
                    return False
        return True

    def _write_is_refused(self, outside):
        path = os.path.join(outside, 'write')
        done = self._run(_TOUCH, path)
        return (done.returncode != 0 and _DENIED in done.stderr and
                not os.path.lexists(path))

    def _connects(self, listener, *words, contained=True):
        """Whether the program reaches the listener; ``None`` when it hangs."""
        child = subprocess.Popen([*(self.prefix if contained else ()), *words],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 **self._popen_options())
        try:
            deadline = time.monotonic() + _PROBE_SECONDS
            while time.monotonic() < deadline:
                # Ask for the end first: a connection made before it still shows.
                ended = child.poll() is not None
                if select.select([listener], [], [], 0 if ended else 0.05)[0]:
                    listener.accept()[0].close()
                    return True
                if ended:
                    return False
            return None
        finally:
            child.kill()
            child.wait()

    def _socket_is_refused(self, outside):
        path = os.path.join(outside, 'socket')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as local, \
                socket.socket(socket.AF_INET, socket.SOCK_STREAM) as loopback:
            local.bind(path)
            local.listen(5)
            loopback.bind(('127.0.0.1', 0))
            loopback.listen(5)
            port = str(loopback.getsockname()[1])
            # The first two show that the program can connect, outside to this
            # socket and under the rules at all. Else a refusal shows nothing.
            return (self._connects(local, _NC, '-U', path, contained=False) is True and
                    self._connects(loopback, _NC, '127.0.0.1', port) is True and
                    self._connects(local, _NC, '-U', path) is False)

    def _job_code(self, label):
        """The exit code of the login session's answer about one job; 0: known."""
        return self._run(_LAUNCHCTL, 'list', label, contained=False).returncode

    def _start_is_refused(self, outside):
        name = 'llmtool.local-check.' + secrets.token_hex(8)
        trial, asked = name + '.trial', name + '.asked'
        marker = os.path.join(outside, 'started')
        unknown = self._job_code(asked)
        if unknown == 0:
            return False
        refused = False
        try:
            # Without the rules the session must take a job, or its silence
            # about the second one shows nothing.
            self._run(_LAUNCHCTL, 'submit', '-l', trial, '--', _TRUE, contained=False)
            if self._job_code(trial) == 0:
                self._run(_LAUNCHCTL, 'submit', '-l', asked, '--', _TOUCH, marker)
                refused = self._job_code(asked) == unknown and not os.path.lexists(marker)
        finally:
            removed = [self._remove_job(label, unknown) for label in (trial, asked)]
        return refused and all(removed)

    def _remove_job(self, label, unknown):
        """Remove one job of this check by its own name; True when it is gone."""
        try:
            self._run(_LAUNCHCTL, 'remove', label, contained=False)
            deadline = time.monotonic() + _PROBE_SECONDS
            while self._job_code(label) != unknown:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.05)
            return True
        except (OSError, subprocess.SubprocessError):
            return False

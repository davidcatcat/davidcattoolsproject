"""Preparation and execution of one local self-development check (#3560 S2).

``remote_test_local._run_local`` runs exact-head local tests through
``run_selfdev_local_check`` (with ``remote_test_local._local_tree`` using
``_git_program`` and ``_git``), and ``project_check_step.run_project_local_check``
runs a project's declared local check through ``run_exported_local_check``.
Given a repository and the exact commit to test, it:

- refuses a commit that does not resolve, or that resolves to another commit,
  and a working tree with uncommitted or untracked changes, before anything is
  created;
- exports exactly that commit (``git archive`` of the commit, never a copy of a
  working tree or a checkout) into a fresh temporary directory that is outside
  the repository and every worktree of it, and verifies the exported files
  against the commit's tree;
- runs one check there through ``local_check_runner.run_local_check`` with an
  environment built only from an explicit allowlist and a temporary home
  directory;
- removes everything it created on every exit path.

One check runs at a time: a second run while one is active refuses. The
limit holds inside one process and, through a lock on the temporary parent
directory, across processes that use the same temporary parent.

The temporary home and the scrubbed environment are not a security sandbox.
The check runs as the calling user, and same-user code may still read every
file that user can read. They narrow what a check sees by default; they do not
contain it.

Every refusal carries one of this module's fixed codes and never echoes a
caller value. No other exception leaves ``run_selfdev_local_check``.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import fcntl
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading

from . import local_check_runner

__all__ = [
    'ALLOWED_ENV_NAMES',
    'BACKEND_LOCAL',
    'SELFDEV_LOCAL_BUSY',
    'SELFDEV_LOCAL_CLEANUP_FAILED',
    'SELFDEV_LOCAL_COMMIT_MISMATCH',
    'SELFDEV_LOCAL_COMMIT_UNRESOLVED',
    'SELFDEV_LOCAL_ENV_NOT_ALLOWED',
    'SELFDEV_LOCAL_EXPORT_FAILED',
    'SELFDEV_LOCAL_INPUT_INVALID',
    'SELFDEV_LOCAL_INTERNAL',
    'SELFDEV_LOCAL_REPOSITORY_INVALID',
    'SELFDEV_LOCAL_RUNNER_FAILED',
    'SELFDEV_LOCAL_RUNNER_REFUSED',
    'SELFDEV_LOCAL_TEMP_PLACE_INVALID',
    'SELFDEV_LOCAL_TREE_DIRTY',
    'SelfdevLocalCheckError',
    'SelfdevLocalCheckResult',
    'run_exported_local_check',
    'run_selfdev_local_check',
]

BACKEND_LOCAL = 'local'

SELFDEV_LOCAL_INPUT_INVALID = 'SELFDEV_LOCAL_INPUT_INVALID'
SELFDEV_LOCAL_REPOSITORY_INVALID = 'SELFDEV_LOCAL_REPOSITORY_INVALID'
SELFDEV_LOCAL_COMMIT_UNRESOLVED = 'SELFDEV_LOCAL_COMMIT_UNRESOLVED'
SELFDEV_LOCAL_COMMIT_MISMATCH = 'SELFDEV_LOCAL_COMMIT_MISMATCH'
SELFDEV_LOCAL_TREE_DIRTY = 'SELFDEV_LOCAL_TREE_DIRTY'
SELFDEV_LOCAL_ENV_NOT_ALLOWED = 'SELFDEV_LOCAL_ENV_NOT_ALLOWED'
SELFDEV_LOCAL_BUSY = 'SELFDEV_LOCAL_BUSY'
SELFDEV_LOCAL_TEMP_PLACE_INVALID = 'SELFDEV_LOCAL_TEMP_PLACE_INVALID'
SELFDEV_LOCAL_EXPORT_FAILED = 'SELFDEV_LOCAL_EXPORT_FAILED'
SELFDEV_LOCAL_RUNNER_REFUSED = 'SELFDEV_LOCAL_RUNNER_REFUSED'
SELFDEV_LOCAL_RUNNER_FAILED = 'SELFDEV_LOCAL_RUNNER_FAILED'
SELFDEV_LOCAL_CLEANUP_FAILED = 'SELFDEV_LOCAL_CLEANUP_FAILED'
SELFDEV_LOCAL_INTERNAL = 'SELFDEV_LOCAL_INTERNAL'

_REFUSAL_CODES = frozenset((
    SELFDEV_LOCAL_INPUT_INVALID,
    SELFDEV_LOCAL_REPOSITORY_INVALID,
    SELFDEV_LOCAL_COMMIT_UNRESOLVED,
    SELFDEV_LOCAL_COMMIT_MISMATCH,
    SELFDEV_LOCAL_TREE_DIRTY,
    SELFDEV_LOCAL_ENV_NOT_ALLOWED,
    SELFDEV_LOCAL_BUSY,
    SELFDEV_LOCAL_TEMP_PLACE_INVALID,
    SELFDEV_LOCAL_EXPORT_FAILED,
    SELFDEV_LOCAL_RUNNER_REFUSED,
    SELFDEV_LOCAL_RUNNER_FAILED,
    SELFDEV_LOCAL_CLEANUP_FAILED,
    SELFDEV_LOCAL_INTERNAL,
))

# The names a caller may pass. Everything else the check sees is set here:
# the search path, the home directory and the temporary directory.
ALLOWED_ENV_NAMES = frozenset((
    'CI',
    'LANG',
    'LC_ALL',
    'LC_CTYPE',
    'NO_COLOR',
    'PYTHONDONTWRITEBYTECODE',
    'PYTHONHASHSEED',
    'PYTHONIOENCODING',
    'PYTHONUNBUFFERED',
    'TERM',
    'TZ',
))

_SEARCH_PATH = os.pathsep.join(('/usr/bin', '/bin', '/usr/sbin', '/sbin'))
_GIT_TIMEOUT_SECONDS = 60.0
_ARCHIVE_TIMEOUT_SECONDS = 600.0
_MAX_GIT_OUTPUT_BYTES = 64 * 1024 * 1024
_COMMIT_ID = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})\Z')
_COPY_CHUNK = 1024 * 1024

_ACTIVE = threading.Lock()


class SelfdevLocalCheckError(ValueError):
    """A refusal with one fixed code; it never carries a caller value."""

    def __init__(self, code):
        if type(code) is not str or code not in _REFUSAL_CODES:
            code = SELFDEV_LOCAL_INTERNAL
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class SelfdevLocalCheckResult:
    """The outcome of one local self-development check."""

    backend: str
    commit: str
    outcome: local_check_runner.LocalCheckResult

    @property
    def passed(self):
        return (self.outcome.status == local_check_runner.STATUS_EXITED and
                self.outcome.exit_code == 0)


def _refuse(code):
    raise SelfdevLocalCheckError(code)


def _checked_run_inputs(commit, argv, timeout_seconds, max_output_bytes, env):
    if type(commit) is not str or _COMMIT_ID.match(commit) is None:
        _refuse(SELFDEV_LOCAL_INPUT_INVALID)
    if type(argv) not in (list, tuple) or not argv:
        _refuse(SELFDEV_LOCAL_INPUT_INVALID)
    for item in argv:
        if type(item) is not str or not item or '\x00' in item:
            _refuse(SELFDEV_LOCAL_INPUT_INVALID)
    if (type(timeout_seconds) not in (int, float) or
            not 0 < timeout_seconds <= local_check_runner.MAX_TIMEOUT_SECONDS):
        _refuse(SELFDEV_LOCAL_INPUT_INVALID)
    if (type(max_output_bytes) is not int or
            not 0 <= max_output_bytes <= local_check_runner.MAX_OUTPUT_BYTES):
        _refuse(SELFDEV_LOCAL_INPUT_INVALID)
    if env is None:
        return {}
    if not isinstance(env, Mapping):
        _refuse(SELFDEV_LOCAL_INPUT_INVALID)
    checked = {}
    for name, value in env.items():
        if (type(name) is not str or not name or '=' in name or '\x00' in name or
                type(value) is not str or '\x00' in value):
            _refuse(SELFDEV_LOCAL_INPUT_INVALID)
        checked[name] = value
    # Shape first, then the allowlist, so a malformed mapping is never
    # reported as a disallowed name.
    if any(name not in ALLOWED_ENV_NAMES for name in checked):
        _refuse(SELFDEV_LOCAL_ENV_NOT_ALLOWED)
    return checked


def _checked_inputs(repository, commit, argv, timeout_seconds, max_output_bytes, env):
    if (type(repository) is not str or not repository or '\x00' in repository or
            not os.path.isabs(repository)):
        _refuse(SELFDEV_LOCAL_INPUT_INVALID)
    return _checked_run_inputs(commit, argv, timeout_seconds, max_output_bytes, env)


def _git_environment():
    """The environment of this module's own git calls: nothing inherited."""
    return {
        'PATH': _SEARCH_PATH,
        'HOME': os.devnull,
        'GIT_CONFIG_GLOBAL': os.devnull,
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_OPTIONAL_LOCKS': '0',
        'GIT_TERMINAL_PROMPT': '0',
        'LC_ALL': 'C',
    }


def _git_program():
    program = shutil.which('git', path=_SEARCH_PATH)
    if program is None:
        _refuse(SELFDEV_LOCAL_REPOSITORY_INVALID)
    return program


def _git(program, repository, *arguments, timeout=_GIT_TIMEOUT_SECONDS):
    """Run one read-only git command; return (exit code, stdout bytes)."""
    try:
        done = subprocess.run(
            (program, '-C', repository) + arguments,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=_git_environment(), timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None, b''
    if len(done.stdout) > _MAX_GIT_OUTPUT_BYTES:
        return None, b''
    return done.returncode, done.stdout


def _checked_repository(program, repository):
    """The real path of the work tree whose top level is ``repository``."""
    real = os.path.realpath(repository)
    if not os.path.isdir(real):
        _refuse(SELFDEV_LOCAL_REPOSITORY_INVALID)
    code, out = _git(program, real, 'rev-parse', '--show-toplevel')
    if code != 0:
        _refuse(SELFDEV_LOCAL_REPOSITORY_INVALID)
    try:
        top = os.path.realpath(os.fsdecode(out.rstrip(b'\n')))
    except (ValueError, OSError):
        _refuse(SELFDEV_LOCAL_REPOSITORY_INVALID)
    if top != real:
        _refuse(SELFDEV_LOCAL_REPOSITORY_INVALID)
    return real


def _check_commit(program, repository, commit):
    code, out = _git(program, repository, 'rev-parse', '--verify', '--quiet',
                     commit + '^{commit}')
    if code != 0:
        _refuse(SELFDEV_LOCAL_COMMIT_UNRESOLVED)
    if out.strip() != commit.encode('ascii'):
        _refuse(SELFDEV_LOCAL_COMMIT_MISMATCH)


def _check_clean(program, repository):
    code, out = _git(program, repository, 'status', '--porcelain=v1', '-z',
                     '--untracked-files=all')
    if code != 0:
        _refuse(SELFDEV_LOCAL_REPOSITORY_INVALID)
    if out:
        _refuse(SELFDEV_LOCAL_TREE_DIRTY)


def _worktree_roots(program, repository):
    code, out = _git(program, repository, 'worktree', 'list', '--porcelain', '-z')
    if code != 0:
        _refuse(SELFDEV_LOCAL_REPOSITORY_INVALID)
    roots = {repository}
    for field in out.split(b'\0'):
        if field.startswith(b'worktree '):
            try:
                roots.add(os.path.realpath(os.fsdecode(field[len(b'worktree '):])))
            except (ValueError, OSError):
                _refuse(SELFDEV_LOCAL_REPOSITORY_INVALID)
    return roots


def _inside(path, root):
    try:
        return os.path.commonpath((path, root)) == root
    except ValueError:
        return False


def _checked_temp_parent(temp_parent, roots):
    """A real, existing directory for the temporary tree, outside every root."""
    if temp_parent is None:
        temp_parent = tempfile.gettempdir()
    if (type(temp_parent) is not str or not temp_parent or '\x00' in temp_parent or
            not os.path.isabs(temp_parent)):
        _refuse(SELFDEV_LOCAL_INPUT_INVALID)
    real = os.path.realpath(temp_parent)
    if not os.path.isdir(real):
        _refuse(SELFDEV_LOCAL_TEMP_PLACE_INVALID)
    if any(_inside(real, root) for root in roots):
        _refuse(SELFDEV_LOCAL_TEMP_PLACE_INVALID)
    return real


class _CrossProcessLock:
    """One run at a time across processes, without creating a file.

    The lock is a non-blocking flock on the temporary parent directory itself,
    held for the length of the run and dropped when its descriptor closes.
    """

    def __init__(self, directory):
        self._directory = directory
        self._fd = None

    def acquire(self):
        flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_CLOEXEC', 0)
        try:
            fd = os.open(self._directory, flags)
        except OSError:
            _refuse(SELFDEV_LOCAL_BUSY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            _refuse(SELFDEV_LOCAL_BUSY)
        self._fd = fd

    def release(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


def _tree_entries(program, repository, commit):
    """The commit's tree as {path bytes: (mode, object id)}; submodules left out."""
    code, out = _git(program, repository, 'ls-tree', '-r', '-z', '--full-tree', commit)
    if code != 0:
        _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
    entries = {}
    for record in out.split(b'\0'):
        if not record:
            continue
        head, tab, name = record.partition(b'\t')
        parts = head.split(b' ')
        if not tab or len(parts) != 3 or not name:
            _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
        mode, kind, object_id = parts
        if kind == b'commit':
            continue
        if kind != b'blob' or mode not in (b'100644', b'100755', b'120000'):
            _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
        entries[name] = (mode, object_id.decode('ascii'))
    return entries


def _write_archive(program, repository, commit, archive_path):
    try:
        with open(archive_path, 'xb') as handle:
            done = subprocess.run(
                (program, '-C', repository, 'archive', '--format=tar', commit),
                stdin=subprocess.DEVNULL, stdout=handle, stderr=subprocess.DEVNULL,
                env=_git_environment(), timeout=_ARCHIVE_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
    if done.returncode != 0:
        _refuse(SELFDEV_LOCAL_EXPORT_FAILED)


def _member_target(tree_dir, name):
    """The path inside tree_dir for one archive member name, or a refusal."""
    parts = name.split('/')
    while parts and parts[-1] == '':
        parts.pop()
    if (not parts or name.startswith('/') or '\x00' in name or
            any(part in ('', '.', '..') for part in parts)):
        _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
    target = os.path.join(tree_dir, *parts)
    # A parent that is a link would let a later member write outside the tree.
    if os.path.realpath(os.path.dirname(target)) != os.path.dirname(target):
        _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
    return target


def _unpack_archive(archive_path, tree_dir):
    try:
        with tarfile.open(archive_path, mode='r:') as archive:
            for member in archive:
                target = _member_target(tree_dir, member.name)
                if member.isdir():
                    os.makedirs(target, mode=0o700, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
                if os.path.realpath(os.path.dirname(target)) != os.path.dirname(target):
                    _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
                if member.issym():
                    os.symlink(member.linkname, target)
                elif member.isreg():
                    source = archive.extractfile(member)
                    if source is None:
                        _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
                    mode = 0o700 if member.mode & 0o100 else 0o600
                    with source, open(target, 'xb') as handle:
                        shutil.copyfileobj(source, handle, _COPY_CHUNK)
                    os.chmod(target, mode)
                else:
                    _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
    except (OSError, tarfile.TarError, ValueError):
        _refuse(SELFDEV_LOCAL_EXPORT_FAILED)


def _blob_id(path, mode, hex_length):
    """The git object id of the exported file at path."""
    hasher = hashlib.sha1() if hex_length == 40 else hashlib.sha256()  # noqa: S324
    if mode == b'120000':
        data = os.fsencode(os.readlink(path))
        hasher.update(b'blob %d\0' % len(data))
        hasher.update(data)
        return hasher.hexdigest()
    hasher.update(b'blob %d\0' % os.lstat(path).st_size)
    with open(path, 'rb') as handle:
        while True:
            chunk = handle.read(_COPY_CHUNK)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _verify_export(tree_dir, entries):
    """Refuse unless tree_dir holds exactly the commit's files, by content."""
    found = set()
    try:
        for directory, names, files in os.walk(tree_dir):
            for name in files:
                relative = os.path.relpath(os.path.join(directory, name), tree_dir)
                found.add(os.fsencode(relative).replace(os.fsencode(os.sep), b'/'))
            for name in names:
                if os.path.islink(os.path.join(directory, name)):
                    relative = os.path.relpath(os.path.join(directory, name), tree_dir)
                    found.add(os.fsencode(relative).replace(os.fsencode(os.sep), b'/'))
        if found != set(entries):
            _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
        for name, (mode, object_id) in entries.items():
            path = os.path.join(os.fsencode(tree_dir), *name.split(b'/'))
            info = os.lstat(path)
            is_link = stat.S_ISLNK(info.st_mode)
            if is_link != (mode == b'120000') or not (is_link or stat.S_ISREG(info.st_mode)):
                _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
            if not is_link and bool(info.st_mode & 0o100) != (mode == b'100755'):
                _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
            if _blob_id(path, mode, len(object_id)) != object_id:
                _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
    except OSError:
        _refuse(SELFDEV_LOCAL_EXPORT_FAILED)


def _check_environment(caller_env, home_dir, scratch_dir):
    environment = dict(caller_env)
    environment['PATH'] = _SEARCH_PATH
    environment['HOME'] = home_dir
    environment['TMPDIR'] = scratch_dir
    return environment


def _open_and_retry(function, path):
    """A read-only directory left by a check is opened once, then retried."""
    try:
        os.chmod(os.path.dirname(path), 0o700)
        os.chmod(path, 0o700)
    except OSError:
        pass
    function(path)


def _remove_tree(path):
    """Remove path; True when nothing is left."""
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=lambda function, target, _error: _open_and_retry(
                function, target))
        else:
            shutil.rmtree(path, onerror=lambda function, target, _error: _open_and_retry(
                function, target))
    except OSError:
        pass
    return not os.path.lexists(path)


def _run_in_copy(commit, argv, export, timeout_seconds, max_output_bytes,
                 caller_env, runner, temp_parent, forbidden_roots):
    parent = _checked_temp_parent(temp_parent, forbidden_roots)
    if not _ACTIVE.acquire(blocking=False):
        _refuse(SELFDEV_LOCAL_BUSY)
    process_lock = _CrossProcessLock(parent)
    base = None
    try:
        process_lock.acquire()
        try:
            base = tempfile.mkdtemp(prefix='llmtool-selfdev-local-', dir=parent)
            tree_dir = os.path.join(base, 'tree')
            home_dir = os.path.join(base, 'home')
            scratch_dir = os.path.join(base, 'tmp')
            for directory in (tree_dir, home_dir, scratch_dir):
                os.mkdir(directory, 0o700)
        except OSError:
            _refuse(SELFDEV_LOCAL_EXPORT_FAILED)
        export(tree_dir)
        try:
            outcome = runner(list(argv), tree_dir, timeout_seconds, max_output_bytes,
                             _check_environment(caller_env, home_dir, scratch_dir))
        except local_check_runner.LocalCheckError:
            _refuse(SELFDEV_LOCAL_RUNNER_REFUSED)
        except Exception:
            _refuse(SELFDEV_LOCAL_RUNNER_FAILED)
        if type(outcome) is not local_check_runner.LocalCheckResult:
            _refuse(SELFDEV_LOCAL_RUNNER_FAILED)
        result = SelfdevLocalCheckResult(backend=BACKEND_LOCAL, commit=commit, outcome=outcome)
    finally:
        removed = base is None or _remove_tree(base)
        process_lock.release()
        _ACTIVE.release()
        if not removed:
            # Left-over files are reported even when another refusal is on its
            # way out: the caller must know the directory still exists.
            raise SelfdevLocalCheckError(SELFDEV_LOCAL_CLEANUP_FAILED) from None
    return result


def _run(repository, commit, argv, timeout_seconds, max_output_bytes, env, runner,
         temp_parent):
    caller_env = _checked_inputs(
        repository, commit, argv, timeout_seconds, max_output_bytes, env)
    if runner is None:
        runner = local_check_runner.run_local_check
    elif not callable(runner):
        _refuse(SELFDEV_LOCAL_INPUT_INVALID)
    program = _git_program()
    root = _checked_repository(program, repository)
    _check_commit(program, root, commit)
    _check_clean(program, root)
    roots = _worktree_roots(program, root)

    def export(tree_dir):
        archive_path = os.path.join(os.path.dirname(tree_dir), 'export.tar')
        _write_archive(program, root, commit, archive_path)
        _unpack_archive(archive_path, tree_dir)
        _verify_export(tree_dir, _tree_entries(program, root, commit))
        try:
            os.unlink(archive_path)
        except OSError:
            _refuse(SELFDEV_LOCAL_EXPORT_FAILED)

    return _run_in_copy(
        commit, argv, export, timeout_seconds, max_output_bytes, caller_env,
        runner, temp_parent, roots)


def run_exported_local_check(commit, argv, export, *, timeout_seconds,
                             max_output_bytes, env=None, runner=None,
                             temp_parent=None):
    """Run one check on an already-exported copy supplied by ``export``.

    ``commit`` is a full lower-case hexadecimal commit id. ``argv`` is the
    check command. ``export`` is a callable taking the empty target directory
    path and populating it with the verified export. ``env``, ``runner`` and
    ``temp_parent`` behave as in ``run_selfdev_local_check``.
    """
    try:
        caller_env = _checked_run_inputs(
            commit, argv, timeout_seconds, max_output_bytes, env)
        if not callable(export):
            _refuse(SELFDEV_LOCAL_INPUT_INVALID)
        if runner is None:
            runner = local_check_runner.run_local_check
        elif not callable(runner):
            _refuse(SELFDEV_LOCAL_INPUT_INVALID)
        return _run_in_copy(
            commit, argv, export, timeout_seconds, max_output_bytes,
            caller_env, runner, temp_parent, ())
    except SelfdevLocalCheckError as refusal:
        raise SelfdevLocalCheckError(refusal.code) from None
    except Exception:
        raise SelfdevLocalCheckError(SELFDEV_LOCAL_INTERNAL) from None


def run_selfdev_local_check(repository, commit, argv, *, timeout_seconds,
                            max_output_bytes, env=None, runner=None, temp_parent=None):
    """Run one check on an exact commit of ``repository``; see the module text.

    ``repository`` is the absolute top-level path of a work tree. ``commit``
    is a full lower-case hexadecimal commit id. ``argv`` is the check command.
    ``env`` may hold only names in ``ALLOWED_ENV_NAMES``. ``runner`` replaces
    ``local_check_runner.run_local_check`` and ``temp_parent`` the system
    temporary directory; both exist for tests and later wiring.

    Returns a ``SelfdevLocalCheckResult``. A check that fails or times out is a
    result, not a refusal. Raises only ``SelfdevLocalCheckError``.
    """
    try:
        return _run(repository, commit, argv, timeout_seconds, max_output_bytes, env,
                    runner, temp_parent)
    except SelfdevLocalCheckError as refusal:
        # The class limits its code to this module's fixed set.
        raise SelfdevLocalCheckError(refusal.code) from None
    except Exception:
        raise SelfdevLocalCheckError(SELFDEV_LOCAL_INTERNAL) from None

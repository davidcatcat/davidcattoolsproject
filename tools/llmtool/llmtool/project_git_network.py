"""Network leg of the protected project Git runner (#2793 piece 2).

Implements design note ``docs/design/project-publish-git-2793.md`` §3 (how a
remote is reached) with three network operations:

- ``read_remote_head``: the head of one branch at the remote (``ls-remote``);
- ``fetch_commit``: one exact commit into the project's object directory;
- ``push_commit``: one exact commit to one branch, never forced.

The separate local export borrows only the objects and never signs in.
Each network operation takes the registered worktree root and Git common directory, the
project's slug and registered origin list, and a commit or branch name, all as
arguments. In order, and before any process starts, the inputs are checked:
the address is built only from the validated slug in its HTTPS form, covered
by the registration (a project registered with the SSH form only is reached
through the HTTPS form of the same slug); the branch passes piece 1's rule;
the commit is 40 lower-case hexadecimal digits. Then:

1. piece 1's binding, tree and settings checks pass for the worktree
   (``project_git_runner.check_project_worktree``);
2. the signed-in GitHub identity is checked as the publish path on main checks
   it before a remote command (``ai_github_exec.verified_ai_env``);
3. a private bare repository, readable by this user only, is created for the
   call; the project's object directory is reached only through the
   registered common directory (``<common>/objects``), as alternates for the
   push and as the object directory for the fetch, never as an answer of Git
   in the worktree;
4. the settings in effect in the private repository are read with the same
   environment and switches and must be exactly the expected set;
5. the one network command runs there with the explicit address. No remote
   name is passed, so no ``remote.*`` or ``url.*`` setting is consulted, and
   the project's settings are not visible.

Every process is piece 1's: ``/usr/bin/git``, the environment built from
nothing with ``GIT_ALLOW_PROTOCOL=https``, the switches with
``protocol.allow=never`` and ``protocol.https.allow=always``, so a local path,
a file address, a program transport and SSH are refused by Git before any
program starts. Added for the network only: ``GH_CONFIG_DIR`` of llmtool's AI
sign-in, ``GIT_DIR`` and the object variable of the private repository, and on
the command line ``http.followRedirects=false`` and the credential helper.

The helper is ``gh auth git-credential``, named by the absolute path of the
``gh`` program that the identity check found on llmtool's own search path
(the ``PATH`` of the verified environment, which comes from llmtool's process
and never from the project). Git's own search path stays piece 1's
``/usr/bin:/bin``; it is not widened. A ``gh`` path with any character outside
a small safe set refuses, so the helper text never needs quoting.

Limits: a network command carries main's limit for it (``NETWORK_TIMEOUT``,
the ``timeout=30`` of ``task_advance._publish_run_git``) and no other value.
No proxy variable is passed, so a machine that reaches GitHub only through a
proxy is not served. The fetch has no local refs to offer the remote, so it may
download more than the missing objects. A writer acting in the worktree
between the checks and the command is not excluded (D6 one-writer rule).

No text of Git's error output is kept or returned. A failed push reports only
the cause word (and, for ``REMOTE_REJECTED``, the reason word) that the
publish path on main derives (``task_advance._publish_push_cause``).
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from types import SimpleNamespace

from . import ai_github_exec
from . import project_context
from . import project_git_runner as _runner
from . import selfdev_local_check as _local
from .origin_url_check import verify_origin_urls
from .project_git_runner import ProjectGitError, valid_branch_name
from .trust import TrustError

ADDRESS_REFUSED = 'PROJECT_GIT_ADDRESS_REFUSED'
IDENTITY_REFUSED = 'PROJECT_GIT_IDENTITY_REFUSED'
HELPER_UNAVAILABLE = 'PROJECT_GIT_HELPER_UNAVAILABLE'
PRIVATE_REPOSITORY_FAILED = 'PROJECT_GIT_PRIVATE_REPOSITORY_FAILED'
REMOTE_ANSWER_INVALID = 'PROJECT_GIT_REMOTE_ANSWER_INVALID'
PUSH_FAILED = 'PROJECT_GIT_PUSH_FAILED'
EXPORT_FAILED = 'PROJECT_GIT_EXPORT_FAILED'

# task_advance._publish_run_git runs push, fetch and ls-remote with timeout=30.
NETWORK_TIMEOUT = 30
# Command-scope settings added for the network, after piece 1's switches.
NETWORK_SETTINGS = (('http.followRedirects', 'false'),)
PRIVATE_CONFIG = '[core]\n\trepositoryformatversion = 0\n\tbare = true\n'
_PRIVATE_LOCAL = (('local', 'core.repositoryformatversion', '0'),
                  ('local', 'core.bare', 'true'))
_PRIVATE_HEAD = 'ref: refs/heads/llmtool-network\n'
_COMMIT = re.compile(r'[0-9a-f]{40}\Z')
_SAFE_PROGRAM = re.compile(r'/[A-Za-z0-9._/+-]{1,1023}\Z')
_REMOTE_LIMIT = 64 * 1024


class PushRefused(ProjectGitError):
    """A failed push: ``PROJECT_GIT_PUSH_FAILED`` with main's cause words only."""

    def __init__(self, cause, reason=None, exit_status=None):
        super().__init__(PUSH_FAILED, exit_status=exit_status)
        self.cause = cause
        self.reason = reason


def _stop(code, **details):
    raise ProjectGitError(code, **details) from None


def registered_address(slug, allowed_origins):
    """Return the HTTPS address of ``slug`` if the registration covers it.

    No process starts. The slug and the origin list must pass the project
    context's own checks for that slug; the HTTPS form is used when it is
    registered, and also when only the SSH form of the same slug is.
    """
    if type(allowed_origins) not in (list, tuple):
        _stop(ADDRESS_REFUSED)
    try:
        project_context._validate_slug(slug)
        project_context._validate_origins(list(allowed_origins), slug)
    except project_context.ProjectContextError:
        _stop(ADDRESS_REFUSED)
    address = f'https://github.com/{slug}.git'
    ssh_form = f'git@github.com:{slug}.git'
    if address in allowed_origins:
        try:
            verify_origin_urls([address], [address], list(allowed_origins))
        except TrustError:
            _stop(ADDRESS_REFUSED)
    elif ssh_form not in allowed_origins:
        _stop(ADDRESS_REFUSED)
    return address


def _check_commit(commit):
    if type(commit) is not str or _COMMIT.fullmatch(commit) is None or commit == '0' * 40:
        _stop(_runner.INPUT_INVALID)


def _check_branch(branch):
    if not valid_branch_name(branch) or branch == 'HEAD':
        _stop(_runner.INPUT_INVALID)


def _check_paths(root, common_dir):
    if not _runner._absolute_real(root) or not _runner._absolute_real(common_dir):
        _stop(_runner.INPUT_INVALID)


def _project_objects(common_dir):
    """The registered common directory's object directory, never Git's answer."""
    objects = os.path.join(common_dir, 'objects')
    try:
        mode = os.lstat(objects).st_mode
    except OSError:
        _stop(_runner.TREE_REFUSED)
    if not stat.S_ISDIR(mode) or os.path.realpath(objects) != objects:
        _stop(_runner.TREE_REFUSED)
    return objects


def _signed_in():
    """Check the AI sign-in as main does; return (GH_CONFIG_DIR, gh program)."""
    try:
        verified = ai_github_exec.verified_ai_env()
    except ai_github_exec.AiIdentityError:
        _stop(IDENTITY_REFUSED)
    config_dir = verified.get('GH_CONFIG_DIR')
    search = verified.get('PATH')
    if (type(config_dir) is not str or not os.path.isabs(config_dir) or
            '\0' in config_dir or '\n' in config_dir):
        _stop(IDENTITY_REFUSED)
    program = shutil.which('gh', path=search) if type(search) is str else None
    if program is None:
        _stop(HELPER_UNAVAILABLE)
    program = os.path.realpath(program)
    if (_SAFE_PROGRAM.fullmatch(program) is None or not os.path.isfile(program) or
            not os.access(program, os.X_OK)):
        _stop(HELPER_UNAVAILABLE)
    return config_dir, program


def network_switches(program):
    """Command-scope settings after piece 1's: no redirect, llmtool's helper only."""
    settings = (*NETWORK_SETTINGS, ('credential.helper', ''),
                ('credential.helper', f'!{program} auth git-credential'))
    return settings, tuple(item for key, value in settings
                           for item in ('-c', f'{key}={value}'))


@contextlib.contextmanager
def _private_repository(*, parent=None):
    """A bare repository for one call, mode 0700, removed afterwards."""
    try:
        made = tempfile.mkdtemp(prefix='llmtool-project-git-', dir=parent)
    except OSError:
        _stop(PRIVATE_REPOSITORY_FAILED)
    try:
        try:
            private = os.path.realpath(made)
            info = os.lstat(private)
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or
                    stat.S_IMODE(info.st_mode) != 0o700):
                _stop(PRIVATE_REPOSITORY_FAILED)
            os.mkdir(os.path.join(private, 'objects'), 0o700)
            os.mkdir(os.path.join(private, 'refs'), 0o700)
            for name, text in (('HEAD', _PRIVATE_HEAD), ('config', PRIVATE_CONFIG)):
                fd = os.open(os.path.join(private, name),
                             os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, 'w', encoding='ascii') as handle:
                    handle.write(text)
        except OSError:
            _stop(PRIVATE_REPOSITORY_FAILED)
        yield private
    finally:
        shutil.rmtree(made, ignore_errors=parent is None)


def _export_parent(root, common_dir):
    # Never use a caller's TMPDIR. Require the system sticky temporary
    # directory and exclude checkouts and bare or linked Git directories.
    parent = Path('/tmp').resolve(strict=True)
    info = parent.stat()
    if (info.st_uid != 0 or not stat.S_ISDIR(info.st_mode) or
            not info.st_mode & stat.S_ISVTX):
        _stop(EXPORT_FAILED)
    for ancestor in (parent, *parent.parents):
        if str(ancestor) in (root, common_dir):
            _stop(EXPORT_FAILED)
        for marker in ('.git', 'HEAD'):
            try:
                (ancestor / marker).lstat()
            except FileNotFoundError:
                continue
            _stop(EXPORT_FAILED)
    return parent


def _export_objects(common_dir):
    objects = _project_objects(common_dir)
    if os.pathsep in objects:
        _stop(EXPORT_FAILED)
    # Git follows alternates recursively, even in a borrowed object store.
    try:
        os.lstat(os.path.join(objects, 'info', 'alternates'))
    except FileNotFoundError:
        return objects
    _stop(EXPORT_FAILED)


def _export_entries(raw):
    """Parse NUL-delimited full-tree records, accepting only file blobs."""
    entries = {}
    if raw and not raw.endswith(b'\0'):
        _stop(EXPORT_FAILED)
    for record in raw.split(b'\0')[:-1]:
        header, _, name = record.partition(b'\t')
        mode, kind, oid = header.split(b' ')
        if (mode not in _runner._INDEX_MODES or kind != b'blob' or
                name in entries or any(part in (b'', b'.', b'..', b'.git')
                                       for part in name.split(b'/'))):
            _stop(EXPORT_FAILED)
        object_id = oid.decode('ascii')
        _check_commit(object_id)
        entries[name] = mode, object_id
    return entries


def _read_export(private, objects, commit):
    home = os.path.join(private, 'home')
    scratch = os.path.join(private, 'tmp')
    os.mkdir(home, 0o700)
    os.mkdir(scratch, 0o700)
    env = _runner._base_env()
    env.update(HOME=home, TMPDIR=scratch, GIT_DIR=private,
               GIT_ALTERNATE_OBJECT_DIRECTORIES=objects, GIT_ALLOW_PROTOCOL='')

    def read(*args, limit=_runner._STAGE_LIMIT):
        data, status = _runner._execute(private, args, env, limit=limit)
        if status:
            _stop(EXPORT_FAILED)
        return data

    settings = read('config', '--list', '-z', '--show-scope', '--includes',
                    limit=_runner._SETTINGS_LIMIT)
    check_private_settings(settings, _runner.COMMAND_SETTINGS)
    if read('cat-file', '-t', commit, limit=64) != b'commit\n':
        _stop(EXPORT_FAILED)
    entries = _export_entries(read('ls-tree', '-r', '-z', '--full-tree', commit))
    archive = os.path.join(private, 'export.tar')
    with open(archive, 'xb') as handle:
        handle.write(read('archive', '--format=tar', commit))
    return entries, archive


@contextlib.contextmanager
def export_commit(root, common_dir, commit):
    """Yield a verified fresh directory for one commit, removing it on exit."""
    workspace = None
    try:
        try:
            _check_paths(root, common_dir)
            _check_commit(commit)
            objects = _export_objects(common_dir)
            if not os.path.isdir(root):
                _stop(EXPORT_FAILED)
            parent = _export_parent(root, common_dir)
            workspace = tempfile.mkdtemp(prefix='llmtool-export-', dir=str(parent))
            tree = os.path.join(workspace, 'tree')
            os.mkdir(tree, 0o700)
            with _private_repository(parent=workspace) as private:
                entries, archive = _read_export(private, objects, commit)
                _local._unpack_archive(archive, tree)
            _local._verify_export(tree, entries)
            # The shared verifier counts files and links. Also reject stray
            # directories that are not ancestors of any listed blob.
            directories = set()
            for name in entries:
                directory = os.path.dirname(name)
                while directory and directory not in directories:
                    directories.add(directory)
                    directory = os.path.dirname(directory)
            tree_bytes = os.fsencode(tree)
            for directory, _, _ in os.walk(tree_bytes):
                if directory != tree_bytes:
                    directories.remove(os.path.relpath(directory, tree_bytes))
            if directories:
                _stop(EXPORT_FAILED)
        except Exception:
            _stop(EXPORT_FAILED)
        yield tree
    finally:
        if workspace is not None:
            try:
                removed = _local._remove_tree(workspace)
            except Exception:
                _stop(EXPORT_FAILED)
            if not removed:
                _stop(EXPORT_FAILED)


def _first_difference(got, want):
    return next((i for i in range(len(got)) if i >= len(want) or got[i] != want[i]),
                len(got))


def check_private_settings(raw, expected_command):
    """Refuse unless the private repository's settings are exactly expected.

    Command scope must equal ``expected_command`` entry for entry; every other
    scope together must equal the private ``config`` file's two entries.
    """
    entries = _runner.parse_settings(raw)
    command = [(key, value) for scope, key, value in entries if scope == 'command']
    rest = [entry for entry in entries if entry[0] != 'command']
    expected = [(key.lower(), value) for key, value in expected_command]
    if command != expected:
        index = _first_difference(command, expected)
        refused = (('command', '<missing>') if index == len(command) else
                   ('command', _runner._reported_key(command[index][0])))
    elif rest != list(_PRIVATE_LOCAL):
        index = _first_difference(rest, _PRIVATE_LOCAL)
        refused = (('local', '<missing>') if index == len(rest) else
                   (rest[index][0], _runner._reported_key(rest[index][1])))
    else:
        return
    _stop(_runner.SETTING_REFUSED, scope=refused[0], key=refused[1], refused=(refused,))


@contextlib.contextmanager
def _prepared(root, common_dir, allowed_origins, *, objects_key=None):
    """Steps 1 to 4 of the module text; yield a runner for the one command."""
    _runner.check_project_worktree(root, common_dir, allowed_origins=allowed_origins)
    objects = _project_objects(common_dir) if objects_key else None
    config_dir, program = _signed_in()
    settings, switches = network_switches(program)
    with _private_repository() as private:
        env = _runner._base_env()
        env['GH_CONFIG_DIR'] = config_dir
        env['GIT_DIR'] = private
        if objects_key:
            env[objects_key] = objects
        raw, status = _runner._execute(
            private, (*switches, 'config', '--list', '-z', '--show-scope', '--includes'),
            env, limit=_runner._SETTINGS_LIMIT)
        if status != 0:
            _stop(_runner.SETTINGS_UNREADABLE)
        check_private_settings(raw, (*_runner.COMMAND_SETTINGS, *settings))
        yield lambda args, **options: _runner._execute(
            private, (*switches, *args), env, limit=_REMOTE_LIMIT,
            timeout=NETWORK_TIMEOUT, **options)


def read_remote_head(root, common_dir, slug, allowed_origins, branch):
    """Return the commit of ``refs/heads/<branch>`` at the remote, or None."""
    _check_paths(root, common_dir)
    address = registered_address(slug, allowed_origins)
    _check_branch(branch)
    ref = f'refs/heads/{branch}'
    with _prepared(root, common_dir, allowed_origins) as run:
        out, status = run(('ls-remote', '--heads', address, ref))
    if status != 0:
        _stop(_runner.GIT_FAILED, exit_status=status)
    try:
        lines = out.decode('ascii', 'strict').split('\n')
    except UnicodeError:
        _stop(REMOTE_ANSWER_INVALID)
    if lines[-1] != '':
        _stop(REMOTE_ANSWER_INVALID)
    found = []
    for line in lines[:-1]:
        commit, tab, name = line.partition('\t')
        if not tab or _COMMIT.fullmatch(commit) is None:
            _stop(REMOTE_ANSWER_INVALID)
        if name == ref:
            found.append(commit)
    if len(found) > 1:
        _stop(REMOTE_ANSWER_INVALID)
    return found[0] if found else None


def fetch_commit(root, common_dir, slug, allowed_origins, commit):
    """Fetch one exact commit's objects into the project; no ref is written."""
    _check_paths(root, common_dir)
    address = registered_address(slug, allowed_origins)
    _check_commit(commit)
    with _prepared(root, common_dir, allowed_origins,
                   objects_key='GIT_OBJECT_DIRECTORY') as run:
        _, status = run(('fetch', '--quiet', '--no-auto-gc', '--no-tags',
                         '--no-write-fetch-head', '--no-recurse-submodules',
                         address, commit))
    if status != 0:
        _stop(_runner.GIT_FAILED, exit_status=status)


def _push_cause(**kwargs):
    from . import task_advance  # main's derivation; imported only on failure
    cause = task_advance._publish_push_cause(**kwargs)
    reason = None
    if cause == 'REMOTE_REJECTED' and 'result' in kwargs:
        reason = task_advance._publish_push_reason(kwargs['result'])
    return cause, reason


def push_commit(root, common_dir, slug, allowed_origins, commit, branch):
    """Push one exact commit to ``refs/heads/<branch>``; never forced."""
    _check_paths(root, common_dir)
    address = registered_address(slug, allowed_origins)
    _check_commit(commit)
    _check_branch(branch)
    sink = bytearray()
    with _prepared(root, common_dir, allowed_origins,
                   objects_key='GIT_ALTERNATE_OBJECT_DIRECTORIES') as run:
        try:
            _, status = run(('push', '--quiet', '--no-verify', '--recurse-submodules=no',
                             address, f'{commit}:refs/heads/{branch}'),
                            stderr_sink=sink)
        except ProjectGitError as error:
            # The push process itself raised before an exit status: main's
            # words for a runner exception (a timeout is NETWORK_OR_TIMEOUT).
            del sink[:]
            exc = TimeoutError() if error.code == _runner.GIT_TIMEOUT else error
            raise PushRefused(_push_cause(exc=exc)[0]) from None
    if status != 0:
        try:
            cause, reason = _push_cause(result=SimpleNamespace(stderr=bytes(sink)))
        finally:
            del sink[:]
        raise PushRefused(cause, reason, exit_status=status)
    del sink[:]

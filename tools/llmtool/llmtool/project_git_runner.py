"""Protected local Git runner for a project worktree (#2793 piece 1).

A project's worktree content and Git settings are untrusted. This module runs
one local Git command in a registered project worktree so that the project can
never make llmtool start a program. It implements the design note
``docs/design/project-publish-git-2793.md`` §2 (the settings rule) and §4
(environment, switches and hooks) and nothing else: no network command, no
remote address and no caller belong here.

Before every command, in this order:

1. ``rev-parse`` checks that the worktree root, Git common directory and Git
   directory are still the registered ones;
2. ``.gitmodules`` in the root and a legacy grafts file refuse;
3. the settings the command would see are read with ``git config --list -z
   --show-scope --includes`` in the same directory, with the same environment
   and switches, and judged fail-closed against the note's accepted list;
4. ``ls-files --stage`` refuses a gitlink in the index;
5. the settings are read and judged again, immediately before the command.

Every Git process is the fixed ``/usr/bin/git`` with an environment built from
nothing (``_base_env``) and the note's switches (``SWITCHES``), so the
repository's hooks folder, the file monitor, signing, pagers, editors and
global or system settings cannot start anything.

Paths are always taken literally, never as patterns (``_literal_paths``): in
a command that reads paths, every argument after ``--`` gets Git's
``:(literal)`` prefix; a command that also takes revisions gets a closing
``--`` when it has none, so no argument before it is read as a path; a command
that takes only paths accepts nothing but options before ``--``.

Refusal codes carry no value. ``PROJECT_GIT_SETTING_REFUSED`` carries the scope
and key name of the first refused setting (``scope``, ``key``) and every
refused pair (``refused``); a key whose subsection could hold an address is
reported with the subsection replaced by ``*``.

Known limit: a writer acting in the worktree between the last settings read
and the command is not excluded here; it rests on the D6 one-writer rule.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import pwd
import re
import selectors
import subprocess
import time

from . import task_completion
from .errors import LLMToolError
from .origin_url_check import verify_origin_urls
from .trust import TrustError

GIT = '/usr/bin/git'

SETTING_REFUSED = 'PROJECT_GIT_SETTING_REFUSED'
SETTINGS_UNREADABLE = 'PROJECT_GIT_SETTINGS_UNREADABLE'
INPUT_INVALID = 'PROJECT_GIT_INPUT_INVALID'
COMMAND_REFUSED = 'PROJECT_GIT_COMMAND_REFUSED'
BINDING_INVALID = 'PROJECT_GIT_BINDING_INVALID'
TREE_REFUSED = 'PROJECT_GIT_TREE_REFUSED'
GIT_UNAVAILABLE = 'PROJECT_GIT_UNAVAILABLE'
GIT_FAILED = 'PROJECT_GIT_FAILED'
GIT_TIMEOUT = 'PROJECT_GIT_TIMEOUT'
OUTPUT_TOO_LARGE = 'PROJECT_GIT_OUTPUT_TOO_LARGE'

# Design note §4: command-scope settings, in the order they are passed.
COMMAND_SETTINGS = (
    ('core.hooksPath', '/dev/null'),
    ('core.fsmonitor', 'false'),
    ('core.untrackedCache', 'false'),
    ('core.attributesFile', '/dev/null'),
    ('core.pager', 'cat'),
    ('color.ui', 'false'),
    ('gc.auto', '0'),
    ('maintenance.auto', 'false'),
    ('commit.gpgSign', 'false'),
    ('protocol.allow', 'never'),
    ('protocol.https.allow', 'always'),
)
SWITCHES = ('--no-pager', '--no-optional-locks', '--no-replace-objects',
            *(item for key, value in COMMAND_SETTINGS
              for item in ('-c', f'{key}={value}')))
# Git prints section and variable names in lower case; none here has a
# mixed-case subsection.
_EXPECTED_COMMAND = tuple((key.lower(), value) for key, value in COMMAND_SETTINGS)

# Local subcommands only (design note §5.1 rows marked G); never a network one.
LOCAL_SUBCOMMANDS = frozenset((
    'add', 'branch', 'cat-file', 'commit', 'diff', 'diff-tree', 'ls-files',
    'ls-tree', 'merge', 'merge-base', 'rev-list', 'rev-parse', 'status',
    'update-ref',
))

# Commands that read paths (#2793 piece 3: paths are always literal). The
# first group also takes revisions; the second takes only paths as positional
# arguments.
_PATH_AND_REVISION_COMMANDS = frozenset(('diff', 'diff-tree', 'rev-list'))
_PATH_ONLY_COMMANDS = frozenset(('add', 'commit', 'ls-files', 'status'))
LITERAL_PATH = ':(literal)'

_SCOPES = frozenset(('system', 'global', 'local', 'worktree', 'command'))
_BOOLEAN_WORDS = frozenset(('true', 'false', 'yes', 'no', 'on', 'off', '1', '0'))
_CORE_BOOLEANS = frozenset((
    'filemode', 'logallrefupdates', 'ignorecase', 'precomposeunicode', 'symlinks'))
_ORIGIN_FETCH = '+refs/heads/*:refs/remotes/origin/*'
_BRANCH_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z')
_REPORTABLE_SUBSECTION = re.compile(r'[A-Za-z0-9._/-]{1,100}\Z')
_REPORTABLE_NAME = re.compile(r'[a-z0-9-]{1,64}\Z')
_IDENTITY_NAME = re.compile(r'[A-Za-z0-9 ._-]{1,100}\Z')
_IDENTITY_EMAIL = re.compile(r'[A-Za-z0-9._+-]{1,64}@[A-Za-z0-9.-]{1,190}\Z')
_INDEX_MODES = frozenset((b'100644', b'100755', b'120000'))
_SETTINGS_LIMIT = 1024 * 1024
_STAGE_LIMIT = 64 * 1024 * 1024
_STDERR_LIMIT = 64 * 1024


class ProjectGitError(LLMToolError):
    """A refusal; ``code`` and, for settings, scope and key name only."""

    def __init__(self, code, *, scope=None, key=None, refused=(), exit_status=None):
        text = code if scope is None else f'{code} scope={scope} key={key}'
        super().__init__(text)
        self.code = code
        self.completion_code = code
        self.scope = scope
        self.key = key
        self.refused = tuple(refused)
        self.exit_status = exit_status


def _stop(code, **details):
    raise ProjectGitError(code, **details) from None


@dataclass(frozen=True)
class CommitIdentity:
    """The commit author and committer, given by the caller; never a setting."""

    name: str
    email: str

    def __post_init__(self):
        if (type(self.name) is not str or type(self.email) is not str or
                _IDENTITY_NAME.fullmatch(self.name) is None or
                self.name != self.name.strip() or
                _IDENTITY_EMAIL.fullmatch(self.email) is None):
            _stop(INPUT_INVALID)


@dataclass(frozen=True)
class ProjectGitResult:
    stdout: bytes
    exit_status: int


def valid_branch_name(name):
    """A conservative subset of Git branch names (no ref-format tricks)."""
    if type(name) is not str or _BRANCH_NAME.fullmatch(name) is None:
        return False
    if name.endswith(('/', '.', '.lock')) or '..' in name or '//' in name:
        return False
    return all(part and not part.startswith('.') and not part.endswith('.lock')
               for part in name.split('/'))


def _base_env(identity=None):
    """Design note §4 environment, built from nothing (HOME from the user database)."""
    env = {
        'PATH': '/usr/bin:/bin',
        'HOME': pwd.getpwuid(os.getuid()).pw_dir,
        'LC_ALL': 'C',
        'TMPDIR': '/tmp',
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_ATTR_NOSYSTEM': '1',
        'GIT_OPTIONAL_LOCKS': '0',
        'GIT_NO_LAZY_FETCH': '1',
        'GIT_NO_REPLACE_OBJECTS': '1',
        'GIT_TERMINAL_PROMPT': '0',
        'GIT_PAGER': 'cat',
        'PAGER': 'cat',
        'GIT_ALLOW_PROTOCOL': 'https',
    }
    if identity is not None:
        env.update({
            'GIT_AUTHOR_NAME': identity.name, 'GIT_AUTHOR_EMAIL': identity.email,
            'GIT_COMMITTER_NAME': identity.name, 'GIT_COMMITTER_EMAIL': identity.email,
        })
    return env


_LOCAL_TIMEOUT = object()


def _execute(root, args, env, *, limit, timeout=_LOCAL_TIMEOUT, stderr_sink=None):
    """Run ``/usr/bin/git SWITCHES args`` once; return (stdout, exit status).

    The local runner uses the defaults: the completion module's Git timeout and
    no error text kept. ``timeout`` and ``stderr_sink`` (a bytearray that
    receives the bounded error output) exist only for the network module.
    """
    if timeout is _LOCAL_TIMEOUT:
        timeout = task_completion._TIMEOUT
    try:
        process = subprocess.Popen(
            [GIT, *SWITCHES, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False,
            close_fds=True, start_new_session=True)
    except OSError:
        _stop(GIT_UNAVAILABLE)
    selector = None
    out, errors = bytearray(), 0
    deadline = time.monotonic() + (float('inf') if timeout is None else timeout)
    try:
        selector = selectors.DefaultSelector()
        for stream, kind in ((process.stdout, 'out'), (process.stderr, 'err')):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, kind)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _stop(GIT_TIMEOUT)
            for key, _ in selector.select(min(remaining, .1)):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                elif key.data == 'out':
                    if len(out) + len(chunk) > limit:
                        _stop(OUTPUT_TOO_LARGE)
                    out.extend(chunk)
                else:
                    # Error text is not kept unless a sink was given; its size
                    # is bounded either way.
                    errors += len(chunk)
                    if errors > _STDERR_LIMIT:
                        _stop(OUTPUT_TOO_LARGE)
                    if stderr_sink is not None:
                        stderr_sink.extend(chunk)
        returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
        if time.monotonic() >= deadline:
            _stop(GIT_TIMEOUT)
        return bytes(out), returncode
    except subprocess.TimeoutExpired:
        _stop(GIT_TIMEOUT)
    except OSError:
        _stop(GIT_FAILED)
    finally:
        if selector is not None:
            selector.close()
        if process.poll() is None:
            try:
                os.killpg(process.pid, 9)
            except OSError:
                process.kill()
            process.wait()
        process.stdout.close()
        process.stderr.close()


def _split_key(key):
    """Return (section, subsection or None, variable), or None if malformed."""
    first, last = key.find('.'), key.rfind('.')
    if first <= 0 or last == len(key) - 1:
        return None
    if first == last:
        return key[:first], None, key[first + 1:]
    return key[:first], key[first + 1:last], key[last + 1:]


def _reported_key(key):
    """The key name to report: never a subsection that could hold an address."""
    parts = _split_key(key)
    if parts is None:
        return '<malformed>'
    section, subsection, variable = parts
    section = section if _REPORTABLE_NAME.fullmatch(section.lower()) else '?'
    variable = variable if _REPORTABLE_NAME.fullmatch(variable.lower()) else '?'
    if subsection is None:
        return f'{section}.{variable}'
    if _REPORTABLE_SUBSECTION.fullmatch(subsection) is None:
        subsection = '*'
    return f'{section}.{subsection}.{variable}'


def parse_settings(raw):
    """Parse ``config --list -z --show-scope`` output into (scope, key, value)."""
    if type(raw) is not bytes or (raw and not raw.endswith(b'\0')):
        _stop(SETTINGS_UNREADABLE)
    fields = raw.split(b'\0')[:-1]
    if len(fields) % 2:
        _stop(SETTINGS_UNREADABLE)
    entries = []
    for index in range(0, len(fields), 2):
        try:
            scope = fields[index].decode('ascii', 'strict')
            item = fields[index + 1].decode('utf-8', 'strict')
        except UnicodeError:
            _stop(SETTINGS_UNREADABLE)
        key, newline, value = item.partition('\n')
        if scope not in _SCOPES or not key or _split_key(key) is None:
            _stop(SETTINGS_UNREADABLE)
        entries.append((scope, key, value if newline else None))
    return entries


def _accepted(key, value, allowed_origins):
    """Design note §2 table: True only for an accepted key with a passing value."""
    section, subsection, variable = _split_key(key)
    section, variable = section.lower(), variable.lower()
    if value is None:
        return False
    if section == 'core' and subsection is None:
        if variable == 'repositoryformatversion':
            return value in ('0', '1')
        if variable in _CORE_BOOLEANS:
            return value.lower() in _BOOLEAN_WORDS
        if variable == 'bare':
            return value.lower() == 'false'
        return False
    if section == 'remote' and subsection == 'origin':
        if variable == 'url':
            try:
                return verify_origin_urls([value], [value], allowed_origins) is True
            except TrustError:
                return False
        return variable == 'fetch' and value == _ORIGIN_FETCH
    if section == 'branch' and valid_branch_name(subsection):
        if variable == 'remote':
            return value == 'origin'
        if variable == 'merge':
            return (value.startswith('refs/heads/') and
                    valid_branch_name(value[len('refs/heads/'):]))
    return False


def check_settings(raw, allowed_origins):
    """Refuse unless every setting in ``raw`` passes the fail-closed rule."""
    entries = parse_settings(raw)
    refused = []
    command = [(key, value) for scope, key, value in entries if scope == 'command']
    if command != list(_EXPECTED_COMMAND):
        index = next((i for i, pair in enumerate(command)
                      if i >= len(_EXPECTED_COMMAND) or pair != _EXPECTED_COMMAND[i]),
                     len(command))
        key = command[index][0] if index < len(command) else '<missing>'
        refused.append(('command', key if key == '<missing>' else _reported_key(key)))
    origin_urls = 0
    for scope, key, value in entries:
        if scope == 'command':
            continue
        if scope in ('local', 'worktree') and _accepted(key, value, allowed_origins):
            section, subsection, variable = _split_key(key)
            if (section.lower(), subsection, variable.lower()) == ('remote', 'origin', 'url'):
                origin_urls += 1
                if origin_urls == 1:
                    continue
            else:
                continue
        refused.append((scope, _reported_key(key)))
    if refused:
        scope, key = refused[0]
        _stop(SETTING_REFUSED, scope=scope, key=key, refused=refused)


def _absolute_real(value):
    return (type(value) is str and os.path.isabs(value) and '\0' not in value and
            os.path.realpath(value) == value)


def _check_inputs(root, common_dir, args, allowed_origins, identity):
    if not _absolute_real(root) or not _absolute_real(common_dir):
        _stop(INPUT_INVALID)
    if (type(allowed_origins) not in (list, tuple) or not 1 <= len(allowed_origins) <= 2 or
            any(type(item) is not str for item in allowed_origins)):
        _stop(INPUT_INVALID)
    if identity is not None and type(identity) is not CommitIdentity:
        _stop(INPUT_INVALID)
    if (type(args) not in (list, tuple) or not args or
            any(type(item) is not str or '\0' in item for item in args)):
        _stop(INPUT_INVALID)
    subcommand = args[0]
    if subcommand not in LOCAL_SUBCOMMANDS:
        _stop(COMMAND_REFUSED)
    if subcommand == 'merge' and '--ff-only' not in args[1:]:
        _stop(COMMAND_REFUSED)
    if subcommand == 'commit' and identity is None:
        _stop(COMMAND_REFUSED)


def _literal_paths(args):
    """Return ``args`` so that Git reads every path literally, or refuse.

    Never a pattern: each argument after the first ``--`` gets the
    ``:(literal)`` prefix (an empty one refuses). A command that also takes
    revisions without ``--`` gets one at the end, so every argument is a
    revision or an option. Before ``--`` a path-only command accepts options
    only (and the value after commit's ``-m``); an option that reads paths from
    a file (``--pathspec-from-file`` or an abbreviation) refuses.
    """
    command, rest = args[0], list(args[1:])
    if command not in _PATH_AND_REVISION_COMMANDS | _PATH_ONLY_COMMANDS:
        return tuple(args)
    index, separator = 0, None
    while index < len(rest):
        item = rest[index]
        if item == '--':
            separator = index
            break
        if item.startswith('--path'):
            _stop(COMMAND_REFUSED)
        if command in _PATH_ONLY_COMMANDS:
            if command == 'commit' and item == '-m':
                index += 2
                continue
            if item == '-' or not item.startswith('-'):
                _stop(COMMAND_REFUSED)
        index += 1
    if separator is None:
        return (command, *rest, *(('--',) if command in _PATH_AND_REVISION_COMMANDS else ()))
    paths = rest[separator + 1:]
    if any(not path for path in paths):
        _stop(COMMAND_REFUSED)
    return (command, *rest[:separator + 1], *(LITERAL_PATH + path for path in paths))


def _check_binding(root, common_dir, env):
    out, status = _execute(
        root, ('rev-parse', '--path-format=absolute', '--show-toplevel',
               '--git-common-dir', '--git-dir'), env, limit=16 * 1024)
    try:
        lines = out.decode('utf-8', 'strict').split('\n')
    except UnicodeError:
        _stop(BINDING_INVALID)
    if status != 0 or len(lines) != 4 or lines[3] != '':
        _stop(BINDING_INVALID)
    toplevel, common, git_dir = lines[:3]
    if (toplevel != root or common != common_dir or not _absolute_real(git_dir) or
            not (git_dir == common_dir or git_dir.startswith(common_dir + '/worktrees/'))):
        _stop(BINDING_INVALID)
    return git_dir


def _check_tree_files(root, common_dir, git_dir):
    for path in (Path(root) / '.gitmodules', Path(common_dir) / 'info' / 'grafts',
                 Path(git_dir) / 'info' / 'grafts'):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            _stop(TREE_REFUSED)
        _stop(TREE_REFUSED)


def _checked_settings(root, env, allowed_origins):
    raw, status = _execute(
        root, ('config', '--list', '-z', '--show-scope', '--includes'), env,
        limit=_SETTINGS_LIMIT)
    if status != 0:
        _stop(SETTINGS_UNREADABLE)
    check_settings(raw, allowed_origins)


def _check_no_gitlink(root, env, allowed_origins):
    _checked_settings(root, env, allowed_origins)
    out, status = _execute(root, ('ls-files', '--stage', '-z'), env, limit=_STAGE_LIMIT)
    if status != 0 or (out and not out.endswith(b'\0')):
        _stop(TREE_REFUSED)
    for record in out.split(b'\0')[:-1]:
        # Only file and symlink entries; a gitlink (160000) or anything else refuses.
        if record.split(b' ', 1)[0] not in _INDEX_MODES:
            _stop(TREE_REFUSED)


def _check_worktree(root, common_dir, env, allowed_origins):
    """Steps 1 to 5 of the module text: binding, tree files, settings, index."""
    git_dir = _check_binding(root, common_dir, env)
    _check_tree_files(root, common_dir, git_dir)
    _check_no_gitlink(root, env, allowed_origins)
    _checked_settings(root, env, allowed_origins)


def check_project_worktree(root, common_dir, *, allowed_origins):
    """Run the binding, tree and settings checks alone, or refuse.

    The same checks, environment and switches ``run_project_git`` uses before
    a command, with no command after them. For the network module (#2793
    piece 2), which must not reach the project's objects before they pass.
    """
    _check_inputs(root, common_dir, ('status',), allowed_origins, None)
    _check_worktree(root, common_dir, _base_env(), allowed_origins)


def run_project_git(root, common_dir, args, *, allowed_origins, identity=None,
                    limit=None, allow_exit_1=False):
    """Run one local Git command in a registered project worktree, or refuse.

    ``root`` and ``common_dir`` are the registered worktree root and Git common
    directory (absolute, already real paths). ``allowed_origins`` is the
    project's registered origin list. ``identity`` is required for ``commit``
    and is the only source of the commit's author and committer.
    """
    _check_inputs(root, common_dir, args, allowed_origins, identity)
    args = _literal_paths(tuple(args))
    limit = task_completion._GIT_LIMIT if limit is None else limit
    env = _base_env(identity if args[0] == 'commit' else None)
    _check_worktree(root, common_dir, env, allowed_origins)
    out, status = _execute(root, args, env, limit=limit)
    if status not in ((0, 1) if allow_exit_1 else (0,)):
        _stop(GIT_FAILED, exit_status=status)
    return ProjectGitResult(out, status)

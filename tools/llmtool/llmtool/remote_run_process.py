"""Build a Developer route runner that executes the provider CLI over SSH."""

from __future__ import annotations

import base64
import json
import math
import os
import re
import select
import subprocess
import threading
import time
from collections.abc import Mapping
from typing import Any, Callable, Sequence

from . import (
    claude_run_commands,
    opencode_run_commands,
    oversized_result_scan,
    remote_run_codex_kind,
    remote_sandbox_evidence,
)
from . import remote_run_test_request
from . import developer_run_stop
from .developer_routes.base import MAX_STDERR_BYTES, MAX_STDOUT_BYTES, RouteError

# #4139: the command limits the host script and the receipt filter keep a
# command call to, the same as the Claude route's own collector.
_CLAUDE_COMMAND_LIMITS = (
    claude_run_commands.COMMAND_TOOL,
    claude_run_commands.MAX_COMMAND_CHARS,
    claude_run_commands.MAX_TOOL_USE_ID_CHARS,
    claude_run_commands.NO_COMMAND,
    claude_run_commands.WITHHELD,
)
# #4139: the exact CLI arguments by which the Claude route gives a run the
# command tool (ClaudeRoute.build_argv). Only a call whose arguments hold
# them, before the prompt separator, keeps command calls in its stream.
_CLAUDE_COMMAND_TOOL_ARGS = (
    '--tools', claude_run_commands.FILE_AND_COMMAND_TOOLS,
    '--allowedTools', claude_run_commands.COMMAND_TOOL,
)

# #4139: the deny-all rule and the one command allow rule llmtool adds after it.
_OPENCODE_DENY_ALL = {'action': '*', 'resource': '*', 'effect': 'deny'}
_OPENCODE_COMMAND_ALLOW = {
    'action': opencode_run_commands.COMMAND_ACTION,
    'resource': '*', 'effect': 'allow'}


def _opencode_commands_allowed(settings: Any) -> bool:
    """True when the settings carry the command allow rule after the deny-all."""
    if not isinstance(settings, Mapping):
        return False
    rules = settings.get('permissions')
    if type(rules) is not list:
        return False
    positions = [index for index, rule in enumerate(rules)
                 if rule == _OPENCODE_DENY_ALL]
    if not positions:
        return False
    return any(rule == _OPENCODE_COMMAND_ALLOW
               for rule in rules[positions[-1] + 1:])


def _claude_command_tool_requested(args: Sequence[str]) -> bool:
    """True only when the CLI arguments give the run the command tool."""
    head = list(args)
    if '--' in head:
        head = head[:head.index('--')]
    size = len(_CLAUDE_COMMAND_TOOL_ARGS)
    return any(tuple(head[index:index + size]) == _CLAUDE_COMMAND_TOOL_ARGS
               for index in range(len(head) - size + 1))

REMOTE_TARGET_INVALID = 'REMOTE_TARGET_INVALID'
REMOTE_RUN_INVALID = 'REMOTE_RUN_INVALID'
REMOTE_CONNECTION_FAILED = 'REMOTE_CONNECTION_FAILED'
REMOTE_CONNECTION_LOST = 'REMOTE_CONNECTION_LOST'
REMOTE_OUTPUT_TOO_LARGE = 'REMOTE_OUTPUT_TOO_LARGE'
REMOTE_HOST_UNSUPPORTED = 'REMOTE_HOST_UNSUPPORTED'
REMOTE_SUBREAPER_FAILED = 'REMOTE_SUBREAPER_FAILED'
REMOTE_DIRECTORY_MISSING = 'REMOTE_DIRECTORY_MISSING'
REMOTE_LAUNCH_DECISION_EXISTS = 'REMOTE_LAUNCH_DECISION_EXISTS'
REMOTE_SANDBOX_UNAVAILABLE = 'REMOTE_SANDBOX_UNAVAILABLE'
REMOTE_SANDBOX_REFUSED = 'REMOTE_SANDBOX_REFUSED'
# #4202: the host's probe did not prove every point the run required, so the
# host started nothing and wrote no launch record.
REMOTE_BOUNDARY_UNPROVED = 'REMOTE_BOUNDARY_UNPROVED'

# #4202: the four points the host's sandbox probe reports; a run may require
# any non-empty set of them.
REQUIRED_POINT_NAMES = ('writes', 'reads', 'git', 'network')


def validate_required_points(value: Any) -> tuple[str, ...] | None:
    """None for no requirement, else the sorted names of a valid requirement.

    A requirement is a non-empty set (or frozenset) of names from
    ``REQUIRED_POINT_NAMES``. Anything else raises ``REMOTE_RUN_INVALID``.
    """
    if value is None:
        return None
    if type(value) not in (set, frozenset) or not value:
        raise RouteError(REMOTE_RUN_INVALID)
    for point in value:
        if type(point) is not str or point not in REQUIRED_POINT_NAMES:
            raise RouteError(REMOTE_RUN_INVALID)
    return tuple(sorted(value))

# Launch state of the remote process for one runner call (#3897).
# LAUNCHED: the host script reported that the sandboxed CLI exec succeeded.
# NOT_LAUNCHED: no command reached the host, or the host script itself gave a
#   complete, consistent report that it stopped before starting the process.
# UNCERTAIN: anything else, including contradictory frames; never reported as
#   NOT_LAUNCHED.
LAUNCH_STATE_LAUNCHED = 'LAUNCHED'
LAUNCH_STATE_NOT_LAUNCHED = 'NOT_LAUNCHED'
LAUNCH_STATE_UNCERTAIN = 'UNCERTAIN'
LAUNCH_STATES = (LAUNCH_STATE_LAUNCHED, LAUNCH_STATE_NOT_LAUNCHED, LAUNCH_STATE_UNCERTAIN)

# Fixed maximum time, in seconds, that the caller waits past the limit it was
# given for the host's own report (#3938, #3718). The caller's total wait for
# one call never exceeds the given limit plus this allowance; see
# remote_call_max_wait(). Read at each call.
#
# The host-side clock starts only when the SSH connection and the host
# interpreter are up, and the host still needs time to clean up the process
# tree and send its closing frame. A fixed wait counted from the call's own
# start ended the call before the host's timeout report whenever the host
# start took longer than that wait (for example the first run after a
# reboot), so cleanup stayed unknown and a host hold was written. The default
# SSH transport therefore follows the host's start report (the STARTED
# header the host writes as its clock starts):
# - the host must send its start report within REMOTE_HOST_START_BOUND
#   seconds of the call's start, else the call ends without a host report;
# - after that report the caller waits the limit plus the rest of this
#   allowance (REMOTE_HOST_REPORT_ALLOWANCE - REMOTE_HOST_START_BOUND), so a
#   host that started late still delivers its timeout report.
# The start bound must be positive and smaller than the allowance.
REMOTE_HOST_START_BOUND = 60.0
REMOTE_HOST_REPORT_ALLOWANCE = 70.0

# How often the streaming transport checks its deadlines while no host output
# arrives, in seconds.
_STREAM_POLL_SECONDS = 0.05

# #3718: SSH's own connection and liveness bounds for every host call. The
# values match the remote test route's default connect timeout (10 s) and its
# alive check: a probe every 15 s, ending after three unanswered probes (about
# 45 s). A live but quiet run answers the probes, so it is not ended; a peer
# that stops answering without closing is. Both are given on the command line,
# so an entry that uses the user's SSH configuration gets them too.
_SSH_LIVENESS_OPTIONS = (
    '-o', 'ConnectTimeout=10',
    '-o', 'ServerAliveInterval=15',
    '-o', 'ServerAliveCountMax=3',
)

# Host-side user-namespace sandbox tool (bubblewrap). Read when a runner is built.
SANDBOX_EXECUTABLE = '/usr/bin/bwrap'

# OpenCode keeps its sign-in in the `opencode` child of its data home
# ($XDG_DATA_HOME/opencode). A host entry names that child directory.
OPENCODE_SIGNIN_DIR_NAME = 'opencode'

# Inside the sandbox, the Task's OpenCode settings are one read-only directory
# holding its opencode.json, outside the writable run directory.
SANDBOX_OPENCODE_CONFIG_DIR = '/tmp/llmtool-opencode-config'

# Inside the sandbox, a Codex run's home (the account's Codex home the caller
# names on the host) is bound at this one fixed path, and CODEX_HOME names it
# (#4200). The host's own layout around that directory stays out of view.
SANDBOX_CODEX_HOME = '/tmp/llmtool-codex-home'

# Most prompt bytes a remote OpenCode or Codex run accepts on the CLI's input.
MAX_PROMPT_BYTES = 5 * 1024 * 1024

# Most bytes of an AGY run's own log that the host returns to the caller. The
# log is read after the CLI exits and is not part of the collected run tree.
MAX_AGY_LOG_BYTES = MAX_STDOUT_BYTES

# Behaviour paths in the account's CLI config directory (#3915): the files and
# directories that steer the CLI's own behaviour. Under the sandbox each one is
# a read-only bind mount laid over the writable config directory bind, so the
# CLI cannot create, modify, replace, rename or delete it (a mount point cannot
# be renamed, unlinked or replaced, and nothing under a read-only mount can be
# written). Each entry is (name, kind); the kind names the neutral placeholder
# used when the path is absent at launch: 'settings' (a JSON file holding an
# empty object), 'file' (an empty file) or 'dir' (an empty directory).
# The host script carries this exact tuple (inserted into the template below).
SANDBOX_CONFIG_BEHAVIOUR_PATHS = (
    ('settings.json', 'settings'),
    ('settings.local.json', 'settings'),
    ('CLAUDE.md', 'file'),
    ('hooks', 'dir'),
    ('commands', 'dir'),
    ('agents', 'dir'),
    ('skills', 'dir'),
)

FIXED_HOST_ENV_NAMES = (
    'PATH',
    'HOME',
    'USER',
    'LOGNAME',
    'LANG',
    'LC_ALL',
    'LC_CTYPE',
    'TMPDIR',
    'SSL_CERT_FILE',
    'SSL_CERT_DIR',
    'NODE_EXTRA_CA_CERTS',
)

_HOST_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9.-]{0,251}[A-Za-z0-9]?\Z')
_USER_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,31}\Z')
_ABS_POSIX_PATH_RE = re.compile(r'/[A-Za-z0-9._/-]{1,1023}\Z')
_STARTED_HEADER = b'LLMTOOL_RUN_V1:STARTED\n'

# The sandboxed command starts with this launch step: a system Python inside
# the sandbox. It writes the ready byte 'R' to the status pipe (the sandbox
# tool finished its setup), then forks a child that replaces itself with the
# CLI, with exactly the given arguments and environment. A private
# close-on-exec pipe tells the launch step whether that exec succeeded: end of
# file means the CLI image replaced the child; an 'E' byte means the exec
# failed and the CLI never started. The launch step reports the outcome as one
# more status byte ('L' launched, 'E' exec failed, 'U' unknown), then waits for
# the CLI and ends with its exit status (or by the same signal). Without 'R'
# the run ends as unavailable; without 'L' the host never reports a launch.
# As its last step before the exec, the child adds 022 to the umask it took over
# from the host account: what the CLI makes is not writable by the group or by
# others. Bits are only added, so a stricter account umask stays as it is.
# The host script carries this exact text (inserted into the template below).
SANDBOX_LAUNCH_STEP = (
    "import json, os, signal, sys\n"
    "fd = int(sys.argv[1])\n"
    "env = json.loads(sys.argv[2])\n"
    "argv = sys.argv[3:]\n"
    "os.set_inheritable(fd, False)\n"
    "try:\n"
    "    os.write(fd, b'R')\n"
    "except OSError:\n"
    "    os._exit(126)\n"
    "pid = None\n"
    "try:\n"
    "    exec_r, exec_w = os.pipe()\n"
    "except OSError:\n"
    "    exec_r = exec_w = None\n"
    "if exec_r is not None:\n"
    "    try:\n"
    "        pid = os.fork()\n"
    "    except OSError:\n"
    "        pid = None\n"
    "if pid == 0:\n"
    "    try:\n"
    "        os.close(exec_r)\n"
    "        os.close(fd)\n"
    "        for name in ('SIGPIPE', 'SIGXFSZ'):\n"
    "            sig = getattr(signal, name, None)\n"
    "            if sig is not None:\n"
    "                signal.signal(sig, signal.SIG_DFL)\n"
    "        os.umask(os.umask(0o077) | 0o022)\n"
    "        os.execve(argv[0], argv, env)\n"
    "    except BaseException:\n"
    "        pass\n"
    "    try:\n"
    "        os.write(exec_w, b'E')\n"
    "    except BaseException:\n"
    "        pass\n"
    "    os._exit(127)\n"
    "if pid is None:\n"
    "    report = b'E'\n"
    "else:\n"
    "    os.close(exec_w)\n"
    "    try:\n"
    "        data = os.read(exec_r, 1)\n"
    "    except OSError:\n"
    "        data = None\n"
    "    if data == b'':\n"
    "        report = b'L'\n"
    "    elif data == b'E':\n"
    "        report = b'E'\n"
    "    else:\n"
    "        report = b'U'\n"
    "try:\n"
    "    os.write(fd, report)\n"
    "except OSError:\n"
    "    pass\n"
    "try:\n"
    "    os.close(fd)\n"
    "except OSError:\n"
    "    pass\n"
    "if pid is None:\n"
    "    os._exit(127)\n"
    "try:\n"
    "    _pid, status = os.waitpid(pid, 0)\n"
    "except OSError:\n"
    "    os._exit(127)\n"
    "if os.WIFEXITED(status):\n"
    "    os._exit(os.WEXITSTATUS(status))\n"
    "if os.WIFSIGNALED(status):\n"
    "    sig = os.WTERMSIG(status)\n"
    "    try:\n"
    "        signal.signal(sig, signal.SIG_DFL)\n"
    "        os.kill(os.getpid(), sig)\n"
    "    except (OSError, ValueError):\n"
    "        pass\n"
    "    os._exit(128 + sig)\n"
    "os._exit(127)\n"
)

SANDBOX_PROBE_STEP = remote_sandbox_evidence.SANDBOX_PROBE_STEP

_REMOTE_SCRIPT_TEMPLATE = r'''import base64, ctypes, hashlib, json, os, re, select, selectors, shutil, signal, stat, subprocess, sys, tempfile, time

FIXED_ENV_NAMES = (
    'PATH', 'HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'LC_CTYPE',
    'TMPDIR', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS',
)

SANDBOX_FLAGS = (
    '--unshare-user', '--unshare-ipc', '--unshare-pid', '--unshare-uts',
    '--unshare-cgroup-try', '--die-with-parent', '--new-session',
)
SANDBOX_SYSTEM_PATHS = (
    '/usr', '/bin', '/sbin', '/lib', '/lib32', '/lib64', '/etc', '/run/systemd/resolve',
)
SANDBOX_PROBE_LIMIT = 10.0
SANDBOX_LAUNCH_INTERPRETERS = ('/usr/bin/python3', '/bin/python3')
# Inside the sandbox, the Task's OpenCode settings are one read-only directory
# holding its opencode.json, outside the writable run directory.
SANDBOX_OPENCODE_CONFIG_DIR = __SANDBOX_OPENCODE_CONFIG_DIR_LITERAL__
# OpenCode resolves its sign-in as $XDG_DATA_HOME/opencode. The sign-in
# directory named by the host entry is bound at this fixed path (ending in
# /opencode), and XDG_DATA_HOME names its parent. Binding it at a fixed path
# keeps the host's real data-home layout out of the sandbox and never exports
# a wider data home to make the default sign-in resolvable (#3987 F1).
SANDBOX_OPENCODE_DATA_HOME = '/tmp/llmtool-opencode-data'
SANDBOX_OPENCODE_SIGNIN_DIR = SANDBOX_OPENCODE_DATA_HOME + '/opencode'
# A Codex run's home is bound at this fixed path and CODEX_HOME names it
# (inserted from the module-level SANDBOX_CODEX_HOME, #4200).
SANDBOX_CODEX_HOME = __SANDBOX_CODEX_HOME_LITERAL__
# The launch step text is defined at module level (SANDBOX_LAUNCH_STEP) and
# inserted here as a Python literal when the module loads.
SANDBOX_LAUNCH_STEP = __SANDBOX_LAUNCH_STEP_LITERAL__
SANDBOX_PROBE_STEP = __SANDBOX_PROBE_STEP_LITERAL__
# Behaviour paths of the config directory that the plan makes read-only
# (inserted from the module-level SANDBOX_CONFIG_BEHAVIOUR_PATHS).
SANDBOX_CONFIG_BEHAVIOUR_PATHS = __SANDBOX_CONFIG_BEHAVIOUR_PATHS_LITERAL__
# Content of a neutral placeholder file, by kind ('dir' is an empty directory).
SANDBOX_CONFIG_PLACEHOLDER_DATA = {'settings': b'{}\n', 'file': b''}
# Most symlinks followed while checking one link under a behaviour path (the
# kernel's own limit); a longer chain is refused.
SANDBOX_SYMLINK_FOLLOW_LIMIT = 40
# Private staging directories made by this script; removed when it ends.
_STAGING_DIRS = []


def _within(path, top):
    if top == '/':
        return True
    return path == top or path.startswith(top + '/')


def _launch_interpreter():
    for candidate in SANDBOX_LAUNCH_INTERPRETERS:
        try:
            info = os.stat(candidate)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _login_home():
    # The account database names the login home; when it has no usable entry
    # the login environment's HOME (set from it at login) is used. With
    # neither, the plan is refused. A home of '/' means the user has no home
    # directory of its own: every bind check still applies ('/' itself is
    # never bound), so it needs no refusal of its own.
    try:
        import pwd
        home = pwd.getpwuid(os.getuid()).pw_dir
    except Exception:
        home = None
    if type(home) is not str or not home.startswith('/'):
        home = os.environ.get('HOME')
    if type(home) is not str or not home.startswith('/'):
        return None
    return os.path.realpath(home)


def _sandbox_tool_present(sandbox_executable):
    if type(sandbox_executable) is not str or not sandbox_executable.startswith('/'):
        return False
    try:
        info = os.stat(sandbox_executable)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and os.access(sandbox_executable, os.X_OK)


def _write_new_file(path, data, mode):
    # Create a new file (never an existing one or through a symlink) holding
    # exactly the given bytes.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
    fd = os.open(path, flags, mode)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _create_placeholder(path, kind):
    # A behaviour path that is absent at launch gets a neutral placeholder in
    # the real config directory, so the read-only bind has a mount point that
    # the host itself made with known content (an absent path and its
    # placeholder steer the CLI the same way).
    try:
        if kind == 'dir':
            os.mkdir(path, 0o700)
        else:
            _write_new_file(path, SANDBOX_CONFIG_PLACEHOLDER_DATA[kind], 0o600)
    except (OSError, KeyError):
        return False
    return True


def _staging_sources():
    # A private directory holding one read-only placeholder of each kind, used
    # as bind sources when the config directory itself is absent at launch
    # (the mount points are then made inside the sandbox only).
    try:
        stage = os.path.realpath(tempfile.mkdtemp(prefix='llmtool-sandbox-config-'))
    except OSError:
        return None
    _STAGING_DIRS.append(stage)
    try:
        for kind, data in sorted(SANDBOX_CONFIG_PLACEHOLDER_DATA.items()):
            _write_new_file(os.path.join(stage, kind), data, 0o400)
        os.mkdir(os.path.join(stage, 'dir'), 0o500)
    except OSError:
        return None
    return stage


def _remove_staging():
    while _STAGING_DIRS:
        shutil.rmtree(_STAGING_DIRS.pop(), ignore_errors=True)


def _opencode_staging(settings_bytes):
    # A private directory holding the Task's OpenCode settings as one
    # read-only bind source. It is removed when the host script ends.
    try:
        stage = os.path.realpath(tempfile.mkdtemp(prefix='llmtool-opencode-config-'))
    except OSError:
        return None
    _STAGING_DIRS.append(stage)
    try:
        _write_new_file(os.path.join(stage, 'opencode.json'), settings_bytes, 0o400)
    except OSError:
        return None
    return stage


def _prompt_file(prompt_bytes):
    # A private regular file holding the prompt, used as the CLI's input. A
    # regular file never blocks delivery when the prompt is large. It is
    # removed when the host script ends.
    try:
        stage = os.path.realpath(tempfile.mkdtemp(prefix='llmtool-prompt-'))
    except OSError:
        return None
    _STAGING_DIRS.append(stage)
    path = os.path.join(stage, 'prompt')
    try:
        _write_new_file(path, prompt_bytes, 0o600)
        return open(path, 'rb')
    except OSError:
        return None


def _link_resolution_safe(link_path, allowed):
    # Resolve a symlink one component at a time, as the kernel does inside
    # the sandbox, and accept it only when no step of that resolution can be
    # changed after launch. Every name looked up must lead into a protected
    # path or a read-only system path (``allowed``): such an entry is either
    # the mount point itself (it cannot be renamed, replaced or removed) or
    # lies on a read-only mount. The only other name accepted is a proper
    # ancestor of one of those paths (inside the sandbox, a directory that
    # holds that mount), and only as a real directory to pass through. A name
    # looked up anywhere else (in the writable config or run directory, the
    # private /tmp or a directory the sandbox could create), whether it is a
    # symlink or a plain directory, could be repointed or replaced after
    # launch, so the link is refused (#3915). '..' moves to the parent of a
    # resolved directory and looks up no name. The final target must lie in
    # a protected or read-only system path.
    def _inside(candidate):
        return any(_within(candidate, top) for top in allowed)

    def _on_mount_route(candidate):
        return any(top != candidate and _within(top, candidate) for top in allowed)

    follows = 0
    current = os.path.dirname(link_path)
    remaining = []
    next_link = link_path
    while True:
        if next_link is not None:
            follows += 1
            if follows > SANDBOX_SYMLINK_FOLLOW_LIMIT:
                return False
            try:
                target = os.readlink(next_link)
            except OSError:
                return False
            if target.startswith('/'):
                current = '/'
            parts = [part for part in target.split('/') if part not in ('', '.')]
            remaining.extend(reversed(parts))
            next_link = None
        if not remaining:
            return _inside(current)
        part = remaining.pop()
        if part == '..':
            current = os.path.dirname(current)
            continue
        candidate = os.path.join(current, part)
        inside = _inside(candidate)
        if not inside and not _on_mount_route(candidate):
            return False
        try:
            info = os.lstat(candidate)
        except FileNotFoundError:
            # Absent on a read-only mount: it stays absent.
            return inside
        except OSError:
            return False
        if stat.S_ISLNK(info.st_mode):
            if not inside:
                return False
            next_link = candidate
            continue
        if remaining and not stat.S_ISDIR(info.st_mode):
            return False
        current = candidate


def _behaviour_path_safe(path, protected, read_only_tops):
    # A behaviour path can be protected only when it is not a symlink (a
    # mount would land on the link target and leave the link itself
    # replaceable), no file in it has another name (a hard link elsewhere in
    # a writable bind would write through), and every symlink under it
    # resolves into a protected path or a read-only system path through
    # steps the sandbox cannot change (never into or through the writable
    # config or run directory, the private /tmp or anywhere the sandbox
    # could create; see _link_resolution_safe).
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return False
    if not stat.S_ISDIR(info.st_mode):
        return info.st_nlink == 1
    allowed = list(protected) + list(read_only_tops)
    pending = [path]
    while pending:
        current = pending.pop()
        try:
            names = os.listdir(current)
        except OSError:
            return False
        for name in names:
            entry = os.path.join(current, name)
            try:
                entry_info = os.lstat(entry)
            except OSError:
                return False
            if stat.S_ISLNK(entry_info.st_mode):
                if not _link_resolution_safe(entry, allowed):
                    return False
            elif stat.S_ISDIR(entry_info.st_mode):
                pending.append(entry)
            elif entry_info.st_nlink != 1:
                return False
    return True


def _config_protection(cfg_real, run_real, exposes_protected):
    # The read-only binds that protect every behaviour path of the config
    # directory, laid after its writable bind; None when the protection
    # cannot be given (the plan is then refused).
    try:
        cfg_info = os.lstat(cfg_real)
    except FileNotFoundError:
        cfg_info = None
    except OSError:
        return None
    args = []
    if cfg_info is None:
        stage = _staging_sources()
        if stage is None:
            return None
        if (exposes_protected(stage) or _within(stage, run_real) or _within(run_real, stage) or
                _within(stage, cfg_real) or _within(cfg_real, stage)):
            return None
        for name, kind in SANDBOX_CONFIG_BEHAVIOUR_PATHS:
            args.extend(['--ro-bind', os.path.join(stage, kind), os.path.join(cfg_real, name)])
        return args
    if not stat.S_ISDIR(cfg_info.st_mode):
        return None
    protected = []
    for name, kind in SANDBOX_CONFIG_BEHAVIOUR_PATHS:
        path = os.path.join(cfg_real, name)
        try:
            os.lstat(path)
        except FileNotFoundError:
            if not _create_placeholder(path, kind):
                return None
        except OSError:
            return None
        protected.append(path)
    # Each system path that is bound read-only, both as named (its mount
    # point inside the sandbox) and as resolved on the host.
    read_only_tops = []
    for system_path in SANDBOX_SYSTEM_PATHS:
        if os.path.isdir(system_path):
            read_only_tops.append(system_path)
            read_only_tops.append(os.path.realpath(system_path))
    for path in protected:
        if not _behaviour_path_safe(path, protected, read_only_tops):
            return None
    for path in protected:
        args.extend(['--ro-bind', path, path])
    return args


def _sandbox_plan(remote_dir, config_dir, executable, signin_dir=None,
                  opencode_settings=None, writable_state_dir=None,
                  bound_state_dir=None):
    home = _login_home()
    if home is None:
        return None
    run_real = os.path.realpath(remote_dir)
    cfg_real = os.path.realpath(config_dir) if config_dir is not None else None
    oc_real = os.path.realpath(signin_dir) if signin_dir is not None else None
    agy_real = (
        os.path.realpath(writable_state_dir)
        if writable_state_dir is not None else None
    )
    codex_real = (
        os.path.realpath(bound_state_dir)
        if bound_state_dir is not None else None
    )
    cli_real = os.path.realpath(executable)
    try:
        cli_info = os.stat(cli_real)
    except OSError:
        return None
    if not stat.S_ISREG(cli_info.st_mode):
        return None
    ssh_dir = os.path.realpath(os.path.join(home, '.ssh'))

    def _exposes_protected(path):
        # A bind source must not be the filesystem top, must not hold the
        # whole login home, and must neither lie inside nor hold the
        # (resolved) SSH material.
        return (
            path == '/' or
            _within(home, path) or
            _within(path, ssh_dir) or
            _within(ssh_dir, path)
        )

    if oc_real is not None:
        # An OpenCode run shows the account's sign-in directory instead of a
        # Claude configuration directory; the directory must already exist.
        if cfg_real is not None:
            return None
        try:
            oc_info = os.stat(oc_real)
        except OSError:
            return None
        if not stat.S_ISDIR(oc_info.st_mode):
            return None

    if agy_real is not None:
        # An AGY run shows the one directory the host entry names, in place,
        # instead of a Claude or OpenCode directory. It holds the CLI's sign-in
        # and state and is writable for the run; it must already exist.
        if cfg_real is not None or oc_real is not None:
            return None
        try:
            agy_info = os.stat(agy_real)
        except OSError:
            return None
        if not stat.S_ISDIR(agy_info.st_mode):
            return None

    if codex_real is not None:
        # A Codex run shows the account's Codex home, which holds the CLI's
        # sign-in and state, instead of any other kind's directory. It is
        # bound, never opened here; it must already exist (#4200).
        if cfg_real is not None or oc_real is not None or agy_real is not None:
            return None
        try:
            codex_info = os.stat(codex_real)
        except OSError:
            return None
        if not stat.S_ISDIR(codex_info.st_mode):
            return None

    writable = [run_real]
    if cfg_real is not None:
        writable.append(cfg_real)
    if oc_real is not None:
        writable.append(oc_real)
    if agy_real is not None:
        writable.append(agy_real)
    if codex_real is not None:
        writable.append(codex_real)
    for path in writable + [cli_real]:
        if _exposes_protected(path):
            return None
    # The fixed read-only system binds are checked by what they really
    # expose: a login home inside one of them (or one of them inside the
    # login home) would make that part of the home visible.
    system_paths = []
    for system_path in SANDBOX_SYSTEM_PATHS:
        system_real = os.path.realpath(system_path)
        if _exposes_protected(system_real) or _exposes_protected(system_path):
            return None
        if home != '/' and (_within(system_real, home) or _within(system_path, home)):
            return None
        system_paths.append(system_path)
        if system_real != system_path:
            system_paths.append(system_real)
    for path in writable:
        for system_path in system_paths:
            if _within(path, system_path) or _within(system_path, path):
                return None
        if _within(cli_real, path):
            return None
    if cfg_real is not None and (_within(cfg_real, run_real) or _within(run_real, cfg_real)):
        return None
    if oc_real is not None and (_within(oc_real, run_real) or _within(run_real, oc_real)):
        return None
    if agy_real is not None and (_within(agy_real, run_real) or _within(run_real, agy_real)):
        return None
    if codex_real is not None:
        if _within(codex_real, run_real) or _within(run_real, codex_real):
            return None
        # The fixed sandbox path must not cover, or lie in, the run
        # directory's or the CLI's own mount.
        for top in (run_real, cli_real):
            if _within(top, SANDBOX_CODEX_HOME) or _within(SANDBOX_CODEX_HOME, top):
                return None
        # As for the config directory, the Codex home as named must not lie
        # in the writable run directory either (a name there could be
        # replaced from inside the sandbox).
        named = os.path.normpath(os.path.abspath(bound_state_dir))
        for top in (run_real, os.path.normpath(os.path.abspath(remote_dir))):
            if _within(named, top) or _within(top, named):
                return None
    if cfg_real is not None:
        # The config path as named must not lie in the writable run directory
        # either: such a name (for example a symlink there to the real config
        # directory) could be replaced from inside the sandbox (#3915 F1). The
        # CLI is in any case given only the resolved, protected path.
        named = os.path.normpath(os.path.abspath(config_dir))
        for top in (run_real, os.path.normpath(os.path.abspath(remote_dir))):
            if _within(named, top) or _within(top, named):
                return None
    config_protection = []
    if cfg_real is not None:
        config_protection = _config_protection(cfg_real, run_real, _exposes_protected)
        if config_protection is None:
            return None
    opencode_protection = []
    if oc_real is not None:
        # The Task's settings are a read-only file outside the writable run
        # directory, so the CLI cannot change them.
        if opencode_settings is None:
            return None
        stage = _opencode_staging(opencode_settings)
        if stage is None:
            return None
        if (_exposes_protected(stage) or _within(stage, run_real) or _within(run_real, stage) or
                _within(stage, oc_real) or _within(oc_real, stage)):
            return None
        opencode_protection = ['--ro-bind', stage, SANDBOX_OPENCODE_CONFIG_DIR]
    args = list(SANDBOX_FLAGS)
    args.extend(['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp'])
    for system_path in SANDBOX_SYSTEM_PATHS:
        args.extend(['--ro-bind-try', system_path, system_path])
    args.extend(['--ro-bind', cli_real, cli_real])
    args.extend(['--bind', run_real, run_real])
    if cfg_real is not None:
        args.extend(['--bind-try', cfg_real, cfg_real])
        # Laid over the writable config bind: each behaviour path is its own
        # read-only mount (a failing mount fails the sandbox setup).
        args.extend(config_protection)
    if oc_real is not None:
        # Expose the sign-in directory only at the fixed sandbox path OpenCode
        # resolves ($XDG_DATA_HOME/opencode), never at the host path or as a
        # wider data home. --dir makes that path's parent first; the bind is
        # required, so a sign-in directory that disappears after the plan is a
        # sandbox refusal rather than an unsigned run (#3987 F1).
        args.extend(['--dir', SANDBOX_OPENCODE_DATA_HOME,
                     '--bind', oc_real, SANDBOX_OPENCODE_SIGNIN_DIR])
        args.extend(opencode_protection)
    if agy_real is not None:
        # The AGY directory is shown at the path the caller named (resolved),
        # so the CLI's own AGY_HOME resolves to it without exposing the login
        # home around it.
        args.extend(['--bind', agy_real, agy_real])
    if codex_real is not None:
        # The Codex home is shown only at the one fixed sandbox path that
        # CODEX_HOME names, never at its host path. The bind is required, so
        # a home that disappears after the plan is a sandbox refusal rather
        # than an unsigned run.
        args.extend(['--bind', codex_real, SANDBOX_CODEX_HOME])
    args.extend(['--chdir', run_real])
    return args, cli_real, cfg_real


def _sandbox_bound_paths(sandbox_args):
    bound = []
    i = 0
    while i < len(sandbox_args):
        opt = sandbox_args[i]
        if opt in ('--ro-bind', '--ro-bind-try', '--bind', '--bind-try') and i + 2 < len(sandbox_args):
            bound.append(sandbox_args[i + 2])
            i += 3
        elif opt in ('--proc', '--dev', '--tmpfs', '--chdir', '--dir') and i + 1 < len(sandbox_args):
            i += 2
        else:
            i += 1
    return bound


def _sandbox_probe(sandbox_executable, sandbox_args, env, remaining, launch_interpreter, probe_spec):
    if remaining <= 0 or not launch_interpreter:
        return None
    try:
        completed = subprocess.run(
            [
                sandbox_executable, *sandbox_args, '--',
                launch_interpreter, '-I', '-S', '-c', SANDBOX_PROBE_STEP,
                json.dumps(probe_spec, ensure_ascii=True, separators=(',', ':'), sort_keys=True),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            timeout=min(remaining, SANDBOX_PROBE_LIMIT),
            shell=False,
            close_fds=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    try:
        observed = json.loads(completed.stdout.decode('utf-8', errors='strict'))
    except (UnicodeError, ValueError):
        return None
    if type(observed) is not dict or set(observed) != {'writes', 'reads', 'git', 'network'}:
        return None
    for key in ('writes', 'reads', 'git', 'network'):
        if type(observed.get(key)) is not bool:
            return None
    digest_payload = {
        'git': observed['git'],
        'network': observed['network'],
        'reads': observed['reads'],
        'sandbox_args': list(sandbox_args),
        'writes': observed['writes'],
    }
    digest = hashlib.sha256(
        json.dumps(digest_payload, ensure_ascii=True, separators=(',', ':'), sort_keys=True).encode('utf-8')
    ).hexdigest()
    return {
        'writes': observed['writes'],
        'reads': observed['reads'],
        'git': observed['git'],
        'network': observed['network'],
        'digest': digest,
    }


def _status_outcome(data):
    # What the launch step's status bytes prove so far:
    # 'none': no byte; the launch step never got past the sandbox setup.
    # 'ready': the sandbox setup finished; the CLI exec outcome is not known.
    # 'launched': the CLI exec succeeded.
    # 'exec_failed': the CLI exec failed; the CLI never started.
    # 'invalid': any other byte sequence (proves nothing).
    if not data:
        return 'none'
    if data == b'R':
        return 'ready'
    if data == b'RL':
        return 'launched'
    if data == b'RE':
        return 'exec_failed'
    return 'invalid'


def _await_launch(proc, status_r, deadline):
    # Read the status pipe until it gives a final answer, closes, the sandbox
    # tool ends with nothing pending, or the run deadline passes. Returns
    # (outcome, data, deadline_hit); a read error gives 'invalid'.
    data = bytearray()
    exited = False
    while True:
        outcome = _status_outcome(bytes(data))
        if outcome in ('launched', 'exec_failed', 'invalid'):
            return outcome, data, False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return outcome, data, True
        try:
            readable, _w, _x = select.select([status_r], [], [], 0 if exited else min(remaining, 0.05))
        except (OSError, ValueError):
            return 'invalid', data, False
        if readable:
            try:
                chunk = os.read(status_r, 8)
            except OSError:
                return 'invalid', data, False
            if not chunk:
                return outcome, data, False
            data.extend(chunk)
            continue
        if exited:
            return outcome, data, False
        if proc.poll() is not None:
            exited = True


def _drain_status(status_r, data):
    # After the tree is cleaned up: add any status bytes that arrived late and
    # name what all of them prove.
    while True:
        try:
            readable, _w, _x = select.select([status_r], [], [], 0)
            if not readable:
                return _status_outcome(bytes(data))
            chunk = os.read(status_r, 64)
        except (OSError, ValueError):
            return 'invalid'
        if not chunk:
            return _status_outcome(bytes(data))
        data.extend(chunk)
        if len(data) > 8:
            return 'invalid'


# Optional request channel
_write_packet = None


def _write_frame(data):
    if _write_packet is not None:
        return _write_packet(data)
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


# #3484: keep only the bounded part a Mac run keeps (same rule as
# _ClaudeStreamFilter in the caller). Memory is bounded by the byte bound.
_CLAUDE_DISCARD_PREFIX = re.compile(rb'^\s*\{\s*"type"\s*:\s*"(?:user|system)"\s*[,}]')
_CLAUDE_USER_PREFIX = re.compile(rb'^\s*\{\s*"type"\s*:\s*"user"\s*[,}]')
_CLAUDE_OBSERVED_READ_TOOLS = frozenset(('Read', 'Glob', 'Grep'))
# #4139: (command tool name, most command characters, most call id
# characters, empty-command word, withheld marker), inserted from
# claude_run_commands.
_CLAUDE_COMMAND_LIMITS = __CLAUDE_COMMAND_LIMITS_LITERAL__
# #4139: the deny-all rule, the command allow rule the settings carry after it,
# both event-stream command tool names and the one kept shape, inserted from
# this module and opencode_run_commands.
_OPENCODE_DENY_ALL = __OPENCODE_DENY_ALL_LITERAL__
_OPENCODE_COMMAND_ALLOW = __OPENCODE_COMMAND_ALLOW_LITERAL__
_OPENCODE_COMMAND_TOOLS = __OPENCODE_COMMAND_TOOLS_LITERAL__
_OPENCODE_KEPT_COMMAND_TOOL = __OPENCODE_KEPT_COMMAND_TOOL_LITERAL__


def _opencode_commands_allowed(settings):
    # The host recognises a run given the command tool only by the Task's own
    # settings: the allow rule must follow the last deny-all rule. The host
    # script holds the settings as their canonical bytes.
    if type(settings) is bytes:
        try:
            settings = json.loads(settings)
        except (UnicodeError, ValueError):
            return False
    if type(settings) is not dict:
        return False
    rules = settings.get('permissions')
    if type(rules) is not list:
        return False
    positions = [index for index, rule in enumerate(rules)
                 if rule == _OPENCODE_DENY_ALL]
    if not positions:
        return False
    return any(rule == _OPENCODE_COMMAND_ALLOW
               for rule in rules[positions[-1] + 1:])


# #4139: the Mac's command screen (claude_run_commands.host_screen_source),
# inserted so a command whose text the Mac would withhold never leaves the
# host as text.
__CLAUDE_COMMAND_SCREEN_SOURCE__

# #4151: bounded streaming scanner for oversized Claude user lines
# (oversized_result_scan.host_scanner_source), inserted so the host script
# keeps command result status without buffering whole oversized lines.
__OVERSIZED_RESULT_SCANNER_SOURCE__


def _claude_command_withheld(text):
    # A screen that fails withholds.
    try:
        return bool(_emitted_sensitive(text))
    except Exception:
        return True


class _ClaudeStreamTooLarge(Exception):
    pass


def _claude_unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _claude_reject_constant(_value):
    raise ValueError('invalid JSON constant')


def _claude_bounded_command(value):
    # #4139: the same one printable bounded line the caller keeps.
    if type(value) is not str:
        return _CLAUDE_COMMAND_LIMITS[3]
    text = ' '.join(''.join(char if char.isprintable() else ' ' for char in value).split())
    text = text[:_CLAUDE_COMMAND_LIMITS[1]].rstrip()
    return text or _CLAUDE_COMMAND_LIMITS[3]


def _claude_kept_command(block, command_ids, withheld):
    # #4139: only the call id and the bounded command of a command call; a
    # command the decision withholds (or whose decision fails) only as the
    # withheld marker.
    tool_input = block.get('input')
    command = tool_input.get('command') if type(tool_input) is dict else None
    text = _claude_bounded_command(command)
    try:
        hidden = bool(withheld(text))
    except Exception:
        hidden = True
    kept = {'type': 'tool_use', 'name': _CLAUDE_COMMAND_LIMITS[0],
            'input': {'command': _CLAUDE_COMMAND_LIMITS[4] if hidden else text}}
    tool_id = block.get('id')
    if type(tool_id) is str and 1 <= len(tool_id) <= _CLAUDE_COMMAND_LIMITS[2]:
        kept['id'] = tool_id
        command_ids.add(tool_id)
    return kept


def _claude_kept_assistant_line(item, command_ids=None, withheld=None):
    message = item.get('message')
    if type(message) is not dict:
        return None
    content = message.get('content')
    if type(content) is not list:
        return None
    kept_blocks = []
    for block in content:
        if type(block) is not dict or block.get('type') != 'tool_use':
            continue
        name = block.get('name')
        if command_ids is not None and name == _CLAUDE_COMMAND_LIMITS[0]:
            kept_blocks.append(_claude_kept_command(
                block, command_ids,
                _claude_command_withheld if withheld is None else withheld))
            continue
        if name not in _CLAUDE_OBSERVED_READ_TOOLS:
            continue
        tool_input = block.get('input')
        kept_input = (
            {key: tool_input[key] for key in ('file_path', 'path') if key in tool_input}
            if type(tool_input) is dict else None
        )
        kept_blocks.append({'type': 'tool_use', 'name': name, 'input': kept_input})
    if not kept_blocks:
        return None
    compact = {'type': 'assistant', 'message': {'content': kept_blocks}}
    return json.dumps(compact, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'


def _claude_kept_result_line(item, command_ids):
    # #4139: only the call id and the error flag of a kept command's result;
    # never its content (the command's output).
    if not command_ids:
        return None
    message = item.get('message')
    content = message.get('content') if type(message) is dict else None
    if type(content) is not list:
        return None
    kept = []
    for block in content:
        if type(block) is not dict or block.get('type') != 'tool_result':
            continue
        tool_id = block.get('tool_use_id')
        if type(tool_id) is not str or tool_id not in command_ids:
            continue
        entry = {'type': 'tool_result', 'tool_use_id': tool_id}
        if type(block.get('is_error')) is bool:
            entry['is_error'] = block['is_error']
        kept.append(entry)
    if not kept:
        return None
    compact = {'type': 'user', 'message': {'content': kept}}
    return json.dumps(compact, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'


class _Activity:
    """Count complete events before the output filters discard any of them."""

    def __init__(self):
        self.count = 0
        self.last = None

    def event(self):
        self.count += 1
        self.last = time.monotonic()

    def timeout_frame(self, stopped):
        age = '-' if self.last is None else max(0, round((stopped - self.last) * 1000))
        return f'T 1 {self.count} {age}\n'.encode('ascii')


class _ClaudeStreamFilter:
    def __init__(self, max_bytes, commands=False, withheld=None):
        # #4139: withheld is the command decision (_claude_command_withheld,
        # the Mac's own screen, unless one is given).
        self.max_bytes = max_bytes
        self._command_ids = set() if commands is True else None
        self._withheld = _claude_command_withheld if withheld is None else withheld
        self.activity = _Activity()
        self._kept_count = 0
        self._line_buf = bytearray()
        self._discard_until_newline = False
        self._oversized_scanner = None

    def _process_line(self, raw_line):
        stripped = raw_line.rstrip(b'\r')
        if not stripped.strip():
            return None
        try:
            text = stripped.decode('utf-8')
            item = json.loads(text, object_pairs_hook=_claude_unique_pairs,
                              parse_constant=_claude_reject_constant)
        except (UnicodeError, ValueError, TypeError, RecursionError):
            return stripped + b'\n'
        if type(item) is not dict:
            return stripped + b'\n'
        event_type = item.get('type')
        if type(event_type) is not str:
            return stripped + b'\n'
        self.activity.event()
        if event_type == 'result':
            return stripped + b'\n'
        if event_type == 'assistant':
            return _claude_kept_assistant_line(item, self._command_ids, self._withheld)
        if event_type == 'user' and self._command_ids is not None:
            return _claude_kept_result_line(item, self._command_ids)
        return None

    def _keep(self, data, out):
        if data is None:
            return
        self._kept_count += len(data)
        if self._kept_count > self.max_bytes:
            raise _ClaudeStreamTooLarge()
        out.extend(data)

    def _feed_oversized_scanner(self, data):
        if not data or self._oversized_scanner is None:
            return
        try:
            self._oversized_scanner.feed(data)
        except OversizedResultTooLarge:
            self._oversized_scanner = None
            raise _ClaudeStreamTooLarge() from None

    def _finish_oversized_scanner(self, out):
        scanner = self._oversized_scanner
        self._oversized_scanner = None
        if scanner is None:
            return
        try:
            kept = scanner.finish()
        except OversizedResultTooLarge:
            raise _ClaudeStreamTooLarge() from None
        if not kept:
            return
        compact = {'type': 'user', 'message': {'content': kept}}
        line = json.dumps(compact, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
        self._keep(line, out)

    def feed(self, chunk):
        out = bytearray()
        if not chunk:
            return bytes(out)
        pos = 0
        if self._discard_until_newline:
            nl = chunk.find(b'\n')
            if nl == -1:
                return bytes(out)
            # The bounded prefix identified a user or system event.
            self.activity.event()
            self._discard_until_newline = False
            pos = nl + 1
        elif self._oversized_scanner is not None:
            nl = chunk.find(b'\n')
            if nl == -1:
                self._feed_oversized_scanner(chunk)
                return bytes(out)
            self._feed_oversized_scanner(chunk[:nl])
            # The bounded prefix identified a user event.
            self.activity.event()
            self._finish_oversized_scanner(out)
            pos = nl + 1
        while pos < len(chunk):
            nl = chunk.find(b'\n', pos)
            if nl == -1:
                tail = chunk[pos:]
                if len(self._line_buf) + len(tail) > self.max_bytes:
                    take = self.max_bytes - len(self._line_buf) + 1
                    self._line_buf.extend(tail[:take])
                    if _CLAUDE_DISCARD_PREFIX.match(self._line_buf):
                        if self._command_ids and _CLAUDE_USER_PREFIX.match(self._line_buf):
                            prefix = bytes(self._line_buf)
                            self._line_buf.clear()
                            self._oversized_scanner = OversizedUserResultScanner(
                                self._command_ids,
                                max_kept_bytes=self.max_bytes - self._kept_count,
                            )
                            self._feed_oversized_scanner(prefix)
                            self._feed_oversized_scanner(tail[take:])
                            return bytes(out)
                        self._discard_until_newline = True
                        self._line_buf.clear()
                        return bytes(out)
                    raise _ClaudeStreamTooLarge()
                self._line_buf.extend(tail)
                return bytes(out)
            if self._line_buf:
                self._line_buf.extend(chunk[pos:nl])
                line = bytes(self._line_buf)
                self._line_buf.clear()
            else:
                line = chunk[pos:nl]
            self._keep(self._process_line(line), out)
            pos = nl + 1
        return bytes(out)

    def finish(self):
        out = bytearray()
        if self._oversized_scanner is not None:
            self._finish_oversized_scanner(out)
        if self._line_buf:
            line = bytes(self._line_buf)
            self._line_buf.clear()
            self._keep(self._process_line(line), out)
        return bytes(out)


class _OpenCodeStreamFilter(_ClaudeStreamFilter):
    """Keep OpenCode events, projecting Bash calls down to command evidence."""

    observe_only = False

    def _process_line(self, raw_line):
        try:
            item = json.loads(raw_line.decode('utf-8'), object_pairs_hook=_claude_unique_pairs,
                              parse_constant=_claude_reject_constant)
        except (UnicodeError, ValueError, TypeError, RecursionError):
            return None if self.observe_only else b'invalid\n'
        if type(item) is not dict:
            return None if self.observe_only else b'invalid\n'
        if type(item.get('type')) is str:
            self.activity.event()
        if self.observe_only:
            return None
        part = item.get('part')
        if (item.get('type') != 'tool_use' or type(part) is not dict or
                part.get('tool') not in _OPENCODE_COMMAND_TOOLS):
            return raw_line + b'\n'
        state = part.get('state')
        if type(state) is not dict:
            return b'invalid\n'
        inputs = state.get('input')
        text = _claude_bounded_command(inputs.get('command') if type(inputs) is dict else None)
        kept = {'input': {'command': _CLAUDE_COMMAND_LIMITS[4] if self._withheld(text) else text},
                'status': state.get('status')}
        metadata = state.get('metadata')
        if type(metadata) is dict and type(metadata.get('exit')) is int:
            kept['metadata'] = {'exit': metadata['exit']}
        error = state.get('error')
        if type(error) is dict:
            kept['error'] = {k: error[k] for k in ('code', 'name') if type(error.get(k)) is str}
        tool = {'tool': _OPENCODE_KEPT_COMMAND_TOOL, 'state': kept}
        call = part.get('callID')
        if type(call) is str and 0 < len(call) <= _CLAUDE_COMMAND_LIMITS[2]:
            tool['callID'] = call
        event = {'type': 'tool_use', 'sessionID': item.get('sessionID'), 'part': tool}
        return json.dumps(event, separators=(',', ':')).encode('ascii') + b'\n'


def _stdout_closed(poller):
    if poller is None:
        return False
    for _fd, revents in poller.poll(0):
        if revents & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
            return True
    return False


_STOP_STATE = {'defer': False, 'pending': None}


def _handle_term_signal(signum, _frame):
    # While a stop is deferred (from just before the child is spawned until
    # the runner is inside a block that cleans the child up on any exit), the
    # stop is only noted; _resume_term_signals raises it there (#3718).
    if _STOP_STATE['defer']:
        if _STOP_STATE['pending'] is None:
            _STOP_STATE['pending'] = signum
        return
    # The runner is ending: a further stop is only noted, so it cannot cut
    # the cleanup that the stop now runs short.
    _STOP_STATE['defer'] = True
    raise SystemExit(128 + signum)


def _defer_term_signals():
    _STOP_STATE['defer'] = True


def _resume_term_signals():
    # Call only where a SystemExit is covered by the child's cleanup.
    _STOP_STATE['defer'] = False
    pending = _STOP_STATE['pending']
    if pending is not None:
        _STOP_STATE['pending'] = None
        raise SystemExit(128 + pending)


def _enable_subreaper():
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        prctl = libc.prctl
        try:
            prctl.argtypes = [
                ctypes.c_int,
                ctypes.c_ulong,
                ctypes.c_ulong,
                ctypes.c_ulong,
                ctypes.c_ulong,
            ]
            prctl.restype = ctypes.c_int
        except (AttributeError, TypeError):
            pass
        return prctl(36, 1, 0, 0, 0) == 0
    except Exception:
        return False


def _reap_children():
    while True:
        try:
            pid, _status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        except OSError:
            return
        if pid == 0:
            return


def _read_process_table():
    entries = []
    if os.path.isdir('/proc'):
        try:
            names = os.listdir('/proc')
        except OSError:
            return None
        for name in names:
            if not name.isdigit():
                continue
            pid = int(name)
            try:
                with open(f'/proc/{pid}/stat', 'r', encoding='utf-8', errors='replace') as fh:
                    stat_line = fh.read()
            except OSError:
                continue
            rparen = stat_line.rfind(')')
            if rparen == -1:
                continue
            fields = stat_line[rparen + 2:].split()
            if len(fields) < 20:
                continue
            state = fields[0]
            try:
                ppid = int(fields[1])
                pgid = int(fields[2])
            except ValueError:
                continue
            start_token = fields[19]
            entries.append((pid, ppid, pgid, state, start_token))
        return entries
    ps_proc = None
    out = None
    for ps_bin in ('ps', '/bin/ps', '/usr/bin/ps'):
        try:
            ps_proc = subprocess.Popen(
                [ps_bin, '-axo', 'pid=,ppid=,pgid=,state=,lstart='],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                shell=False,
            )
            out, _ = ps_proc.communicate(timeout=2.0)
            break
        except FileNotFoundError:
            ps_proc = None
            continue
        except Exception:
            if ps_proc is not None and ps_proc.poll() is None:
                ps_proc.kill()
                try:
                    ps_proc.wait(timeout=1.0)
                except Exception:
                    pass
            return None
    if ps_proc is None or ps_proc.returncode != 0 or out is None:
        return None
    ps_pid = ps_proc.pid
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            pgid = int(parts[2])
        except ValueError:
            continue
        if pid == ps_pid:
            continue
        entries.append((pid, ppid, pgid, parts[3], parts[4].strip()))
    return entries


def _list_descendants(owner_pid, child_pgid=None):
    table = _read_process_table()
    if table is None:
        return None
    children_by_ppid = {}
    pgid_matches = []
    for pid, ppid, pgid, state, start_token in table:
        if state.startswith('Z'):
            continue
        children_by_ppid.setdefault(ppid, []).append((pid, start_token))
        if child_pgid is not None and pgid == child_pgid and pid != owner_pid:
            pgid_matches.append((pid, start_token))
    descendants = []
    seen = {owner_pid}
    queue = [owner_pid]
    for pid, start_token in pgid_matches:
        if pid not in seen:
            seen.add(pid)
            descendants.append((pid, start_token))
            queue.append(pid)
    while queue:
        current = queue.pop(0)
        for child_pid, start_token in children_by_ppid.get(current, ()):
            if child_pid in seen:
                continue
            seen.add(child_pid)
            descendants.append((child_pid, start_token))
            queue.append(child_pid)
    return descendants


def _signal_descendants(descendants, sig, known_tokens):
    for pid, start_token in descendants:
        if pid in known_tokens and known_tokens[pid] != start_token:
            continue
        known_tokens[pid] = start_token
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def _signal_fallback(proc, sig):
    try:
        os.killpg(proc.pid, sig)
    except OSError:
        pass
    if proc.poll() is None:
        try:
            os.kill(proc.pid, sig)
        except OSError:
            pass


def _kill_process_tree(proc, timeout):
    owner_pid = os.getpid()
    term_wait = min(0.1, timeout * 0.05)
    kill_wait = min(0.5, timeout * 0.1)
    known_tokens = {}

    term_deadline = time.monotonic() + term_wait
    while True:
        _reap_children()
        descendants = _list_descendants(owner_pid, proc.pid)
        if descendants is not None and not descendants and proc.poll() is not None:
            return True
        if descendants is None:
            _signal_fallback(proc, signal.SIGTERM)
        else:
            _signal_descendants(descendants, signal.SIGTERM, known_tokens)
        if time.monotonic() >= term_deadline:
            break
        time.sleep(min(0.01, max(0.0, term_deadline - time.monotonic())))

    kill_deadline = time.monotonic() + kill_wait
    while True:
        _reap_children()
        descendants = _list_descendants(owner_pid, proc.pid)
        if descendants is not None and not descendants and proc.poll() is not None:
            return True
        if descendants is None:
            _signal_fallback(proc, signal.SIGKILL)
        else:
            _signal_descendants(descendants, signal.SIGKILL, known_tokens)
        if time.monotonic() >= kill_deadline:
            break
        time.sleep(min(0.01, max(0.0, kill_deadline - time.monotonic())))

    _reap_children()
    descendants = _list_descendants(owner_pid, proc.pid)
    return proc.poll() is not None and descendants is not None and not descendants


def _agy_log_raw_path(log_path, run_real):
    # The path the CLI was given, in the form this host script can remove. A
    # relative name is resolved against the run directory; only a path inside
    # that directory is removed here.
    if type(log_path) is not str or not log_path:
        return None
    raw = log_path if os.path.isabs(log_path) else os.path.join(run_real, log_path)
    raw = os.path.normpath(raw)
    return raw if _within(raw, run_real) else None


def _read_agy_log(log_path, run_real, agy_real, max_bytes):
    # Read the bounded content of the AGY log, then remove a log that was
    # written inside the run directory so it is not collected as Developer
    # work. A symlink or other non-regular entry is never read through: the
    # target must resolve inside the run or AGY directory and open without
    # following a final symlink.
    raw = _agy_log_raw_path(log_path, run_real)
    if type(log_path) is not str or not log_path:
        return None
    if os.path.isabs(log_path):
        candidate = os.path.realpath(log_path)
    else:
        candidate = os.path.realpath(os.path.join(run_real, log_path))
    inside_run = _within(candidate, run_real)
    allowed = inside_run or (agy_real is not None and _within(candidate, agy_real))
    data = None
    if allowed:
        try:
            fd = os.open(
                candidate,
                os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) |
                getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0),
            )
        except OSError:
            fd = None
        if fd is not None:
            try:
                info = os.fstat(fd)
                if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid():
                    limit = max(0, int(max_bytes))
                    chunks = []
                    while limit > 0:
                        chunk = os.read(fd, min(65536, limit))
                        if not chunk:
                            break
                        chunks.append(chunk)
                        limit -= len(chunk)
                    data = b''.join(chunks)
            except (OSError, TypeError, ValueError):
                data = None
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
    if raw is not None and _within(os.path.realpath(os.path.dirname(raw)), run_real):
        # Unlink the entry itself (never follow it): a log the CLI left in the
        # run directory, including a symlink it made there, is not returned as
        # Developer work.
        try:
            os.unlink(raw)
        except OSError:
            pass
    return data


def _read_boot_id():
    try:
        with open('/proc/sys/kernel/random/boot_id', 'r', encoding='utf-8', errors='strict') as fh:
            value = fh.read().strip()
    except OSError:
        return None
    if not value or len(value) > 128 or any(ord(ch) < 0x21 or ord(ch) > 0x7e for ch in value):
        return None
    return value


def _exclusive_create_decision(path, payload):
    parent = os.path.dirname(path) or '/'
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix='.llmtool-launch-')
    try:
        try:
            handle = os.fdopen(fd, 'w', encoding='utf-8')
        except BaseException:
            os.close(fd)
            raise
        with handle:
            json.dump(payload, handle, separators=(',', ':'), sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.link(tmp_path, path)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _write_terminated_record(path, boot_id):
    if path is None:
        return
    term_path = path + '.terminated'
    parent = os.path.dirname(term_path) or '/'
    try:
        fd, tmp_path = tempfile.mkstemp(dir=parent, prefix='.llmtool-terminated-')
    except OSError:
        return
    try:
        try:
            handle = os.fdopen(fd, 'w', encoding='utf-8')
        except BaseException:
            os.close(fd)
            raise
        with handle:
            json.dump({'terminated': True, 'boot_id': boot_id}, handle, separators=(',', ':'), sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, term_path)
    except OSError:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _ignore_term_signals():
    # Once the runner is ending, a further stop signal must not cut its
    # cleanup or the termination record short.
    for sig_name in ('SIGTERM', 'SIGHUP'):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, signal.SIG_IGN)
            except (OSError, ValueError):
                pass


def _end_run_cleanup(proc, timeout, launch_record_path, boot_id):
    # Clean up the whole process tree on a path where the runner ends without
    # its own report (its caller is gone, its output pipe failed or it was
    # told to stop). A confirmed cleanup leaves the same termination record
    # as the paths that report (#3718), so the next clearance check can
    # release the host hold; an unconfirmed cleanup leaves none.
    _ignore_term_signals()
    cleaned = _kill_process_tree(proc, timeout)
    if cleaned:
        _write_terminated_record(launch_record_path, boot_id)
    return cleaned


def _main():
    payload = json.loads(base64.b64decode('__PAYLOAD_B64__').decode('utf-8'))
    executable = payload['executable']
    remote_dir = payload['dir']
    config_dir = payload.get('config_dir')
    signin_dir = payload.get('signin_dir')
    opencode_settings_b64 = payload.get('opencode_settings_b64')
    writable_state_dir = payload.get('writable_state_dir')
    agy_log_path = payload.get('agy_log_path')
    bound_state_dir = payload.get('bound_state_dir')
    max_log_bytes = payload.get('max_log_bytes')
    stdin_b64 = payload.get('stdin_b64')
    launch_record_path = payload.get('launch_record_path')
    sandbox_executable = payload['sandbox_executable']
    args = payload['args']
    timeout = payload['timeout']
    max_stdout = payload['max_stdout_bytes']
    max_stderr = payload['max_stderr_bytes']
    claude_stream = payload.get('claude_stream') is True
    claude_commands = claude_stream and payload.get('claude_commands') is True
    deadline = time.monotonic() + timeout
    boot_id = _read_boot_id()
    boot_frame = f'B {boot_id}\n'.encode('ascii') if boot_id is not None else b''
    _write_frame(b'LLMTOOL_RUN_V1:STARTED\n' + boot_frame)
    try:
        opencode_settings = (base64.b64decode(opencode_settings_b64, validate=True)
                             if opencode_settings_b64 is not None else None)
        stdin_bytes = (base64.b64decode(stdin_b64, validate=True)
                       if stdin_b64 is not None else None)
    except Exception:
        _write_frame(b'R SANDBOX_REFUSED\n')
        return 0

    if not sys.platform.startswith('linux'):
        _write_frame(b'R HOST_UNSUPPORTED\n')
        return 0

    if os.geteuid() == 0 or os.getuid() == 0:
        msg = b'refusing to run as uid 0\n'[:max_stderr]
        _write_frame(b'N\n')
        _write_frame(f'E {len(msg)}\n'.encode('ascii') + msg)
        _write_frame(b'X 126\n')
        return 0

    if not _enable_subreaper():
        _write_frame(b'R SUBREAPER_FAILED\n')
        return 0
    for sig_name in ('SIGTERM', 'SIGHUP'):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, _handle_term_signal)

    if time.monotonic() >= deadline:
        _write_frame(b'N\nT 1\n')
        return 0

    try:
        dir_info = os.lstat(remote_dir)
    except OSError:
        dir_info = None
    if dir_info is None or not stat.S_ISDIR(dir_info.st_mode):
        _write_frame(b'R DIRECTORY_MISSING\n')
        return 0

    host_env = {name: os.environ[name] for name in FIXED_ENV_NAMES if name in os.environ}

    if not _sandbox_tool_present(sandbox_executable):
        _write_frame(b'R SANDBOX_UNAVAILABLE\n')
        return 0
    launch_interpreter = _launch_interpreter()
    if launch_interpreter is None:
        _write_frame(b'R SANDBOX_UNAVAILABLE\n')
        return 0
    plan = _sandbox_plan(
        remote_dir, config_dir, executable, signin_dir, opencode_settings,
        writable_state_dir, bound_state_dir)
    if plan is None:
        _write_frame(b'R SANDBOX_REFUSED\n')
        return 0
    sandbox_args, cli_real, cfg_real = plan
    listener = None
    if _write_packet is not None:
        try:
            listener = _request_listener(sandbox_args, launch_interpreter)
        except OSError:
            _write_frame(b'R SANDBOX_REFUSED\n')
            return 0
    if cfg_real is not None:
        # The CLI gets the resolved config path, the one the plan binds and
        # protects, never the name as given (#3915 F1).
        host_env['CLAUDE_CONFIG_DIR'] = cfg_real
    if signin_dir is not None:
        # OpenCode reads its sign-in from $XDG_DATA_HOME/opencode, which the
        # plan binds to the host entry's directory, and its Task settings from
        # the read-only file; project and host settings are disabled so only
        # the Task's settings take effect.
        host_env['XDG_DATA_HOME'] = SANDBOX_OPENCODE_DATA_HOME
        host_env['OPENCODE_CONFIG'] = (
            SANDBOX_OPENCODE_CONFIG_DIR + '/opencode.json')
        host_env['OPENCODE_CONFIG_DIR'] = SANDBOX_OPENCODE_CONFIG_DIR
        host_env['OPENCODE_CONFIG_PROJECT_DISABLE'] = '1'
        host_env['OPENCODE_DISABLE_CLAUDE_CODE'] = '1'
        host_env['OPENCODE_DISABLE_FFF'] = '1'
        host_env['OPENCODE_FILEWATCHER_DISABLE'] = '1'
        host_env['NO_COLOR'] = '1'
        host_env['TERM'] = 'dumb'
    if writable_state_dir is not None:
        # AGY keeps its sign-in and its own state under AGY_HOME. It is given
        # the resolved directory the plan bounds, never the login home.
        host_env['AGY_HOME'] = os.path.realpath(writable_state_dir)
    if bound_state_dir is not None:
        # Codex keeps its sign-in and state under CODEX_HOME, which names the
        # fixed sandbox path the plan binds the caller's Codex home to.
        host_env['CODEX_HOME'] = SANDBOX_CODEX_HOME
    run_real = os.path.realpath(remote_dir)
    outside_dir = os.path.dirname(run_real)
    try:
        outside_info = os.lstat(outside_dir)
        outside_stat = [outside_info.st_dev, outside_info.st_ino]
    except OSError:
        outside_stat = None
    home = _login_home()
    home_stat = None
    if type(home) is str and home.startswith('/') and home != '/':
        try:
            home_info = os.lstat(home)
            home_stat = [home_info.st_dev, home_info.st_ino]
        except OSError:
            home_stat = None
    probe_spec = {
        'run_dir': run_real,
        'outside_dir': outside_dir,
        'outside_stat': outside_stat,
        'home': home,
        'home_stat': home_stat,
        'bound_paths': _sandbox_bound_paths(sandbox_args),
    }
    evidence = _sandbox_probe(
        sandbox_executable, sandbox_args, host_env, deadline - time.monotonic(),
        launch_interpreter, probe_spec)
    if evidence is None:
        _write_frame(b'R SANDBOX_UNAVAILABLE\n')
        return 0
    evidence_bytes = json.dumps(
        evidence, ensure_ascii=True, separators=(',', ':'), sort_keys=True,
    ).encode('ascii')
    _write_frame(f'P {len(evidence_bytes)}\n'.encode('ascii') + evidence_bytes)
    if time.monotonic() >= deadline:
        _write_frame(b'N\nT 1\n')
        return 0

    # From the launch decision on, a stop signal is deferred until the runner
    # is inside a block that cleans up the child on any exit, so no stop can
    # land between the spawn and that block and leave the child running or
    # the launch without a termination record (#3718).
    _defer_term_signals()
    if launch_record_path is not None:
        boot_id = _read_boot_id()
        if boot_id is None:
            _write_frame(b'R BOOT_ID_UNAVAILABLE\n')
            return 0
        try:
            _exclusive_create_decision(launch_record_path, {'decision': 'launch', 'boot_id': boot_id})
        except FileExistsError:
            _write_frame(b'R LAUNCH_DECISION_EXISTS\n')
            return 0
        except OSError:
            _write_frame(b'R LAUNCH_RECORD_FAILED\n')
            return 0

    try:
        status_r, status_w = os.pipe()
    except OSError:
        _write_terminated_record(launch_record_path, boot_id)
        _write_frame(b'R SANDBOX_UNAVAILABLE\n')
        return 0
    command = [
        sandbox_executable, *sandbox_args, '--',
        launch_interpreter, '-I', '-S', '-c', SANDBOX_LAUNCH_STEP,
        str(status_w), json.dumps(host_env, separators=(',', ':'), sort_keys=True),
        cli_real, *args,
    ]
    if _STOP_STATE['pending'] is not None:
        # Told to stop before anything was spawned: nothing runs, so the
        # launch is recorded as terminated before the stop takes effect.
        os.close(status_r)
        os.close(status_w)
        _write_terminated_record(launch_record_path, boot_id)
        _resume_term_signals()
    stdin_source = subprocess.DEVNULL
    if stdin_bytes is not None:
        # An OpenCode or Codex run takes its prompt on the CLI's input; every
        # other run still gives the CLI no input.
        stdin_source = _prompt_file(stdin_bytes)
        if stdin_source is None:
            os.close(status_r)
            os.close(status_w)
            _write_terminated_record(launch_record_path, boot_id)
            _resume_term_signals()
            _write_frame(b'R SANDBOX_REFUSED\n')
            return 0
    try:
        proc = subprocess.Popen(
            command,
            cwd=remote_dir,
            env=host_env,
            stdin=stdin_source,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            close_fds=True,
            pass_fds=(status_w,),
            start_new_session=True,
        )
    except OSError as exc:
        os.close(status_r)
        os.close(status_w)
        _write_terminated_record(launch_record_path, boot_id)
        if stdin_source is not subprocess.DEVNULL:
            stdin_source.close()
        # Nothing was spawned: a stop noted meanwhile may take effect now.
        _resume_term_signals()
        msg = f'{type(exc).__name__}: {exc}\n'.encode('utf-8', 'replace')[:max_stderr]
        _write_frame(b'N\n')
        _write_frame(f'E {len(msg)}\n'.encode('ascii') + msg)
        _write_frame(b'X 127\n')
        return 0
    if stdin_source is not subprocess.DEVNULL:
        stdin_source.close()
    os.close(status_w)

    # The CLI starts only after the sandbox setup finished: a sandbox tool
    # that fails in this run (even after a passing probe) never yields a
    # normal process exit; it ends the run as unavailable. The spawn frame is
    # written only after the launch step reports that the CLI exec succeeded.
    try:
        # A stop noted since the spawn takes effect here, where the child's
        # cleanup covers it.
        _resume_term_signals()
        outcome, status_data, deadline_hit = _await_launch(proc, status_r, deadline)
        # Defer again until the next covering block: the not-launched branch
        # below cleans up the child itself, and the launched path resumes
        # only inside the streaming block's try.
        _defer_term_signals()
    except BaseException:
        _end_run_cleanup(proc, timeout, launch_record_path, boot_id)
        os.close(status_r)
        proc.stdout.close()
        proc.stderr.close()
        raise
    if outcome != 'launched':
        cleaned = _kill_process_tree(proc, timeout)
        final = outcome if outcome == 'invalid' else _drain_status(status_r, status_data)
        os.close(status_r)
        proc.stdout.close()
        proc.stderr.close()
        if not cleaned:
            return 1
        _write_terminated_record(launch_record_path, boot_id)
        # The child tree is gone and recorded: a stop noted meanwhile may
        # take effect now, before any report write that could block.
        _resume_term_signals()
        if final == 'launched':
            # The CLI exec succeeded after all: it was launched.
            _write_frame(b'S\n')
            if deadline_hit:
                _write_frame(b'T 1 0 -\n' if claude_stream or opencode_settings is not None
                             else b'T 1\n')
                return 0
            return 1
        if final == 'exec_failed':
            # The launch step proved that the CLI exec failed.
            msg = b'the sandboxed CLI could not be started\n'[:max_stderr]
            _write_frame(b'N\n')
            _write_frame(f'E {len(msg)}\n'.encode('ascii') + msg)
            _write_frame(b'X 127\n')
            return 0
        if final == 'none':
            # No ready byte: the sandbox setup never finished.
            if deadline_hit:
                _write_frame(b'N\nT 1\n')
                return 0
            _write_frame(b'R SANDBOX_UNAVAILABLE\n')
            return 0
        # The sandbox was ready but the CLI exec outcome is unknown, or the
        # status bytes prove nothing: neither a launch nor a non-launch.
        if deadline_hit:
            _write_frame(b'T 1\n')
            return 0
        return 1
    os.close(status_r)

    out_total = 0
    err_total = 0
    stream_filter = (_ClaudeStreamFilter(max_stdout, commands=claude_commands)
                     if claude_stream else None)
    observer = None
    if opencode_settings is not None:
        if _opencode_commands_allowed(opencode_settings):
            stream_filter = _OpenCodeStreamFilter(max_stdout)
        else:
            # Preserve the unfiltered byte stream and its original size bound.
            observer = _OpenCodeStreamFilter(max_stdout)
            observer.observe_only = True
    activity_filter = stream_filter or observer

    def timeout_frame(cleaned, stopped):
        if cleaned and activity_filter is not None:
            return activity_filter.activity.timeout_frame(stopped)
        return b'T 1\n' if cleaned else b'T 0\n'

    selector = None
    cleanup_done = False
    # Everything from here to the end of the run, including the spawn frame
    # and the selector and poller setup, is inside this block: any exit,
    # including a stop signal at any point, cleans up the child (#3718).
    try:
        # A stop noted since the launch step's report takes effect here.
        _resume_term_signals()
        try:
            _write_frame(b'S\n')
        except Exception:
            # The caller is gone (the spawn frame could not be sent).
            return 1
        if listener is not None:
            # Blocked clients and replies must never hold up process cleanup.
            threading.Thread(target=_serve_requests, args=(listener,), daemon=True).start()
        selector = selectors.DefaultSelector()
        poller = None
        if hasattr(select, 'poll'):
            poller = select.poll()
            poller.register(sys.stdout.fileno(), getattr(select, 'POLLOUT', 0))
        for stream, tag in ((proc.stdout, b'O'), (proc.stderr, b'E')):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, tag)
        while selector.get_map():
            if _stdout_closed(poller):
                return 1
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                cleaned = _kill_process_tree(proc, timeout)
                cleanup_done = True
                if cleaned:
                    _write_terminated_record(launch_record_path, boot_id)
                _write_frame(timeout_frame(cleaned, now))
                return 0
            for key, _ in selector.select(min(remaining, 0.1)):
                chunk = os.read(key.fileobj.fileno(), 8192)
                if key.data == b'O' and observer is not None and out_total + len(chunk) <= max_stdout:
                    if chunk:
                        observer.feed(chunk)
                    else:
                        observer.finish()
                if not chunk:
                    if key.data == b'O' and stream_filter is not None:
                        try:
                            kept = stream_filter.finish()
                        except _ClaudeStreamTooLarge:
                            cleaned = _kill_process_tree(proc, timeout)
                            cleanup_done = True
                            if cleaned:
                                _write_terminated_record(launch_record_path, boot_id)
                            _write_frame(b'L stdout 1\n' if cleaned else b'L stdout 0\n')
                            return 0
                        if kept:
                            _write_frame(b'O ' + f'{len(kept)}\n'.encode('ascii') + kept)
                    selector.unregister(key.fileobj)
                    continue
                if key.data == b'O':
                    if stream_filter is not None:
                        try:
                            kept = stream_filter.feed(chunk)
                        except _ClaudeStreamTooLarge:
                            cleaned = _kill_process_tree(proc, timeout)
                            cleanup_done = True
                            if cleaned:
                                _write_terminated_record(launch_record_path, boot_id)
                            _write_frame(b'L stdout 1\n' if cleaned else b'L stdout 0\n')
                            return 0
                        if kept:
                            _write_frame(b'O ' + f'{len(kept)}\n'.encode('ascii') + kept)
                        continue
                    out_total += len(chunk)
                    if out_total > max_stdout:
                        cleaned = _kill_process_tree(proc, timeout)
                        cleanup_done = True
                        if cleaned:
                            _write_terminated_record(launch_record_path, boot_id)
                        _write_frame(b'L stdout 1\n' if cleaned else b'L stdout 0\n')
                        return 0
                else:
                    err_total += len(chunk)
                    if err_total > max_stderr:
                        cleaned = _kill_process_tree(proc, timeout)
                        cleanup_done = True
                        if cleaned:
                            _write_terminated_record(launch_record_path, boot_id)
                        _write_frame(b'L stderr 1\n' if cleaned else b'L stderr 0\n')
                        return 0
                _write_frame(key.data + f' {len(chunk)}\n'.encode('ascii') + chunk)
        while True:
            if _stdout_closed(poller):
                return 1
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                cleaned = _kill_process_tree(proc, timeout)
                cleanup_done = True
                if cleaned:
                    _write_terminated_record(launch_record_path, boot_id)
                _write_frame(timeout_frame(cleaned, now))
                return 0
            try:
                code = proc.wait(timeout=min(remaining, 0.1))
                break
            except subprocess.TimeoutExpired:
                continue
        cleaned = _kill_process_tree(proc, timeout)
        cleanup_done = True
        if not cleaned:
            return 1
        _write_terminated_record(launch_record_path, boot_id)
        if agy_log_path is not None:
            log_data = _read_agy_log(
                agy_log_path, os.path.realpath(remote_dir),
                os.path.realpath(writable_state_dir) if writable_state_dir is not None else None,
                max_log_bytes if type(max_log_bytes) is int else 0)
            if log_data is not None:
                _write_frame(f'G {len(log_data)}\n'.encode('ascii') + log_data)
        _write_frame(f'X {code}\n'.encode('ascii'))
        return 0
    except (BrokenPipeError, OSError):
        return 1
    finally:
        # Inline, not a call: no stop can be raised between here and the
        # cleanup below.
        _STOP_STATE['defer'] = True
        if not cleanup_done:
            # The caller is gone (output pipe closed or failed) or the runner
            # was told to stop (SIGTERM, SIGHUP): no report reaches the
            # caller, but a confirmed cleanup is still recorded (#3718).
            _end_run_cleanup(proc, timeout, launch_record_path, boot_id)
        if selector is not None:
            selector.close()
        proc.stdout.close()
        proc.stderr.close()


if __name__ == '__main__':
    try:
        _exit_code = _main()
    finally:
        _remove_staging()
    raise SystemExit(_exit_code)
'''
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__SANDBOX_LAUNCH_STEP_LITERAL__', repr(SANDBOX_LAUNCH_STEP), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__SANDBOX_PROBE_STEP_LITERAL__', repr(SANDBOX_PROBE_STEP), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__SANDBOX_CONFIG_BEHAVIOUR_PATHS_LITERAL__', repr(SANDBOX_CONFIG_BEHAVIOUR_PATHS), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__SANDBOX_OPENCODE_CONFIG_DIR_LITERAL__', repr(SANDBOX_OPENCODE_CONFIG_DIR), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__SANDBOX_CODEX_HOME_LITERAL__', repr(SANDBOX_CODEX_HOME), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__CLAUDE_COMMAND_LIMITS_LITERAL__', repr(_CLAUDE_COMMAND_LIMITS), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__OPENCODE_DENY_ALL_LITERAL__', repr(_OPENCODE_DENY_ALL), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__OPENCODE_COMMAND_ALLOW_LITERAL__', repr(_OPENCODE_COMMAND_ALLOW), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__OPENCODE_COMMAND_TOOLS_LITERAL__',
    repr(opencode_run_commands.COMMAND_TOOLS), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__OPENCODE_KEPT_COMMAND_TOOL_LITERAL__',
    repr(opencode_run_commands.KEPT_COMMAND_TOOL), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__CLAUDE_COMMAND_SCREEN_SOURCE__', claude_run_commands.host_screen_source(), 1)
_REMOTE_SCRIPT_TEMPLATE = _REMOTE_SCRIPT_TEMPLATE.replace(
    '__OVERSIZED_RESULT_SCANNER_SOURCE__', oversized_result_scan.host_scanner_source(), 1)

# #4202: the host's own refusal when its probe did not prove a required point.
_BOUNDARY_REFUSAL_FRAME = b'R BOUNDARY_UNPROVED'
# The line after which the host compares its probe with the requirement: the
# probe's evidence is already written, and nothing is launched or recorded as
# launched yet (no launch record, no spawn).
_PROBE_FRAME_LINE = (
    "    _write_frame(f'P {len(evidence_bytes)}\\n'.encode('ascii') + evidence_bytes)\n")
# Added to the host script only for a run that carries a requirement, so a run
# without one sends exactly the script main sends. A point counts as proved
# only when the probe reports the literal True for it; a missing or malformed
# requirement in the payload is refused the same way.
_REQUIRED_POINTS_CHECK = (
    "    required_points = payload.get('required_points')\n"
    "    if (type(required_points) is not list or not required_points or\n"
    "            any(type(point) is not str or point not in "
    + repr(REQUIRED_POINT_NAMES) + " for point in required_points) or\n"
    "            any(evidence.get(point) is not True for point in required_points)):\n"
    "        _write_frame(" + repr(_BOUNDARY_REFUSAL_FRAME + b'\n') + ")\n"
    "        return 0\n"
)
if _REMOTE_SCRIPT_TEMPLATE.count(_PROBE_FRAME_LINE) != 1:
    raise RuntimeError('remote script has no single probe frame line')


def _script_with_required_points(template: str) -> str:
    """The host script with the requirement check right after the probe frame."""
    if template.count(_PROBE_FRAME_LINE) != 1:
        raise RouteError(REMOTE_RUN_INVALID)
    return template.replace(_PROBE_FRAME_LINE, _PROBE_FRAME_LINE + _REQUIRED_POINTS_CHECK, 1)


# #4950: the two host script places that differ for a run directory prepared
# with a practice repository: the probe step, and the digest's mark (the same
# as remote_sandbox_evidence.evidence_digest adds). Only a run with the option
# gets them, so every other run sends exactly the script main sends.
_PRACTICE_SCRIPT_CHANGES = (
    ('SANDBOX_PROBE_STEP = ' + repr(SANDBOX_PROBE_STEP) + '\n',
     'SANDBOX_PROBE_STEP = '
     + repr(remote_sandbox_evidence.SANDBOX_PRACTICE_PROBE_STEP) + '\n'),
    ("        'sandbox_args': list(sandbox_args),\n",
     "        'practice': True,\n        'sandbox_args': list(sandbox_args),\n"),
)
if any(_REMOTE_SCRIPT_TEMPLATE.count(old) != 1 for old, _new in _PRACTICE_SCRIPT_CHANGES):
    raise RuntimeError('remote script has no single place for the practice probe')


def _script_with_practice(template: str) -> str:
    """The host script whose probe needs the practice repository."""
    for old, new in _PRACTICE_SCRIPT_CHANGES:
        if template.count(old) != 1:
            raise RouteError(REMOTE_RUN_INVALID)
        template = template.replace(old, new, 1)
    return template


def _has_control_or_dot_segment(value: str) -> bool:
    if any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in value):
        return True
    parts = value.split('/')
    return any(part in ('.', '..') for part in parts)


def _validate_host(host: Any) -> str:
    if (type(host) is not str or not host or '..' in host or
            host.startswith('-') or host.startswith('.') or host.endswith('.') or
            _HOST_RE.fullmatch(host) is None):
        raise RouteError(REMOTE_TARGET_INVALID)
    return host


def _validate_user(user: Any) -> str:
    if type(user) is not str or _USER_RE.fullmatch(user) is None or user.lower() == 'root':
        raise RouteError(REMOTE_TARGET_INVALID)
    return user


def _validate_remote_path(path: Any, *, allow_slash_only: bool) -> str:
    if type(path) is not str or not path:
        raise RouteError(REMOTE_TARGET_INVALID)
    if path == '/' and allow_slash_only:
        return path
    if (not allow_slash_only and path.endswith('/')) or _ABS_POSIX_PATH_RE.fullmatch(path) is None:
        raise RouteError(REMOTE_TARGET_INVALID)
    if _has_control_or_dot_segment(path):
        raise RouteError(REMOTE_TARGET_INVALID)
    return path


def _validate_expected_executable(executable: Any) -> str:
    if (type(executable) is not str or not executable or
            not os.path.isabs(executable) or
            any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in executable)):
        raise RouteError(REMOTE_TARGET_INVALID)
    return executable


def _validate_prompt(prompt: Any) -> bytes:
    """Return the prompt bytes a remote OpenCode run puts on the CLI input."""
    if type(prompt) is str:
        if not prompt:
            raise RouteError(REMOTE_RUN_INVALID)
        try:
            raw = prompt.encode('utf-8')
        except UnicodeError:
            raise RouteError(REMOTE_RUN_INVALID) from None
    elif type(prompt) is bytes:
        raw = prompt
    else:
        raise RouteError(REMOTE_RUN_INVALID)
    if not raw or len(raw) > MAX_PROMPT_BYTES:
        raise RouteError(REMOTE_RUN_INVALID)
    return raw


def _path_within(path: str, top: str) -> bool:
    if top == '/':
        return True
    return path == top or path.startswith(top + '/')


def _agy_log_argument(argv: Sequence[str]) -> str:
    """Return the one value of the AGY run's ``--log-file`` argument."""
    found = []
    skip = False
    for index, item in enumerate(argv):
        if skip:
            skip = False
            continue
        if item in ('-p', '--prompt'):
            # The prompt is the next token, whatever it looks like.
            skip = True
            continue
        if item.startswith('--prompt='):
            continue
        if item == '--log-file':
            if index + 1 >= len(argv):
                raise RouteError(REMOTE_RUN_INVALID)
            found.append(argv[index + 1])
        elif item.startswith('--log-file='):
            found.append(item.split('=', 1)[1])
    if len(found) != 1:
        raise RouteError(REMOTE_RUN_INVALID)
    return found[0]


def _agy_prompt_bytes(argv: Sequence[str]) -> bytes | None:
    """Return the prompt bytes an AGY run carries in its own arguments."""
    skip = False
    for index, item in enumerate(argv):
        if skip:
            skip = False
            continue
        if item == '--log-file':
            # The log path is the next token, whatever it looks like.
            skip = True
            continue
        if item.startswith('--log-file='):
            continue
        if item in ('-p', '--prompt'):
            if index + 1 < len(argv):
                return argv[index + 1].encode('utf-8', 'replace')
        elif item.startswith('--prompt='):
            return item.split('=', 1)[1].encode('utf-8', 'replace')
    return None


def _validate_agy_log_path(value: Any, remote_dir: str, writable_state_dir: str) -> tuple[str, str | None]:
    """Refuse a log path that is not a safe file in the run or AGY directory.

    Returns the path as given and, when it names a file inside the run
    directory, its relative path there so the caller can keep that file out of
    the collected Developer work.
    """
    if (type(value) is not str or not value or '\x00' in value or '\\' in value or
            any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        raise RouteError(REMOTE_RUN_INVALID)
    run_real = os.path.realpath(remote_dir)
    agy_real = os.path.realpath(writable_state_dir)
    if os.path.isabs(value):
        resolved = os.path.realpath(os.path.normpath(value))
        if _path_within(resolved, agy_real):
            # An absolute log lives in the one state directory the host entry
            # names, outside the collected run tree.
            return value, None
        raise RouteError(REMOTE_RUN_INVALID)
    parts = value.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise RouteError(REMOTE_RUN_INVALID)
    resolved = os.path.realpath(os.path.join(run_real, value))
    if not _path_within(resolved, run_real):
        raise RouteError(REMOTE_RUN_INVALID)
    return value, value


def _encode_opencode_settings(settings: Any) -> bytes:
    """Return the canonical bytes of the Task's OpenCode settings."""
    if not isinstance(settings, Mapping) or not settings:
        raise RouteError(REMOTE_RUN_INVALID)
    try:
        return json.dumps(dict(settings), ensure_ascii=True, sort_keys=True,
                          separators=(',', ':'), allow_nan=False).encode('ascii')
    except (TypeError, ValueError):
        raise RouteError(REMOTE_RUN_INVALID) from None


def _validate_port(port: Any) -> int | None:
    if port is None:
        return None
    if type(port) is not int or not 1 <= port <= 65535:
        raise RouteError(REMOTE_TARGET_INVALID)
    return port


def _validate_byte_bound(value: Any) -> int:
    if type(value) is not int or value < 1:
        raise RouteError(REMOTE_TARGET_INVALID)
    return value


def _validate_timeout(timeout: Any) -> int | float:
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise RouteError(REMOTE_RUN_INVALID)
    return timeout


def _wait_bounds() -> tuple[float, float]:
    """Return (start bound, allowance), both read now; refuse invalid values."""
    allowance = REMOTE_HOST_REPORT_ALLOWANCE
    start_bound = REMOTE_HOST_START_BOUND
    for value in (allowance, start_bound):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise RouteError(REMOTE_RUN_INVALID)
    if not 0 < start_bound < allowance:
        raise RouteError(REMOTE_RUN_INVALID)
    return float(start_bound), float(allowance)


def remote_call_max_wait(timeout: int | float) -> float:
    """Return the fixed maximum the caller waits for one call with ``timeout``.

    The runner's total wait for one call (connection, host start, run, the
    host's cleanup and its report) never exceeds this value: the given limit
    plus ``REMOTE_HOST_REPORT_ALLOWANCE``. Raises ``RouteError``
    (``REMOTE_RUN_INVALID``) for an invalid limit or allowance.
    """
    valid_timeout = _validate_timeout(timeout)
    _start_bound, allowance = _wait_bounds()
    return float(valid_timeout) + allowance


class HostReportWait(float):
    """The wait a runner call gives its transport (#3718).

    As a number it is the call's remaining fixed maximum wait in seconds, so a
    transport that does not follow the host's start report still ends within
    that maximum. The default SSH transport also uses the anchors it carries
    (``time.monotonic`` values and seconds):

    - ``start_deadline``: the host's start report must arrive by then;
    - ``report_after_start``: how long to wait for the host's report once its
      start report arrived (the host's limit plus the report allowance left
      after the start bound);
    - ``final_deadline``: the call's fixed maximum; never waited past.
    """

    start_deadline: float
    report_after_start: float
    final_deadline: float

    def __new__(
        cls,
        value: float,
        *,
        start_deadline: float,
        report_after_start: float,
        final_deadline: float,
    ) -> 'HostReportWait':
        wait = super().__new__(cls, value)
        wait.start_deadline = float(start_deadline)
        wait.report_after_start = float(report_after_start)
        wait.final_deadline = float(final_deadline)
        return wait


def _ssh_transport(argv: Sequence[str], script: str, timeout: int | float) -> subprocess.CompletedProcess[bytes]:
    if isinstance(timeout, HostReportWait):
        return _start_anchored_transport(argv, script, timeout)
    return subprocess.run(
        list(argv),
        input=script.encode('utf-8'),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        shell=False,
        check=False,
    )


def _owned_connection(argv, source, script, write_fd, deadline, state):
    """Expose only this worker's SSH child to its supervising reader."""
    with subprocess.Popen(argv, stdin=subprocess.PIPE if source is None else source,
                          stdout=write_fd, stderr=subprocess.PIPE, shell=False) as child:
        state['child'] = child
        try:
            _, stderr = child.communicate(
                input=script if source is None else None,
                timeout=max(deadline - time.monotonic(), 0.001))
        except BaseException:
            child.kill()
            raise
        return subprocess.CompletedProcess(argv, child.returncode, None, stderr)


def _start_anchored_transport(
    argv: Sequence[str],
    script: str,
    wait: HostReportWait,
) -> subprocess.CompletedProcess[bytes]:
    """Run ``argv`` with ``script`` on stdin; follow the host's start report.

    The command runs in a worker thread bounded by
    the call's fixed maximum (``wait.final_deadline``), with its stdout sent
    to a pipe that this thread reads as the host writes it. This thread waits
    for the host's start report (the STARTED header) until
    ``wait.start_deadline``; once it arrives, it waits for the rest of the
    host's report until ``wait.report_after_start`` seconds after that moment,
    and never past ``wait.final_deadline``. When a deadline passes first, it
    raises ``subprocess.TimeoutExpired`` carrying the output received so far
    (the caller then treats the cleanup as unknown). The command itself is
    then still ended by the worker at the fixed maximum at the latest;
    the caller no longer waits for it.
    """
    argv_list = list(argv)
    script_bytes = script.encode('utf-8')
    channel = getattr(wait, 'request_channel', None)
    read_fd, write_fd = os.pipe()
    state: dict[str, Any] = {}
    done = threading.Event()
    run = developer_run_stop.current()
    supervised = run is not None and run.fd is not None

    def _work() -> None:
        source = None
        try:
            if channel is not None:
                source = channel.start(script_bytes)
            if supervised:
                state['result'] = _owned_connection(
                    argv_list, source, script_bytes, write_fd, wait.final_deadline, state)
                return
            state['result'] = subprocess.run(
                argv_list,
                **({'input': script_bytes} if source is None else {'stdin': source}),
                stdout=write_fd,
                stderr=subprocess.PIPE,
                timeout=max(wait.final_deadline - time.monotonic(), 0.001),
                shell=False,
                check=False,
            )
        except BaseException as exc:  # handed to the waiting thread
            state['error'] = exc
        finally:
            if source is not None:
                source.close()
            try:
                os.close(write_fd)
            except OSError:
                pass
            done.set()

    worker = threading.Thread(target=_work, name='llmtool-remote-run', daemon=True)
    try:
        worker.start()
    except BaseException:
        os.close(read_fd)
        os.close(write_fd)
        raise

    received = bytearray()
    started = False
    deadline = min(wait.start_deadline, wait.final_deadline)
    eof = False
    disconnected = False
    try:
        while True:
            finished = done.is_set()
            if supervised and not disconnected and not finished and run.poll():
                child = state.get('child')
                if child is not None:
                    # Popen checks whether its own child has already exited.
                    # The worker still owns communicate/wait and reaping.
                    child.kill()
                    disconnected = True
            if finished:
                poll = 0.0
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                poll = min(remaining, _STREAM_POLL_SECONDS)
            readable, _w, _x = select.select([read_fd], [], [], poll)
            if readable:
                chunk = os.read(read_fd, 65536)
                if not chunk:
                    eof = True
                    break
                received.extend(channel.feed(chunk) if channel is not None else chunk)
                if (not started and len(received) >= len(_STARTED_HEADER) and
                        received.startswith(_STARTED_HEADER)):
                    # The host's clock started when it wrote this header.
                    started = True
                    deadline = min(time.monotonic() + wait.report_after_start, wait.final_deadline)
                continue
            if finished:
                break
        if eof and not done.is_set():
            # Every writer closed the pipe; the worker is finishing.
            done.wait(max(deadline - time.monotonic(), 0.0))
        if not done.is_set():
            raise subprocess.TimeoutExpired(argv_list, float(wait), output=bytes(received))
    finally:
        if channel is not None:
            channel.close()
        os.close(read_fd)

    error = state.get('error')
    if error is not None:
        if isinstance(error, subprocess.TimeoutExpired):
            partial = bytes(received)
            if not partial and type(error.output) is bytes:
                partial = error.output
            raise subprocess.TimeoutExpired(
                argv_list, float(wait), output=partial, stderr=error.stderr) from None
        raise error
    result = state['result']
    stdout = bytes(received)
    result_stdout = getattr(result, 'stdout', None)
    if not stdout and type(result_stdout) is bytes:
        stdout = result_stdout
    return subprocess.CompletedProcess(
        argv_list, getattr(result, 'returncode', None), stdout, getattr(result, 'stderr', None))


class _RemoteTimeout(TimeoutError):
    stopped_run = None
    commands = None

    def __init__(self, cleanup_confirmed: bool) -> None:
        super().__init__('remote process timed out')
        self.cleanup_confirmed = cleanup_confirmed


class _RemoteOutputTooLarge(RouteError):
    def __init__(self, cleanup_confirmed: bool) -> None:
        super().__init__(REMOTE_OUTPUT_TOO_LARGE, facts={'result_known': False})
        self.cleanup_confirmed = cleanup_confirmed


class _RemoteHostRefusal(RouteError):
    def __init__(self, code: str) -> None:
        super().__init__(code, facts={'cli_started': False})


def _is_valid_boot_id(value: Any) -> bool:
    return (
        type(value) is str and
        1 <= len(value) <= 128 and
        all(0x21 <= ord(ch) <= 0x7e for ch in value)
    )


_HOST_REFUSAL_CODES = {
    b'R HOST_UNSUPPORTED': REMOTE_HOST_UNSUPPORTED,
    b'R SUBREAPER_FAILED': REMOTE_SUBREAPER_FAILED,
    b'R DIRECTORY_MISSING': REMOTE_DIRECTORY_MISSING,
    b'R LAUNCH_DECISION_EXISTS': REMOTE_LAUNCH_DECISION_EXISTS,
    b'R BOOT_ID_UNAVAILABLE': REMOTE_CONNECTION_FAILED,
    b'R LAUNCH_RECORD_FAILED': REMOTE_CONNECTION_FAILED,
    b'R SANDBOX_UNAVAILABLE': REMOTE_SANDBOX_UNAVAILABLE,
    b'R SANDBOX_REFUSED': REMOTE_SANDBOX_REFUSED,
}


def _new_launch_progress() -> dict[str, bool]:
    return {'spawned': False, 'not_spawned': False, 'contradicted': False}


def _launch_state_from_progress(progress: Mapping[str, bool]) -> str:
    """Name the launch state that the parsed host frames prove.

    Only the host script's own spawn frame proves a launch; the host writes it
    only after the launch step reported that the CLI exec succeeded. Only a
    consistent pre-spawn report proves that nothing was started: an ``R``
    refusal as the complete last frame of the stream, with no spawn, output or
    ``N`` frame before it, or ``N`` followed by nothing but its stderr message
    and its own closing ``X`` or ``T 1`` frame. Anything else, including a
    stream cut after ``N``, any frame after a refusal and any contradictory
    frames, is uncertain (or launched when a spawn frame is among them).
    """
    if progress.get('spawned') is True:
        return LAUNCH_STATE_LAUNCHED
    if progress.get('contradicted') is True:
        return LAUNCH_STATE_UNCERTAIN
    if progress.get('not_spawned') is True:
        return LAUNCH_STATE_NOT_LAUNCHED
    return LAUNCH_STATE_UNCERTAIN


def _frame_allowed_after_not_spawned(header: bytes) -> bool:
    return header.startswith(b'E ') or header.startswith(b'X ') or header in (b'T', b'T 1')


# #3484 on a host (#3718): count only the part of a Claude stream-json that the
# Mac run keeps. A user or system line is dropped without buffering past the
# bound; a result line is kept whole and an assistant line is trimmed to its
# Read/Glob/Grep inputs, exactly as the Mac collector trims it. A line with no
# string "type" is not a stream event and is kept, so a runner's own output is
# never lost. The host script carries the same filter (see the template).
_CLAUDE_DISCARD_PREFIX = re.compile(rb'^\s*\{\s*"type"\s*:\s*"(?:user|system)"\s*[,}]')
_CLAUDE_USER_PREFIX = re.compile(rb'^\s*\{\s*"type"\s*:\s*"user"\s*[,}]')
_CLAUDE_OBSERVED_READ_TOOLS = frozenset(('Read', 'Glob', 'Grep'))


class _ClaudeStreamTooLarge(Exception):
    """The kept part of a Claude stream exceeds its byte bound."""


def _claude_unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _claude_reject_constant(_value):
    raise ValueError('invalid JSON constant')


def _claude_kept_assistant_line(item, command_ids=None, withheld=None):
    message = item.get('message')
    if type(message) is not dict:
        return None
    content = message.get('content')
    if type(content) is not list:
        return None
    kept_blocks = []
    for block in content:
        if type(block) is not dict or block.get('type') != 'tool_use':
            continue
        name = block.get('name')
        if command_ids is not None and name == claude_run_commands.COMMAND_TOOL:
            # #4139: only the call id and the bounded command, or the
            # withheld marker for a command the decision withholds.
            kept_blocks.append(claude_run_commands.kept_tool_use(
                block, command_ids, withheld))
            continue
        if name not in _CLAUDE_OBSERVED_READ_TOOLS:
            continue
        tool_input = block.get('input')
        kept_input = (
            {key: tool_input[key] for key in ('file_path', 'path') if key in tool_input}
            if type(tool_input) is dict else None
        )
        kept_blocks.append({'type': 'tool_use', 'name': name, 'input': kept_input})
    if not kept_blocks:
        return None
    compact = {'type': 'assistant', 'message': {'content': kept_blocks}}
    return json.dumps(compact, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'


class _ClaudeStreamFilter:
    """Keep and count only the bounded part a Mac run keeps (#3484).

    Memory stays bounded by ``max_bytes`` plus one line: a user or system line
    over the bound is discarded as it arrives, without being held whole.

    #4139: with ``commands`` True (the call's arguments gave the run the
    command tool) a command call keeps only its id and bounded command, and
    its result only its id and error flag; the same bound counts them. A
    command the decision ``withheld`` (claude_run_commands.command_withheld,
    the screen the host carries, unless one is given) withholds keeps only
    the withheld marker, as the host sends it.
    """

    def __init__(self, max_bytes, commands=False, withheld=None):
        self.max_bytes = max_bytes
        self._command_ids = set() if commands is True else None
        self._withheld = withheld
        self._kept_count = 0
        self._line_buf = bytearray()
        self._discard_until_newline = False
        self._oversized_scanner = None

    def _process_line(self, raw_line):
        stripped = raw_line.rstrip(b'\r')
        if not stripped.strip():
            return None
        try:
            text = stripped.decode('utf-8')
            item = json.loads(text, object_pairs_hook=_claude_unique_pairs,
                              parse_constant=_claude_reject_constant)
        except (UnicodeError, ValueError, TypeError, RecursionError):
            return stripped + b'\n'
        if type(item) is not dict:
            return stripped + b'\n'
        event_type = item.get('type')
        if type(event_type) is not str:
            return stripped + b'\n'
        if event_type == 'result':
            return stripped + b'\n'
        if event_type == 'assistant':
            return _claude_kept_assistant_line(item, self._command_ids, self._withheld)
        if event_type == 'user' and self._command_ids is not None:
            return claude_run_commands.kept_result_line(item, self._command_ids)
        return None

    def _keep(self, data, out):
        if data is None:
            return
        self._kept_count += len(data)
        if self._kept_count > self.max_bytes:
            raise _ClaudeStreamTooLarge()
        out.extend(data)

    def _feed_oversized_scanner(self, data):
        if not data or self._oversized_scanner is None:
            return
        try:
            self._oversized_scanner.feed(data)
        except oversized_result_scan.OversizedResultTooLarge:
            self._oversized_scanner = None
            raise _ClaudeStreamTooLarge() from None

    def _finish_oversized_scanner(self, out):
        scanner = self._oversized_scanner
        self._oversized_scanner = None
        if scanner is None:
            return
        try:
            kept = scanner.finish()
        except oversized_result_scan.OversizedResultTooLarge:
            raise _ClaudeStreamTooLarge() from None
        if not kept:
            return
        compact = {'type': 'user', 'message': {'content': kept}}
        line = json.dumps(compact, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
        self._keep(line, out)

    def feed(self, chunk):
        out = bytearray()
        if not chunk:
            return bytes(out)
        pos = 0
        if self._discard_until_newline:
            nl = chunk.find(b'\n')
            if nl == -1:
                return bytes(out)
            self._discard_until_newline = False
            pos = nl + 1
        elif self._oversized_scanner is not None:
            nl = chunk.find(b'\n')
            if nl == -1:
                self._feed_oversized_scanner(chunk)
                return bytes(out)
            self._feed_oversized_scanner(chunk[:nl])
            self._finish_oversized_scanner(out)
            pos = nl + 1
        while pos < len(chunk):
            nl = chunk.find(b'\n', pos)
            if nl == -1:
                tail = chunk[pos:]
                if len(self._line_buf) + len(tail) > self.max_bytes:
                    take = self.max_bytes - len(self._line_buf) + 1
                    self._line_buf.extend(tail[:take])
                    if _CLAUDE_DISCARD_PREFIX.match(self._line_buf):
                        if self._command_ids and _CLAUDE_USER_PREFIX.match(self._line_buf):
                            prefix = bytes(self._line_buf)
                            self._line_buf.clear()
                            self._oversized_scanner = oversized_result_scan.OversizedUserResultScanner(
                                self._command_ids,
                                max_kept_bytes=self.max_bytes - self._kept_count,
                            )
                            self._feed_oversized_scanner(prefix)
                            self._feed_oversized_scanner(tail[take:])
                            return bytes(out)
                        self._discard_until_newline = True
                        self._line_buf.clear()
                        return bytes(out)
                    raise _ClaudeStreamTooLarge()
                self._line_buf.extend(tail)
                return bytes(out)
            if self._line_buf:
                self._line_buf.extend(chunk[pos:nl])
                line = bytes(self._line_buf)
                self._line_buf.clear()
            else:
                line = chunk[pos:nl]
            self._keep(self._process_line(line), out)
            pos = nl + 1
        return bytes(out)

    def finish(self):
        out = bytearray()
        if self._oversized_scanner is not None:
            self._finish_oversized_scanner(out)
        if self._line_buf:
            line = bytes(self._line_buf)
            self._line_buf.clear()
            self._keep(self._process_line(line), out)
        return bytes(out)


def _command_events(stdout):
    for line in stdout.split(b'\n'):
        try:
            event = json.loads(line.decode('utf-8'), object_pairs_hook=_claude_unique_pairs,
                               parse_constant=_claude_reject_constant)
        except (UnicodeError, ValueError, TypeError, RecursionError):
            continue
        if type(event) is dict:
            yield event


def _parse_framed_output(
    raw: bytes,
    *,
    max_stdout_bytes: int,
    max_stderr_bytes: int,
    boot_id_holder: list[str | None] | None = None,
    log_holder: list[bytes | None] | None = None,
    evidence_holder: list[dict[str, Any] | None] | None = None,
    max_log_bytes: int = MAX_AGY_LOG_BYTES,
    progress: dict[str, bool] | None = None,
    claude_stream: bool = False,
    claude_commands: bool = False,
    opencode_commands: bool = False,
    points_required: bool = False,
) -> tuple[int, bytes, bytes]:
    if not raw.startswith(_STARTED_HEADER):
        raise RouteError(REMOTE_CONNECTION_FAILED, facts={'result_known': False})

    pos = len(_STARTED_HEADER)
    total_len = len(raw)
    out_buf = bytearray()
    err_buf = bytearray()
    claude_filter = (
        _ClaudeStreamFilter(max_stdout_bytes, commands=claude_commands is True)
        if claude_stream else None)
    # #4202: the host's boundary refusal is a known frame only for a call that
    # sent a requirement; for any other call it stays an unknown frame, as on
    # main.
    refusal_codes = (
        {**_HOST_REFUSAL_CODES, _BOUNDARY_REFUSAL_FRAME: REMOTE_BOUNDARY_UNPROVED}
        if points_required is True else _HOST_REFUSAL_CODES)
    seen = {'spawned': False, 'not_spawned': False, 'refused': False, 'output': False,
            'probe': False}
    if progress is None:
        progress = _new_launch_progress()

    def _contradiction() -> RouteError:
        progress['contradicted'] = True
        return RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})

    while pos < total_len:
        nl = raw.find(b'\n', pos)
        if nl == -1:
            raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})
        header = raw[pos:nl]
        pos = nl + 1

        if header == b'S':
            # A spawn frame always counts, even when it contradicts an
            # earlier frame: the CLI may have started.
            contradicted = seen['spawned'] or seen['not_spawned'] or seen['refused']
            seen['spawned'] = True
            progress['spawned'] = True
            if contradicted:
                raise _contradiction()
            continue
        if seen['refused']:
            # A refusal is the host's last frame; anything after it
            # contradicts it (a later spawn frame is handled above).
            raise _contradiction()
        if seen['not_spawned'] and not _frame_allowed_after_not_spawned(header):
            # After the host said it started nothing, only its stderr message
            # and its closing frame may follow; anything else contradicts it.
            raise _contradiction()
        if header == b'N':
            if seen['spawned'] or seen['output']:
                raise _contradiction()
            seen['not_spawned'] = True
            continue
        if header in refusal_codes:
            if seen['spawned'] or seen['output']:
                raise _contradiction()
            if header == _BOUNDARY_REFUSAL_FRAME and not seen['probe']:
                # The host refuses this way only after it wrote its probe's
                # evidence; without it the refusal is not the host's.
                raise _contradiction()
            if pos != total_len:
                # Validate the rest of the stream before the refusal counts:
                # it proves a non-launch only as the complete last frame.
                seen['refused'] = True
                continue
            progress['not_spawned'] = True
            raise _RemoteHostRefusal(refusal_codes[header])

        if header.startswith(b'T 1 ') and seen['spawned'] and pos == total_len:
            match = re.fullmatch(rb'T 1 (0 -|[1-9][0-9]{0,17} [0-9]{1,18})', header)
            if match is None:
                raise _contradiction()
            count, age = match[1].split()
            stop = _RemoteTimeout(True)
            stop.stopped_run = {'launch_state': LAUNCH_STATE_LAUNCHED, 'stop_confirmed': True,
                                'event_count': int(count),
                                'last_event_age_ms': None if age == b'-' else int(age)}
            if claude_commands:
                stop.commands = claude_run_commands.collect_commands(_command_events(out_buf))
            elif opencode_commands:
                stop.commands = opencode_run_commands.collect_commands(_command_events(out_buf))
            raise stop
        if header in (b'T', b'T 1'):
            if seen['not_spawned']:
                if pos != total_len:
                    raise _contradiction()
                progress['not_spawned'] = True
            raise _RemoteTimeout(True)
        if header == b'T 0':
            raise _RemoteTimeout(False)
        if header in (b'L stdout', b'L stderr', b'L stdout 1', b'L stderr 1'):
            raise _RemoteOutputTooLarge(True)
        if header in (b'L stdout 0', b'L stderr 0'):
            raise _RemoteOutputTooLarge(False)
        if header.startswith(b'X '):
            if pos != total_len:
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})
            try:
                exit_code = int(header[2:].decode('ascii'))
            except (UnicodeError, ValueError):
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False}) from None
            if seen['not_spawned']:
                progress['not_spawned'] = True
            if claude_filter is not None:
                try:
                    out_buf.extend(claude_filter.finish())
                except _ClaudeStreamTooLarge:
                    raise _RemoteOutputTooLarge(True) from None
            return exit_code, bytes(out_buf), bytes(err_buf)

        if header.startswith(b'B '):
            try:
                candidate = header[2:].decode('ascii')
            except UnicodeError:
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False}) from None
            if not _is_valid_boot_id(candidate):
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})
            if boot_id_holder is not None:
                boot_id_holder[0] = candidate
            continue

        if header.startswith(b'P '):
            try:
                chunk_len = int(header[2:].decode('ascii'))
            except (UnicodeError, ValueError):
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False}) from None
            if chunk_len < 0 or chunk_len > remote_sandbox_evidence.MAX_EVIDENCE_BYTES or pos + chunk_len > total_len:
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})
            chunk = raw[pos:pos + chunk_len]
            pos += chunk_len
            parsed = remote_sandbox_evidence.parse_evidence(chunk)
            if parsed is None:
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})
            seen['probe'] = True
            if evidence_holder is not None:
                evidence_holder[0] = parsed
            continue

        if header.startswith(b'G '):
            try:
                chunk_len = int(header[2:].decode('ascii'))
            except (UnicodeError, ValueError):
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False}) from None
            if chunk_len < 0 or pos + chunk_len > total_len:
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})
            if chunk_len > max_log_bytes:
                raise RouteError(REMOTE_OUTPUT_TOO_LARGE, facts={'result_known': False})
            chunk = raw[pos:pos + chunk_len]
            pos += chunk_len
            seen['output'] = True
            if log_holder is not None:
                current = log_holder[0] or b''
                if len(current) + chunk_len > max_log_bytes:
                    raise RouteError(REMOTE_OUTPUT_TOO_LARGE, facts={'result_known': False})
                log_holder[0] = current + chunk
            continue

        if header.startswith(b'O ') or header.startswith(b'E '):
            tag = header[:1]
            try:
                chunk_len = int(header[2:].decode('ascii'))
            except (UnicodeError, ValueError):
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False}) from None
            if chunk_len < 0 or pos + chunk_len > total_len:
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})
            chunk = raw[pos:pos + chunk_len]
            pos += chunk_len
            seen['output'] = True
            if tag == b'O':
                if claude_filter is not None:
                    try:
                        out_buf.extend(claude_filter.feed(chunk))
                    except _ClaudeStreamTooLarge:
                        raise _RemoteOutputTooLarge(True) from None
                else:
                    if len(out_buf) + chunk_len > max_stdout_bytes:
                        raise RouteError(REMOTE_OUTPUT_TOO_LARGE, facts={'result_known': False})
                    out_buf.extend(chunk)
            else:
                if len(err_buf) + chunk_len > max_stderr_bytes:
                    raise RouteError(REMOTE_OUTPUT_TOO_LARGE, facts={'result_known': False})
                err_buf.extend(chunk)
            continue

        raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})

    raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False})


def build_remote_runner(
    *,
    host: str,
    user: str,
    remote_executable: str,
    remote_dir: str,
    expected_executable: str,
    config_dir: str | None = None,
    signin_dir: str | None = None,
    opencode_settings: Mapping[str, Any] | None = None,
    writable_state_dir: str | None = None,
    bound_state_dir: str | None = None,
    prompt: str | bytes | None = None,
    port: int | None = None,
    max_stdout_bytes: int = MAX_STDOUT_BYTES,
    max_stderr_bytes: int = MAX_STDERR_BYTES,
    launch_record_path: str | None = None,
    transport: Callable[[Sequence[str], str, int | float], Any] | None = None,
    sandbox_executable: str | None = None,
    use_user_ssh_config: bool = False,
    requests: remote_run_test_request.Requests | None = None,
    required_points: Any = None,
    practice: bool = False,
) -> Callable[[Sequence[str], Any, Mapping[str, str] | None, int | float], tuple[int, bytes, bytes]]:
    """Return a runner for ``run_route`` that executes the command on a remote host via SSH.

    The host script runs the CLI only inside the host-side user-namespace
    sandbox named by ``sandbox_executable`` (default ``SANDBOX_EXECUTABLE``).
    A missing or failing sandbox ends the call with
    ``REMOTE_SANDBOX_UNAVAILABLE``; an unsafe bind plan ends it with
    ``REMOTE_SANDBOX_REFUSED``. Both happen before the CLI starts: the CLI is
    started only by a launch step inside the sandbox that first reports, over
    a status pipe, that the sandbox setup finished, and then whether the CLI
    exec succeeded; a launch is reported only after a successful exec, and a
    failed exec ends the call as not launched with exit 127. A sandbox that
    fails in the real run (even after a passing probe) ends as unavailable.
    Inside the writable config directory every behaviour path named by
    ``SANDBOX_CONFIG_BEHAVIOUR_PATHS`` is a read-only mount (#3915); an absent
    one gets a neutral placeholder first (made on the host when the config
    directory exists, staged privately when it does not). A behaviour path
    that cannot be protected (a symlink, a hard-linked file, a symlink under
    it that leads somewhere writable or whose resolution looks up any name
    the sandbox could change, such as a second symlink or a directory in the
    writable config directory, or a placeholder that cannot be made)
    ends the call with ``REMOTE_SANDBOX_REFUSED``. There is no
    unconfined fallback. After each call ``runner.last_launch_state`` names
    the launch state.

    An OpenCode run is requested by giving ``signin_dir`` (the
    account's sign-in directory on the host; its basename must be
    ``opencode``), ``opencode_settings`` (the Task's settings) and
    ``prompt`` together; ``config_dir`` must then be omitted. Its sandbox
    binds that sign-in directory at the fixed path
    ``SANDBOX_OPENCODE_SIGNIN_DIR`` instead of a Claude configuration
    directory, and the settings are one read-only directory outside the
    writable run directory at ``SANDBOX_OPENCODE_CONFIG_DIR``. The host
    environment sets ``XDG_DATA_HOME`` to the bound path's parent, so
    OpenCode's ``$XDG_DATA_HOME/opencode`` resolves to the bound sign-in
    directory without exporting any wider data home. The CLI gets the prompt
    on its input; every other run still gets no input. The host environment
    names that settings directory and disables project and host OpenCode
    settings.

    An AGY run is requested by giving ``writable_state_dir``, the one
    directory the caller's host entry names, and by omitting ``config_dir``
    and every OpenCode value. Its sandbox binds that directory writable in
    place, so the CLI's sign-in and state stay in it, and the host environment
    sets ``AGY_HOME`` to the resolved directory. The CLI's own arguments (its
    prompt and ``--log-file`` among them) are passed through unchanged, and it
    still gets no input. The ``--log-file`` path must be a relative file under
    the run directory or an absolute file in the AGY directory. After the CLI
    exits the host reads its bounded content and returns it in the stream
    (``runner.last_log``); a log written in the run directory is removed there
    so it is not collected as Developer work.

    A Codex run is requested by giving ``bound_state_dir`` (the account's
    Codex home on the host) and ``prompt``, and by omitting ``config_dir``,
    every OpenCode value and ``writable_state_dir`` (#4200). Its sandbox binds
    that directory writable at the one fixed path ``SANDBOX_CODEX_HOME``,
    never at its host path, and the host environment sets ``CODEX_HOME`` to
    that path.
    The CLI gets the prompt on its input through the same private prompt file
    an OpenCode run uses. The directory is only bound: nothing in llmtool
    opens, reads, copies or logs its content. The stream bounds are the
    caller's ``max_stdout_bytes`` and ``max_stderr_bytes``.

    Only one of the Claude, OpenCode, AGY and Codex shapes may be requested
    at a time; any other combination is refused before a connection.

    The host gets the call's limit and enforces it on its own clock, which
    starts only when the host interpreter is up. The caller's wait for the
    host's report follows the host's start report (#3718): the host must
    report its start within ``REMOTE_HOST_START_BOUND`` seconds of the call's
    start, and from that report the caller waits the limit plus the rest of
    ``REMOTE_HOST_REPORT_ALLOWANCE``, so a host that started late (for
    example on the first run after a reboot) can still report its timeout
    and whether its cleanup was confirmed. The default SSH transport follows
    the start report; the wait it gets is a ``HostReportWait``, whose number
    is the call's remaining fixed maximum (an injected transport that only
    reads the number ends within that maximum). The caller's total wait for
    one call never exceeds the limit plus ``REMOTE_HOST_REPORT_ALLOWANCE``
    (``remote_call_max_wait``; after each call ``runner.last_max_wait``).
    The caller's own limit still decides the run: a host exit report that
    arrives after that limit (but within the wait) ends the call as a
    timeout, with the cleanup confirmed by that report. A host that does not
    report its start within the start bound, a lost connection, or a host
    that sends no timeout report within the wait still leaves the cleanup
    unknown.

    With ``use_user_ssh_config`` the SSH call reads the user's SSH
    configuration instead of ``/dev/null``. Such a host may be started by its
    first connection, so the caller waits the call's own limit for the start
    report and then gives the run that limit again plus the report allowance
    (#3987).

    #4202: ``required_points`` (default None) is the set of probe points
    (``REQUIRED_POINT_NAMES``) that must be proved for this run; anything but
    None or a non-empty set of those names is refused with
    ``REMOTE_RUN_INVALID`` here, before any connection. With a requirement the
    host compares its own probe result with it after the probe and before any
    launch record or spawn; when a required point is not literally True it
    writes its own refusal and starts nothing, and the call ends with
    ``REMOTE_BOUNDARY_UNPROVED``, ``NOT_LAUNCHED`` and the probe's evidence in
    ``runner.last_sandbox_evidence``. Without one, the payload, the script and
    every answer are as before.

    #4950: ``practice`` (default False) says that the run directory was
    prepared with a practice repository. The caller says it; the host never
    finds it out. The probe's ``git`` point is then True only when that
    repository is at the top of the run directory, as ``prepare`` makes it,
    and no other Git data is found; the evidence digest is marked. A missing or changed one makes the point False, so a run that
    requires the point ends with ``REMOTE_BOUNDARY_UNPROVED``. Anything but a
    boolean is refused with ``REMOTE_RUN_INVALID`` before any connection.
    """
    if type(practice) is not bool:
        raise RouteError(REMOTE_RUN_INVALID)
    valid_required_points = validate_required_points(required_points)
    valid_host = _validate_host(host)
    valid_user = _validate_user(user)
    valid_executable = _validate_remote_path(remote_executable, allow_slash_only=False)
    valid_dir = _validate_remote_path(remote_dir, allow_slash_only=True)
    valid_expected_executable = _validate_expected_executable(expected_executable)
    valid_config_dir = (
        _validate_remote_path(config_dir, allow_slash_only=False)
        if config_dir is not None else None
    )
    valid_signin_dir = (
        _validate_remote_path(signin_dir, allow_slash_only=False)
        if signin_dir is not None else None
    )
    if (valid_signin_dir is not None and
            valid_signin_dir.rsplit('/', 1)[-1] != OPENCODE_SIGNIN_DIR_NAME):
        # OpenCode's sign-in is always the `opencode` child of its data home;
        # a parent directory would export unrelated data (#3987 F1/F2).
        raise RouteError(REMOTE_RUN_INVALID)
    valid_writable_state_dir = (
        _validate_remote_path(writable_state_dir, allow_slash_only=False)
        if writable_state_dir is not None else None
    )
    valid_bound_state_dir = (
        _validate_remote_path(bound_state_dir, allow_slash_only=False)
        if bound_state_dir is not None else None
    )
    # A Codex run names only its own home and carries the prompt (#4200).
    codex_requested = remote_run_codex_kind.check_codex_request(
        bound_state_dir=valid_bound_state_dir,
        config_dir=valid_config_dir,
        signin_dir=valid_signin_dir,
        opencode_settings=opencode_settings,
        writable_state_dir=valid_writable_state_dir,
        prompt=prompt,
    )
    opencode_requested = (
        valid_signin_dir is not None or
        opencode_settings is not None or
        (prompt is not None and not codex_requested)
    )
    agy_requested = valid_writable_state_dir is not None
    if agy_requested and (valid_config_dir is not None or opencode_requested):
        # An AGY run names its own one directory and no other CLI's state.
        raise RouteError(REMOTE_RUN_INVALID)
    opencode_settings_bytes = None
    prompt_bytes = None
    if opencode_requested:
        if valid_signin_dir is None or valid_config_dir is not None:
            raise RouteError(REMOTE_RUN_INVALID)
        opencode_settings_bytes = _encode_opencode_settings(opencode_settings)
        prompt_bytes = _validate_prompt(prompt)
    if codex_requested:
        prompt_bytes = _validate_prompt(prompt)
    # A Claude run is the only shape that names a config directory (OpenCode
    # names a sign-in directory and AGY its own directory). Only that shape
    # keeps the bounded Mac stream on the host and on receipt (#3484).
    is_claude_stream = valid_config_dir is not None
    valid_launch_record_path = (
        _validate_remote_path(launch_record_path, allow_slash_only=False)
        if launch_record_path is not None else None
    )
    valid_sandbox_executable = _validate_remote_path(
        SANDBOX_EXECUTABLE if sandbox_executable is None else sandbox_executable,
        allow_slash_only=False,
    )
    valid_port = _validate_port(port)
    valid_max_stdout = _validate_byte_bound(max_stdout_bytes)
    valid_max_stderr = _validate_byte_bound(max_stderr_bytes)
    if type(use_user_ssh_config) is not bool:
        raise RouteError(REMOTE_TARGET_INVALID)
    if transport is not None and not callable(transport):
        raise RouteError(REMOTE_TARGET_INVALID)
    execute_transport = transport if transport is not None else _ssh_transport

    ssh_argv: list[str] = ['ssh']
    if not use_user_ssh_config:
        ssh_argv.extend(['-F', '/dev/null'])
    ssh_argv.extend([
        '-T',
        '-o', 'BatchMode=yes',
        '-o', 'ForwardAgent=no',
        '-o', 'ForwardX11=no',
        '-o', 'ClearAllForwardings=yes',
        '-o', 'PermitLocalCommand=no',
        *_SSH_LIVENESS_OPTIONS,
    ])
    if valid_port is not None:
        ssh_argv.extend(['-p', str(valid_port)])
    ssh_argv.extend([f'{valid_user}@{valid_host}', 'python3', '-'])
    if requests is not None:
        ssh_argv[-1:] = ['-I', '-S', '-c', remote_run_test_request.LOADER]

    def runner(
        argv: Sequence[str],
        cwd: Any,
        env: Mapping[str, str] | None,
        timeout: int | float,
    ) -> tuple[int, bytes, bytes]:
        del cwd, env
        runner.last_stop = None
        runner.last_cleanup_status = 'UNKNOWN'
        runner.last_boot_id = None
        runner.last_launch_state = LAUNCH_STATE_NOT_LAUNCHED
        runner.last_max_wait = None
        runner.last_log = None
        runner.last_log_path = None
        runner.last_log_relative = None
        runner.last_sandbox_evidence = None
        if (type(argv) not in (list, tuple) or not argv or
                any(type(item) is not str for item in argv) or
                argv[0] != valid_expected_executable):
            raise RouteError(REMOTE_RUN_INVALID)
        valid_agy_log_path = None
        valid_agy_log_relative = None
        agy_prompt_bytes = None
        if agy_requested:
            # An AGY run must name its log file. The path is checked here,
            # before any connection, and must stay inside the run or AGY
            # directory the host entry names.
            valid_agy_log_path, valid_agy_log_relative = _validate_agy_log_path(
                _agy_log_argument(list(argv)), valid_dir, valid_writable_state_dir)
            agy_prompt_bytes = _agy_prompt_bytes(list(argv))
            runner.last_log_path = valid_agy_log_path
            runner.last_log_relative = valid_agy_log_relative
        # #4139: only a Claude call whose own arguments give the CLI the
        # command tool keeps command calls; every other call is as on main.
        is_claude_commands = (is_claude_stream and
                              _claude_command_tool_requested(argv[1:]))
        valid_timeout = _validate_timeout(timeout)
        call_started = time.monotonic()
        caller_deadline = call_started + valid_timeout
        start_bound, allowance = _wait_bounds()
        if use_user_ssh_config:
            # The host may be started by this first connection: the caller
            # waits the call's own limit for the start report, then gives the
            # run that limit again plus the report allowance (#3987).
            start_deadline = caller_deadline
            report_after_start = float(valid_timeout) + allowance
        else:
            start_deadline = call_started + start_bound
            report_after_start = float(valid_timeout) + (allowance - start_bound)
        # The fixed maximum this call waits, stated before anything is sent.
        final_deadline = start_deadline + report_after_start
        completion_deadline = (
            final_deadline if use_user_ssh_config else caller_deadline)
        runner.last_max_wait = final_deadline - call_started

        payload = {
            'executable': valid_executable,
            'dir': valid_dir,
            'args': list(argv[1:]),
            'timeout': valid_timeout,
            'max_stdout_bytes': valid_max_stdout,
            'max_stderr_bytes': valid_max_stderr,
            'sandbox_executable': valid_sandbox_executable,
        }
        if is_claude_stream:
            # The host keeps only the bounded part a Mac run would keep.
            payload['claude_stream'] = True
        if is_claude_commands:
            # #4139: the CLI was given the command tool, so the host keeps
            # each command call's id and bounded command and its result's id
            # and error flag; never the command output.
            payload['claude_commands'] = True
        if valid_config_dir is not None:
            payload['config_dir'] = valid_config_dir
        if valid_signin_dir is not None:
            payload['signin_dir'] = valid_signin_dir
            if _opencode_commands_allowed(json.loads(opencode_settings_bytes)):
                # Only the Task's own command allow rule, after the deny-all
                # rule, makes the host keep command evidence.
                payload['opencode_commands'] = True
            payload['opencode_settings_b64'] = base64.b64encode(
                opencode_settings_bytes).decode('ascii')
            payload['stdin_b64'] = base64.b64encode(prompt_bytes).decode('ascii')
        if valid_writable_state_dir is not None:
            # The prompt of an AGY run travels in the caller's own arguments,
            # never in a hold record, refusal or result llmtool writes.
            payload['writable_state_dir'] = valid_writable_state_dir
        if valid_agy_log_path is not None:
            # The host reads the bounded log after the CLI exits and returns
            # it in its own frame; the log is not collected as Developer work.
            payload['agy_log_path'] = valid_agy_log_path
            payload['max_log_bytes'] = MAX_AGY_LOG_BYTES
        if valid_bound_state_dir is not None:
            # The host binds this path at the fixed sandbox path; the prompt
            # reaches the CLI on its input through the private prompt file.
            payload['bound_state_dir'] = valid_bound_state_dir
            payload['stdin_b64'] = base64.b64encode(prompt_bytes).decode('ascii')
        if valid_launch_record_path is not None:
            payload['launch_record_path'] = valid_launch_record_path
        template = _REMOTE_SCRIPT_TEMPLATE
        if valid_required_points is not None:
            # #4202: only a run with a requirement carries it and the host's
            # comparison; every other run sends what main sends.
            payload['required_points'] = list(valid_required_points)
            template = _script_with_required_points(template)
        if practice:
            template = _script_with_practice(template)
        encoded_payload = base64.b64encode(
            json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode('ascii')
        ).decode('ascii')
        script = template.replace('__PAYLOAD_B64__', encoded_payload, 1)
        if requests is not None:
            script = script.replace('_write_packet = None', remote_run_test_request.HOST, 1)

        now = time.monotonic()
        if caller_deadline - now <= 0:
            raise TimeoutError('remote runner timed out')
        # The host's clock starts later than the caller's (#3938, #3718): the
        # caller's wait for the host's report follows the host's start
        # report. For an ordinary host the host must report its start within
        # the start bound, and the caller then waits the host's limit plus the
        # rest of the allowance. A host started by its first connection
        # (use_user_ssh_config) gets the call's limit to report its start, and
        # then the run's limit plus the allowance (#3987). As a number the
        # wait is the call's remaining fixed maximum.
        report_wait = HostReportWait(
            final_deadline - now,
            start_deadline=start_deadline,
            report_after_start=report_after_start,
            final_deadline=final_deadline,
        )
        if requests is not None:
            report_wait.request_channel = remote_run_test_request.Channel(
                requests, valid_dir, valid_timeout, completion_deadline)
        progress = _new_launch_progress()
        # From here on the command may reach the host: only the host's own
        # frames can prove a launch or a non-launch.
        runner.last_launch_state = LAUNCH_STATE_UNCERTAIN

        def record_timeout(rto):
            runner.last_boot_id = boot_id_holder[0]
            runner.last_cleanup_status = 'CONFIRMED' if rto.cleanup_confirmed else 'UNKNOWN'
            if rto.stopped_run is not None:
                runner.last_stop = (rto.stopped_run, rto.commands)

        try:
            result = execute_transport(tuple(ssh_argv), script, report_wait)
        except (subprocess.TimeoutExpired, TimeoutError) as exc:
            partial_stdout = getattr(exc, 'stdout', None)
            if type(partial_stdout) is bytes and partial_stdout.startswith(_STARTED_HEADER):
                boot_id_holder: list[str | None] = [None]
                log_holder: list[bytes | None] = [None]
                evidence_holder: list[dict[str, Any] | None] = [None]
                try:
                    _parse_framed_output(
                        partial_stdout,
                        max_stdout_bytes=valid_max_stdout,
                        max_stderr_bytes=valid_max_stderr,
                        boot_id_holder=boot_id_holder,
                        log_holder=log_holder,
                        evidence_holder=evidence_holder,
                        max_log_bytes=MAX_AGY_LOG_BYTES,
                        progress=progress,
                        claude_stream=is_claude_stream,
                        claude_commands=is_claude_commands,
                        opencode_commands=payload.get('opencode_commands') is True,
                        points_required=valid_required_points is not None,
                    )
                except _RemoteTimeout as rto:
                    record_timeout(rto)
                    raise TimeoutError('remote runner timed out') from None
                except _RemoteOutputTooLarge as rotl:
                    runner.last_boot_id = boot_id_holder[0]
                    runner.last_cleanup_status = 'CONFIRMED' if rotl.cleanup_confirmed else 'UNKNOWN'
                    raise
                except _RemoteHostRefusal:
                    runner.last_boot_id = boot_id_holder[0]
                    runner.last_cleanup_status = 'CONFIRMED'
                    raise
                except RouteError:
                    runner.last_boot_id = boot_id_holder[0]
                finally:
                    runner.last_launch_state = _launch_state_from_progress(progress)
                    runner.last_log = log_holder[0]
                    runner.last_sandbox_evidence = evidence_holder[0]
                    if runner.last_log is not None and agy_prompt_bytes:
                        runner.last_log = runner.last_log.replace(
                            agy_prompt_bytes, b'')[:MAX_AGY_LOG_BYTES]
                if time.monotonic() >= completion_deadline:
                    raise TimeoutError('remote runner timed out') from None
                raise RouteError(REMOTE_CONNECTION_LOST, facts={'result_known': False}) from None
            if time.monotonic() >= completion_deadline:
                raise TimeoutError('remote runner timed out') from None
            raise RouteError(REMOTE_CONNECTION_FAILED, facts={'result_known': False}) from None
        except (OSError, ConnectionError):
            raise RouteError(REMOTE_CONNECTION_FAILED, facts={'result_known': False}) from None

        raw_stdout = getattr(result, 'stdout', None)
        if type(raw_stdout) is not bytes:
            raise RouteError(REMOTE_CONNECTION_FAILED, facts={'result_known': False})

        boot_id_holder = [None]
        log_holder = [None]
        evidence_holder = [None]
        try:
            exit_code, stdout_bytes, stderr_bytes = _parse_framed_output(
                raw_stdout,
                max_stdout_bytes=valid_max_stdout,
                max_stderr_bytes=valid_max_stderr,
                boot_id_holder=boot_id_holder,
                log_holder=log_holder,
                evidence_holder=evidence_holder,
                max_log_bytes=MAX_AGY_LOG_BYTES,
                progress=progress,
                claude_stream=is_claude_stream,
                claude_commands=is_claude_commands,
                opencode_commands=payload.get('opencode_commands') is True,
                points_required=valid_required_points is not None,
            )
        except _RemoteTimeout as rto:
            record_timeout(rto)
            raise TimeoutError('remote runner timed out') from None
        except _RemoteOutputTooLarge as rotl:
            runner.last_boot_id = boot_id_holder[0]
            runner.last_cleanup_status = 'CONFIRMED' if rotl.cleanup_confirmed else 'UNKNOWN'
            raise
        except _RemoteHostRefusal:
            runner.last_boot_id = boot_id_holder[0]
            runner.last_cleanup_status = 'CONFIRMED'
            raise
        except RouteError:
            runner.last_boot_id = boot_id_holder[0]
            raise
        finally:
            runner.last_launch_state = _launch_state_from_progress(progress)
            runner.last_log = log_holder[0]
            runner.last_sandbox_evidence = evidence_holder[0]
            if runner.last_log is not None and agy_prompt_bytes:
                runner.last_log = runner.last_log.replace(
                    agy_prompt_bytes, b'')[:MAX_AGY_LOG_BYTES]
        runner.last_boot_id = boot_id_holder[0]
        # The host writes its exit report only after it confirmed the cleanup
        # of the whole process tree, so the cleanup is confirmed either way.
        runner.last_cleanup_status = 'CONFIRMED'
        # The caller's own limit still decides the run (#3938): the report
        # allowance only gives the host time to send its report. An exit
        # report that arrives after the caller's limit ends the call as a
        # timeout, with the host's confirmed cleanup (so no host hold). A host
        # started by its first connection gets that connection wait before
        # its own limit applies (#3987). The caller's total wait stays
        # bounded by the transport wait above.
        if time.monotonic() >= completion_deadline:
            raise TimeoutError('remote runner timed out')
        return exit_code, stdout_bytes, stderr_bytes

    runner.last_cleanup_status = 'UNKNOWN'
    runner.last_boot_id = None
    runner.last_launch_state = LAUNCH_STATE_NOT_LAUNCHED
    runner.last_max_wait = None
    runner.last_log = None
    runner.last_log_path = None
    runner.last_log_relative = None
    runner.last_sandbox_evidence = None
    return runner

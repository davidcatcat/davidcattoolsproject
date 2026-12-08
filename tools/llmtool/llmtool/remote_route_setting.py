"""#3718 R-4: the explicit setting naming where the Claude Developer route runs.

The setting lives in the user llmtool configuration directory, next to
``config.yaml``, as ``claude-route.yaml`` (``config.yaml`` itself refuses
unknown top-level keys). Absent means the Mac, with behaviour unchanged. A
remote selection names one host entry in the shape the merged remote run
(``remote_developer_run``) validates and the account whose host config
directory the run uses::

    runs_on: aws-ec2
    account: <name of one config_dirs entry>
    host:
      host: <host name>
      user: <non-root user>
      repo_path: <absolute host path of the repository>
      executable: <absolute host path of the claude CLI>
      config_dirs:
        <name>: <absolute host path of that account's Claude config directory>

``runs_on: mac`` alone is also accepted and means the Mac. Anything else, a
file that cannot be read, or a malformed host entry refuses with
REMOTE_ROUTE_SETTING_INVALID. The file is opened without blocking and must be
a regular file, so a FIFO or other special file refuses at once. There is
never an automatic fallback to the Mac or to the host: the PM chooses by
editing the setting.

``check_remote_cli`` is the doctor's one bounded, read-only call: it reports
whether the CLI is present on the host, its version, and whether the CLI
itself reports being signed in. A sign-in report counts only when the CLI's
status call exited successfully; a non-zero exit gives unknown, whatever its
output claims. Any failure gives a fixed code; host output is
never returned.

This module uses only public names of other llmtool modules. The host entry
is checked here in the same shape the merged remote run accepts; the merged
run still validates it again itself before any host call. ``ssh_transport``
is the one SSH call used by the doctor check and, through the Claude route,
as the default run-directory transport of the merged remote run.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from typing import Any, Callable, Mapping

from . import config as llmtool_config

SETTING_FILE_NAME = 'claude-route.yaml'
RUNS_ON_MAC = 'mac'
RUNS_ON_AWS_EC2 = 'aws-ec2'

REMOTE_ROUTE_SETTING_INVALID = 'REMOTE_ROUTE_SETTING_INVALID'
REMOTE_CLI_CHECK_UNAVAILABLE = 'REMOTE_CLI_CHECK_UNAVAILABLE'
REMOTE_CLI_CHECK_FAILED = 'REMOTE_CLI_CHECK_FAILED'
REMOTE_CLI_CHECK_ANSWER_INVALID = 'REMOTE_CLI_CHECK_ANSWER_INVALID'

CHECK_TIMEOUT_SECONDS = 60
_CHECK_ANSWER_LIMIT = 4096
_ACCOUNT_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
_VERSION_RE = re.compile(r'[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,6}\Z')
_REMOTE_KEYS = frozenset(('runs_on', 'account', 'host'))
_SETTING_LIMIT = 64 * 1024
# The host entry shape the merged remote run accepts (#3718 R-3).
_REQUIRED_HOST_KEYS = frozenset(('host', 'user', 'repo_path', 'executable', 'config_dirs'))
_ALLOWED_HOST_KEYS = _REQUIRED_HOST_KEYS | frozenset(('port', 'base'))
_HOST_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9.-]{0,251}[A-Za-z0-9]?\Z')
_USER_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,31}\Z')
_HOST_PATH_RE = re.compile(r'/[A-Za-z0-9._/-]{1,1023}\Z')
_DIRECTORY_PATH_LIMIT = 513
# Only these variables reach the local ssh process.
_SSH_ENV_KEEP = ('PATH', 'HOME', 'USER', 'LOGNAME', 'SSH_AUTH_SOCK')

_CLI_CHECK_SCRIPT = r'''import base64, json, os, re, subprocess, sys

FIXED_ENV_NAMES = ('PATH', 'HOME', 'USER', 'LOGNAME', 'LANG', 'LC_ALL', 'LC_CTYPE',
                   'TMPDIR', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS')
VERSION_RE = re.compile(r'(?<![0-9.])([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,6})(?![0-9])')
OUTPUT_LIMIT = 65536


def _run(executable, args, env, timeout):
    try:
        proc = subprocess.run([executable] + args, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=timeout, shell=False, close_fds=True, check=False)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None
    return proc.returncode, proc.stdout[:OUTPUT_LIMIT]


def main():
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        return {'ok': False, 'code': 'ROOT_REFUSED'}
    payload = json.loads(base64.b64decode('__PAYLOAD_B64__').decode('utf-8'))
    executable = payload['executable']
    config_dir = payload['config_dir']
    if not (os.path.isfile(executable) and os.access(executable, os.X_OK)):
        return {'ok': True, 'present': False, 'version': None, 'signed_in': None}
    env = {name: os.environ[name] for name in FIXED_ENV_NAMES if name in os.environ}
    env['CLAUDE_CONFIG_DIR'] = config_dir
    version = None
    answer = _run(executable, ['--version'], env, 20)
    if answer is not None and answer[0] == 0:
        match = VERSION_RE.search(answer[1].decode('utf-8', 'replace'))
        if match is not None:
            version = match.group(1)
    signed_in = None
    answer = _run(executable, ['auth', 'status'], env, 20)
    # A sign-in report counts only from a successful exit; otherwise unknown.
    if answer is not None and answer[0] == 0:
        try:
            data = json.loads(answer[1].decode('utf-8'))
        except (UnicodeError, ValueError):
            data = None
        if type(data) is dict and type(data.get('loggedIn')) is bool:
            signed_in = data['loggedIn']
    return {'ok': True, 'present': True, 'version': version, 'signed_in': signed_in}


try:
    reply = main()
except Exception:
    reply = {'ok': False, 'code': 'CHECK_FAILED'}
sys.stdout.write(json.dumps(reply, separators=(',', ':'), sort_keys=True))
sys.stdout.flush()
'''


class RemoteRouteSettingError(Exception):
    """Fixed-code refusal of the Claude route setting; never carries setting text.

    ``remote_selected`` is True only when the file was read and strictly parsed
    into a mapping whose ``runs_on`` names the remote host, so the doctor can
    tell a malformed remote selection from a malformed Mac or unidentified one.
    It is a boolean, never setting text.
    """

    def __init__(self, code: str = REMOTE_ROUTE_SETTING_INVALID, *,
                 remote_selected: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.remote_selected = remote_selected is True


@dataclass(frozen=True)
class RemoteClaudeSetting:
    """A validated remote selection for the Claude Developer route."""

    runs_on: str
    host_entry: Mapping[str, Any]
    account: str


def setting_path(home=None):
    """Path of the setting file in the user llmtool configuration directory."""
    return llmtool_config.user_config_path(home).parent / SETTING_FILE_NAME


def ssh_transport(argv, script, timeout):
    """Run one SSH call with ``script`` on standard input; ``timeout`` is the caller's.

    Only a fixed set of environment variables reaches ssh; stderr is never
    read, so no host text is kept from it.
    """
    env = {key: os.environ[key] for key in _SSH_ENV_KEEP if key in os.environ}
    return subprocess.run(list(argv), input=script.encode('utf-8'), stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=timeout, check=False, env=env)


def _host_path_ok(value: Any, limit: int | None = None) -> bool:
    if (type(value) is not str or _HOST_PATH_RE.fullmatch(value) is None or
            value.endswith('/') or (limit is not None and len(value) > limit)):
        return False
    return all(part not in ('', '.', '..') for part in value.split('/')[1:])


def _host_entry_ok(host: Any) -> bool:
    """True when ``host`` has the host entry shape the merged remote run accepts."""
    if type(host) is not dict:
        return False
    keys = set(host)
    if not _REQUIRED_HOST_KEYS.issubset(keys) or not keys.issubset(_ALLOWED_HOST_KEYS):
        return False
    name, user = host['host'], host['user']
    if (type(name) is not str or _HOST_RE.fullmatch(name) is None or '..' in name or
            name.startswith(('-', '.')) or name.endswith('.')):
        return False
    if type(user) is not str or _USER_RE.fullmatch(user) is None or user.lower() == 'root':
        return False
    if (not _host_path_ok(host['repo_path'], _DIRECTORY_PATH_LIMIT) or
            not _host_path_ok(host['executable'])):
        return False
    if 'port' in host and host['port'] is not None:
        return False
    if 'base' in host and not _host_path_ok(host['base'], _DIRECTORY_PATH_LIMIT):
        return False
    config_dirs = host['config_dirs']
    if type(config_dirs) is not dict or not config_dirs:
        return False
    return all(type(name) is str and name and
               not any(ord(ch) < 0x20 or 0x7f <= ord(ch) <= 0x9f for ch in name) and
               _host_path_ok(path)
               for name, path in config_dirs.items())


def _read_setting_file(path: Path) -> Any:
    """Read the setting as strict YAML: a regular file of at most 64 KiB, no
    aliases, unique string keys. Any problem raises the fixed refusal."""
    yaml = llmtool_config.yaml_module()

    class _StrictLoader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise RemoteRouteSettingError()
            return super().compose_node(parent, index)

        def construct_mapping(self, node, deep=False):
            result = {}
            for key_node, value_node in node.value:
                key = self.construct_object(key_node, deep=deep)
                if not isinstance(key, str) or key in result:
                    raise RemoteRouteSettingError()
                result[key] = self.construct_object(value_node, deep=deep)
            return result

    # Open without blocking: a FIFO (directly or through a symlink) would
    # otherwise wait for a writer before its type could be checked. The type is
    # then checked on the opened descriptor, so a path swapped after any
    # earlier look cannot slip past it.
    flags = (os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOCTTY', 0) |
             getattr(os, 'O_CLOEXEC', 0))
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise RemoteRouteSettingError() from None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise RemoteRouteSettingError()
        chunks = []
        remaining = _SETTING_LIMIT + 1
        while remaining > 0:
            chunk = os.read(descriptor, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b''.join(chunks)
    except OSError:
        raise RemoteRouteSettingError() from None
    finally:
        os.close(descriptor)
    if len(raw) > _SETTING_LIMIT:
        raise RemoteRouteSettingError()
    try:
        return yaml.load(raw.decode('utf-8'), Loader=_StrictLoader)
    except RemoteRouteSettingError:
        raise
    except Exception:
        raise RemoteRouteSettingError() from None


def _validated(value: Any) -> RemoteClaudeSetting | None:
    if type(value) is not dict:
        raise RemoteRouteSettingError()
    runs_on = value.get('runs_on')
    if runs_on == RUNS_ON_MAC and set(value) == {'runs_on'}:
        return None
    # Only a strictly parsed mapping naming the remote host counts as a remote
    # selection; a malformed Mac or unknown value does not.
    remote = type(runs_on) is str and runs_on == RUNS_ON_AWS_EC2
    if not remote or set(value) != _REMOTE_KEYS:
        raise RemoteRouteSettingError(remote_selected=remote)
    account = value['account']
    if type(account) is not str or _ACCOUNT_RE.fullmatch(account) is None:
        raise RemoteRouteSettingError(remote_selected=True)
    host = value['host']
    if not _host_entry_ok(host) or account not in host['config_dirs']:
        raise RemoteRouteSettingError(remote_selected=True)
    host_copy = json.loads(json.dumps(host))
    return RemoteClaudeSetting(runs_on=RUNS_ON_AWS_EC2, host_entry=host_copy, account=account)


def load_claude_route_setting(home=None) -> RemoteClaudeSetting | None:
    """Return None for the Mac (setting absent or ``runs_on: mac``), else the remote setting.

    Raises RemoteRouteSettingError(REMOTE_ROUTE_SETTING_INVALID) for anything
    malformed, before any provider call; there is no fallback to the Mac.
    """
    try:
        path = Path(setting_path(home))
        if not os.path.lexists(path):
            return None
        return _validated(_read_setting_file(path))
    except RemoteRouteSettingError:
        raise
    except Exception:
        raise RemoteRouteSettingError() from None


def _check_argv(user: str, host: str) -> tuple[str, ...]:
    return ('ssh', '-F', '/dev/null', '-T',
            '-o', 'BatchMode=yes', '-o', 'ForwardAgent=no', '-o', 'ForwardX11=no',
            '-o', 'ClearAllForwardings=yes', '-o', 'PermitLocalCommand=no',
            '-o', 'ConnectTimeout=10',
            '--', f'{user}@{host}', 'python3', '-I', '-X', 'utf8', '-')


def _check_script(executable: str, config_dir: str) -> str:
    payload = base64.b64encode(json.dumps(
        {'executable': executable, 'config_dir': config_dir},
        ensure_ascii=True, separators=(',', ':')).encode('ascii')).decode('ascii')
    return _CLI_CHECK_SCRIPT.replace('__PAYLOAD_B64__', payload, 1)


def _parse_check_answer(stdout: Any) -> dict[str, Any]:
    if type(stdout) is not bytes or len(stdout) > _CHECK_ANSWER_LIMIT:
        return {'ok': False, 'code': REMOTE_CLI_CHECK_ANSWER_INVALID}
    try:
        data = json.loads(stdout.decode('utf-8'))
    except (UnicodeError, ValueError):
        return {'ok': False, 'code': REMOTE_CLI_CHECK_ANSWER_INVALID}
    if type(data) is not dict:
        return {'ok': False, 'code': REMOTE_CLI_CHECK_ANSWER_INVALID}
    if data.get('ok') is False and set(data) == {'ok', 'code'}:
        return {'ok': False, 'code': REMOTE_CLI_CHECK_FAILED}
    if data.get('ok') is not True or set(data) != {'ok', 'present', 'version', 'signed_in'}:
        return {'ok': False, 'code': REMOTE_CLI_CHECK_ANSWER_INVALID}
    present, version, signed_in = data['present'], data['version'], data['signed_in']
    if (type(present) is not bool or
            not (version is None or (type(version) is str and
                                     _VERSION_RE.fullmatch(version) is not None)) or
            not (signed_in is None or type(signed_in) is bool) or
            (not present and (version is not None or signed_in is not None))):
        return {'ok': False, 'code': REMOTE_CLI_CHECK_ANSWER_INVALID}
    return {'ok': True, 'present': present, 'version': version, 'signed_in': signed_in}


def check_remote_cli(setting: RemoteClaudeSetting, *,
                     transport: Callable[..., Any] | None = None,
                     timeout: int = CHECK_TIMEOUT_SECONDS) -> dict[str, Any]:
    """One bounded, read-only SSH call reporting the host CLI state.

    Success: ``{'ok': True, 'present': bool, 'version': str | None,
    'signed_in': bool | None}`` (None when the CLI did not report it).
    Failure: ``{'ok': False, 'code': <fixed code>}``; no host output is kept.
    """
    try:
        entry = setting.host_entry
        if not _host_entry_ok(entry):
            raise RemoteRouteSettingError()
        config_dir = entry['config_dirs'][setting.account]
    except Exception:
        return {'ok': False, 'code': REMOTE_ROUTE_SETTING_INVALID}
    execute = transport if transport is not None else ssh_transport
    try:
        result = execute(_check_argv(entry['user'], entry['host']),
                         _check_script(entry['executable'], config_dir), timeout)
    except (subprocess.TimeoutExpired, TimeoutError, OSError):
        return {'ok': False, 'code': REMOTE_CLI_CHECK_UNAVAILABLE}
    except Exception:
        return {'ok': False, 'code': REMOTE_CLI_CHECK_FAILED}
    returncode = getattr(result, 'returncode', None)
    stdout = getattr(result, 'stdout', None)
    if type(returncode) is not int:
        return {'ok': False, 'code': REMOTE_CLI_CHECK_ANSWER_INVALID}
    if returncode == 255:
        return {'ok': False, 'code': REMOTE_CLI_CHECK_UNAVAILABLE}
    if returncode != 0:
        return {'ok': False, 'code': REMOTE_CLI_CHECK_FAILED}
    return _parse_check_answer(stdout)

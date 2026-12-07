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
REMOTE_ROUTE_SETTING_INVALID. There is never an automatic fallback to the Mac
or to the host: the PM chooses by editing the setting.

``check_remote_cli`` is the doctor's one bounded, read-only call: it reports
whether the CLI is present on the host, its version, and whether the CLI
itself reports being signed in. Any failure gives a fixed code; host output is
never returned.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import os
import re
import subprocess
from typing import Any, Callable, Mapping

from . import config as llmtool_config
from . import remote_developer_run
from . import remote_run_dir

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
    if answer is not None:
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
    """Fixed-code refusal of the Claude route setting; never carries setting text."""

    def __init__(self, code: str = REMOTE_ROUTE_SETTING_INVALID) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RemoteClaudeSetting:
    """A validated remote selection for the Claude Developer route."""

    runs_on: str
    host_entry: Mapping[str, Any]
    account: str


def setting_path(home=None):
    """Path of the setting file in the user llmtool configuration directory."""
    return llmtool_config.user_config_path(home).parent / SETTING_FILE_NAME


def _validated(value: Any) -> RemoteClaudeSetting | None:
    if type(value) is not dict:
        raise RemoteRouteSettingError()
    runs_on = value.get('runs_on')
    if runs_on == RUNS_ON_MAC and set(value) == {'runs_on'}:
        return None
    if runs_on != RUNS_ON_AWS_EC2 or set(value) != _REMOTE_KEYS:
        raise RemoteRouteSettingError()
    account = value['account']
    if type(account) is not str or _ACCOUNT_RE.fullmatch(account) is None:
        raise RemoteRouteSettingError()
    host = value['host']
    try:
        entry = remote_developer_run._validate_host_entry(host)
    except Exception:
        raise RemoteRouteSettingError() from None
    if account not in entry['config_dirs']:
        raise RemoteRouteSettingError()
    host_copy = json.loads(json.dumps(host))
    return RemoteClaudeSetting(runs_on=RUNS_ON_AWS_EC2, host_entry=host_copy, account=account)


def load_claude_route_setting(home=None) -> RemoteClaudeSetting | None:
    """Return None for the Mac (setting absent or ``runs_on: mac``), else the remote setting.

    Raises RemoteRouteSettingError(REMOTE_ROUTE_SETTING_INVALID) for anything
    malformed, before any provider call; there is no fallback to the Mac.
    """
    try:
        path = setting_path(home)
        if not os.path.lexists(path):
            return None
        value = llmtool_config._read_yaml(path, 'claude route setting')
        return _validated(value)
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
        entry = remote_developer_run._validate_host_entry(setting.host_entry)
        config_dir = entry['config_dirs'][setting.account]
    except Exception:
        return {'ok': False, 'code': REMOTE_ROUTE_SETTING_INVALID}
    execute = transport if transport is not None else remote_run_dir._ssh_transport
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

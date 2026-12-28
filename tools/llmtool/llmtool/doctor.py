"""Offline configuration, executable-presence and read-only diagnostics inspection."""

import base64
from dataclasses import dataclass
import importlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import threading
import time
from typing import Mapping, NamedTuple

from . import roles_cli
from .config import inspect_config
from .diagnostics_reader import DiagnosticsReader, ReaderError
from .diagnostics_settings import resolve_diagnostics_home
from .diagnostics_store import persistence_supported
from .errors import LLMToolError

ROLES_OK = 'ok'
ROLES_FAILED = 'failed'
ROLES_UNAVAILABLE = 'unavailable'
DOCTOR_ROLES_REPORT_FAILED = 'DOCTOR_ROLES_REPORT_FAILED'
REMOTE_CHECKS_CHECK_FAILED = 'REMOTE_CHECKS_CHECK_FAILED'
CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED = 'CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED'
CLAUDE_DEVELOPER_ACCOUNT_SKIPPED = 'CLAUDE_DEVELOPER_ACCOUNT_SKIPPED'
CLAUDE_DEVELOPER_ACCOUNT_OK = 'CLAUDE_DEVELOPER_ACCOUNT_OK'
CLAUDE_DEVELOPER_ACCOUNT_CHECK_FAILED = 'CLAUDE_DEVELOPER_ACCOUNT_CHECK_FAILED'

COMPONENT_STATUSES = frozenset(('PASS', 'FAIL', 'NOT_RUN', 'SKIPPED'))
COMPONENT_REQUIREDNESS = frozenset(('required', 'optional'))
_COMPONENT_REQUIREDNESS = {
    'runtime': 'required',
    'platform': 'required',
    'install_mode': 'required',
    'git': 'required',
    'gh': 'optional',
    'agent_clis': 'required',
    'developer_routes': 'required',
    'dispatch_policy': 'required',
    'provider_probe': 'optional',
    'project_registry': 'optional',
    'github_identity': 'optional',
    'remote_checks': 'optional',
    'claude_developer_account': 'optional',
    'config': 'required',
    'diagnostics_store': 'required',
}
_ROUTES_REMEDIATION = (
    'Run llmtool setup for first-time setup. Otherwise, repair or restore developer-routes.json.'
)
_COMPONENT_REMEDIATIONS = {
    ('runtime', 'RUNTIME_PYTHON_UNSUPPORTED'): 'Upgrade to Python 3.9 or newer.',
    ('runtime', 'RUNTIME_PYYAML_MISSING'): 'Install PyYAML in the active Python environment.',
    ('platform', 'PLATFORM_UNSUPPORTED'): 'Run llmtool on a targeted operating system (macOS or Linux).',
    ('install_mode', 'LLMTOOL_ARTIFACT_METADATA_MISSING'): (
        'Run from a git checkout or install a package with valid install-metadata.json.'
    ),
    ('install_mode', 'LLMTOOL_ARTIFACT_METADATA_INVALID'): (
        'Fix or regenerate install-metadata.json with valid JSON and schema.'
    ),
    ('install_mode', 'LLMTOOL_ARTIFACT_METADATA_CONFLICT'): (
        'Remove conflicting install-metadata.json from the source checkout or reinstall cleanly.'
    ),
    ('git', 'GIT_MISSING'): 'Install git and ensure it is available on PATH.',
    ('gh', 'GH_CLI_MISSING'): 'Install GitHub CLI (gh) if GitHub operations are needed.',
    ('gh', 'GH_AUTH_UNAUTHENTICATED'): 'Authenticate GitHub CLI using gh auth login.',
    ('gh', 'GH_AUTH_NOT_RUN'): (
        'Sign-in not checked for a supplied home; check it there if GitHub operations are needed.'
    ),
    ('gh', 'GH_AUTH_TIMEOUT'):'Check GitHub CLI responsiveness and re-authenticate with gh auth login if needed.',
    ('gh', 'GH_AUTH_ERROR'): 'Verify GitHub CLI installation and permissions on PATH.',
    ('agent_clis', 'AGENT_CLIS_NONE_AVAILABLE'): (
        'Install at least one supported agent CLI (claude, codex, agy, or opencode) on PATH.'
    ),
    ('developer_routes', 'ROUTE_CONFIG_INVALID'): _ROUTES_REMEDIATION,
    ('developer_routes', 'DEVELOPER_ROUTES_INVALID'): _ROUTES_REMEDIATION,
    ('dispatch_policy', 'WORKER_POLICY_MISSING'): (
        'Run llmtool setup for first-time setup. Otherwise, restore worker-dispatch.json.'
    ),
    ('dispatch_policy', 'WORKER_POLICY_INVALID'): 'Fix schema or field errors in worker-dispatch.json.',
    ('dispatch_policy', 'WORKER_POLICY_ENTRY_MISSING'): 'Add the missing worker entries to worker-dispatch.json.',
    ('dispatch_policy', 'WORKER_POLICY_AMBIGUOUS'): 'Resolve ambiguous worker-dispatch.json policy locations.',
    ('dispatch_policy', 'WORKER_POLICY_CHANGED'): 'Reload or reconcile the modified worker-dispatch.json policy.',
    ('dispatch_policy', 'WORKER_REPOSITORY_CONFIG_INVALID'): (
        "Check llmtool's own trust file (~/.config/llmtool/trust.json) and the folders above it. "
        'They must belong to you and must not be writable by group or others.'
    ),
    ('provider_probe', 'PROVIDER_PROBE_NOT_RUN'): (
        'Offline check only; verify provider connectivity explicitly when needed.'
    ),
    ('project_registry', 'PROJECT_REGISTRY_ABSENT'): 'Register a project if project-scoped operations are needed.',
    ('project_registry', 'PROJECT_REGISTRY_MISSING'): 'Repair or recreate the missing project registry file.',
    ('project_registry', 'PROJECT_REGISTRY_PROJECTS_INVALID'): 'Fix or re-register invalid project trust files.',
    ('github_identity', 'OWNER_ANCHORS_MISSING'): (
        'Create the private owner anchors file with the owner and AI GitHub logins.'
    ),
    ('github_identity', 'OWNER_ANCHORS_DIRECTORY_NOT_PRIVATE'): (
        'Make the owner anchors directory private and owned by you.'
    ),
    ('github_identity', 'OWNER_ANCHORS_UNSUPPORTED_PLATFORM'): (
        'Run llmtool on a supported POSIX platform for owner anchors.'
    ),
    ('github_identity', 'OWNER_ANCHORS_ANCESTOR_INVALID'): (
        'Fix ownership and permissions of the directories leading to the owner anchors file.'
    ),
    ('github_identity', 'OWNER_ANCHORS_INSIDE_WORKTREE'): (
        'Keep the owner anchors directory outside a git worktree.'
    ),
    ('github_identity', 'OWNER_ANCHORS_FILE_NOT_PRIVATE'): (
        'Make the owner anchors file private, owned by you, and a regular file.'
    ),
    ('github_identity', 'OWNER_ANCHORS_TOO_LARGE'): (
        'Replace the owner anchors file with a small valid document.'
    ),
    ('github_identity', 'OWNER_ANCHORS_CHANGED_DURING_READ'): (
        'Keep the owner anchors file unchanged while it is read, then retry.'
    ),
    ('github_identity', 'OWNER_ANCHORS_SCHEMA_INVALID'): (
        'Fix the owner anchors file schema and required fields.'
    ),
    ('github_identity', 'OWNER_ANCHORS_SCHEMA_VERSION_UNSUPPORTED'): (
        'Set the owner anchors schema version to a supported value.'
    ),
    ('github_identity', 'OWNER_ANCHORS_IDENTITY_INVALID'): (
        'Run the owner anchors check as the owning user without privilege escalation.'
    ),
    ('github_identity', 'OWNER_ANCHORS_HOME_INVALID'): (
        'Use a canonical absolute home directory for owner anchors.'
    ),
    ('github_identity', 'OWNER_ANCHORS_MALFORMED'): (
        'Fix the owner anchors file JSON syntax and encoding.'
    ),
    ('github_identity', 'GITHUB_IDENTITY_INVALID'): (
        'Set distinct valid owner and AI GitHub logins in the owner anchors file.'
    ),
    ('github_identity', 'AI_GH_CONFIG_MISSING'): (
        'Create the private AI GitHub configuration directory and sign in there manually.'
    ),
    ('github_identity', 'AI_GH_CONFIG_SYMLINK'): (
        'Replace the AI GitHub configuration symlink with a private real directory owned by you.'
    ),
    ('github_identity', 'AI_GH_CONFIG_NOT_DIRECTORY'): (
        'Replace the AI GitHub configuration path with a private real directory owned by you.'
    ),
    ('github_identity', 'AI_GH_CONFIG_NOT_OWNED'): (
        'Make the AI GitHub configuration directory owned by you.'
    ),
    ('github_identity', 'AI_GH_CONFIG_UNREADABLE'): (
        'Fix permissions so the AI GitHub configuration directory can be inspected.'
    ),
    ('github_identity', 'GITHUB_IDENTITY_CHECK_FAILED'): (
        'Resolve the GitHub identity readiness check error and retry.'
    ),
    ('claude_developer_account', 'CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED'): (
        'Add a private Claude account folder for claude-developer in config.yaml, '
        'name it for the role, and sign in to Claude once for that folder.'
    ),
    ('claude_developer_account', 'CLAUDE_DEVELOPER_ACCOUNT_SKIPPED'): (
        'Allow claude-developer in worker-dispatch.json and ensure its policy can be read.'
    ),
    ('config', 'CONFIG_INVALID'): 'Fix the llmtool configuration file syntax and required fields.',
    ('diagnostics_store', 'STORE_UNSAFE'): 'Fix diagnostics store directory permissions or ownership.',
    ('diagnostics_store', 'STORE_UNAVAILABLE'): 'Ensure the diagnostics store directory is accessible and valid.',
}
_COMPONENT_DEFAULT_REMEDIATIONS = {
    'install_mode': 'Verify source checkout or installed package metadata.',
    'dispatch_policy': 'Check worker-dispatch.json and repository configuration.',
    'project_registry': 'Check project registry and trust file permissions, JSON syntax, and schema.',
    'github_identity': 'Check the owner anchors file and AI GitHub configuration directory permissions and ownership.',
    'remote_checks': 'Check remote-checks.json and places.json permissions, fields, and place entries.',
    'claude_developer_account': 'Check the claude-developer role and account settings in config.yaml.',
    'diagnostics_store': 'Check diagnostics store accessibility and permissions.',
}
_AGENT_CLI_NAMES = ('claude', 'codex', 'agy', 'opencode')
_GH_AUTH_TIMEOUT_SECONDS = 10
_GH_SIGN_IN_AI = 'ai'
_GH_SIGN_IN_OTHER = 'other'
_GH_AI_AUTH_COMMAND = 'GH_CONFIG_DIR="$HOME/.config/gh-ai" gh auth login'
_GH_AI_AUTH_REMEDIATION = (
    'Sign in the AI GitHub account into its own folder: ' + _GH_AI_AUTH_COMMAND + '.'
)

# #3718 R-4: the remote Claude CLI doctor line.
#
# It appears only when the explicit Claude route setting selects a remote host.
# One bounded, read-only call reaches that host the way the merged remote run
# does: the same host, user and port, the same SSH hardening options, and a
# fixed remote command. The configured CLI path and config directory travel
# inside the script as a base64 JSON payload, so no setting value is ever part
# of the remote shell string. The host script runs only the configured CLI's
# version report and its sign-in status report (with the account's config
# directory, as the run does), writes nothing, and returns only fixed fields:
# presence, a validated version, the status exit code and the CLI's own
# signed-in claim. No other host output reaches the doctor line.
REMOTE_CLI_PRESENT = 'REMOTE_CLI_PRESENT'
REMOTE_CLI_ABSENT = 'REMOTE_CLI_ABSENT'
REMOTE_ACCOUNT_MISSING = 'REMOTE_ACCOUNT_MISSING'
REMOTE_ROLE_CONFIG_INVALID = 'ROLE_CONFIG_INVALID'
REMOTE_HOST_UNAVAILABLE = 'REMOTE_HOST_UNAVAILABLE'
REMOTE_DOCTOR_TIMEOUT = 'REMOTE_DOCTOR_TIMEOUT'
REMOTE_DOCTOR_HOST_FAILED = 'REMOTE_DOCTOR_HOST_FAILED'
REMOTE_DOCTOR_ANSWER_TOO_LARGE = 'REMOTE_DOCTOR_ANSWER_TOO_LARGE'
REMOTE_DOCTOR_ANSWER_INVALID = 'REMOTE_DOCTOR_ANSWER_INVALID'
REMOTE_DOCTOR_ROOT_REFUSED = 'REMOTE_DOCTOR_ROOT_REFUSED'
REMOTE_DOCTOR_PROBE_FAILED = 'REMOTE_DOCTOR_PROBE_FAILED'
REMOTE_DOCTOR_FAILED = 'REMOTE_DOCTOR_FAILED'
# #4202: fixed words when the only reason the selection refuses the first
# remote place is that only each run's host proof can decide commands there.
# Doctor proves nothing itself and reports no decision for a run.
REMOTE_COMMANDS_PROOF_NOTE = ' commands=decided_per_run_from_host_proof'

_REMOTE_DOCTOR_TIMEOUT_SECONDS = 30
_REMOTE_DOCTOR_ANSWER_LIMIT = 4096
# The same hardening the merged remote run uses for every SSH call. The user's
# SSH configuration is shut out only for an entry that does not ask for it,
# exactly as the merged run decides it.
_REMOTE_SSH_OPTIONS = (
    '-T',
    '-o', 'BatchMode=yes',
    '-o', 'ForwardAgent=no',
    '-o', 'ForwardX11=no',
    '-o', 'ClearAllForwardings=yes',
    '-o', 'PermitLocalCommand=no',
    # #3718: the same connection and liveness bounds as the merged run.
    '-o', 'ConnectTimeout=10',
    '-o', 'ServerAliveInterval=15',
    '-o', 'ServerAliveCountMax=3',
)
# The fixed remote command: the script arrives on stdin, never as arguments.
_REMOTE_DOCTOR_COMMAND = ('python3', '-I', '-X', 'utf8', '-')
_REMOTE_VERSION_RE = re.compile(r'[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}\Z')
_REMOTE_OPENCODE_VERSION_RE = re.compile(
    r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}'
    r'(?:-[0-9A-Za-z.-]{1,64})?(?:\+[0-9A-Za-z.-]{1,64})?\Z')
_REMOTE_REPLY_KEYS = frozenset(('v', 'present', 'version', 'status_exit', 'logged_in'))
_REMOTE_OPENCODE_REPLY_KEYS = frozenset(('v', 'present', 'version'))
_OPENCODE_ROUTE_SETTING_RELATIVE = '.config/llmtool/deployment.json'
_REMOTE_REPLY_ERRORS = {
    'ROOT_REFUSED': REMOTE_DOCTOR_ROOT_REFUSED,
    'PROBE_FAILED': REMOTE_DOCTOR_PROBE_FAILED,
}
_FIXED_LINE_CODE = re.compile(r'[A-Z0-9_]{1,64}\Z')
# The host environment names the merged remote run passes to the CLI; a test
# pins this tuple equal to the merged run's own list.
_REMOTE_HOST_ENV_NAMES = (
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

_REMOTE_DOCTOR_SCRIPT = r'''import base64, json, os, re, stat, subprocess, sys, threading, time

COMMAND_TIMEOUT = 10
OUTPUT_LIMIT = 65536
READ_CHUNK = 4096
VERSION_RE = re.compile(r'[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}\Z')


def _present(path):
    try:
        info = os.stat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and os.access(path, os.X_OK)


def _read_bounded(stream, limit, holder):
    # Stop reading as soon as the output passes the limit: at most
    # limit + READ_CHUNK bytes are ever held.
    chunks = []
    total = 0
    try:
        while True:
            chunk = stream.read(READ_CHUNK)
            if not chunk:
                break
            if type(chunk) is not bytes:
                holder['failed'] = True
                return
            total += len(chunk)
            if total > limit:
                holder['too_large'] = True
                return
            chunks.append(chunk)
    except (OSError, ValueError):
        holder['failed'] = True
        return
    holder['out'] = b''.join(chunks)


def _stop(proc):
    try:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=COMMAND_TIMEOUT)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def _run(argv, env):
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd='/',
            shell=False,
            close_fds=True,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None
    deadline = time.monotonic() + COMMAND_TIMEOUT
    holder = {}
    reader = threading.Thread(target=_read_bounded,
                              args=(proc.stdout, OUTPUT_LIMIT, holder), daemon=True)
    code = None
    try:
        reader.start()
        reader.join(COMMAND_TIMEOUT)
        if not reader.is_alive() and 'out' in holder:
            code = proc.wait(timeout=max(deadline - time.monotonic(), 0.001))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        code = None
    finally:
        _stop(proc)
        if not reader.is_alive():
            try:
                proc.stdout.close()
            except (OSError, ValueError):
                pass
    if type(code) is not int or 'out' not in holder:
        # A timeout, an oversized or unreadable output: nothing is reported.
        return None, None
    return code, holder['out']


def _version(code, out):
    if code != 0 or not out:
        return None
    try:
        tokens = out.decode('utf-8', 'strict').split()
    except UnicodeError:
        return None
    if not tokens or VERSION_RE.fullmatch(tokens[0]) is None:
        return None
    return tokens[0]


def _signed_in_claim(out):
    if not out:
        return None
    try:
        data = json.loads(out.decode('utf-8', 'strict'))
    except (UnicodeError, ValueError):
        return None
    if type(data) is not dict:
        return None
    value = data.get('loggedIn')
    return value if type(value) is bool else None


def main():
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        return {'v': 1, 'error': 'ROOT_REFUSED'}
    payload = json.loads(base64.b64decode('__PAYLOAD_B64__').decode('ascii'))
    executable = payload['executable']
    if not _present(executable):
        return {'v': 1, 'present': False, 'version': None, 'status_exit': None,
                'logged_in': None}
    env = {name: os.environ[name] for name in payload['env_names'] if name in os.environ}
    env['CLAUDE_CONFIG_DIR'] = payload['config_dir']
    version_code, version_out = _run([executable, '--version'], env)
    status_code, status_out = _run([executable, 'auth', 'status'], env)
    return {'v': 1, 'present': True, 'version': _version(version_code, version_out),
            'status_exit': status_code, 'logged_in': _signed_in_claim(status_out)}


if __name__ == '__main__':
    try:
        reply = main()
    except Exception:
        reply = {'v': 1, 'error': 'PROBE_FAILED'}
    sys.stdout.write(json.dumps(reply, separators=(',', ':'), sort_keys=True))
    sys.stdout.flush()
'''

_REMOTE_OPENCODE_DOCTOR_SCRIPT = r'''import base64, json, os, re, stat, subprocess, sys, threading, time

COMMAND_TIMEOUT = 10
OUTPUT_LIMIT = 65536
READ_CHUNK = 4096
VERSION_RE = re.compile(
    r'opencode v([0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}'
    r'(?:-[0-9A-Za-z.-]{1,64})?(?:\+[0-9A-Za-z.-]{1,64})?)\Z')


def _present(path):
    try:
        info = os.stat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and os.access(path, os.X_OK)


def _read_bounded(stream, limit, holder):
    chunks = []
    total = 0
    try:
        while True:
            chunk = stream.read(READ_CHUNK)
            if not chunk:
                break
            if type(chunk) is not bytes:
                holder['failed'] = True
                return
            total += len(chunk)
            if total > limit:
                holder['too_large'] = True
                return
            chunks.append(chunk)
    except (OSError, ValueError):
        holder['failed'] = True
        return
    holder['out'] = b''.join(chunks)


def _stop(proc):
    try:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=COMMAND_TIMEOUT)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def _run(argv, env):
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd='/',
            shell=False,
            close_fds=True,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None
    deadline = time.monotonic() + COMMAND_TIMEOUT
    holder = {}
    reader = threading.Thread(target=_read_bounded,
                              args=(proc.stdout, OUTPUT_LIMIT, holder), daemon=True)
    code = None
    try:
        reader.start()
        reader.join(COMMAND_TIMEOUT)
        if not reader.is_alive() and 'out' in holder:
            code = proc.wait(timeout=max(deadline - time.monotonic(), 0.001))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        code = None
    finally:
        _stop(proc)
        if not reader.is_alive():
            try:
                proc.stdout.close()
            except (OSError, ValueError):
                pass
    if type(code) is not int or 'out' not in holder:
        return None, None
    return code, holder['out']


def _version(code, out):
    if code != 0 or not out:
        return None
    try:
        text = out.decode('utf-8', 'strict').strip()
    except UnicodeError:
        return None
    match = VERSION_RE.fullmatch(text)
    return match.group(1) if match is not None else None


def main():
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        return {'v': 1, 'error': 'ROOT_REFUSED'}
    payload = json.loads(base64.b64decode('__PAYLOAD_B64__').decode('ascii'))
    executable = payload['executable']
    if not _present(executable):
        return {'v': 1, 'present': False, 'version': None}
    env = {name: os.environ[name] for name in payload['env_names'] if name in os.environ}
    version_code, version_out = _run([executable, '--version'], env)
    return {'v': 1, 'present': True, 'version': _version(version_code, version_out)}


if __name__ == '__main__':
    try:
        reply = main()
    except Exception:
        reply = {'v': 1, 'error': 'PROBE_FAILED'}
    sys.stdout.write(json.dumps(reply, separators=(',', ':'), sort_keys=True))
    sys.stdout.flush()
'''


def _uses_user_ssh_config(host_entry):
    """True only when the entry asks for the user's SSH configuration.

    The same rule the merged remote run applies to a host entry (#3987, #4096):
    an explicit boolean True uses the user's configuration; an absent key or
    any other value shuts it out. The entry validator refuses a non-boolean
    value before this point, so this only reads the validated setting.
    """
    return host_entry.get('ssh_config', False) is True


def _remote_doctor_ssh_argv(host, user, port, use_user_ssh_config=False):
    """The SSH argv of the doctor call: the merged run's options, a fixed command."""
    argv = ['ssh']
    if not use_user_ssh_config:
        argv.extend(['-F', '/dev/null'])
    argv.extend(_REMOTE_SSH_OPTIONS)
    if port is not None:
        argv.extend(['-p', str(port)])
    argv.append(f'{user}@{host}')
    argv.extend(_REMOTE_DOCTOR_COMMAND)
    return tuple(argv)


def _remote_doctor_script(executable, config_dir, env_names):
    payload = json.dumps({'executable': executable, 'config_dir': config_dir,
                          'env_names': list(env_names)},
                         ensure_ascii=True, separators=(',', ':'), sort_keys=True)
    encoded = base64.b64encode(payload.encode('ascii')).decode('ascii')
    return _REMOTE_DOCTOR_SCRIPT.replace('__PAYLOAD_B64__', encoded, 1)


def _remote_opencode_doctor_script(executable, env_names):
    payload = json.dumps({'executable': executable, 'env_names': list(env_names)},
                         ensure_ascii=True, separators=(',', ':'), sort_keys=True)
    encoded = base64.b64encode(payload.encode('ascii')).decode('ascii')
    return _REMOTE_OPENCODE_DOCTOR_SCRIPT.replace('__PAYLOAD_B64__', encoded, 1)


def _resolve_remote_account():
    """The account the remote run uses: the claude-developer role's account."""
    from . import role_config

    role = role_config.resolve_role('claude-developer')
    if type(role) is not dict:
        raise LLMToolError('claude-developer role configuration is invalid')
    account = role.get('account')
    return account if type(account) is str and account else None


def _settings_hint(code):
    from . import remote_route_setting
    if code == remote_route_setting.SETTINGS_FILES_RETIRED:
        return ' ' + remote_route_setting.RETIRED_MESSAGE
    return ''


def _remote_line(code, present='unknown', version='unknown', signed_in='unknown'):
    if type(code) is not str or _FIXED_LINE_CODE.fullmatch(code) is None:
        code = REMOTE_DOCTOR_FAILED
    return ('remote_claude_cli=' + present + ' version=' + version +
            ' signed_in=' + signed_in + ' code=' + code + _settings_hint(code))


def _remote_opencode_line(code, present='unknown', version='unknown'):
    if type(code) is not str or _FIXED_LINE_CODE.fullmatch(code) is None:
        code = REMOTE_DOCTOR_FAILED
    return ('remote_opencode_cli=' + present + ' version=' + version +
            ' signed_in=not_checked code=' + code + _settings_hint(code))


def _remote_reply_line(data):
    """Render a validated host reply; anything unexpected is an invalid answer."""
    if type(data) is not dict or data.get('v') != 1 or type(data.get('v')) is not int:
        return _remote_line(REMOTE_DOCTOR_ANSWER_INVALID)
    if 'error' in data:
        if (set(data) != {'v', 'error'} or type(data['error']) is not str or
                data['error'] not in _REMOTE_REPLY_ERRORS):
            return _remote_line(REMOTE_DOCTOR_ANSWER_INVALID)
        return _remote_line(_REMOTE_REPLY_ERRORS[data['error']])
    if set(data) != _REMOTE_REPLY_KEYS:
        return _remote_line(REMOTE_DOCTOR_ANSWER_INVALID)
    present = data['present']
    version = data['version']
    status_exit = data['status_exit']
    logged_in = data['logged_in']
    if (type(present) is not bool or
            not (version is None or (type(version) is str and
                                     _REMOTE_VERSION_RE.fullmatch(version) is not None)) or
            not (status_exit is None or type(status_exit) is int) or
            not (logged_in is None or type(logged_in) is bool)):
        return _remote_line(REMOTE_DOCTOR_ANSWER_INVALID)
    if not present:
        if version is not None or status_exit is not None or logged_in is not None:
            return _remote_line(REMOTE_DOCTOR_ANSWER_INVALID)
        return _remote_line(REMOTE_CLI_ABSENT, present='absent')
    # Signed in (or not) only on a successful exit with the CLI's own claim;
    # a non-zero exit is unknown whatever the output says.
    if status_exit == 0 and logged_in is True:
        signed_in = 'yes'
    elif status_exit == 0 and logged_in is False:
        signed_in = 'no'
    else:
        signed_in = 'unknown'
    return _remote_line(REMOTE_CLI_PRESENT, present='present',
                        version=version if version is not None else 'unknown',
                        signed_in=signed_in)


def _remote_opencode_reply_line(data):
    """Render a validated OpenCode host reply; anything unexpected is invalid."""
    if type(data) is not dict or data.get('v') != 1 or type(data.get('v')) is not int:
        return _remote_opencode_line(REMOTE_DOCTOR_ANSWER_INVALID)
    if 'error' in data:
        if (set(data) != {'v', 'error'} or type(data['error']) is not str or
                data['error'] not in _REMOTE_REPLY_ERRORS):
            return _remote_opencode_line(REMOTE_DOCTOR_ANSWER_INVALID)
        return _remote_opencode_line(_REMOTE_REPLY_ERRORS[data['error']])
    if set(data) != _REMOTE_OPENCODE_REPLY_KEYS:
        return _remote_opencode_line(REMOTE_DOCTOR_ANSWER_INVALID)
    present = data['present']
    version = data['version']
    if (type(present) is not bool or
            not (version is None or (type(version) is str and
                                     _REMOTE_OPENCODE_VERSION_RE.fullmatch(version) is not None))):
        return _remote_opencode_line(REMOTE_DOCTOR_ANSWER_INVALID)
    if not present:
        if version is not None:
            return _remote_opencode_line(REMOTE_DOCTOR_ANSWER_INVALID)
        return _remote_opencode_line(REMOTE_CLI_ABSENT, present='absent')
    return _remote_opencode_line(REMOTE_CLI_PRESENT, present='present',
                                 version=version if version is not None else 'unknown')


class _RemoteAnswerTooLarge(Exception):
    """The host answer passed the byte limit while it was being read."""


class _RemoteAnswerUnreadable(Exception):
    """The host answer could not be read."""


_REMOTE_READ_CHUNK = 4096


def _read_bounded(stream, limit, holder):
    """Read ``stream`` to EOF, stopping as soon as it passes ``limit`` bytes.

    At most ``limit + _REMOTE_READ_CHUNK`` bytes are ever held. The result goes
    into ``holder``: ``out`` (the bytes), ``too_large`` or ``failed``.
    """
    chunks = []
    total = 0
    try:
        while True:
            chunk = stream.read(_REMOTE_READ_CHUNK)
            if not chunk:
                break
            if type(chunk) is not bytes:
                holder['failed'] = True
                return
            total += len(chunk)
            if total > limit:
                holder['too_large'] = True
                return
            chunks.append(chunk)
    except (OSError, ValueError):
        holder['failed'] = True
        return
    holder['out'] = b''.join(chunks)


def _write_and_close(stream, data):
    try:
        stream.write(data)
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except (OSError, ValueError):
            pass


def _stop_process(proc):
    try:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def _remote_doctor_ssh_transport(argv, script, timeout, *, limit=_REMOTE_DOCTOR_ANSWER_LIMIT):
    """Run the doctor's SSH call with its time and its output size both bounded.

    The argv list with no shell and the script on stdin, as the merged run's
    SSH transport does. Unlike a plain ``subprocess.run`` capture, stdout is
    read in chunks and the call is stopped as soon as the answer passes
    ``limit`` bytes (``_RemoteAnswerTooLarge``); stderr is never captured, so
    no host output beyond the bounded answer is held. The whole call, stdin
    write included, ends by ``timeout`` (``subprocess.TimeoutExpired``). The
    R-3 boundary keeps the merged process module private to the merged remote
    run module, so the doctor carries its own transport.
    """
    argv = list(argv)
    deadline = time.monotonic() + timeout
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        shell=False,
        close_fds=True,
    )
    holder = {}
    writer = threading.Thread(target=_write_and_close,
                              args=(proc.stdin, script.encode('utf-8')), daemon=True)
    reader = threading.Thread(target=_read_bounded,
                              args=(proc.stdout, limit, holder), daemon=True)
    try:
        writer.start()
        reader.start()
        reader.join(max(deadline - time.monotonic(), 0))
        if reader.is_alive():
            raise subprocess.TimeoutExpired(argv, timeout)
        if holder.get('too_large'):
            raise _RemoteAnswerTooLarge()
        if 'out' not in holder:
            raise _RemoteAnswerUnreadable()
        returncode = proc.wait(timeout=max(deadline - time.monotonic(), 0.001))
        return subprocess.CompletedProcess(argv, returncode, holder['out'], b'')
    finally:
        _stop_process(proc)
        # Once the process has ended or was stopped, the stdin write ends too.
        if writer.ident is not None:
            writer.join(1)
        if not reader.is_alive():
            try:
                proc.stdout.close()
            except (OSError, ValueError):
                pass


def _execute_remote_probe(argv, script, transport, line_fn):
    execute = transport if transport is not None else _remote_doctor_ssh_transport
    try:
        result = execute(argv, script, _REMOTE_DOCTOR_TIMEOUT_SECONDS)
    except (subprocess.TimeoutExpired, TimeoutError):
        return None, line_fn(REMOTE_DOCTOR_TIMEOUT)
    except _RemoteAnswerTooLarge:
        return None, line_fn(REMOTE_DOCTOR_ANSWER_TOO_LARGE)
    except _RemoteAnswerUnreadable:
        return None, line_fn(REMOTE_DOCTOR_ANSWER_INVALID)
    except Exception:
        return None, line_fn(REMOTE_HOST_UNAVAILABLE)
    returncode = getattr(result, 'returncode', None)
    stdout = getattr(result, 'stdout', None)
    if type(returncode) is not int:
        return None, line_fn(REMOTE_DOCTOR_ANSWER_INVALID)
    if returncode == 255:
        return None, line_fn(REMOTE_HOST_UNAVAILABLE)
    if returncode != 0:
        return None, line_fn(REMOTE_DOCTOR_HOST_FAILED)
    if type(stdout) is not bytes:
        return None, line_fn(REMOTE_DOCTOR_ANSWER_INVALID)
    if len(stdout) > _REMOTE_DOCTOR_ANSWER_LIMIT:
        return None, line_fn(REMOTE_DOCTOR_ANSWER_TOO_LARGE)
    try:
        data = json.loads(stdout.decode('utf-8', 'strict'))
    except (UnicodeError, ValueError, RecursionError):
        return None, line_fn(REMOTE_DOCTOR_ANSWER_INVALID)
    return data, None


def _remote_probe_line(host_entry, account_resolver, transport):
    # The merged remote run module validates the host entry exactly as the
    # run does (host, user, port, executable and every config directory); the
    # doctor never imports the run's process, directory or result modules.
    from . import remote_developer_run

    try:
        account = (account_resolver or _resolve_remote_account)()
    except Exception:
        return _remote_line(REMOTE_ROLE_CONFIG_INVALID)
    try:
        entry = remote_developer_run._validate_host_entry(host_entry)
    except Exception:
        return _remote_line('ROUTE_SETTING_HOST_ENTRY_INVALID')
    config_dirs = entry.get('config_dirs') if type(entry) is dict else None
    if (type(account) is not str or type(config_dirs) is not dict or
            account not in config_dirs):
        return _remote_line(REMOTE_ACCOUNT_MISSING)
    host = entry.get('host')
    user = entry.get('user')
    port = entry.get('port')
    executable = entry.get('executable')
    config_dir = config_dirs[account]
    if (type(host) is not str or type(user) is not str or
            not (port is None or type(port) is int) or
            type(executable) is not str or type(config_dir) is not str):
        return _remote_line('ROUTE_SETTING_HOST_ENTRY_INVALID')
    argv = _remote_doctor_ssh_argv(host, user, port,
                                   _uses_user_ssh_config(entry))
    script = _remote_doctor_script(executable, config_dir, _REMOTE_HOST_ENV_NAMES)
    data, error_line = _execute_remote_probe(argv, script, transport, _remote_line)
    if error_line is not None:
        return error_line
    return _remote_reply_line(data)


def _remote_opencode_probe_line(host_entry, transport):
    from . import remote_developer_run

    try:
        entry = remote_developer_run._validate_host_entry(host_entry)
    except Exception:
        return _remote_opencode_line('ROUTE_SETTING_HOST_ENTRY_INVALID')
    host = entry.get('host')
    user = entry.get('user')
    port = entry.get('port')
    executable = entry.get('executable')
    if (type(host) is not str or type(user) is not str or
            not (port is None or type(port) is int) or
            type(executable) is not str):
        return _remote_opencode_line('ROUTE_SETTING_HOST_ENTRY_INVALID')
    argv = _remote_doctor_ssh_argv(host, user, port,
                                   _uses_user_ssh_config(entry))
    script = _remote_opencode_doctor_script(executable, _REMOTE_HOST_ENV_NAMES)
    data, error_line = _execute_remote_probe(argv, script, transport, _remote_opencode_line)
    if error_line is not None:
        return error_line
    return _remote_opencode_reply_line(data)


def _render_remote_lines(host_entries, needs_proof, probe_fn, line_fn):
    note = REMOTE_COMMANDS_PROOF_NOTE if needs_proof else ''
    if len(host_entries) == 1:
        return probe_fn(host_entries[0]) + note
    lines = []
    for entry in host_entries:
        host = entry.get('host')
        if (type(host) is not str or not 1 <= len(host) <= 255 or
                any(char.isspace() or not char.isprintable() for char in host)):
            return line_fn('ROUTE_SETTING_HOST_ENTRY_INVALID')
        lines.append(probe_fn(entry) + note + ' host=' + host)
    return '\n'.join(lines)


def _local_claude_line(path):
    """The line for a refused first place on the user's own machine, else None.

    The selection itself says whether its first place is a local one. A
    setting that cannot be read, a remote first place and a local place
    without a refusal give None. No host is asked.
    """
    from . import developer_place_selection

    try:
        selection = developer_place_selection.select('claude', path)
        if selection.error or selection.view is None:
            return None
        if selection.view.places[selection.names[0]]['kind'] != 'local':
            return None
        code = selection.first.refusal
    except Exception:
        return None
    if type(code) is not str or _FIXED_LINE_CODE.fullmatch(code) is None:
        return None
    return 'local_claude_developer=refused code=' + code


def remote_claude_line(route_setting_path=None, *, transport=None, account_resolver=None):
    """Return the remote Claude CLI doctor line, or None for the Mac.

    None (no line at all) for no setting or a Mac selection. A refused setting
    gives a line with the reader's own fixed code and makes no host call. A
    remote selection makes one bounded read-only host call; ``transport`` has
    the merged run's process-transport shape ``(argv, script, timeout)`` and
    defaults to its SSH transport. ``account_resolver`` returns the account
    name (default: the claude-developer role's account, as the run uses).

    The deployment may name several hosts in order with local overflow.
    A setting that names one
    host gives the one line as before. One that names several gives one line
    per named host, in order, each ending with ``host=`` and that host's name,
    and makes one bounded call per host.

    When the only reason the selection refuses the first remote place is that
    the delegate leaves its command decision to each run's host proof, the
    named hosts are still probed as on main and each line carries the fixed
    per-run proof words (REMOTE_COMMANDS_PROOF_NOTE). Every other refusal is
    shown with no host call.

    When the refused first place is the user's own machine, the line is the
    ``local_claude_developer=`` one (_local_claude_line) instead.
    """
    from .developer_routes import claude as claude_route

    try:
        path = (claude_route.claude_route_setting_path() if route_setting_path is None
                else route_setting_path)
        (route, host_entries, refusal, _overflow_to_local, needs_proof) = (
            claude_route.select_claude_hosts_for_doctor(path))
    except Exception:
        return _remote_line(claude_route.CLAUDE_ROUTE_SETTING_UNREADABLE)
    if route == claude_route.CLAUDE_ROUTE_MAC:
        return None
    if (route != claude_route.CLAUDE_ROUTE_REMOTE or type(host_entries) is not tuple or
            not host_entries or any(type(entry) is not dict for entry in host_entries)):
        local_line = _local_claude_line(path) if refusal is not None else None
        if local_line is not None:
            return local_line
        return _remote_line(refusal if refusal is not None
                            else claude_route.CLAUDE_ROUTE_SETTING_UNREADABLE)
    return _render_remote_lines(
        host_entries, needs_proof,
        lambda entry: _remote_host_line(entry, account_resolver, transport),
        _remote_line)


def _remote_host_line(host_entry, account_resolver, transport):
    try:
        return _remote_probe_line(host_entry, account_resolver, transport)
    except Exception:
        return _remote_line(REMOTE_DOCTOR_FAILED)


def opencode_route_setting_path(home=None):
    """The user setting file that chooses where an OpenCode Developer run executes."""
    return (Path(home) if home is not None else Path.home()) / _OPENCODE_ROUTE_SETTING_RELATIVE


def remote_opencode_line(route_setting_path=None, *, transport=None):
    """Return the remote OpenCode CLI doctor line, or None for the Mac.

    None (no line at all) for no setting or a Mac selection. A refused setting
    gives a line with the reader's own fixed code and makes no host call. A
    remote selection makes one bounded read-only host call per named host,
    checking presence and version only (sign-in is never checked).

    When the only reason the selection refuses the first remote place is that
    the delegate leaves its command decision to each run's host proof, the
    named hosts are still probed and each line carries REMOTE_COMMANDS_PROOF_NOTE.
    """
    from . import developer_place_selection

    try:
        path = (opencode_route_setting_path() if route_setting_path is None
                else route_setting_path)
        route, host_entries, refusal, needs_proof = (
            developer_place_selection.select_hosts_for_doctor('opencode', path))
    except Exception:
        return _remote_opencode_line('ROUTE_SETTING_UNREADABLE')
    if route == 'MAC':
        return None
    if (route != 'REMOTE' or type(host_entries) is not tuple or
            not host_entries or any(type(entry) is not dict for entry in host_entries)):
        return _remote_opencode_line(refusal if refusal is not None
                                     else 'ROUTE_SETTING_UNREADABLE')
    return _render_remote_lines(
        host_entries, needs_proof,
        lambda entry: _remote_opencode_host_line(entry, transport),
        _remote_opencode_line)


def _remote_opencode_host_line(host_entry, transport):
    try:
        return _remote_opencode_probe_line(host_entry, transport)
    except Exception:
        return _remote_opencode_line(REMOTE_DOCTOR_FAILED)


class _Scope(NamedTuple):
    """An explicit home and environment a readiness call uses instead of the process's."""

    home: str
    environ: Mapping


def _which(name, scope=None):
    """Look ``name`` up on the process's search path, or on the scope's own."""
    if scope is None:
        return shutil.which(name)
    path = scope.environ.get('PATH')
    # shutil.which(path=None) would read the process's PATH.
    return shutil.which(name, path=os.defpath if path is None else path)


def _diagnostics_reader(scope=None):
    if scope is None:
        return DiagnosticsReader()
    if not persistence_supported():
        # The reader reports this before it uses any location.
        return DiagnosticsReader(home=scope.home)
    try:
        location = resolve_diagnostics_home(environ=scope.environ, home=scope.home)
    except LLMToolError:
        raise ReaderError('STORE_UNSAFE') from None
    return DiagnosticsReader(home=location)


def doctor_output(*, remote=True, route_setting_path=None, remote_transport=None,
                  remote_account_resolver=None, scope=None,
                  opencode_route_setting_path=None):
    """Buffer the complete safe projection before touching stdout.

    Returns the rendered report and whether diagnostics metadata is degraded.
    With ``remote`` (the text report) a remote Claude route selection adds one
    ``remote_claude_cli=`` line (remote_claude_line), one per named host when
    the setting names several; no setting or the Mac adds nothing, except that
    a refused place on the user's own machine adds one
    ``local_claude_developer=`` line. The line never changes ``overall`` or the exit status. A
    ``scope`` (readiness for a supplied home) never adds the line; its project
    configuration is the one in the supplied home, not in the process's
    working directory.
    """
    try:
        view = (inspect_config() if scope is None else
                inspect_config(environ=scope.environ, cwd=scope.home, home=scope.home))
    except LLMToolError:
        # Do not render foreign/config strings, even if normally safe to show.
        raise LLMToolError('code=CONFIG_INVALID offline configuration invalid; details omitted') from None
    kind = view['provider_type']
    executable = 'not-applicable'
    if kind in ('claude-cli', 'codex-cli'):
        # Same lookup/absolute-path requirement as complete(); never invoke it.
        found = _which('claude' if kind == 'claude-cli' else 'codex', scope)
        executable = 'available' if found is not None and os.path.isabs(found) else 'missing'
    supported = persistence_supported()
    store = _diagnostics_reader(scope).inspect_store()
    degraded = store['metadata'] == 'degraded'
    settings = view['settings']
    lines = ['Offline checks only; authentication and inference unverified.',
             'persistence_supported=' + str(supported).lower(),
             'persist_metadata=' + str(settings.persist_metadata).lower()]
    lines.extend(key + '=' + str(getattr(settings, key)) for key in
                 ('max_runs', 'max_total_bytes', 'max_age_days', 'max_run_bytes'))
    readiness = view['readiness']
    credential = view['credential']
    credential_required = (kind == 'openai' or
                           (kind == 'openai-compatible' and
                            (credential != 'not-configured' or readiness != 'ready')))
    if kind in ('claude-cli', 'codex-cli'):
        credential = 'not-applicable'
    credential_ready = (not credential_required or
                        credential not in ('not-configured', 'env-configured-absent'))
    overall = ('ready' if readiness == 'ready' and executable != 'missing' and
               credential_ready else 'not-ready')
    lines.append('provider_type=' + kind + ' readiness=' + readiness +
                 ' executable=' + executable + ' credential=' + credential)
    lines.append('overall=' + overall)
    lines.append('store=' + store['state'] + ' run_count=' + str(store['run_count']) +
                 ' active_count=' + str(store['active_count']) +
                 ' unknown_count=' + str(store['unknown_count']) +
                 ' root_unknown_count=' + str(store['root_unknown_count']))
    capacity_blocked = (store['staging_scan_limited'] or
                        store['staging_bytes'] + store['root_unknown_bytes'] +
                        settings.max_run_bytes > settings.max_total_bytes)
    lines.append('staging_count=' + str(store['staging_count']) +
                 ' capacity=' + ('blocked' if capacity_blocked else 'ok'))
    if capacity_blocked:
        lines.append('nothing deleted; manual review required')
    lines.append('metadata=' + store['metadata'] + ' damaged_count=' +
                 str(store['damaged_count']))
    lines.append('Damaged diagnostics metadata reported; nothing repaired, '
                 'displayed or traced.' if degraded else
                 'Metadata validated read-only; trace evidence and write access unverified.')
    if remote and scope is None:
        remote_line = remote_claude_line(route_setting_path, transport=remote_transport,
                                         account_resolver=remote_account_resolver)
        if remote_line is not None:
            lines.append(remote_line)
        opencode_line = remote_opencode_line(
            opencode_route_setting_path, transport=remote_transport)
        if opencode_line is not None:
            lines.append(opencode_line)
    return '\n'.join(lines) + '\n', degraded, overall


def _component(name, code, status, details=None, requiredness=None, remediation=None):
    """Build one validated component readiness entry."""
    if status not in COMPONENT_STATUSES:
        raise ValueError(f'invalid component status: {status}')
    if requiredness is None:
        requiredness = _COMPONENT_REQUIREDNESS.get(name)
    if requiredness not in COMPONENT_REQUIREDNESS:
        raise ValueError(f'invalid component requiredness: {requiredness}')
    if remediation is None:
        if status == 'PASS':
            remediation = ''
        else:
            remediation = _COMPONENT_REMEDIATIONS.get(
                (name, code),
                _COMPONENT_DEFAULT_REMEDIATIONS.get(
                    name,
                    f'Resolve {name} issue ({code}).',
                ),
            )
    entry = {
        'name': name,
        'code': code,
        'status': status,
        'requiredness': requiredness,
        'remediation': remediation,
    }
    if details is not None:
        entry['details'] = details
    return entry


def _has_abs_executable(name, scope=None):
    found = _which(name, scope)
    return found is not None and os.path.isabs(found), found


def _check_runtime():
    """Check Python >= 3.9 and PyYAML availability."""
    version_info = sys.version_info
    version_str = f'{version_info[0]}.{version_info[1]}.{version_info[2]}'
    if tuple(version_info[:2]) < (3, 9):
        return _component(
            'runtime',
            'RUNTIME_PYTHON_UNSUPPORTED',
            'FAIL',
            {'python_version': version_str, 'pyyaml': False},
        )
    try:
        importlib.import_module('yaml')
    except ImportError:
        return _component(
            'runtime',
            'RUNTIME_PYYAML_MISSING',
            'FAIL',
            {'python_version': version_str, 'pyyaml': False},
        )
    return _component(
        'runtime',
        'RUNTIME_OK',
        'PASS',
        {'python_version': version_str, 'pyyaml': True},
    )


def _machine_architecture():
    """Return the interpreter machine type without a subprocess or file read."""
    try:
        return os.uname().machine
    except (AttributeError, OSError):
        return platform.machine()


def _check_platform():
    """Report the observed operating-system family and machine architecture."""
    families = {'darwin': 'macOS', 'linux': 'Linux', 'win32': 'Windows'}
    os_family = families.get(sys.platform, sys.platform)
    details = {'os_family': os_family, 'architecture': _machine_architecture()}
    if sys.platform == 'darwin' or sys.platform.startswith('linux'):
        return _component('platform', 'PLATFORM_TARGETED', 'PASS', details)
    return _component('platform', 'PLATFORM_UNSUPPORTED', 'FAIL', details)


def _check_install_mode():
    """Check source-checkout vs installed-artifact mode via install_mode."""
    from .install_mode import InstallMode, decide_install_mode

    package_dir = Path(__file__).resolve().parent
    repo_root = package_dir.parents[2] if len(package_dir.parents) >= 3 else package_dir.parent
    has_git_dir = os.path.lexists(repo_root / '.git')
    candidates = (
        package_dir / 'install-metadata.json',
        package_dir.parent / 'install-metadata.json',
        Path(sysconfig.get_path('data')) / 'llmtool' / 'install-metadata.json',
    )
    metadata = None
    for candidate in candidates:
        if os.path.lexists(candidate):
            try:
                metadata = json.loads(candidate.read_text(encoding='utf-8'))
            except (OSError, UnicodeError, ValueError):
                return _component('install_mode', 'LLMTOOL_ARTIFACT_METADATA_INVALID', 'FAIL')
            break
    if metadata is None and has_git_dir:
        metadata = {'schema_version': 1, 'mode': InstallMode.SOURCE.value}
    try:
        decision = decide_install_mode(metadata, has_git_dir=has_git_dir)
    except LLMToolError as exc:
        code = getattr(exc, 'completion_code', None) or 'LLMTOOL_ARTIFACT_METADATA_INVALID'
        return _component('install_mode', code, 'FAIL')
    if decision.mode is InstallMode.SOURCE:
        return _component('install_mode', 'INSTALL_MODE_SOURCE', 'PASS',
                          {'mode': decision.mode.value})
    return _component('install_mode', 'INSTALL_MODE_INSTALLED', 'PASS',
                      {'mode': decision.mode.value, 'artifact_state': _artifact_state()})


_ARTIFACT_STATE_CODE = re.compile(r'LLMTOOL_ARTIFACT_[A-Z0-9_]{1,64}\Z')
_ARTIFACT_STATE_UNKNOWN = 'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN'


def _artifact_state():
    """Return the installed artifact state as a status, never the identity.

    FRESH or the fixed LLMTOOL_ARTIFACT_* code from
    source_freshness.install_state; any other answer (including None, which
    disagrees with installed mode) or any failure gives
    LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN. No integrity string, digest or path
    is returned.
    """
    try:
        from . import source_freshness
        state = source_freshness.install_state()
    except Exception:  # noqa: BLE001 - any failure reports the unknown code
        return _ARTIFACT_STATE_UNKNOWN
    if type(state) is str and (state == 'FRESH' or _ARTIFACT_STATE_CODE.match(state)):
        return state
    return _ARTIFACT_STATE_UNKNOWN


def _check_git(scope=None):
    """Check git executable presence without invoking it."""
    available, _ = _has_abs_executable('git', scope)
    if available:
        return _component('git', 'GIT_AVAILABLE', 'PASS', {'available': True})
    return _component('git', 'GIT_MISSING', 'FAIL', {'available': False})


def _gh_sign_in_env(home):
    """Return the fixed sign-in word and isolated env for the gh auth check.

    When the AI gh config folder is present and valid, the check looks at
    that folder through ai_github_env. A missing or refused folder looks at
    the same sign-in as before, with the untouched environment.
    """
    from . import github_identity, github_identity_readiness

    try:
        record = github_identity_readiness.github_identity_readiness(home, os.environ)
        if (record.ai_gh_config_dir_state == github_identity_readiness.AI_GH_CONFIG_PRESENT
                and record.ai_gh_config_dir_code == github_identity_readiness.AI_GH_CONFIG_OK):
            return _GH_SIGN_IN_AI, github_identity.ai_github_env(os.environ, home)
    except Exception:
        pass
    return _GH_SIGN_IN_OTHER, None


def _check_gh(scope=None):
    """Check gh executable presence and read-only gh auth status.

    For a supplied home no program is started, so the sign-in is not run.
    """
    available, found = _has_abs_executable('gh', scope)
    if not available:
        return _component('gh', 'GH_CLI_MISSING', 'SKIPPED', {'available': False})
    if scope is not None:
        return _component('gh', 'GH_AUTH_NOT_RUN', 'NOT_RUN', {'available': True})
    sign_in, env = _gh_sign_in_env(str(Path.home()))
    details = {'available': True, 'sign_in': sign_in}
    run_args = {} if env is None else {'env': env}
    try:
        proc = subprocess.run(
            [found, 'auth', 'status'],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=_GH_AUTH_TIMEOUT_SECONDS,
            check=False,
            **run_args,
        )
    except subprocess.TimeoutExpired:
        return _component('gh', 'GH_AUTH_TIMEOUT', 'FAIL', details)
    except OSError:
        return _component('gh', 'GH_AUTH_ERROR', 'FAIL', details)
    if proc.returncode == 0:
        details = dict(details, authenticated=True)
        return _component('gh', 'GH_AUTH_OK', 'PASS', details)
    details = dict(details, authenticated=False)
    remediation = _GH_AI_AUTH_REMEDIATION if sign_in == _GH_SIGN_IN_AI else None
    return _component(
        'gh',
        'GH_AUTH_UNAUTHENTICATED',
        'FAIL',
        details,
        remediation=remediation,
    )


def _check_agent_clis(scope=None):
    """Check agent CLI executables by presence only; never invoke them."""
    presence = {name: _has_abs_executable(name, scope)[0] for name in _AGENT_CLI_NAMES}
    present_count = sum(1 for available in presence.values() if available)
    if present_count == len(_AGENT_CLI_NAMES):
        return _component('agent_clis', 'AGENT_CLIS_ALL_AVAILABLE', 'PASS', presence)
    if present_count > 0:
        return _component('agent_clis', 'AGENT_CLIS_PARTIAL', 'PASS', presence)
    return _component('agent_clis', 'AGENT_CLIS_NONE_AVAILABLE', 'FAIL', presence)


def _scoped_route_config_path(scope):
    """The routes file ``load_route_config()`` selects, for an explicit scope.

    The same resolver call as ``developer_routes._default_route_config_path``,
    which reads the process's environment and home; a test pins them equal.
    """
    from . import developer_routes
    from .config_override import ConfigOverrideError, resolve_config_resource
    from .resource_locator import ResourceLocatorError

    module_path = Path(developer_routes.__file__).resolve()
    try:
        path, _source = resolve_config_resource(
            scope.environ, Path(scope.home), 'developer-routes.json',
            (module_path.parents[2], module_path.parents[1]))
    except (ResourceLocatorError, ConfigOverrideError, RuntimeError):
        raise developer_routes.RouteError('ROUTE_CONFIG_UNAVAILABLE') from None
    return path


def _check_developer_routes(scope=None):
    """Validate developer routes using the real route configuration loader."""
    from .developer_routes import RouteError, load_route_config

    try:
        config = (load_route_config() if scope is None
                  else load_route_config(_scoped_route_config_path(scope)))
    except (RouteError, OSError, ValueError, TypeError) as exc:
        if (isinstance(exc, RouteError) and (
                getattr(exc, 'code', None) == 'ROUTE_CONFIG_INVALID' or
                getattr(exc, 'completion_code', None) == 'ROUTE_CONFIG_INVALID' or
                'ROUTE_CONFIG_INVALID' in str(exc) or
                (exc.args and exc.args[0] == 'ROUTE_CONFIG_INVALID'))):
            code = 'ROUTE_CONFIG_INVALID'
        else:
            code = 'DEVELOPER_ROUTES_INVALID'
        return _component('developer_routes', code, 'FAIL')
    routes = sorted(config.get('routes', {}))
    roles = sorted(config.get('roles', {})) if 'roles' in config else []
    return _component(
        'developer_routes',
        'DEVELOPER_ROUTES_OK',
        'PASS',
        {'routes': routes, 'roles': roles},
    )


def _dispatch_folder_line(scope):
    """Only suggest a command using ~ when it names the home checked by trust."""
    from . import folder_mode_hint, trust

    if scope is None:
        try:
            home = trust.pwd.getpwuid(os.geteuid()).pw_dir
        except (KeyError, OSError):
            return None
        environ = os.environ
    else:
        home, environ = scope
    if environ.get('HOME', home) != home:
        return None
    return folder_mode_hint.registry_line(home)


def _check_dispatch_policy(scope=None):
    """Validate dispatch policy through the real worker_dispatch policy parser."""
    from . import worker_dispatch

    worker_keys = sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS)
    decisions = {}
    policy_sha256 = None
    parse_error_codes = {
        'WORKER_REPOSITORY_CONFIG_INVALID',
        'WORKER_POLICY_MISSING',
        'WORKER_POLICY_AMBIGUOUS',
        'WORKER_POLICY_CHANGED',
        'WORKER_POLICY_INVALID',
        'WORKER_POLICY_ENTRY_MISSING',
    }
    for key in worker_keys:
        decision = (worker_dispatch.evaluate(key) if scope is None else
                    worker_dispatch.evaluate_for(
                        key, home=scope.home, environ=scope.environ))
        if decision.reason_code in parse_error_codes:
            remediation = None
            if decision.reason_code == 'WORKER_REPOSITORY_CONFIG_INVALID':
                remediation = _dispatch_folder_line(scope)
            return _component('dispatch_policy', decision.reason_code, 'FAIL',
                              remediation=remediation)
        if policy_sha256 is None and decision.policy_sha256 is not None:
            policy_sha256 = decision.policy_sha256
        decisions[key] = decision.reason_code
    return _component(
        'dispatch_policy',
        'DISPATCH_POLICY_OK',
        'PASS',
        {'policy_sha256': policy_sha256, 'workers': decisions},
    )


def _check_provider_probe():
    """Report that no provider probe or inference runs by default."""
    return _component(
        'provider_probe',
        'PROVIDER_PROBE_NOT_RUN',
        'NOT_RUN',
        {'probe_ran': False, 'inference_ran': False},
    )


def _check_project_registry(scope=None):
    """Validate the A13.1 project registry and per-project trust files read-only."""
    from . import project_cli, project_files_read, project_listing
    from .project_key import ProjectKeyError
    from .trust import TrustError

    home = Path.home() if scope is None else scope.home
    try:
        registry_read = project_files_read.read_registry(home)
        if registry_read is None:
            if project_files_read.projects_directory_has_entries(home):
                return _component(
                    'project_registry',
                    project_cli.PROJECT_REGISTRY_MISSING,
                    'FAIL',
                )
            return _component(
                'project_registry',
                'PROJECT_REGISTRY_ABSENT',
                'SKIPPED',
            )
        registry = registry_read.document
        trust_files = {}
        read_errors = {}
        for key in registry['projects']:
            try:
                result = project_files_read.read_project_trust(home, key)
            except (TrustError, ProjectKeyError) as exc:
                if exc.code == project_listing.TRUST_MALFORMED:
                    trust_files[key] = project_cli._MALFORMED_SENTINEL
                elif exc.code == project_listing.TRUST_TOO_LARGE:
                    trust_files[key] = project_cli._TOO_LARGE_SENTINEL
                else:
                    read_errors[key] = exc.code
            else:
                if result is not None:
                    trust_files[key] = result.raw
        rows = project_listing.list_projects(registry, trust_files)
    except (TrustError, ProjectKeyError) as exc:
        return _component('project_registry', exc.code, 'FAIL')

    projects = {
        row.key: read_errors.get(row.key, row.status)
        for row in rows
    }
    # Only the two declared values of an OK row are added; they are not
    # secrets. An undeclared project shows data_class None and no providers.
    declarations = {}
    for row in rows:
        if projects[row.key] != project_listing.OK:
            continue
        data_class, providers = project_cli.declaration_values(row)
        declarations[row.key] = {
            'data_class': data_class,
            'allowed_providers': providers,
        }
    details = {'projects': projects, 'declarations': declarations}
    if all(status == project_listing.OK for status in projects.values()):
        return _component(
            'project_registry',
            'PROJECT_REGISTRY_OK',
            'PASS',
            details,
        )
    return _component(
        'project_registry',
        'PROJECT_REGISTRY_PROJECTS_INVALID',
        'FAIL',
        details,
    )


def _check_github_identity(scope=None):
    """Report read-only GitHub identity readiness with fixed codes only."""
    from . import github_identity_readiness as gir

    home = str(Path.home()) if scope is None else str(scope.home)
    environ = os.environ if scope is None else scope.environ
    try:
        record = gir.github_identity_readiness(home, environ)
        anchors_code = record.owner_anchors
        gh_state = record.ai_gh_config_dir_state
        gh_code = record.ai_gh_config_dir_code
        ready = record.ready
        values = (anchors_code, gh_state, gh_code)
        if (type(ready) is not bool or
                any(type(value) is not str or _FIXED_LINE_CODE.fullmatch(value) is None
                    for value in values)):
            raise ValueError('invalid github identity readiness record')
    except Exception:
        return _component(
            'github_identity',
            'GITHUB_IDENTITY_CHECK_FAILED',
            'FAIL',
        )
    details = {
        'owner_anchors': anchors_code,
        'ai_gh_config_dir_state': gh_state,
        'ai_gh_config_dir_code': gh_code,
    }
    if ready:
        return _component('github_identity', 'GITHUB_IDENTITY_OK', 'PASS', details)
    anchors_absent = anchors_code == 'OWNER_ANCHORS_MISSING'
    anchors_refused = anchors_code != gir.OWNER_ANCHORS_OK and not anchors_absent
    gh_absent = gh_state == gir.AI_GH_CONFIG_MISSING_STATE
    gh_refused = gh_state == gir.AI_GH_CONFIG_REFUSED
    if anchors_refused:
        return _component('github_identity', anchors_code, 'FAIL', details)
    if gh_refused:
        return _component('github_identity', gh_code, 'FAIL', details)
    if anchors_absent:
        return _component('github_identity', anchors_code, 'SKIPPED', details)
    if gh_absent:
        return _component('github_identity', gh_code, 'SKIPPED', details)
    return _component('github_identity', 'GITHUB_IDENTITY_CHECK_FAILED', 'FAIL', details)


def _check_remote_checks(scope=None):
    """Report the remote-checks setting read-only with fixed codes only."""
    from . import remote_check_setting

    home = Path.home() if scope is None else Path(scope.home)
    try:
        path = remote_check_setting.setting_path(home)
        catalogue_path = path.with_name(remote_check_setting.CATALOGUE_NAME)
        result = remote_check_setting.check_remote_check_setting_readonly(
            path, catalogue_path=catalogue_path)
        if (type(result) is not dict or type(result.get('ok')) is not bool or
                type(result.get('code')) is not str or
                _FIXED_LINE_CODE.fullmatch(result['code']) is None):
            raise ValueError('invalid remote checks setting result')
        code = result['code']
        if result['ok']:
            if code == remote_check_setting.REMOTE_CHECK_SETTING_NOT_SET:
                return _component('remote_checks', code, 'SKIPPED',
                                  {'projects': []})
            entries = result.get('entries')
            if (code != remote_check_setting.REMOTE_CHECK_SETTING_OK or
                    type(entries) is not dict or
                    any(type(key) is not str for key in entries)):
                raise ValueError('invalid remote checks setting result')
            return _component('remote_checks', code, 'PASS',
                              {'projects': sorted(entries)})
        if code not in remote_check_setting.REFUSAL_CODES:
            raise ValueError('invalid remote checks setting result')
        return _component('remote_checks', code, 'FAIL')
    except Exception:
        return _component('remote_checks', REMOTE_CHECKS_CHECK_FAILED, 'FAIL')


def _scope_role_config_matches_process(scope):
    """True when role_config's process-based config path is the scoped file."""
    from .config import user_config_path
    from .user_config_paths import user_config_dir

    try:
        scoped = Path(user_config_dir(scope.environ, scope.home)) / 'config.yaml'
        process = Path(user_config_path(Path(scope.home)))
    except Exception:
        return False
    return os.path.abspath(scoped) == os.path.abspath(process)


def _resolve_scoped_claude_role(role_config, scope):
    """Resolve claude-developer from the supplied home and environment files."""
    from .config import _read_yaml
    from .user_config_paths import user_config_dir

    path = Path(user_config_dir(scope.environ, scope.home)) / 'config.yaml'
    user = _read_yaml(path, 'user config') if os.path.lexists(path) else {}
    accounts, roles = role_config.validate_role_config(user)
    configured = roles.get('claude-developer')
    settings = dict(configured) if type(configured) is dict else {}
    values = role_config._env_values(scope.environ, 'claude-developer')
    ordered = sorted(values.items(), key=lambda item: (item[0] != 'account', item[0]))
    for key, value in ordered:
        if key not in ('account', 'provider'):
            continue
        role_config._override_value(key, value)
        if key == 'account':
            settings['account'] = value
            if value not in accounts:
                role_config._fail('role override names an unknown account',
                                  'ROLE_CONFIG_OVERRIDE_INVALID')
            settings['provider'] = accounts[value]['kind']
        else:
            if (settings.get('account') is not None and
                    accounts[settings['account']]['kind'] != value):
                role_config._fail('role override conflicts with account kind',
                                  'ROLE_CONFIG_OVERRIDE_INVALID')
            settings['provider'] = value
    account_name = settings.get('account')
    if account_name is None:
        return {'config_dir': None}
    if account_name not in accounts:
        role_config._fail('role override names an unknown account',
                          'ROLE_CONFIG_OVERRIDE_INVALID')
    account = accounts[account_name]
    return {'config_dir': role_config._validate_account_dir(account['config_dir'])}


def _check_claude_developer_account(scope=None):
    """Report the claude-developer account folder read-only with fixed codes only."""
    from . import role_config, worker_dispatch

    try:
        if scope is None:
            decision = worker_dispatch.evaluate('claude-developer')
        else:
            decision = worker_dispatch.evaluate_for(
                'claude-developer', home=scope.home, environ=scope.environ)
        if getattr(decision, 'allowed', None) is not True:
            return _component('claude_developer_account',
                              CLAUDE_DEVELOPER_ACCOUNT_SKIPPED, 'SKIPPED')
        try:
            if scope is None:
                role = role_config.resolve_role('claude-developer')
            elif _scope_role_config_matches_process(scope):
                role = role_config.resolve_role(
                    'claude-developer', environ=scope.environ, home=scope.home)
            else:
                role = _resolve_scoped_claude_role(role_config, scope)
        except LLMToolError as exc:
            code = getattr(exc, 'role_config_code', None)
            if code == 'ROLE_ACCOUNT_DIR_INVALID':
                code = CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED
            elif type(code) is not str or _FIXED_LINE_CODE.fullmatch(code) is None:
                code = 'ROLE_CONFIG_INVALID'
            return _component('claude_developer_account', code, 'FAIL')
        if type(role) is not dict:
            raise ValueError('invalid claude-developer role')
        config_dir = role.get('config_dir')
        if type(config_dir) is not str or not os.path.isabs(config_dir):
            return _component('claude_developer_account',
                              CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED, 'FAIL')
        try:
            role_config._validate_account_dir(config_dir)
        except LLMToolError as exc:
            if getattr(exc, 'role_config_code', None) == 'ROLE_ACCOUNT_DIR_INVALID':
                return _component('claude_developer_account',
                                  CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED, 'FAIL')
            raise
        return _component('claude_developer_account',
                          CLAUDE_DEVELOPER_ACCOUNT_OK, 'PASS')
    except Exception:
        return _component('claude_developer_account',
                          CLAUDE_DEVELOPER_ACCOUNT_CHECK_FAILED, 'FAIL')


def collect_doctor_components(scope=None):
    """Collect read-only readiness checks for all doctor components."""
    scoped = () if scope is None else (scope,)
    return [
        _check_runtime(),
        _check_platform(),
        _check_install_mode(),
        _check_git(*scoped),
        _check_gh(*scoped),
        _check_agent_clis(*scoped),
        _check_developer_routes(*scoped),
        _check_dispatch_policy(*scoped),
        _check_provider_probe(),
        _check_project_registry(*scoped),
        _check_github_identity(*scoped),
        _check_remote_checks(*scoped),
        _check_claude_developer_account(*scoped),
    ]


@dataclass(frozen=True)
class Readiness:
    """The complete readiness result: what ``doctor --json`` reports.

    As in ``doctor --json``, ``config`` and ``diagnostics_store`` appear among
    the components only when they fail.
    """

    components: tuple
    degraded: bool
    overall: str

    @property
    def any_fail(self):
        return any(item['status'] == 'FAIL' for item in self.components)

    @property
    def store_error(self):
        return any(item['name'] == 'diagnostics_store' and item['status'] == 'FAIL'
                   for item in self.components)

    @property
    def required_failures(self):
        """Names of the required components that failed, in report order."""
        return tuple(item['name'] for item in self.components
                     if item['requiredness'] == 'required' and item['status'] == 'FAIL')


def readiness(*, home=None, environ=None):
    """Return the complete :class:`Readiness` for one home and environment.

    With neither argument the process's own home and environment are checked,
    as ``doctor --json`` does. With both, only the supplied home and environment
    are used and no program is started: the gh sign-in is reported as not run,
    which is not a failure. No process-wide state is changed either way.
    """
    if (home is None) != (environ is None):
        raise ValueError('home and environ must be given together')
    scoped = {}
    if home is not None:
        home = str(Path(home))
        if not os.path.isabs(home):
            raise ValueError('home must be an absolute path')
        scoped = {'scope': _Scope(home, environ)}
    config_component = None
    store_component = None
    degraded = False
    overall = 'not-ready'
    try:
        # The JSON report has no remote line, so it makes no host call.
        _, degraded, overall = doctor_output(remote=False, **scoped)
    except ReaderError as exc:
        code = getattr(exc, 'code', None) or 'STORE_UNAVAILABLE'
        store_component = _component('diagnostics_store', code, 'FAIL')
    except LLMToolError:
        config_component = _component('config', 'CONFIG_INVALID', 'FAIL')
        try:
            store = _diagnostics_reader(**scoped).inspect_store()
            degraded = store['metadata'] == 'degraded'
        except ReaderError as exc:
            code = getattr(exc, 'code', None) or 'STORE_UNAVAILABLE'
            store_component = _component('diagnostics_store', code, 'FAIL')
        except BrokenPipeError:
            raise
        except (OSError, ValueError, TypeError, KeyError):
            store_component = _component('diagnostics_store', 'STORE_UNAVAILABLE', 'FAIL')
    except BrokenPipeError:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        store_component = _component('diagnostics_store', 'STORE_UNAVAILABLE', 'FAIL')
    components = list(collect_doctor_components(**scoped))
    if config_component is not None:
        components.append(config_component)
    if store_component is not None:
        components.append(store_component)
    if degraded or any(item['status'] == 'FAIL' for item in components):
        overall = 'not-ready'
    return Readiness(tuple(components), degraded, overall)


def _roles_report_json(*, env=None, home=None):
    """Build the information-only roles_report for ``doctor --json``.

    Uses ``roles_cli.role_lines`` so the lines and state words match
    ``llmtool roles`` and ``setup --plan --json``. When ``role_lines`` raises
    or returns invalid lines, returns ``unavailable`` with one fixed code and
    no lines.
    """
    try:
        lines, failed = roles_cli.role_lines(environ=env, home=home)
        lines = list(lines)
        if (type(failed) is not bool or
                any(type(line) is not str or '\n' in line or '\r' in line
                    for line in lines)):
            raise ValueError('roles report line is invalid')
    except Exception:
        return {
            'state': ROLES_UNAVAILABLE,
            'lines': [],
            'refusal': DOCTOR_ROLES_REPORT_FAILED,
        }
    return {
        'state': ROLES_FAILED if failed else ROLES_OK,
        'lines': lines,
    }


def _doctor_json_report():
    """Build the JSON readiness report and return (json_text, degraded, overall, any_fail, store_error)."""
    result = readiness()
    components = list(result.components)
    report = {
        'schema_version': 1,
        'offline_only': True,
        'overall': result.overall,
        'degraded': result.degraded,
        'components': components,
        'summary': {
            'pass': sum(1 for item in components if item['status'] == 'PASS'),
            'fail': sum(1 for item in components if item['status'] == 'FAIL'),
            'not_run': sum(1 for item in components if item['status'] == 'NOT_RUN'),
            'skipped': sum(1 for item in components if item['status'] == 'SKIPPED'),
        },
        'roles_report': _roles_report_json(),
    }
    return (json.dumps(report, ensure_ascii=True, indent=2) + '\n', result.degraded,
            result.overall, result.any_fail, result.store_error)


def doctor_json_output():
    """Build the JSON readiness report and return (json_text, degraded, overall, any_fail)."""
    return _doctor_json_report()[:4]


def run_doctor(strict=False, json_output=False):
    try:
        if json_output:
            output, degraded, overall, any_fail, store_error = _doctor_json_report()
            sys.stdout.write(output)
            sys.stdout.flush()
            return 1 if degraded or store_error or (strict and (overall == 'not-ready' or any_fail)) else 0
        output, degraded, overall = doctor_output()
        sys.stdout.write(output)
        sys.stdout.flush()
        # A damaged-metadata finding is a real nonzero result, never a silent pass.
        return 1 if degraded or (strict and overall == 'not-ready') else 0
    except ReaderError as exc:
        print(exc.line(), file=sys.stderr)
        return 1
    except BrokenPipeError:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        print(ReaderError('STORE_UNAVAILABLE').line(), file=sys.stderr)
        return 1

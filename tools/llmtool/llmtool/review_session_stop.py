"""#2962: stop a Claude Reviewer's background session after its result is recorded.

A separate module keeps this one provider CLI call, and the account environment
it needs, out of review_result's classification code. ``claude stop`` ends the
background process and keeps the conversation; nothing here removes a session.
"""

import os
import pwd
import re
import shutil
import subprocess

from . import role_config, task_completion


_SESSION_ID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
_STOP_TIMEOUT = 15


def _failed(reason, **extra):
    """Fixed-word failure metadata; never CLI output or exception text."""
    return dict({'state': 'FAILED', 'reason': reason}, **extra)


def _account_environment(config_dir, recorded=None):
    """The CLI environment of the Reviewer account, or None when it is not known.

    ``recorded`` is the account name the dispatch claim recorded. It wins over
    ``config_dir`` and over the current Reviewer role: it is resolved through
    the role configuration as a one-shot account override, and an unusable
    recorded account gives None, never another account. Without a recorded
    account, ``config_dir`` is the caller's explicit Reviewer account directory;
    without that the Reviewer role is resolved as review dispatch resolves it.
    The built-in or a non-Claude account is never used.
    """
    selected = config_dir
    if recorded is not None:
        if type(recorded) is not str or not recorded:
            return None
        role = role_config.resolve_role('reviewer', cli={'account': recorded})
        if role.get('provider') not in (None, 'claude') or role.get('source') == 'builtin':
            return None
        selected = role.get('config_dir')
    elif selected is None:
        role = role_config.resolve_role('reviewer')
        if role.get('provider') not in (None, 'claude') or role.get('source') == 'builtin':
            return None
        selected = role.get('config_dir')
    if not selected:
        return None
    environ = os.environ.copy()
    default_dir = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, '.claude')
    # As in scripts/claude_bg_dispatch.py: the default account is selected by
    # HOME alone, every other account by CLAUDE_CONFIG_DIR.
    if os.path.realpath(selected) == os.path.realpath(default_dir):
        environ['HOME'] = os.path.dirname(default_dir)
        environ.pop('CLAUDE_CONFIG_DIR', None)
    else:
        environ['CLAUDE_CONFIG_DIR'] = str(selected)
    return environ


def _claude_executable():
    return shutil.which('claude')


def _run(argv, env):
    """Run the stop command, discard its output and return its exit code."""
    return subprocess.run(
        argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, check=False, timeout=_STOP_TIMEOUT).returncode


def stop_reviewer_session(claim, *, resolve_common_dir, config_dir=None):
    """Stop the claim's claude-reviewer session; return metadata and never raise.

    The caller decides when the claim's result is recorded. None means there is
    no claude-reviewer session to stop. The session is stopped only when the
    claim's Reviewer D6 record names claude-reviewer and binds exactly the
    claim's full native session ID; the registry is read from the directory
    ``resolve_common_dir()`` returns.
    """
    try:
        session_id = claim.get('native_session_id')
        reviewer_task = claim.get('reviewer_task')
        if (claim.get('account_mode') == 'CODEX_CLI' or type(session_id) is not str or
                _SESSION_ID.fullmatch(session_id) is None or
                type(reviewer_task) is not str):
            return None
        try:
            registration = task_completion.read_d6_registration(
                reviewer_task, resolve_common_dir(),
                allowed_states=task_completion._D6_EVIDENCE_STATES)
        except Exception:
            return _failed('REVIEWER_SESSION_UNVERIFIED')
        if registration.trusted_agent_id != 'claude-reviewer':
            return None
        if registration.native_session_id != session_id:
            return _failed('REVIEWER_SESSION_UNVERIFIED')
        try:
            environ = _account_environment(config_dir, claim.get('account'))
        except Exception:
            environ = None
        if environ is None:
            return _failed('REVIEWER_ACCOUNT_UNAVAILABLE')
        executable = _claude_executable()
        if executable is None:
            return _failed('CLAUDE_CLI_UNAVAILABLE')
        try:
            code = _run([executable, 'stop', session_id], environ)
        except subprocess.TimeoutExpired:
            return _failed('STOP_TIMEOUT')
        except OSError:
            return _failed('CLAUDE_CLI_UNAVAILABLE')
        if code != 0:
            return _failed('STOP_EXIT_NONZERO', exit=code)
        return {'state': 'STOPPED'}
    except Exception:
        return _failed('STOP_FAILED')

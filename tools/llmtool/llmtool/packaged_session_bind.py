"""Bind a native session on a project worktree from a verified installed package.

Used by callers running from an installed llmtool package (#2793), where
llmtool has no trust file or source checkout of its own. Reads the packed
``d6_worktree_lifecycle.py`` script through ``installed_package.py`` so its
bytes are verified against the package manifest immediately before starting it
in isolated mode with a bare environment, closed stdin and a fixed timeout.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

from . import installed_package
from .errors import LLMToolError


BOUND = 'BOUND'
D6_BIND_NATIVE_SESSION_INPUT_INVALID = 'D6_BIND_NATIVE_SESSION_INPUT_INVALID'
D6_BIND_NATIVE_SESSION_HELPER_UNAVAILABLE = 'D6_BIND_NATIVE_SESSION_HELPER_UNAVAILABLE'
D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED = 'D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED'
D6_BIND_NATIVE_SESSION_REFUSED = 'D6_BIND_NATIVE_SESSION_REFUSED'

_LIFECYCLE_REL = 'python/llmtool/scripts/d6_worktree_lifecycle.py'
_MAX_SCRIPT_BYTES = 4 * 1024 * 1024
_TIMEOUT_SECONDS = 120
_REJECTED_RE = re.compile(rb'D6 lifecycle rejected \(([A-Z0-9_]{1,64})\)')


def _valid_arg(value):
    if type(value) is not str or not value or value.startswith('-'):
        return False
    return not any(
        ord(ch) <= 0x20 or ord(ch) == 0x7f or 0x80 <= ord(ch) <= 0x9f or ch.isspace()
        for ch in value
    )


def _bare_env():
    return {
        'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin',
        'HOME': os.path.expanduser('~'),
        'LC_ALL': 'C',
        'LANG': 'C',
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_CONFIG_GLOBAL': os.devnull,
        'GIT_ATTR_NOSYSTEM': '1',
        'GIT_OPTIONAL_LOCKS': '0',
        'GIT_NO_LAZY_FETCH': '1',
        'GIT_TERMINAL_PROMPT': '0',
    }


def bind_session(project_key, task_id, session_id):
    """Bind ``session_id`` on a project worktree's D6 record in a verified package.

    Returns ``None`` when ``project_key`` is ``None`` or llmtool is running from
    a source checkout so the caller keeps its present path. Otherwise returns
    ``'BOUND'`` or a fixed refusal code, never a path or script output.
    """
    if project_key is None:
        return None
    if not (_valid_arg(project_key) and _valid_arg(task_id) and _valid_arg(session_id)):
        return D6_BIND_NATIVE_SESSION_INPUT_INVALID
    try:
        package = installed_package.installed_package()
    except LLMToolError:
        return D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED
    if package is None:
        return None
    try:
        script_bytes = installed_package.read_packed_file(
            package, _LIFECYCLE_REL, _MAX_SCRIPT_BYTES
        )
        script_bytes.decode('utf-8')
    except (LLMToolError, UnicodeDecodeError):
        return D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED

    script_path = package.folder / _LIFECYCLE_REL
    try:
        result = subprocess.run(
            [
                sys.executable,
                '-B',
                '-I',
                str(script_path),
                '--project',
                project_key,
                '--bind-native-session-task-id',
                task_id,
                '--native-session-id',
                session_id,
            ],
            cwd=package.folder,
            env=_bare_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return D6_BIND_NATIVE_SESSION_HELPER_UNAVAILABLE
    if result.returncode == 0:
        return BOUND
    stderr = result.stderr if isinstance(result.stderr, bytes) else b''
    match = _REJECTED_RE.search(stderr)
    if match:
        return match.group(1).decode('ascii')
    return D6_BIND_NATIVE_SESSION_REFUSED


__all__ = [
    'BOUND',
    'D6_BIND_NATIVE_SESSION_HELPER_UNAVAILABLE',
    'D6_BIND_NATIVE_SESSION_HELPER_UNTRUSTED',
    'D6_BIND_NATIVE_SESSION_INPUT_INVALID',
    'D6_BIND_NATIVE_SESSION_REFUSED',
    'bind_session',
]

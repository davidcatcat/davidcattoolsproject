"""#2793: one small start of Claude before a Developer run on the user's own machine.

The Developer run of Claude is held in a write boundary, so Claude can most
likely not store there the part of its sign-in that it renews by itself. This
module starts the same program once outside that boundary, right before the
Developer run, so that Claude itself can renew and store it.

The start gets one fixed text, no tool, no stored session and a new, empty,
private temporary folder as its working folder; nothing of the Task, the
project or the user is given to it. Program, model, sign-in folder and cleaned
environment are those of the Developer run (the route's own ``config`` and
``build_env``). llmtool reads nothing of the sign-in here, and the output is
only handed to ``parse_account_signin_result``: it is never printed, stored or
returned.
"""

from __future__ import annotations

import shutil
import tempfile

from .account_signin_result import parse_account_signin_result
from .developer_routes import base

SIGNIN_FAILED_CODE = 'CLAUDE_ACCOUNT_SIGNIN_FAILED'
START_TEXT = 'Reply with the single word OK.'
TIME_LIMIT_SECONDS = 60


def build_argv(executable, model):
    """The fixed command of the small start; ``--tools ''`` offers no tool."""
    return [executable, '-p', '--output-format', 'json', '--model', model,
            '--no-session-persistence', '--restricted', '--tools', '',
            '--permission-mode', 'default', '--permission-prompts', 'none',
            '--strict-mcp-config', '--', START_TEXT]


def signin_refused(route, model, *, runner=None):
    """Start Claude once; True only when its result is an authentication error.

    ``route`` is the ClaudeRoute of the Developer run that follows. Every other
    end (a good answer, a time limit, a used-up quota, an answer that cannot be
    read, a program that does not start) is False and never raises. The default
    runner is the one of a Developer run: at the time limit it ends the whole
    process group. A stop by the user (a signal) passes through.
    """
    execute = base._default_runner if runner is None else runner
    folder = None
    try:
        folder = tempfile.mkdtemp(prefix='llmtool-signin-')
        _code, stdout, _stderr = execute(
            build_argv(route.config['executable'], model), folder,
            route.build_env(folder), TIME_LIMIT_SECONDS)
        return parse_account_signin_result(stdout.decode('utf-8')).auth_error
    except Exception:
        return False
    finally:
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)

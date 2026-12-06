"""CLI handlers for the per-user configuration plan and apply forms.

``user-config --plan --file <input>`` reads one explicit input document and
prints the plan rendered by ``user_config_plan.build_user_config_plan``.  It
writes nothing.  ``user-config --apply --file <input> --plan-digest <hex>``
passes the same document and the confirmed digest to
``user_config_apply.apply_user_config_plan``; this module computes no digest,
compares nothing and writes no file.

The input file is read here, before either library is called: it must be an
explicit regular file no larger than ``user_config_plan.MAX_INPUT_BYTES``.
The command prompts for nothing and needs no terminal.  ``env`` and ``home``
are resolved once, from the process by default, and passed to the library.
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import sys

from . import user_config_apply, user_config_plan

#: The top-level command name, derived from the plan library's command string
#: (``user config plan``) so the two names cannot drift apart.
COMMAND = user_config_plan.COMMAND.replace(' plan', '').replace(' ', '-')

USER_CONFIG_CLI_INPUT_INVALID = 'USER_CONFIG_CLI_INPUT_INVALID'
USER_CONFIG_CLI_FAILED = 'USER_CONFIG_CLI_FAILED'
USAGE_MESSAGE = 'llmtool: invalid command or options; use --help'

_CODE = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')


class _InputError(Exception):
    """An input-file refusal carrying one fixed code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def add_user_config_parser(subparsers):
    """Register ``user-config`` with its plan and apply forms."""
    parser = subparsers.add_parser(
        COMMAND, help='Plan or apply per-user configuration files')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        '--plan', action='store_true', help='print the plan; write nothing')
    mode.add_argument(
        '--apply', action='store_true',
        help='apply the plan confirmed by --plan-digest')
    parser.add_argument(
        '--file', '--input', dest='file',
        help='explicit input document file')
    parser.add_argument(
        '--plan-digest', '--digest', dest='plan_digest',
        help='digest of the plan confirmed by --apply')
    # ``user-config plan`` and ``user-config apply`` name the same two forms;
    # the flags above are the project-register shape.
    parser.add_argument(
        'action', nargs='?', choices=('plan', 'apply'),
        help=argparse.SUPPRESS)
    return parser


def _usage_error():
    print(USAGE_MESSAGE, file=sys.stderr)
    return 2


def _refusal(code):
    print('llmtool: ' + code, file=sys.stderr)
    return 1


def _read_input_file(filename):
    """Read one explicit regular file within the plan module's own bound."""
    try:
        filename = os.fspath(filename)
    except TypeError:
        raise _InputError(USER_CONFIG_CLI_INPUT_INVALID) from None
    if type(filename) not in (str, bytes) or not filename:
        raise _InputError(USER_CONFIG_CLI_INPUT_INVALID)
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0)
    flags |= getattr(os, 'O_NOFOLLOW', 0)
    try:
        descriptor = os.open(filename, flags)
    except (OSError, ValueError):
        raise _InputError(USER_CONFIG_CLI_INPUT_INVALID) from None
    limit = user_config_plan.MAX_INPUT_BYTES
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise _InputError(USER_CONFIG_CLI_INPUT_INVALID)
        if info.st_size > limit:
            raise _InputError(user_config_plan.USER_CONFIG_PLAN_INPUT_TOO_LARGE)
        with os.fdopen(descriptor, 'rb', closefd=False) as stream:
            raw = stream.read(limit + 1)
    except _InputError:
        raise
    except (OSError, ValueError):
        raise _InputError(USER_CONFIG_CLI_INPUT_INVALID) from None
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass
    if len(raw) > limit:
        raise _InputError(user_config_plan.USER_CONFIG_PLAN_INPUT_TOO_LARGE)
    return raw


def _refusal_code(error):
    """Return one fixed code from a library refusal; never its message."""
    code = getattr(error, 'code', None)
    if type(code) is str and _CODE.fullmatch(code):
        return code
    return USER_CONFIG_CLI_FAILED


def run_user_config(args, *, env=None, home=None):
    """Run one plan or apply form and return its exit status (0, 1 or 2).

    ``env`` and ``home`` are the inputs both library calls receive.  They
    default to the process environment and the user's home directory.  The
    only results are: the plan text (exit 0), the per-file apply result
    (exit 0), a usage refusal (exit 2), or one fixed library/input code on
    stderr (exit 1).
    """
    plan_mode = bool(getattr(args, 'plan', False))
    apply_mode = bool(getattr(args, 'apply', False))
    action = getattr(args, 'action', None)
    if action == 'plan':
        plan_mode = True
    elif action == 'apply':
        apply_mode = True
    filename = getattr(args, 'file', None)
    digest = getattr(args, 'plan_digest', None)
    if plan_mode == apply_mode:
        return _usage_error()
    if plan_mode:
        if filename is None or digest is not None:
            return _usage_error()
    elif (filename is None or type(digest) is not str or
            not digest):
        return _usage_error()

    try:
        raw = _read_input_file(filename)
    except _InputError as error:
        return _refusal(error.code)

    if env is None:
        env = os.environ
    if home is None:
        home = os.path.expanduser('~')
    else:
        home = os.fspath(home)

    try:
        if plan_mode:
            plan = user_config_plan.build_user_config_plan(
                raw, env=env, home=home)
        else:
            result = user_config_apply.apply_user_config_plan(
                raw, digest, env=env, home=home)
    except Exception as error:
        return _refusal(_refusal_code(error))

    if plan_mode:
        print(plan.text)
        return 0

    outcomes = {'created': 'written', 'updated': 'written', 'kept': 'kept'}
    lines = []
    for item in result.files:
        outcome = outcomes.get(item.action)
        if outcome is None:
            return _refusal(USER_CONFIG_CLI_FAILED)
        lines.append('file=' + item.name + ' ' + outcome)
    for line in lines:
        print(line)
    return 0


__all__ = [
    'COMMAND',
    'USAGE_MESSAGE',
    'USER_CONFIG_CLI_FAILED',
    'USER_CONFIG_CLI_INPUT_INVALID',
    'add_user_config_parser',
    'run_user_config',
]

"""CLI handler for ``llmtool setup --plan`` (issue #3094).

``setup --plan`` builds the read-only setup plan for the current user's home
through ``setup_plan.build_setup_plan`` and prints either text or version-1
JSON.  It writes nothing, prompts for nothing and starts no program beyond
what ``setup_plan.build_setup_plan`` already does.
"""

from __future__ import annotations

import json
import os
import stat
import sys

from . import setup_plan, user_config_plan

COMMAND = 'setup'
SETUP_CLI_INPUT_INVALID = 'SETUP_CLI_INPUT_INVALID'
USAGE_MESSAGE = 'llmtool: invalid command or options; use --help'


class _InputError(Exception):
    """An input-file refusal carrying one fixed code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def add_setup_parser(subparsers):
    """Register ``setup`` with its read-only ``--plan`` form."""
    parser = subparsers.add_parser(
        COMMAND, help='Plan a full setup for the current home')
    parser.add_argument(
        '--plan', action='store_true',
        help='print the setup plan; write nothing')
    parser.add_argument(
        '--user-config', dest='user_config',
        help='explicit input document file for user configuration')
    parser.add_argument(
        '--project', dest='project',
        help='project key for project registration')
    parser.add_argument(
        '--project-config', dest='project_config',
        help='explicit config file for project registration')
    parser.add_argument(
        '--json', action='store_true',
        help='output version-1 JSON')
    return parser


def _usage_error():
    print(USAGE_MESSAGE, file=sys.stderr)
    return 2


def _refusal(code):
    print('llmtool: ' + code, file=sys.stderr)
    return 1


def _read_user_config_file(filename):
    """Read one explicit regular user-config file once as bytes."""
    try:
        filename = os.fspath(filename)
    except TypeError:
        raise _InputError(SETUP_CLI_INPUT_INVALID) from None
    if type(filename) not in (str, bytes) or not filename:
        raise _InputError(SETUP_CLI_INPUT_INVALID)
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0)
    flags |= getattr(os, 'O_NOFOLLOW', 0)
    try:
        descriptor = os.open(filename, flags)
    except (OSError, ValueError):
        raise _InputError(SETUP_CLI_INPUT_INVALID) from None
    limit = user_config_plan.MAX_INPUT_BYTES
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise _InputError(SETUP_CLI_INPUT_INVALID)
        if info.st_size > limit:
            raise _InputError(user_config_plan.USER_CONFIG_PLAN_INPUT_TOO_LARGE)
        with os.fdopen(descriptor, 'rb', closefd=False) as stream:
            raw = stream.read(limit + 1)
    except _InputError:
        raise
    except (OSError, ValueError):
        raise _InputError(SETUP_CLI_INPUT_INVALID) from None
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass
    if len(raw) > limit:
        raise _InputError(user_config_plan.USER_CONFIG_PLAN_INPUT_TOO_LARGE)
    return raw


def _step_json(step):
    item = {
        'name': step.name,
        'state': step.state,
    }
    if step.digest is not None:
        item['digest'] = step.digest
    if step.refusal is not None:
        item['refusal'] = step.refusal
    return item


def _plan_json(plan):
    return {
        'schema_version': 1,
        'appliable': plan.appliable,
        'digest': plan.digest,
        'steps': [_step_json(step) for step in plan.steps],
        'readiness': {
            'overall': plan.readiness.overall,
            'degraded': plan.readiness.degraded,
            'required_failures': list(plan.readiness.required_failures),
        },
    }


def _format_text(plan):
    lines = []
    for step in plan.steps:
        line = 'step=' + step.name + ' state=' + step.state
        if step.digest is not None:
            line += ' digest=' + step.digest
        elif step.refusal is not None:
            line += ' refusal=' + step.refusal
        lines.append(line)
    failures = (','.join(plan.readiness.required_failures)
                if plan.readiness.required_failures else 'none')
    lines.append(
        'readiness=' + plan.readiness.overall +
        ' degraded=' + ('yes' if plan.readiness.degraded else 'no') +
        ' required_failures=' + failures
    )
    lines.append('appliable=' + ('yes' if plan.appliable else 'no'))
    lines.append('plan_digest=' + plan.digest)
    return '\n'.join(lines)


def run_setup(args, *, env=None, home=None, build_plan=None):
    """Run ``setup --plan`` and return its exit status (0, 1 or 2)."""
    if not bool(getattr(args, 'plan', False)):
        return _usage_error()
    project = getattr(args, 'project', None)
    project_config = getattr(args, 'project_config', None)
    if (project is None) != (project_config is None):
        return _usage_error()

    user_config_path = getattr(args, 'user_config', None)
    user_config_bytes = None
    if user_config_path is not None:
        try:
            user_config_bytes = _read_user_config_file(user_config_path)
        except _InputError as error:
            return _refusal(error.code)

    registration = (None if project is None
                    else setup_plan.Registration(project, project_config))
    if env is None:
        env = os.environ
    if home is None:
        home = os.path.expanduser('~')
    else:
        home = os.fspath(home)
    if build_plan is None:
        build_plan = setup_plan.build_setup_plan

    plan = build_plan(
        home=home,
        environ=env,
        user_config=user_config_bytes,
        registration=registration,
    )
    if bool(getattr(args, 'json', False)):
        print(json.dumps(_plan_json(plan), ensure_ascii=True, indent=2))
    else:
        print(_format_text(plan))
    return 0 if plan.appliable else 1


__all__ = [
    'COMMAND',
    'SETUP_CLI_INPUT_INVALID',
    'USAGE_MESSAGE',
    'add_setup_parser',
    'run_setup',
]

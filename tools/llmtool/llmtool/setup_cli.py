"""CLI handler for ``llmtool setup --plan`` and ``--apply`` (issue #3094).

``setup --plan`` builds the read-only setup plan for the current user's home
through ``setup_plan.build_setup_plan`` and prints either text or version-1
JSON.  ``setup --apply --plan-digest`` rebuilds the same plan and applies
each requested step through that step's own apply function, passing the
rebuilt step digest.  Neither form prompts; ``--plan`` writes nothing, and
``--apply`` refuses without writing when the plan is not appliable or its
combined digest differs from the confirmed one.

``setup --plan`` (text and JSON) and the guided form also show a roles
report after the steps, built by ``roles_cli.role_lines`` for the same home
and environment as the plan.  The report is information only: it is not a
step, it is not part of the combined digest, it never makes a plan not
appliable, and ``--apply`` neither builds nor shows it.  When ``role_lines``
itself raises, the report carries the single fixed code
``SETUP_CLI_ROLES_REPORT_FAILED`` and the plan is otherwise unchanged.

When the data_directories step is refused and its plan holds the refused
entry, ``setup --plan`` (text and JSON) also shows that entry's name
(``entry=``), found by ``_refused_entry`` (issue #4633).  Only the name is
shown, never a path or mode, and the combined digest is unchanged.

When a step is refused because a folder below the home folder may be written
to by group or others, ``--plan`` in its text form and ``--apply`` add one
line on standard error that names the folder and the command that puts it
right (``folder_mode_hint``, issue #2793).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import stat
import sys

from . import (folder_mode_hint, project_register_commit, roles_cli,
               setup_data_dirs, setup_plan, user_config_apply,
               user_config_plan)

COMMAND = 'setup'
SETUP_CLI_INPUT_INVALID = 'SETUP_CLI_INPUT_INVALID'
SETUP_CLI_PLAN_NOT_APPLIABLE = 'SETUP_CLI_PLAN_NOT_APPLIABLE'
SETUP_CLI_PLAN_DIGEST_MISMATCH = 'SETUP_CLI_PLAN_DIGEST_MISMATCH'
SETUP_CLI_ROLES_REPORT_FAILED = 'SETUP_CLI_ROLES_REPORT_FAILED'

ROLES_OK = 'ok'
ROLES_FAILED = 'failed'
ROLES_UNAVAILABLE = 'unavailable'
USAGE_MESSAGE = 'llmtool: invalid command or options; use --help'

APPLIED = 'applied'
REFUSED = 'refused'
NOT_ATTEMPTED = 'not_attempted'
_CODE = re.compile(r'[A-Z][A-Z0-9_]{0,99}')
_ENTRY_NAME = re.compile(r'[a-z][a-z0-9_]{0,63}')
_FIELD_NAME = re.compile(
    r'[A-Za-z][A-Za-z0-9_-]{0,63}(?:\.[A-Za-z][A-Za-z0-9_-]{0,63}){0,7}')


@dataclass(frozen=True)
class _StepResult:
    name: str
    result: str
    refusal: str | None = None


@dataclass(frozen=True)
class _RolesReport:
    """Information-only roles report shown by ``--plan`` and guided setup."""
    state: str
    lines: tuple = ()
    refusal: str | None = None


def _roles_report(*, env, home):
    """Build the roles report from ``roles_cli.role_lines``; write nothing.

    The lines are exactly those ``llmtool roles`` prints, so a role that
    fails to resolve shows its code the same way.  When ``role_lines`` raises
    or returns something other than lines of text, the report carries one
    fixed code and no lines.
    """
    try:
        lines, failed = roles_cli.role_lines(environ=env, home=home)
        lines = tuple(lines)
        if any(type(line) is not str or '\n' in line or '\r' in line
               for line in lines):
            raise ValueError('roles report line is invalid')
    except Exception:
        return _RolesReport(ROLES_UNAVAILABLE, (),
                            SETUP_CLI_ROLES_REPORT_FAILED)
    return _RolesReport(ROLES_FAILED if failed else ROLES_OK, lines)


def _roles_report_json(report):
    item = {'state': report.state, 'lines': list(report.lines)}
    if report.refusal is not None:
        item['refusal'] = report.refusal
    return item


def _roles_report_text(report):
    line = 'roles_report=' + report.state
    if report.refusal is not None:
        line += ' refusal=' + report.refusal
    return [line] + ['role=' + role_line for role_line in report.lines]


class _InputError(Exception):
    """An input-file refusal carrying one fixed code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def add_setup_parser(subparsers):
    """Register ``setup`` with its ``--plan`` and ``--apply`` forms."""
    parser = subparsers.add_parser(
        COMMAND, help='Plan or apply a full setup for the current home')
    parser.add_argument(
        '--plan', action='store_true',
        help='print the setup plan; write nothing')
    parser.add_argument(
        '--apply', action='store_true',
        help='apply the plan confirmed by --plan-digest')
    parser.add_argument(
        '--plan-digest', dest='plan_digest',
        help='combined digest of the plan confirmed by --apply')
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
    parser.add_argument(
        'action', nargs='?', choices=('run',),
        help='guide a first-time user through setup at a terminal')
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


def _refused_entry(step):
    """Return the name of the refused data folder of ``step``, or ``None``.

    Only a refused data_directories step whose plan holds the refused entry
    has one: the first entry planned as refused with the step's own refusal
    code.  Only the entry name is returned, never its path or mode, and a
    name that is not a plain lower-case word is not shown.
    """
    if (step.name != setup_plan.DATA_DIRECTORIES_STEP or
            step.state != setup_plan.REFUSED or step.plan is None):
        return None
    for entry in getattr(step.plan, 'entries', ()):
        if getattr(entry, 'status', None) != setup_data_dirs.REFUSED:
            continue
        name = getattr(entry, 'name', None)
        if (getattr(entry, 'refusal', None) == step.refusal and
                type(name) is str and _ENTRY_NAME.fullmatch(name)):
            return name
        return None
    return None


def _refused_field(step):
    """Return the declared input field path of ``step``, or ``None``.

    Only a ``user_config`` step refused with
    ``USER_CONFIG_PLAN_INPUT_INVALID`` has one, and only when it matches the
    shape of declared field names.
    """
    if (step.name != setup_plan.USER_CONFIG_STEP or
            step.state != setup_plan.REFUSED or
            step.refusal != user_config_plan.USER_CONFIG_PLAN_INPUT_INVALID):
        return None
    field = getattr(step, 'field', None)
    if type(field) is str and _FIELD_NAME.fullmatch(field):
        return field
    return None


def _folder_line(steps, *, env, home):
    """Return the ``folder_mode_hint`` line for the refused ``steps``.

    ``steps`` are plan steps or apply results.  The data folders are looked
    at again, read-only, because an apply result holds no plan.
    """
    for step in steps:
        line = None
        if (step.name == setup_plan.DATA_DIRECTORIES_STEP and
                step.refusal == setup_data_dirs.DATA_DIR_WRITABLE):
            try:
                entries = setup_data_dirs.plan_data_directories(
                    home=home, environ=env).entries
            except Exception:
                continue
            refused = [entry for entry in entries
                       if entry.status == setup_data_dirs.REFUSED]
            if refused and refused[0].refusal == step.refusal:
                line = folder_mode_hint.data_folder_line(
                    refused[0].path, home)
        elif (step.name == setup_plan.PROJECT_REGISTER_STEP and
                step.refusal == 'TRUST_ANCESTOR_INVALID'):
            line = folder_mode_hint.registry_line(home)
        if line is not None:
            return line
    return None


def _step_json(step):
    item = {
        'name': step.name,
        'state': step.state,
    }
    if step.digest is not None:
        item['digest'] = step.digest
    if step.refusal is not None:
        item['refusal'] = step.refusal
    entry = _refused_entry(step)
    if entry is not None:
        item['entry'] = entry
    field = _refused_field(step)
    if field is not None:
        item['field'] = field
    return item


def _plan_json(plan, roles_report=None):
    payload = {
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
    if roles_report is not None:
        payload['roles_report'] = _roles_report_json(roles_report)
    return payload


def _format_text(plan, roles_report=None):
    lines = []
    for step in plan.steps:
        line = 'step=' + step.name + ' state=' + step.state
        if step.digest is not None:
            line += ' digest=' + step.digest
        elif step.refusal is not None:
            line += ' refusal=' + step.refusal
            entry = _refused_entry(step)
            if entry is not None:
                line += ' entry=' + entry
            field = _refused_field(step)
            if field is not None:
                line += ' field=' + field
        lines.append(line)
    if roles_report is not None:
        lines.extend(_roles_report_text(roles_report))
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


def _refusal_code(error):
    """Return the fixed code carried by an apply refusal, or ``None``."""
    code = getattr(error, 'code', None)
    if type(code) is str and _CODE.fullmatch(code):
        return code
    return None


def _apply_step(step, *, user_config_bytes, registration, env, home):
    if step.name == setup_plan.DATA_DIRECTORIES_STEP:
        setup_data_dirs.apply_data_directories_plan(
            step.plan, step.digest, home=home, environ=env)
    elif step.name == setup_plan.USER_CONFIG_STEP:
        user_config_apply.apply_user_config_plan(
            user_config_bytes, step.digest, env=env, home=home)
    elif step.name == setup_plan.PROJECT_REGISTER_STEP:
        config_path = (None if registration is None
                       else registration.config_path)
        project_register_commit.commit_register_plan(
            step.plan, step.digest, config_path, home=home)
    else:
        raise ValueError('unknown setup step')


def _apply_plan(plan, *, user_config_bytes, registration, env, home):
    """Apply requested steps in plan order; stop at the first refusal."""
    results = []
    stopped = False
    for step in plan.steps:
        if step.state == setup_plan.NOT_REQUESTED:
            results.append(_StepResult(step.name, setup_plan.NOT_REQUESTED))
            continue
        if stopped:
            results.append(_StepResult(step.name, NOT_ATTEMPTED))
            continue
        try:
            _apply_step(step, user_config_bytes=user_config_bytes,
                        registration=registration, env=env, home=home)
        except Exception as error:
            code = _refusal_code(error)
            if code is None:
                raise
            results.append(_StepResult(step.name, REFUSED, code))
            stopped = True
        else:
            results.append(_StepResult(step.name, APPLIED))
    return tuple(results)


def _apply_json(results):
    steps = []
    for result in results:
        item = {'name': result.name, 'result': result.result}
        if result.refusal is not None:
            item['refusal'] = result.refusal
        steps.append(item)
    return {
        'schema_version': 1,
        'steps': steps,
    }


def _format_apply_text(results):
    lines = []
    for result in results:
        line = 'step=' + result.name + ' result=' + result.result
        if result.refusal is not None:
            line += ' refusal=' + result.refusal
        lines.append(line)
    return '\n'.join(lines)


def _apply_confirmed_plan(plan, plan_digest, *, user_config_bytes,
                          registration, env, home):
    """Apply ``plan`` when ``plan_digest`` confirms its combined digest.

    Returns ``(refusal_code, results)``.  On a refusal before any step runs
    ``results`` is ``None``; when the plan is appliable and confirmed, each
    requested step runs through the step's own apply function.
    """
    if not plan.appliable:
        return SETUP_CLI_PLAN_NOT_APPLIABLE, None
    if type(plan_digest) is not str or plan_digest != plan.digest:
        return SETUP_CLI_PLAN_DIGEST_MISMATCH, None
    results = _apply_plan(
        plan,
        user_config_bytes=user_config_bytes,
        registration=registration,
        env=env,
        home=home,
    )
    for result in results:
        if result.result == REFUSED:
            return result.refusal, results
    return None, results


def _is_terminal():
    for stream in (sys.stdin, sys.stdout):
        try:
            if not stream.isatty():
                return False
        except Exception:
            return False
    return True


def run_setup(args, *, env=None, home=None, build_plan=None):
    """Run ``setup --plan``, ``setup --apply`` or guided ``setup [run]``."""
    plan_form = bool(getattr(args, 'plan', False))
    apply_form = bool(getattr(args, 'apply', False))
    action = getattr(args, 'action', None)
    plan_digest = getattr(args, 'plan_digest', None)
    project = getattr(args, 'project', None)
    project_config = getattr(args, 'project_config', None)
    user_config_path = getattr(args, 'user_config', None)
    as_json = bool(getattr(args, 'json', False))
    if action == 'run':
        if (plan_form or apply_form or plan_digest is not None or
                user_config_path is not None or project is not None or
                project_config is not None or as_json):
            return _usage_error()
        from . import setup_guided
        return setup_guided.run_guided_setup(env=env, home=home)
    if plan_form == apply_form:
        if (action is None and not plan_form and not apply_form and
                plan_digest is None and user_config_path is None and
                project is None and project_config is None and
                not as_json and _is_terminal()):
            from . import setup_guided
            return setup_guided.run_guided_setup(env=env, home=home)
        return _usage_error()
    if plan_form and plan_digest is not None:
        return _usage_error()
    if apply_form and plan_digest is None:
        return _usage_error()
    if (project is None) != (project_config is None):
        return _usage_error()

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
    if plan_form:
        # Information only: built after the plan, never part of its digest
        # or of whether it is appliable.
        report = _roles_report(env=env, home=home)
        if as_json:
            print(json.dumps(_plan_json(plan, report), ensure_ascii=True,
                             indent=2))
        else:
            print(_format_text(plan, report))
            folder_mode_hint.write_line(
                _folder_line(plan.steps, env=env, home=home), sys.stderr)
        return 0 if plan.appliable else 1

    refusal, results = _apply_confirmed_plan(
        plan,
        plan_digest,
        user_config_bytes=user_config_bytes,
        registration=registration,
        env=env,
        home=home,
    )
    if results is not None:
        if as_json:
            print(json.dumps(_apply_json(results), ensure_ascii=True,
                             indent=2))
        else:
            print(_format_apply_text(results))
    if refusal is not None:
        status = _refusal(refusal)
        folder_mode_hint.write_line(
            _folder_line(plan.steps if results is None else results,
                         env=env, home=home), sys.stderr)
        return status
    return 0


__all__ = [
    'APPLIED',
    'COMMAND',
    'NOT_ATTEMPTED',
    'REFUSED',
    'ROLES_FAILED',
    'ROLES_OK',
    'ROLES_UNAVAILABLE',
    'SETUP_CLI_INPUT_INVALID',
    'SETUP_CLI_PLAN_DIGEST_MISMATCH',
    'SETUP_CLI_PLAN_NOT_APPLIABLE',
    'SETUP_CLI_ROLES_REPORT_FAILED',
    'USAGE_MESSAGE',
    'add_setup_parser',
    'run_setup',
]

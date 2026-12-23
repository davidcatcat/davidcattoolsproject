"""Guided terminal setup for a first-time user (issue #3094).

``run_guided_setup`` asks a short fixed set of plain questions, each with a
shown default, builds the same user-config input document that ``setup
--user-config`` accepts, builds the setup plan through
``setup_plan.build_setup_plan``, prints the plan in the ``--plan`` text form
(including its information-only roles report) and asks for one explicit confirmation.  On ``yes`` it applies through the
same confirmed apply path as ``setup --apply`` using the plan's combined
digest; on anything else it writes nothing.

Every answer is judged by the real plan code, never by a copy of the plan's
rules.  When the plan refuses an answer, its fixed code is shown and the
question is asked again, up to ``MAX_ATTEMPTS`` attempts.  When standard
input or standard output is not a terminal the command refuses with
``SETUP_GUIDED_TTY_REQUIRED`` naming the ``--plan`` and ``--apply`` forms and
writes nothing.

An existing valid ``developer-routes.json`` of the user keeps its route and
role values unless the user answers otherwise: the values are read with the
plan's own reader and the ``agy`` values go into the input document unchanged.
A file the reader refuses is never replaced.  Before the confirmation the
route and role values that the plan sets or changes are shown by field name
and new value, taken from the plan itself.

One question asks whether a pull request needs a formal review; Enter alone
always means that it does.  The present value of ``formal-review.json``, as
``formal_review_setting`` reads it, is shown when the file is there.  The
question comes last and is left out when another step of the plan is refused:
nothing can be applied then, and the plan does not cover the file.

When the user answers that the ``claude`` route is wanted, one more question
after the route and role questions asks for the absolute path of the Claude
account folder.  A short note before it says that the folder must exist,
belong to the user, be private and be signed in to ``claude`` already, that
setup neither makes it nor signs in nor looks inside, and that Enter alone
leaves the question out.  With a path the input document gets the
``claude_account`` section with that folder and the three Claude roles; with
Enter alone it is left out.  The answer is judged by the plan code like every
other answer, and the path never appears in any output.

When the plan is refused because a folder below the home folder may be written
to by group or others, one line on standard error names the folder and the
command that puts it right (``folder_mode_hint``, issue #2793).

No sign-in, credential or token is asked for or written.  A step that needs
one is shown as a prerequisite for the user to do.
"""

from __future__ import annotations

import json
import os
import sys

from . import (
    folder_mode_hint, formal_review_setting, setup_plan,
    user_config_claude_plan, user_config_plan)
from .developer_routes import registry_default_model

SETUP_GUIDED_TTY_REQUIRED = 'SETUP_GUIDED_TTY_REQUIRED'
SETUP_GUIDED_ATTEMPTS_EXHAUSTED = 'SETUP_GUIDED_ATTEMPTS_EXHAUSTED'
SETUP_GUIDED_INPUT_CLOSED = 'SETUP_GUIDED_INPUT_CLOSED'
SETUP_GUIDED_ANSWER_INVALID = 'SETUP_GUIDED_ANSWER_INVALID'
MAX_ATTEMPTS = 3

REPOSITORY_PROMPT = 'Repository the user works on (owner/name)'
AI_MODE_PROMPT = 'One AI or several? (one/several)'
ROUTES_NOTE = (
    'A route or a role starts no AI, and every Worker of a new user stays '
    'paused.')
CHOOSE_ROUTES_PROMPT = 'Choose the AI routes and models now? (yes/no)'
ROUTE_WANTED_PROMPT = 'Use the {} route? (yes/no)'
ROUTE_MODEL_PROMPT = 'Default model of the {} route'
ROUTE_EFFORT_PROMPT = 'Default effort of the {} route ({})'
ROLE_MODEL_PROMPT = 'Default model of the {} role'
ROUTE_KEPT_NOTE = (
    'The {} route stays as it is in your file; this form removes no route.')
CLAUDE_ACCOUNT_NOTE = (
    'The Claude account folder must exist, belong to you, be private and be '
    'signed in to claude already. Setup neither makes it nor signs in to it '
    'nor looks inside. Enter alone leaves this question out.')
CLAUDE_ACCOUNT_PROMPT = 'Claude account folder (absolute path)'
CHANGES_HEADING = 'Route and role values that this plan sets or changes:'
NO_CHANGES_NOTE = 'Route and role values: no change.'
TESTS_LOCATION_PROMPT = (
    'Where exact-head tests run? (hosted/remote/local; '
    'local needs explicit risk confirmation)')
REMOTE_HOST_PROMPT = 'SSH host for exact-head tests'
LOCAL_RISK_PROMPT = (
    'Confirm running exact-head tests on this local machine carries risk '
    '(yes/no)')
FORMAL_REVIEW_NOTE = (
    'A formal review is an AI Reviewer checking a pull request before it is '
    'merged. The automatic checks, and a security review where one is needed, '
    'are not changed by your answer.')
FORMAL_REVIEW_PRESENT_NOTE = (
    'Your settings now say that a formal review is {}. Enter alone means '
    'required.')
FORMAL_REVIEW_PROMPT = 'Does a pull request need a formal review? (yes/no)'
CONFIRM_PROMPT = 'Apply this plan? Type yes to apply'

DEFAULT_REPOSITORY = 'example/project'
DEFAULT_AI_MODE = 'several'
DEFAULT_TESTS_LOCATION = 'hosted'
DEFAULT_REMOTE_HOST = 'build.example'
DEFAULT_LOCAL_RISK = 'no'
DEFAULT_CHOOSE_ROUTES = 'no'
DEFAULT_FORMAL_REVIEW = 'yes'
DEFAULT_AGY_ROUTE = {
    'default_model': 'gemini-3-pro',
    'default_effort': 'high',
}

# Shown as help in the effort questions only; the plan code judges the answer.
_ROUTE_EFFORTS = {
    'agy': 'minimal/low/medium/high',
    'claude': 'low/medium/high/xhigh/max',
    'opencode': 'low/medium/high',
}
# The plan needs a complete document to judge one answer.  These values stand
# in for questions that are not answered yet; they are never shown, and every
# one is replaced by the user's answer before the final plan is built.
_PENDING_EFFORT = 'high'
_PENDING_ROLE_MODELS = {
    'codex-reviewer': 'codex-pending',
    'claude-reviewer': 'claude-pending',
    'agy-reviewer': 'claude-pending',
    'codex-debug': 'codex-pending',
    'claude-debug': 'claude-pending',
}

DEFAULT_ANSWERS = {
    'repository': DEFAULT_REPOSITORY,
    'ai_mode': DEFAULT_AI_MODE,
    'tests_location': DEFAULT_TESTS_LOCATION,
    'remote_host': DEFAULT_REMOTE_HOST,
    'local_risk_acknowledged': DEFAULT_LOCAL_RISK,
    'formal_review': DEFAULT_FORMAL_REVIEW,
}

class _GuidedStop(Exception):
    """Stop the guided run with one fixed refusal code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _encode(document):
    return json.dumps(document, sort_keys=True).encode('utf-8')


def build_input_document(answers):
    """Build the user-config input document from the guided answers.

    The mapping only turns chosen answers into document fields; whether an
    answer is acceptable is left to the plan code, which judges the document.

    ``developer_routes`` (route name to model and effort) and ``roles`` (role
    name to model) are optional answers.  A role whose model equals the one in
    ``kept_roles`` (the user's file) is left out, so the plan keeps it.  A
    ``formal_review`` answer of ``None`` (not asked) leaves that field out.
    """
    merged = dict(DEFAULT_ANSWERS)
    merged.update(answers)
    slug = merged['repository']
    ai_choice = str(merged['ai_mode']).strip().lower()
    if ai_choice == 'one':
        single_ai_mode = True
    elif ai_choice == 'several':
        single_ai_mode = False
    else:
        single_ai_mode = merged['ai_mode']
    document = {
        'schema_version': 1,
        'repository': {
            'slug': slug,
            'dispatch_issue': 1,
            'dispatch_evidence_pr': 1,
        },
        'policy': {
            'evidence_ref': 'https://github.com/{}/issues/{}'.format(slug, 1),
            'decided_at': '2026-01-01',
        },
        'developer_routes': {
            name: dict(route) for name, route in merged.get(
                'developer_routes', {'agy': DEFAULT_AGY_ROUTE}).items()
        },
        'single_ai_mode': single_ai_mode,
    }
    kept_roles = merged.get('kept_roles', {})
    roles = {role: {'default_model': model}
             for role, model in merged.get('roles', {}).items()
             if kept_roles.get(role) != model}
    if roles:
        document['roles'] = roles
    formal_review = merged['formal_review']
    if formal_review is not None:
        document[user_config_plan.FORMAL_REVIEW_KEY] = {
            'yes': formal_review_setting.VALUE_REQUIRED,
            'no': formal_review_setting.VALUE_NOT_REQUIRED,
        }.get(str(formal_review).strip().lower(), formal_review)
    claude_account = merged.get(user_config_plan.CLAUDE_KEY)
    if claude_account is not None:
        document[user_config_plan.CLAUDE_KEY] = {
            'config_dir': claude_account['config_dir'],
            'roles': list(claude_account['roles']),
        }
    location = str(merged['tests_location']).strip().lower()
    if location == 'hosted':
        return document
    if location == 'remote':
        host = merged['remote_host']
        document['places'] = {
            'places': [{
                'id': 'exact-head',
                'kind': 'ssh',
                'host': host,
                'user': 'runner',
                'repo_path': '/srv/repo',
                'python': '/usr/bin/python3',
                'capacity': 1,
                'routes': {
                    'claude': {
                        'executable': '/usr/local/bin/claude',
                        'signin': '/srv/claude/account',
                        'confinement': 'place',
                    },
                },
            }],
        }
        document['deployment'] = {
            'roles': {
                'claude-developer': {
                    'places': ['exact-head'],
                    'commands': {'exact-head': 'on'},
                },
            },
            'tests': {'exact_head': ['exact-head']},
        }
        return document
    if location == 'local':
        acknowledged = (
            str(merged['local_risk_acknowledged']).strip().lower() == 'yes')
        document['places'] = {
            'places': [{
                'id': 'local',
                'kind': 'local',
                'capacity': 1,
                'routes': {
                    'claude': {
                        'executable': '/usr/local/bin/claude',
                        'signin': '/srv/claude/account',
                        'confinement': 'place',
                    },
                },
            }],
        }
        document['deployment'] = {
            'roles': {
                'claude-developer': {
                    'places': ['local'],
                    'commands': {'local': 'on'},
                },
            },
            'tests': {
                'exact_head': ['local'],
                'local_risk_acknowledged': acknowledged,
            },
        }
        return document
    # An unknown location is passed to the plan as an invalid deployment
    # section; the plan code refuses it with its own fixed code.
    document['places'] = {'places': []}
    document['deployment'] = merged['tests_location']
    return document


def _is_terminal(stream):
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def _write_code(stderr, code):
    stderr.write('llmtool: ' + code + '\n')
    stderr.flush()


def _prompt(stdin, stdout, label, default):
    """Ask one question; without a default an empty answer stays empty."""
    stdout.write(label + (': ' if default is None else ' [' + default + ']: '))
    stdout.flush()
    line = stdin.readline()
    if line == '':
        return None
    value = line.rstrip('\r\n')
    if value == '' and default is not None:
        return default
    return value


def _ask_yes_no(label, default, *, stdin, stdout, stderr):
    for _attempt in range(MAX_ATTEMPTS):
        value = _prompt(stdin, stdout, label, default)
        if value is None:
            raise _GuidedStop(SETUP_GUIDED_INPUT_CLOSED)
        choice = value.strip().lower()
        if choice in ('yes', 'no'):
            return choice == 'yes'
        _write_code(stderr, SETUP_GUIDED_ANSWER_INVALID)
    raise _GuidedStop(SETUP_GUIDED_ATTEMPTS_EXHAUSTED)


def _read_user_routes(env, home):
    """Return ``(document, refusal)`` of the user's developer-routes.json.

    The plan's own reader finds and judges the file.  Both values are ``None``
    when there is no file.
    """
    try:
        directory, _source = user_config_plan._resolve_directory(env, home)
        existing = user_config_plan._read_routes(directory)
    except Exception as error:
        known = user_config_plan._passthrough(error)
        return None, (user_config_plan.USER_CONFIG_PLAN_FAILED
                      if known is None else known.code)
    return (None if existing is None else existing[1]), None


def _route_values(route):
    return {name: route[name] for name in ('default_model', 'default_effort')}


def _plan_for(answers, *, build_plan, env, home):
    raw = _encode(build_input_document(answers))
    plan = build_plan(home=home, environ=env, user_config=raw,
                      registration=None)
    refusal = None
    for step in plan.steps:
        if step.name == setup_plan.USER_CONFIG_STEP:
            refusal = step.refusal
            break
    if refusal is None:
        # A file that could not be read at the start is never replaced, even
        # when the plan can read it later in the same run.
        refusal = answers.get('routes_refusal')
    return plan, raw, refusal


def _ask_validated(answers, key, label, default, *, stdin, stdout, stderr,
                   build_plan, env, home, target=None):
    """Ask until the plan accepts ``answers`` with the value stored.

    The value is stored in ``target``, a part of ``answers`` (default: all).
    """
    if target is None:
        target = answers
    for _attempt in range(MAX_ATTEMPTS):
        value = _prompt(stdin, stdout, label, default)
        if value is None:
            raise _GuidedStop(SETUP_GUIDED_INPUT_CLOSED)
        target[key] = value
        plan, raw, refusal = _plan_for(
            answers, build_plan=build_plan, env=env, home=home)
        if refusal is None:
            return plan, raw
        _write_code(stderr, refusal)
    raise _GuidedStop(SETUP_GUIDED_ATTEMPTS_EXHAUSTED)


def _ask_claude_account(answers, *, stdin, stdout, stderr, build_plan, env,
                        home):
    """Ask for the Claude account folder, judged by the real plan code."""
    stdout.write(CLAUDE_ACCOUNT_NOTE + '\n')
    for _attempt in range(MAX_ATTEMPTS):
        value = _prompt(stdin, stdout, CLAUDE_ACCOUNT_PROMPT, None)
        if value is None:
            raise _GuidedStop(SETUP_GUIDED_INPUT_CLOSED)
        if value == '':
            answers.pop(user_config_plan.CLAUDE_KEY, None)
            return
        answers[user_config_plan.CLAUDE_KEY] = {
            'config_dir': value,
            'roles': list(user_config_claude_plan.CLAUDE_ROLES),
        }
        plan, raw, refusal = _plan_for(
            answers, build_plan=build_plan, env=env, home=home)
        if refusal is None:
            return
        _write_code(stderr, refusal)
    raise _GuidedStop(SETUP_GUIDED_ATTEMPTS_EXHAUSTED)


def _ask_routes_and_roles(answers, current, *, stdin, stdout, stderr,
                          build_plan, env, home):
    """Ask for the routes and role models; ``current`` is the user's file."""
    streams = {'stdin': stdin, 'stdout': stdout, 'stderr': stderr}
    context = dict(streams, build_plan=build_plan, env=env, home=home)
    current = current or {}
    current_routes = current.get('routes', {'agy': DEFAULT_AGY_ROUTE})
    routes = answers['developer_routes']
    claude_wanted = False
    for name in ('agy', 'claude', 'opencode'):
        existing = current_routes.get(name)
        if name != 'agy' and not _ask_yes_no(
                ROUTE_WANTED_PROMPT.format(name),
                'no' if existing is None else 'yes', **streams):
            if existing is not None:
                stdout.write(ROUTE_KEPT_NOTE.format(name) + '\n')
            continue
        if name == 'claude':
            claude_wanted = True
        shown = {} if existing is None else _route_values(existing)
        routes[name] = dict({'default_effort': _PENDING_EFFORT}, **shown)
        _ask_validated(
            answers, 'default_model', ROUTE_MODEL_PROMPT.format(name),
            shown.get('default_model'), target=routes[name], **context)
        _ask_validated(
            answers, 'default_effort',
            ROUTE_EFFORT_PROMPT.format(name, _ROUTE_EFFORTS[name]),
            shown.get('default_effort'), target=routes[name], **context)
    kept = {role: registry_default_model(entry)
            for role, entry in current.get('roles', {}).items()}
    answers['kept_roles'] = kept
    answers['roles'] = dict(_PENDING_ROLE_MODELS, **kept)
    for role in _PENDING_ROLE_MODELS:
        _ask_validated(
            answers, role, ROLE_MODEL_PROMPT.format(role), kept.get(role),
            target=answers['roles'], **context)
    if claude_wanted:
        _ask_claude_account(answers, **context)


def _change_lines(plan):
    """Return the route and role values that ``plan`` sets or changes."""
    lines = []
    for step in plan.steps:
        if step.name != setup_plan.USER_CONFIG_STEP or step.plan is None:
            continue
        for item in step.plan.files:
            if (item.name != user_config_plan.ROUTES_FILE or
                    item.action == 'keep'):
                continue
            document = json.loads(item.planned_bytes.decode('utf-8'))
            for section in ('routes', 'roles'):
                for name, entry in sorted(document.get(section, {}).items()):
                    for field in ('default_model', 'default_effort'):
                        path = '.'.join((section, name, field))
                        if field in entry and (
                                item.action == 'create' or
                                path in item.changed_fields):
                            lines.append(path + ' = ' + entry[field])
    if not lines:
        return [NO_CHANGES_NOTE]
    return [CHANGES_HEADING] + ['  ' + line for line in lines]


def _ask_tests_location(answers, *, stdin, stdout, stderr, build_plan, env,
                        home):
    for _attempt in range(MAX_ATTEMPTS):
        value = _prompt(stdin, stdout, TESTS_LOCATION_PROMPT,
                        DEFAULT_TESTS_LOCATION)
        if value is None:
            raise _GuidedStop(SETUP_GUIDED_INPUT_CLOSED)
        answers['tests_location'] = value
        location = value.strip().lower()
        if location == 'local':
            for _local_attempt in range(MAX_ATTEMPTS):
                ack = _prompt(stdin, stdout, LOCAL_RISK_PROMPT,
                              DEFAULT_LOCAL_RISK)
                if ack is None:
                    raise _GuidedStop(SETUP_GUIDED_INPUT_CLOSED)
                answers['local_risk_acknowledged'] = ack
                plan, raw, refusal = _plan_for(
                    answers, build_plan=build_plan, env=env, home=home)
                if refusal is None:
                    return plan, raw
                _write_code(stderr, refusal)
            raise _GuidedStop(SETUP_GUIDED_ATTEMPTS_EXHAUSTED)
        if location == 'remote':
            for _remote_attempt in range(MAX_ATTEMPTS):
                host = _prompt(stdin, stdout, REMOTE_HOST_PROMPT,
                               DEFAULT_REMOTE_HOST)
                if host is None:
                    raise _GuidedStop(SETUP_GUIDED_INPUT_CLOSED)
                answers['remote_host'] = host
                plan, raw, refusal = _plan_for(
                    answers, build_plan=build_plan, env=env, home=home)
                if refusal is None:
                    return plan, raw
                _write_code(stderr, refusal)
            raise _GuidedStop(SETUP_GUIDED_ATTEMPTS_EXHAUSTED)
        plan, raw, refusal = _plan_for(
            answers, build_plan=build_plan, env=env, home=home)
        if refusal is None:
            return plan, raw
        _write_code(stderr, refusal)
    raise _GuidedStop(SETUP_GUIDED_ATTEMPTS_EXHAUSTED)


def _ask_formal_review(answers, *, stdin, stdout, stderr, build_plan, env,
                       home):
    """Ask whether a formal review is needed; show the present value if any."""
    stdout.write(FORMAL_REVIEW_NOTE + '\n')
    path = formal_review_setting.setting_path(home)
    if os.path.lexists(path):
        stdout.write(FORMAL_REVIEW_PRESENT_NOTE.format(
            'required' if formal_review_setting.required(path)
            else 'not required') + '\n')
    return _ask_validated(
        answers, 'formal_review', FORMAL_REVIEW_PROMPT, DEFAULT_FORMAL_REVIEW,
        stdin=stdin, stdout=stdout, stderr=stderr, build_plan=build_plan,
        env=env, home=home)


def run_guided_setup(*, env=None, home=None, stdin=None, stdout=None,
                     stderr=None, build_plan=None):
    """Run guided setup at a terminal and return exit status (0 or 1)."""
    if stdin is None:
        stdin = sys.stdin
    if stdout is None:
        stdout = sys.stdout
    if stderr is None:
        stderr = sys.stderr
    if not (_is_terminal(stdin) and _is_terminal(stdout)):
        stderr.write(
            'llmtool: ' + SETUP_GUIDED_TTY_REQUIRED +
            '; use --plan or --apply when not at a terminal\n')
        stderr.flush()
        return 1
    if env is None:
        env = os.environ
    if home is None:
        home = os.path.expanduser('~')
    else:
        home = os.fspath(home)
    if build_plan is None:
        build_plan = setup_plan.build_setup_plan

    # The formal review field stays out of the plan until it is answered.
    answers = dict(DEFAULT_ANSWERS, formal_review=None)
    current, answers['routes_refusal'] = _read_user_routes(env, home)
    answers['developer_routes'] = {'agy': (
        dict(DEFAULT_AGY_ROUTE) if current is None
        else _route_values(current['routes']['agy']))}
    try:
        plan, raw = _ask_validated(
            answers, 'repository', REPOSITORY_PROMPT, DEFAULT_REPOSITORY,
            stdin=stdin, stdout=stdout, stderr=stderr,
            build_plan=build_plan, env=env, home=home)
        plan, raw = _ask_validated(
            answers, 'ai_mode', AI_MODE_PROMPT, DEFAULT_AI_MODE,
            stdin=stdin, stdout=stdout, stderr=stderr,
            build_plan=build_plan, env=env, home=home)
        stdout.write(ROUTES_NOTE + '\n')
        if _ask_yes_no(CHOOSE_ROUTES_PROMPT, DEFAULT_CHOOSE_ROUTES,
                       stdin=stdin, stdout=stdout, stderr=stderr):
            _ask_routes_and_roles(
                answers, current, stdin=stdin, stdout=stdout, stderr=stderr,
                build_plan=build_plan, env=env, home=home)
        plan, raw = _ask_tests_location(
            answers, stdin=stdin, stdout=stdout, stderr=stderr,
            build_plan=build_plan, env=env, home=home)
        if not any(step.state == setup_plan.REFUSED for step in plan.steps):
            plan, raw = _ask_formal_review(
                answers, stdin=stdin, stdout=stdout, stderr=stderr,
                build_plan=build_plan, env=env, home=home)
        # Rebuild once from the final validated answers through the same
        # library as --plan so the printed plan is the one that is applied.
        plan = build_plan(home=home, environ=env, user_config=raw,
                          registration=None)
    except _GuidedStop as stop:
        _write_code(stderr, stop.code)
        return 1

    from . import setup_cli
    # The roles report is information only; the confirmed digest below is
    # the plan's own combined digest and does not cover it.
    report = setup_cli._roles_report(env=env, home=home)
    stdout.write(setup_cli._format_text(plan, report) + '\n')
    stdout.write('\n'.join(_change_lines(plan)) + '\n')
    stdout.flush()
    # Shown with the refused plan, before the question, and only once.
    folder_line = setup_cli._folder_line(plan.steps, env=env, home=home)
    folder_mode_hint.write_line(folder_line, stderr)
    stdout.write(CONFIRM_PROMPT + ' [no]: ')
    stdout.flush()
    line = stdin.readline()
    if line == '':
        return 1
    if line.rstrip('\r\n') != 'yes':
        return 1

    refusal, results = setup_cli._apply_confirmed_plan(
        plan, plan.digest, user_config_bytes=raw, registration=None,
        env=env, home=home)
    if results is not None:
        stdout.write(setup_cli._format_apply_text(results) + '\n')
        stdout.flush()
    if refusal is not None:
        _write_code(stderr, refusal)
        if folder_line is None and results is not None:
            folder_mode_hint.write_line(
                setup_cli._folder_line(results, env=env, home=home), stderr)
        return 1
    return 0


__all__ = [
    'CLAUDE_ACCOUNT_NOTE',
    'CLAUDE_ACCOUNT_PROMPT',
    'CONFIRM_PROMPT',
    'DEFAULT_ANSWERS',
    'MAX_ATTEMPTS',
    'SETUP_GUIDED_ANSWER_INVALID',
    'SETUP_GUIDED_ATTEMPTS_EXHAUSTED',
    'SETUP_GUIDED_INPUT_CLOSED',
    'SETUP_GUIDED_TTY_REQUIRED',
    'build_input_document',
    'run_guided_setup',
]

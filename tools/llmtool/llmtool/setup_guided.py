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

No sign-in, credential or token is asked for or written.  A step that needs
one is shown as a prerequisite for the user to do.
"""

from __future__ import annotations

import json
import os
import sys

from . import setup_plan

SETUP_GUIDED_TTY_REQUIRED = 'SETUP_GUIDED_TTY_REQUIRED'
SETUP_GUIDED_ATTEMPTS_EXHAUSTED = 'SETUP_GUIDED_ATTEMPTS_EXHAUSTED'
SETUP_GUIDED_INPUT_CLOSED = 'SETUP_GUIDED_INPUT_CLOSED'
MAX_ATTEMPTS = 3

REPOSITORY_PROMPT = 'Repository the user works on (owner/name)'
AI_MODE_PROMPT = 'One AI or several? (one/several)'
TESTS_LOCATION_PROMPT = (
    'Where exact-head tests run? (hosted/remote/local; '
    'local needs explicit risk confirmation)')
REMOTE_HOST_PROMPT = 'SSH host for exact-head tests'
LOCAL_RISK_PROMPT = (
    'Confirm running exact-head tests on this local machine carries risk '
    '(yes/no)')
CONFIRM_PROMPT = 'Apply this plan? Type yes to apply'

DEFAULT_REPOSITORY = 'example/project'
DEFAULT_AI_MODE = 'several'
DEFAULT_TESTS_LOCATION = 'hosted'
DEFAULT_REMOTE_HOST = 'build.example'
DEFAULT_LOCAL_RISK = 'no'

DEFAULT_ANSWERS = {
    'repository': DEFAULT_REPOSITORY,
    'ai_mode': DEFAULT_AI_MODE,
    'tests_location': DEFAULT_TESTS_LOCATION,
    'remote_host': DEFAULT_REMOTE_HOST,
    'local_risk_acknowledged': DEFAULT_LOCAL_RISK,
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
            'agy': {
                'default_model': 'gemini-3-pro',
                'default_effort': 'high',
            },
        },
        'single_ai_mode': single_ai_mode,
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
    stdout.write(label + ' [' + default + ']: ')
    stdout.flush()
    line = stdin.readline()
    if line == '':
        return None
    value = line.rstrip('\r\n')
    if value == '':
        return default
    return value


def _plan_for(answers, *, build_plan, env, home):
    raw = _encode(build_input_document(answers))
    plan = build_plan(home=home, environ=env, user_config=raw,
                      registration=None)
    refusal = None
    for step in plan.steps:
        if step.name == setup_plan.USER_CONFIG_STEP:
            refusal = step.refusal
            break
    return plan, raw, refusal


def _ask_validated(answers, key, label, default, *, stdin, stdout, stderr,
                   build_plan, env, home):
    for _attempt in range(MAX_ATTEMPTS):
        value = _prompt(stdin, stdout, label, default)
        if value is None:
            raise _GuidedStop(SETUP_GUIDED_INPUT_CLOSED)
        answers[key] = value
        plan, raw, refusal = _plan_for(
            answers, build_plan=build_plan, env=env, home=home)
        if refusal is None:
            return plan, raw
        _write_code(stderr, refusal)
    raise _GuidedStop(SETUP_GUIDED_ATTEMPTS_EXHAUSTED)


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

    answers = dict(DEFAULT_ANSWERS)
    try:
        plan, raw = _ask_validated(
            answers, 'repository', REPOSITORY_PROMPT, DEFAULT_REPOSITORY,
            stdin=stdin, stdout=stdout, stderr=stderr,
            build_plan=build_plan, env=env, home=home)
        plan, raw = _ask_validated(
            answers, 'ai_mode', AI_MODE_PROMPT, DEFAULT_AI_MODE,
            stdin=stdin, stdout=stdout, stderr=stderr,
            build_plan=build_plan, env=env, home=home)
        plan, raw = _ask_tests_location(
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
        return 1
    return 0


__all__ = [
    'CONFIRM_PROMPT',
    'DEFAULT_ANSWERS',
    'MAX_ATTEMPTS',
    'SETUP_GUIDED_ATTEMPTS_EXHAUSTED',
    'SETUP_GUIDED_INPUT_CLOSED',
    'SETUP_GUIDED_TTY_REQUIRED',
    'build_input_document',
    'run_guided_setup',
]

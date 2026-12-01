"""The ``consent`` command group: ``grant``, ``show`` and ``revoke``.

Wiring only. The rules live in the merged modules this file calls:

* ``consent_prompt`` asks for the exact typed confirmation and builds the
  record;
* ``external_write_consent_store`` saves, loads and removes the record;
* ``project_files_read`` reads the registry and the selected project's trust
  file, ``project_selection`` binds the selected key to the registered
  digest, and ``project_trust_schema`` validates the trust document whose
  repository slug is shown to the user;
* ``external_write_authorization`` decides whether a stored record is still
  in force.

All three actions are interactive only. They refuse with
``INTERACTIVE_TERMINAL_REQUIRED`` unless stdin and stderr are both
terminals, before any record, registry or trust file is read or written.
The confirmation prompt, and the recorded consent shown before a revoke, are
written to the controlling terminal (``/dev/tty``), not to stdout or stderr.
They name the project key and repository slug, which a refusal must never
carry, so a declined or refused action leaves nothing on stdout and exactly
one ``llmtool: <CODE>`` line on stderr: no path, project key, slug or input
value. If the controlling terminal cannot be opened the action refuses with
``INTERACTIVE_TERMINAL_REQUIRED``. Stdout carries only a successful result:
``show`` output, the no-consent message, and the recorded or revoked line.
A declined confirmation refuses with ``CONFIRMATION_DECLINED``. An
interrupt of the confirmation ends with ``llmtool: interrupted`` and exit 130,
not as a declined confirmation.

The command needs no configured provider; ``cli.main`` dispatches it before
configuration is resolved.
"""

import json
import os
import re
import sys

from . import trust
from .consent_prompt import ConsentPromptError, prompt_external_write_consent
from .external_write_authorization import (
    ALLOWED_OPERATIONS,
    REFUSE_TRUST_MISMATCH,
    RESULT_ALLOWED,
    check_external_write,
)
from . import external_write_consent_store as consent_store
from .project_files_read import read_project_trust, read_registry
from .project_key import ProjectKeyError, check_key
from .project_selection import check_project_selection
from .project_trust_schema import validate_project_trust
from .user_config_paths import UserConfigDirError

INTERACTIVE_TERMINAL_REQUIRED = 'INTERACTIVE_TERMINAL_REQUIRED'
CONFIRMATION_DECLINED = 'CONFIRMATION_DECLINED'
#: Fixed code for a refusal whose own code is not a plain upper-case code.
CONSENT_REFUSED = 'CONSENT_REFUSED'

NO_CONSENT_MESSAGE = 'No external-write consent is recorded for this project.'
USAGE_MESSAGE = 'llmtool: invalid command or options; use --help'

_CODE = re.compile(r'[A-Z][A-Z0-9_]{0,63}\Z')


class _Refusal(Exception):
    """A refusal of this module; ``code`` is the only detail."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class _Project:
    """The selected project: its key, repository slug and bound digest."""

    def __init__(self, key, slug, trust_sha256):
        self.key = key
        self.slug = slug
        self.trust_sha256 = trust_sha256


def add_consent_parser(subparsers):
    """Register ``consent`` with the required actions grant, show, revoke."""
    consent = subparsers.add_parser(
        'consent', help='Grant, show or revoke per-project external-write consent')
    actions = consent.add_subparsers(dest='action', required=True)
    grant = actions.add_parser(
        'grant', help='Record consent for named external-write operations')
    grant.add_argument('key', nargs='?', help='registered project key')
    grant.add_argument(
        '--operation', dest='operations', action='append', required=True,
        choices=sorted(ALLOWED_OPERATIONS), metavar='OPERATION',
        help='operation class to allow (repeatable; one of '
             + ', '.join(sorted(ALLOWED_OPERATIONS)) + ')')
    show = actions.add_parser(
        'show', help='Show the recorded consent and whether it is in force')
    show.add_argument('key', nargs='?', help='registered project key')
    revoke = actions.add_parser('revoke', help='Remove the recorded consent')
    revoke.add_argument('key', nargs='?', help='registered project key')
    return consent


def _stdio_is_terminal():
    """True only when stdin and stderr are both terminals."""
    try:
        return bool(sys.stdin.isatty()) and bool(sys.stderr.isatty())
    except (AttributeError, ValueError):
        return False


#: The controlling terminal that receives the prompt text.
_PROMPT_DEVICE = '/dev/tty'


def _read_answer(text):
    """Write the prompt to the terminal and read one answer line from stdin.

    The prompt names the project key and repository slug, so it goes to
    neither stdout nor stderr: a refusal leaves nothing on stdout and only
    its code line on stderr.
    """
    try:
        with open(_PROMPT_DEVICE, 'w', encoding='utf-8') as stream:
            stream.write(text)
            stream.flush()
    except OSError:
        raise _Refusal(INTERACTIVE_TERMINAL_REQUIRED) from None
    line = sys.stdin.readline()
    if line == '':
        raise EOFError
    return line.rstrip('\r\n')


class _GuardedInput:
    """Wrap the prompt input and remember an interrupt.

    ``prompt_external_write_consent`` treats an interrupt like any other
    unconfirmed answer and returns no record. The wrapper records that an
    interrupt happened, so the action can end with the interrupt exit status
    instead of a declined confirmation.
    """

    def __init__(self, input_fn):
        self._input_fn = input_fn
        self.interrupted = False
        #: Text shown on the prompt channel before the confirmation text.
        self.preface = ''

    def __call__(self, text):
        try:
            return self._input_fn(self.preface + text)
        except KeyboardInterrupt:
            self.interrupted = True
            raise

    def raise_if_interrupted(self):
        if self.interrupted:
            raise KeyboardInterrupt


def _refusal_code(exc):
    """Return a fixed upper-case code for a refusal, never a value."""
    code = getattr(exc, 'code', None)
    if type(code) is not str or _CODE.fullmatch(code) is None:
        code = str(exc)
    if type(code) is not str or _CODE.fullmatch(code) is None:
        return CONSENT_REFUSED
    return code


def _unique_pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate key')
        value[key] = item
    return value


def _reject_constant(value):
    raise ValueError('non-finite number')


def _parse_trust_document(raw):
    """Parse the trust bytes as strict JSON; None when they are not an object."""
    try:
        document = json.loads(raw.decode('utf-8'),
                              object_pairs_hook=_unique_pairs,
                              parse_constant=_reject_constant)
    except (UnicodeError, ValueError, RecursionError):
        return None
    return document if type(document) is dict else None


def _resolve_project(home, key):
    """Resolve and bind the selected project key; refuse with a fixed code.

    The digest bound is the registered trust-file digest of the selected
    project, the one the registry holds, never the global trust file.
    """
    if key is None:
        check_project_selection(None, {}, b'', None)
    check_key(key)
    registry = read_registry(home)
    registered = {}
    if registry is not None:
        registered = {name: entry['trust_sha256']
                      for name, entry in registry.document['projects'].items()}
    if key not in registered:
        check_project_selection(key, registered, b'', None)
    trust_read = read_project_trust(home, key)
    if trust_read is None:
        # A registered project whose trust file is absent cannot match its
        # registered digest; the selection check refuses it.
        check_project_selection(key, registered, b'', None)
        raise _Refusal(CONSENT_REFUSED)
    document = _parse_trust_document(trust_read.raw)
    project_id = None if document is None else document.get('project_id')
    check_project_selection(key, registered, trust_read.raw, project_id)
    validate_project_trust(document, home=home)
    return _Project(key, document['repository']['slug'], registered[key])


def _in_force(project, record):
    """True when the record is in force; False when the trust digest changed."""
    result = check_external_write(
        record, project.key, project.trust_sha256, record['operations'][0])
    if result == RESULT_ALLOWED:
        return True
    if result == REFUSE_TRUST_MISMATCH:
        return False
    raise _Refusal(consent_store.CONSENT_STORE_INVALID)


def _record_lines(project, record):
    state = ('in force' if _in_force(project, record)
             else 'lapsed (the project trust file changed)')
    return [
        'project: ' + project.key,
        'repository: ' + project.slug,
        'operations: ' + ', '.join(record['operations']),
        'state: ' + state,
    ]


def _grant(args, env, home, input_fn):
    project = _resolve_project(home, args.key)
    record = prompt_external_write_consent(
        project.key, project.slug, sorted(set(args.operations)),
        project.trust_sha256, input_fn, True)
    if record is None:
        input_fn.raise_if_interrupted()
        raise _Refusal(CONFIRMATION_DECLINED)
    consent_store.save(env, home, record)
    print('Consent recorded for project ' + project.key + '.')
    return 0


def _show(args, env, home):
    project = _resolve_project(home, args.key)
    record = consent_store.load(env, home, project.key)
    if record is None:
        print(NO_CONSENT_MESSAGE)
        return 0
    for line in _record_lines(project, record):
        print(line)
    return 0


def _revoke(args, env, home, input_fn):
    project = _resolve_project(home, args.key)
    record = consent_store.load(env, home, project.key)
    if record is None:
        print(NO_CONSENT_MESSAGE)
        return 0
    # The recorded consent is shown on the prompt channel with the
    # confirmation, never on stdout, so a declined revoke leaves no value there.
    input_fn.preface = '\n'.join(
        ['Revoking the recorded external-write consent:']
        + ['  ' + line for line in _record_lines(project, record)]) + '\n'
    confirmed = prompt_external_write_consent(
        project.key, project.slug, list(record['operations']),
        project.trust_sha256, input_fn, True)
    if confirmed is None:
        input_fn.raise_if_interrupted()
        raise _Refusal(CONFIRMATION_DECLINED)
    consent_store.revoke(env, home, project.key)
    print('Consent revoked for project ' + project.key + '.')
    return 0


def run_consent(args, *, env=None, home=None, terminal=None, input_fn=None):
    """Run one consent action and return its exit status (0, 1, 2 or 130).

    ``env`` and ``home`` locate the per-user configuration; ``terminal`` and
    ``input_fn`` replace the real terminal check and prompt input. They
    default to the process environment, the user's home, the real stdin and
    stderr terminal state and a stdout prompt.
    """
    action = getattr(args, 'action', None)
    if action not in ('grant', 'show', 'revoke'):
        print(USAGE_MESSAGE, file=sys.stderr)
        return 2
    if action == 'grant' and not getattr(args, 'operations', None):
        print(USAGE_MESSAGE, file=sys.stderr)
        return 2
    if terminal is None:
        terminal = _stdio_is_terminal()
    try:
        if not terminal:
            raise _Refusal(INTERACTIVE_TERMINAL_REQUIRED)
        if env is None:
            env = os.environ
        if home is None:
            home = os.path.expanduser('~')
        if input_fn is None:
            input_fn = _read_answer
        input_fn = _GuardedInput(input_fn)
        if action == 'grant':
            return _grant(args, env, home, input_fn)
        if action == 'show':
            return _show(args, env, home)
        return _revoke(args, env, home, input_fn)
    except (_Refusal, trust.TrustError, ProjectKeyError,
            consent_store.ConsentStoreError, ConsentPromptError,
            UserConfigDirError) as exc:
        print('llmtool: ' + _refusal_code(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('llmtool: interrupted', file=sys.stderr)
        return 130

__all__ = (
    'CONFIRMATION_DECLINED',
    'CONSENT_REFUSED',
    'INTERACTIVE_TERMINAL_REQUIRED',
    'NO_CONSENT_MESSAGE',
    'add_consent_parser',
    'run_consent',
)

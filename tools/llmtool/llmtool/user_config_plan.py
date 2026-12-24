"""Read-only plan of the per-user configuration files of the setup wizard.

Issue #3094 (A13.4 setup wizard), part C-1a. ``build_user_config_plan``
reads an explicit input document and the current per-user configuration
directory and returns what the wizard would create or update.  It writes
nothing: it creates no file or directory, takes no lock, starts no process
and uses no network.

The plan covers the two base files in the per-user configuration directory
(``user_config_paths.user_config_dir``) and, only when the input carries the
optional boolean ``single_ai_mode``, the user setting
``single-ai-mode.json``.  A present ``single_ai_mode`` field requires the
configuration directory to be the home's ``.config/llmtool`` (the only
directory the setting reader uses), or the plan refuses with
``USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH``:

* ``worker-dispatch.json``, the per-user worker dispatch policy.  When it is
  absent the plan creates the all-paused policy of
  ``policy_template.build_all_paused_policy``; no worker is ever planned as
  allowed.  When it is present it is kept, never replaced.
* ``developer-routes.json``, the per-user developer-routes override.  When
  it is absent the plan creates the smallest document the route loader
  accepts (the ``agy`` route the loader requires).  When it is present the
  declared fields are set; every other key keeps its value.  The ``claude``
  and ``opencode`` routes are added when the input asks for them, with the
  fixed values the route loader requires; a ``gw-agent`` profile is still
  only planned for a file that already has a ``gw-agent`` route.  The
  optional ``roles`` input sets role defaults and timeouts; when the file
  has no ``roles`` part the input names all five roles, and when it has one
  only the named roles change.
* ``single-ai-mode.json``, only when ``single_ai_mode`` is present in the
  input: the exact JSON object holding that boolean.  Existing bytes equal
  to the planned bytes are kept; any other present file is replaced.
* ``config.yaml``, only when ``codex_developer`` or ``claude_account`` is
  present in the input and the file is absent: the Codex Developer profile
  (``user_config_codex_plan``) and the Claude account with its named roles
  (``user_config_claude_plan``) in one planned file.  A present file is never
  changed.
* ``formal-review.json``, only when ``formal_review`` is present in the
  input: the exact JSON object that ``formal_review_setting.required`` reads,
  with one of its two values.  It is handled as ``single-ai-mode.json`` is,
  with ``USER_CONFIG_PLAN_FORMAL_REVIEW_DIR_MISMATCH`` for another
  configuration directory.

Existing files are judged by their real loaders, never by a copy of their
rules here:

* the policy by ``worker_dispatch._read_policy_file`` and
  ``worker_dispatch._parse_policy`` (with the reference patterns of the input
  repository), refusing with that module's ``WORKER_POLICY_INVALID`` or
  ``WORKER_POLICY_CHANGED``;
* the routes override by the real per-user override resolver of
  ``config_override`` (the one ``developer_routes`` uses for
  ``developer-routes.json``): its directory resolution
  (``_resolve_user_config_dir``), its directory and file rules
  (``_check_user_override``: a non-symlink directory, a regular non-symlink
  file, the ``resource_locator.MAX_RESOURCE_BYTES`` size limit and change
  detection, with its ``USER_OVERRIDE_INVALID`` code), never stricter or
  looser; the bytes are then read by the same ``_read_regular_file`` with the
  same arguments and judged by ``developer_routes.load_route_config``,
  refusing with ``ROUTE_CONFIG_INVALID``.

Every planned file is checked by the same loader before a plan is returned:
the planned policy by ``_parse_policy`` and the planned routes override by
``load_route_config``.  The loader reads a path, so the bytes are passed to it
through an in-memory pipe; no file is written for the check (only the
reader of ``config.yaml`` needs a regular file and gets an unnamed temporary
one).  The pipe does not apply the per-user readers' size caps, so planned bytes are also held to
those readers' own bounds: ``worker_dispatch.MAX_POLICY_BYTES`` for the
policy and ``resource_locator.MAX_RESOURCE_BYTES`` (``USER_OVERRIDE_INVALID``)
for the routes override.

Plan digest: SHA-256 over the compact, key-sorted JSON of the command name,
the plan format version, the SHA-256 of the input bytes, the identity of the
per-user configuration directory (the SHA-256 of its path) and, per planned
file, its name, the SHA-256 of its current bytes (``null`` when absent) and
the SHA-256 of its planned bytes.  Only hashes and names go in.

The rendered text names environment variables, never their values, and names
files only by their name inside the configuration directory.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import threading
from types import MappingProxyType
from typing import Mapping, NamedTuple

from . import config_override, policy_template, resource_locator, reviewer_setting, worker_dispatch
from . import formal_review_setting
from . import user_config_claude_plan, user_config_codex_plan, user_config_places_plan
from .config_override import (
    INVALID_ENV_CODE,
    USER_OVERRIDE_INVALID_CODE,
    ConfigOverrideError,
)
from .developer_routes import RouteError, load_route_config
from .errors import LLMToolError
from .resource_locator import ResourceLocatorError
from .user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
)

COMMAND = 'user config plan'
PLAN_FORMAT_VERSION = 1
INPUT_SCHEMA_VERSION = 1

POLICY_FILE = 'worker-dispatch.json'
ROUTES_FILE = 'developer-routes.json'
SINGLE_AI_MODE_FILE = 'single-ai-mode.json'
SINGLE_AI_MODE_KEY = 'single_ai_mode'
REVIEWERS_FILE = 'reviewers.json'
REVIEWERS_KEY = 'reviewers'
PLACES_KEY = user_config_places_plan.PLACES_KEY
DEPLOYMENT_KEY = user_config_places_plan.DEPLOYMENT_KEY
REMOTE_CHECKS_KEY = user_config_places_plan.REMOTE_CHECKS_KEY
PLACES_FILE = user_config_places_plan.PLACES_FILE
DEPLOYMENT_FILE = user_config_places_plan.DEPLOYMENT_FILE
REMOTE_CHECKS_FILE = user_config_places_plan.REMOTE_CHECKS_FILE
CODEX_KEY = user_config_codex_plan.CODEX_KEY
CODEX_FILE = user_config_codex_plan.CODEX_FILE
CLAUDE_KEY = user_config_claude_plan.CLAUDE_KEY
CLAUDE_FILE = user_config_claude_plan.CLAUDE_FILE
FORMAL_REVIEW_KEY = formal_review_setting.SETTING_KEY
FORMAL_REVIEW_FILE = Path(formal_review_setting.SETTING_RELATIVE).name
FORMAL_REVIEW_VALUES = (formal_review_setting.VALUE_REQUIRED,
                        formal_review_setting.VALUE_NOT_REQUIRED)
PLANNED_FILES = (POLICY_FILE, ROUTES_FILE)

#: Environment variable name reported when XDG_CONFIG_HOME is not set (the
#: directory then comes from the home path the caller passes).
HOME_ENV = 'HOME'

MAX_INPUT_BYTES = 16 * 1024
MAX_INPUT_DEPTH = 5
# The optional places and deployment sections are whole file documents, so
# they nest deeper than the base declaration; the files' own checks bound it.
_MAX_SECTION_INPUT_DEPTH = 64

# Codes this module defines.
USER_CONFIG_PLAN_FAILED = 'USER_CONFIG_PLAN_FAILED'
USER_CONFIG_PLAN_INPUT_INVALID = 'USER_CONFIG_PLAN_INPUT_INVALID'
USER_CONFIG_PLAN_INPUT_NOT_JSON = 'USER_CONFIG_PLAN_INPUT_NOT_JSON'
USER_CONFIG_PLAN_INPUT_TOO_DEEP = 'USER_CONFIG_PLAN_INPUT_TOO_DEEP'
USER_CONFIG_PLAN_INPUT_TOO_LARGE = 'USER_CONFIG_PLAN_INPUT_TOO_LARGE'
USER_CONFIG_PLAN_DIR_INVALID = 'USER_CONFIG_PLAN_DIR_INVALID'
USER_CONFIG_PLAN_ROUTE_ABSENT = 'USER_CONFIG_PLAN_ROUTE_ABSENT'
USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH = (
    'USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH')
USER_CONFIG_PLAN_REVIEWERS_DIR_MISMATCH = (
    'USER_CONFIG_PLAN_REVIEWERS_DIR_MISMATCH')
USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH = (
    user_config_places_plan.DIR_MISMATCH_CODE)
USER_CONFIG_PLAN_PLACES_DIR_MISMATCH = (
    user_config_places_plan.USER_CONFIG_PLAN_PLACES_DIR_MISMATCH)
USER_CONFIG_PLAN_DEPLOYMENT_DIR_MISMATCH = (
    user_config_places_plan.USER_CONFIG_PLAN_DEPLOYMENT_DIR_MISMATCH)
USER_CONFIG_PLAN_EXTRA_DIR_MISMATCH = (
    user_config_places_plan.USER_CONFIG_PLAN_EXTRA_DIR_MISMATCH)
USER_CONFIG_PLAN_LOCAL_SETTINGS_DIR_MISMATCH = (
    user_config_places_plan.USER_CONFIG_PLAN_LOCAL_SETTINGS_DIR_MISMATCH)
USER_CONFIG_PLAN_CODEX_ENTRY_BY_HAND = (
    user_config_codex_plan.CODEX_ENTRY_BY_HAND_CODE)
USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND = (
    user_config_claude_plan.CLAUDE_ENTRY_BY_HAND_CODE)
USER_CONFIG_PLAN_FORMAL_REVIEW_DIR_MISMATCH = (
    'USER_CONFIG_PLAN_FORMAL_REVIEW_DIR_MISMATCH')

OWN_CODES = frozenset((
    USER_CONFIG_PLAN_FAILED,
    USER_CONFIG_PLAN_INPUT_INVALID,
    USER_CONFIG_PLAN_INPUT_NOT_JSON,
    USER_CONFIG_PLAN_INPUT_TOO_DEEP,
    USER_CONFIG_PLAN_INPUT_TOO_LARGE,
    USER_CONFIG_PLAN_DIR_INVALID,
    USER_CONFIG_PLAN_ROUTE_ABSENT,
    USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH,
    USER_CONFIG_PLAN_REVIEWERS_DIR_MISMATCH,
    USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH,
    USER_CONFIG_PLAN_CODEX_ENTRY_BY_HAND,
    USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND,
    USER_CONFIG_PLAN_FORMAL_REVIEW_DIR_MISMATCH,
))

# Codes of the readers and loaders this module calls.
WORKER_POLICY_INVALID = 'WORKER_POLICY_INVALID'
WORKER_POLICY_CHANGED = 'WORKER_POLICY_CHANGED'
ROUTE_CONFIG_INVALID = 'ROUTE_CONFIG_INVALID'
CALLED_CODES = frozenset((
    WORKER_POLICY_INVALID,
    WORKER_POLICY_CHANGED,
    ROUTE_CONFIG_INVALID,
    USER_OVERRIDE_INVALID_CODE,
    INVALID_ENV_CODE,
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
)) | user_config_places_plan.REFUSAL_CODES

#: The closed set of codes that leave the public entry unchanged.
PASSTHROUGH_CODES = OWN_CODES | CALLED_CODES

# The fixed values the route loader requires of an ``agy`` entry.
_AGY_FIXED = MappingProxyType({
    'executable': 'agy',
    'denied_dirs': ('.gemini',),
    'state_dirs': MappingProxyType({'policy': 'private-temp-only'}),
})
_ROUTES_SCHEMA_VERSION = 1
_FD_DIRECTORY = '/dev/fd'
_FEED_JOIN_SECONDS = 10


class UserConfigPlanError(ValueError):
    """A plan refusal carrying one fixed ``code`` and no value or path.

    ``text`` is an optional fixed sentence in general words.  ``field`` is an
    optional dotted path of declared input field names for
    ``USER_CONFIG_PLAN_INPUT_INVALID``.
    """

    def __init__(self, code, text=None, field=None):
        super().__init__(code if text is None else code + ': ' + text)
        self.code = code
        self.field = field


# -- input declaration ------------------------------------------------------

OBJECT = 'object'
STRING = 'string'
NULLABLE_STRING = 'nullable-string'
INTEGER = 'integer'
STRING_LIST = 'string-list'
BOOLEAN = 'boolean'
KINDS = frozenset((OBJECT, STRING, NULLABLE_STRING, INTEGER, STRING_LIST,
                   BOOLEAN))


class Field(NamedTuple):
    """One declared input key: its kind, whether it is required and, for an
    object, its declared keys (an object is never open)."""

    kind: str
    required: bool = True
    fields: Mapping[str, 'Field'] | None = None
    minimum: int | None = None
    allowed: tuple = ()


def _object(fields, required=True):
    return Field(OBJECT, required, MappingProxyType(dict(fields)))


#: Per-route limits: the keys of ``developer_routes.base.ROUTE_LIMIT_KEYS``,
#: each an int (the loader checks the ranges and the timeout pair).
ROUTE_LIMITS_DECLARATION = MappingProxyType({
    'default_timeout': Field(INTEGER, required=False),
    'max_timeout': Field(INTEGER, required=False),
    'max_diff_bytes': Field(INTEGER, required=False),
    'max_task_paths': Field(INTEGER, required=False),
    'max_prompt_bytes': Field(INTEGER, required=False),
})

#: The home LLM (gw-agent) profile: the keys ``GwAgentRoute`` reads, with
#: the types it requires.  ``data_class_map`` is optional there.
GW_AGENT_PROFILE_DECLARATION = MappingProxyType({
    'auth_env': Field(NULLABLE_STRING),
    'adapter': Field(STRING),
    'base_url': Field(STRING),
    'context_cap_tokens': Field(INTEGER),
    'max_output_tokens': Field(INTEGER),
    'allowed_data_classes': Field(STRING_LIST),
    'model': Field(STRING),
    'data_class_map': _object({
        'SYNTHETIC': Field(STRING),
        'PUBLIC_REPO': Field(STRING),
    }, required=False),
})

#: The five role names the route loader requires together when it has a
#: ``roles`` part.  Each role entry carries a required default model and an
#: optional timeout; the loader judges the model family and timeout range.
ROLE_MODELS_DECLARATION = MappingProxyType({
    role: _object({
        'default_model': Field(STRING),
        'timeout': Field(INTEGER, required=False),
    }, required=False)
    for role in ('codex-reviewer', 'claude-reviewer', 'agy-reviewer',
                 'codex-debug', 'claude-debug')
})
_ROLE_NAMES = tuple(ROLE_MODELS_DECLARATION)

#: The whole input document, declared once; validation reads only this.
INPUT_DECLARATION = _object({
    'schema_version': Field(INTEGER, allowed=(INPUT_SCHEMA_VERSION,)),
    'repository': _object({
        'slug': Field(STRING),
        'dispatch_issue': Field(INTEGER, minimum=1),
        'dispatch_evidence_pr': Field(INTEGER, minimum=1),
    }),
    'policy': _object({
        'evidence_ref': Field(STRING),
        'decided_at': Field(STRING),
    }),
    'developer_routes': _object({
        'agy': _object({
            'default_model': Field(STRING),
            'default_effort': Field(STRING),
            'limits': _object(ROUTE_LIMITS_DECLARATION, required=False),
        }),
        'claude': _object({
            'default_model': Field(STRING),
            'default_effort': Field(STRING),
            'limits': _object(ROUTE_LIMITS_DECLARATION, required=False),
        }, required=False),
        'opencode': _object({
            'default_model': Field(STRING),
            'default_effort': Field(STRING),
            'limits': _object(ROUTE_LIMITS_DECLARATION, required=False),
        }, required=False),
        'gw-agent': _object({
            'profile': _object(GW_AGENT_PROFILE_DECLARATION),
        }, required=False),
    }),
    'roles': _object(ROLE_MODELS_DECLARATION, required=False),
})

#: The optional Codex Developer section, checked beside the base declaration
#: like the other optional sections.
CODEX_DECLARATION = _object({
    'model': Field(STRING),
    'effort': Field(STRING),
}, required=False)


_TOP_LEVEL_FIELD = 'input'


def _input_invalid(field=None):
    return UserConfigPlanError(USER_CONFIG_PLAN_INPUT_INVALID, field=field)


def _check_value(value, field, path=''):
    """Refuse ``value`` unless it matches the declared ``field`` exactly."""
    kind = field.kind
    if kind == OBJECT:
        if type(value) is not dict or not set(value) <= set(field.fields):
            raise _input_invalid(path or _TOP_LEVEL_FIELD)
        for name, child in field.fields.items():
            child_path = name if not path else path + '.' + name
            if name in value:
                _check_value(value[name], child, child_path)
            elif child.required:
                raise _input_invalid(child_path)
    elif kind == STRING:
        if type(value) is not str:
            raise _input_invalid(path or None)
    elif kind == NULLABLE_STRING:
        if value is not None and type(value) is not str:
            raise _input_invalid(path or None)
    elif kind == INTEGER:
        # type() is exact: a bool is never accepted as a number.
        if (type(value) is not int or
                (field.minimum is not None and value < field.minimum) or
                (field.allowed and value not in field.allowed)):
            raise _input_invalid(path or None)
    elif kind == STRING_LIST:
        if type(value) is not list or any(type(item) is not str for item in value):
            raise _input_invalid(path or None)
    elif kind == BOOLEAN:
        if type(value) is not bool:
            raise _input_invalid(path or None)
    else:
        raise _input_invalid(path or None)


def _depth_within(text, limit):
    """Return whether no JSON container in ``text`` nests deeper than ``limit``."""
    depth = 0
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in '[{':
            depth += 1
            if depth > limit:
                return False
        elif char in ']}':
            depth -= 1
    return True


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _refuse_constant(_name):
    raise ValueError('non-finite constant')


def _value_depth(value):
    if type(value) is dict:
        return 1 + max((_value_depth(item) for item in value.values()),
                       default=0)
    if type(value) is list:
        return 1 + max((_value_depth(item) for item in value), default=0)
    return 0


def _validate_input(input_bytes):
    """The one input validation step: bounds, strict JSON, then the declaration."""
    if type(input_bytes) is not bytes:
        raise _input_invalid()
    if len(input_bytes) > MAX_INPUT_BYTES:
        raise UserConfigPlanError(USER_CONFIG_PLAN_INPUT_TOO_LARGE)
    if input_bytes.startswith(b'\xef\xbb\xbf'):
        raise UserConfigPlanError(USER_CONFIG_PLAN_INPUT_NOT_JSON)
    try:
        text = input_bytes.decode('utf-8')
    except UnicodeError:
        raise UserConfigPlanError(USER_CONFIG_PLAN_INPUT_NOT_JSON) from None
    within = _depth_within(text, MAX_INPUT_DEPTH)
    if not within and not _depth_within(text, _MAX_SECTION_INPUT_DEPTH):
        raise UserConfigPlanError(USER_CONFIG_PLAN_INPUT_TOO_DEEP)
    try:
        document = json.loads(text, object_pairs_hook=_unique_pairs,
                              parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        if not within:
            raise UserConfigPlanError(USER_CONFIG_PLAN_INPUT_TOO_DEEP) from None
        raise UserConfigPlanError(USER_CONFIG_PLAN_INPUT_NOT_JSON) from None
    if not within:
        has_section = (type(document) is dict and
                       (PLACES_KEY in document or DEPLOYMENT_KEY in document
                        or REMOTE_CHECKS_KEY in document))
        if not has_section:
            raise UserConfigPlanError(USER_CONFIG_PLAN_INPUT_TOO_DEEP)
        base = {name: value for name, value in document.items()
                if name not in (PLACES_KEY, DEPLOYMENT_KEY,
                                REMOTE_CHECKS_KEY)}
        if _value_depth(base) > MAX_INPUT_DEPTH:
            raise UserConfigPlanError(USER_CONFIG_PLAN_INPUT_TOO_DEEP)
    _check_document(document)
    return document


def _check_reviewers_input(value):
    """Validate the optional reviewers section shape before planning."""
    if (type(value) is not dict or not value or
            set(value) - set(reviewer_setting.KINDS)):
        raise _input_invalid(REVIEWERS_KEY)
    for kind, keys in value.items():
        if type(keys) is not list or any(type(key) is not str for key in keys):
            raise _input_invalid(REVIEWERS_KEY + '.' + kind)


def _check_document(document):
    """Check the base declaration and the optional sections and fields."""
    if type(document) is not dict:
        raise _input_invalid()
    base = {}
    for name, value in document.items():
        if name == SINGLE_AI_MODE_KEY:
            if type(value) is not bool:
                raise _input_invalid(SINGLE_AI_MODE_KEY)
        elif name == REVIEWERS_KEY:
            _check_reviewers_input(value)
        elif name == CODEX_KEY:
            _check_value(value, CODEX_DECLARATION, CODEX_KEY)
        elif name == CLAUDE_KEY:
            user_config_claude_plan.check_section(value)
        elif name == FORMAL_REVIEW_KEY:
            if type(value) is not str or value not in FORMAL_REVIEW_VALUES:
                raise _input_invalid(FORMAL_REVIEW_KEY)
        elif name in (PLACES_KEY, DEPLOYMENT_KEY, REMOTE_CHECKS_KEY):
            continue
        else:
            base[name] = value
    _check_value(base, INPUT_DECLARATION)


# -- plan result ------------------------------------------------------------

@dataclass(frozen=True)
class PlannedFile:
    """One planned file, named only by its name in the configuration directory.

    ``state`` is ``absent`` or ``present``; ``action`` is ``create``, ``keep``
    or ``update``.  ``changed_fields`` names the fields an update changes and
    ``reformats_existing`` says whether an update also changes the formatting
    of the existing file.
    """

    name: str
    state: str
    action: str
    current_sha256: str | None
    planned_sha256: str
    planned_bytes: bytes
    changed_fields: tuple = ()
    reformats_existing: bool = False


@dataclass(frozen=True)
class UserConfigPlan:
    """The planned files, the configuration directory source, digest and text."""

    files: tuple
    config_dir_from: str
    plan_digest: str
    text: str


def _sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def _planner_bytes(document):
    """The planner's own form: sorted keys, two-space indent, final newline."""
    return (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False,
                       allow_nan=False) + '\n').encode('utf-8')


def _same(left, right):
    """Exact JSON value equality: ``true`` differs from ``1``, ``1`` from ``1.0``."""
    return (json.dumps(left, sort_keys=True, separators=(',', ':')) ==
            json.dumps(right, sort_keys=True, separators=(',', ':')))


# -- configuration directory -------------------------------------------------

def _resolve_directory(env, home):
    """Return the per-user configuration directory and the env name it came from.

    The directory is resolved by the real per-user override resolver
    (``config_override._resolve_user_config_dir``), with its own refusals
    (``CONFIG_ENV_INVALID``, ``xdg-config-home-not-absolute``).  A path the
    file system cannot name (a NUL character) gives no plan.
    """
    directory = config_override._resolve_user_config_dir(env, home)
    text = str(directory)
    if '\x00' in text or not os.path.isabs(text):
        raise UserConfigPlanError(USER_CONFIG_PLAN_DIR_INVALID)
    source = (XDG_CONFIG_HOME_ENV if env.get(XDG_CONFIG_HOME_ENV) is not None
              else HOME_ENV)
    return directory, source


def _directory_identity(directory):
    return _sha256(os.fsencode(str(directory)))


# -- worker dispatch policy --------------------------------------------------

def _check_policy(raw, patterns):
    """Judge policy bytes with the real policy parser."""
    try:
        worker_dispatch._parse_policy(raw, patterns)
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise UserConfigPlanError(WORKER_POLICY_INVALID) from None


def _read_policy(path, patterns):
    """Read an existing policy with the real reader; ``None`` when absent.

    Absence is decided once, by one ``lstat`` before the read.  A file that
    was present there and then disappears during the real reader (at its
    open or at any of its ``lstat`` calls) has changed during the read and is
    refused, never planned as absent.
    """
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError):
        raise UserConfigPlanError(WORKER_POLICY_INVALID) from None
    try:
        raw = worker_dispatch._read_policy_file(path)
    except (FileNotFoundError, RuntimeError):
        raise UserConfigPlanError(WORKER_POLICY_CHANGED) from None
    except (OSError, ValueError, TypeError):
        raise UserConfigPlanError(WORKER_POLICY_INVALID) from None
    _check_policy(raw, patterns)
    return raw


def _check_policy_size(planned):
    """Refuse planned policy bytes the real policy reader would refuse by size.

    ``worker_dispatch._read_policy_file`` accepts 2 to ``MAX_POLICY_BYTES``
    bytes; the bound is that module's constant, not a copy.
    """
    if not 2 <= len(planned) <= worker_dispatch.MAX_POLICY_BYTES:
        raise UserConfigPlanError(WORKER_POLICY_INVALID)


def _plan_policy(directory, policy_input, repository):
    repository = {name: repository[name]
                  for name in ('slug', 'dispatch_issue', 'dispatch_evidence_pr')}
    patterns = worker_dispatch._build_reference_patterns(repository)
    try:
        template = policy_template.build_all_paused_policy(
            repository, policy_input['evidence_ref'], policy_input['decided_at'])
    except ValueError:
        raise _input_invalid() from None
    current = _read_policy(Path(directory) / POLICY_FILE, patterns)
    if current is not None:
        digest = _sha256(current)
        return PlannedFile(POLICY_FILE, 'present', 'keep', digest, digest, current)
    planned = _planner_bytes(template)
    _check_policy_size(planned)
    _check_policy(planned, patterns)
    return PlannedFile(POLICY_FILE, 'absent', 'create', None, _sha256(planned),
                       planned)


# -- developer-routes override -----------------------------------------------

def _feed(write_fd, raw):
    try:
        view = memoryview(raw)
        while view:
            view = view[os.write(write_fd, view):]
    except OSError:
        pass
    finally:
        os.close(write_fd)


def _route_loader_check(raw):
    """Run ``load_route_config`` on exactly ``raw`` without writing a file.

    The loader reads a path, so the bytes go through an in-memory pipe that
    the loader opens by its descriptor path.  A refusal is the loader's own
    ``RouteError``.
    """
    read_fd, write_fd = os.pipe()
    feeder = threading.Thread(target=_feed, args=(write_fd, raw), daemon=True)
    try:
        feeder.start()
    except BaseException:
        os.close(write_fd)
        os.close(read_fd)
        raise
    try:
        return load_route_config(_FD_DIRECTORY + '/' + str(read_fd))
    finally:
        os.close(read_fd)
        feeder.join(_FEED_JOIN_SECONDS)


def _check_routes_size(planned):
    """Refuse planned routes bytes the per-user override resolver would refuse.

    The pipe check of ``_route_loader_check`` does not apply the resolver's
    size limit, so it is applied here with the resolver's own bound
    (``resource_locator.MAX_RESOURCE_BYTES``, read at call time) and its own
    ``USER_OVERRIDE_INVALID`` code: an update that grows an accepted file
    past the limit (added fields or the planner's indentation) gives no plan.
    """
    if len(planned) > resource_locator.MAX_RESOURCE_BYTES:
        raise ConfigOverrideError(USER_OVERRIDE_INVALID_CODE)


def _read_routes(directory):
    """Return ``(raw, document)`` of the existing override, or ``None``.

    The directory and file are judged by the real per-user override resolver
    (``config_override._check_user_override``) with the limit the route
    loader's resolution uses (``resource_locator.MAX_RESOURCE_BYTES``).  The
    resolver returns only a path, so the bytes are then read by the same
    ``_read_regular_file`` with the same arguments; a file that disappears
    between the two reads has changed during the read and is refused.  The
    content is judged by the route loader on exactly those bytes.
    """
    limit = resource_locator.MAX_RESOURCE_BYTES
    path = config_override._check_user_override(directory, ROUTES_FILE, limit)
    if path is None:
        return None
    try:
        raw = resource_locator._read_regular_file(
            path, USER_OVERRIDE_INVALID_CODE, limit)
    except ResourceLocatorError as error:
        raise ConfigOverrideError(error.code) from None
    if raw is None:
        raise ConfigOverrideError(USER_OVERRIDE_INVALID_CODE)
    _route_loader_check(raw)
    try:
        document = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs,
                              parse_constant=_refuse_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise RouteError(ROUTE_CONFIG_INVALID) from None
    return raw, document


def _new_routes_document():
    return {
        'schema_version': _ROUTES_SCHEMA_VERSION,
        'routes': {'agy': {
            'executable': _AGY_FIXED['executable'],
            'denied_dirs': list(_AGY_FIXED['denied_dirs']),
            'state_dirs': dict(_AGY_FIXED['state_dirs']),
        }},
    }


def _new_route_entry(name):
    """Return the fixed values the route loader requires of a new route."""
    if name == 'claude':
        return {'executable': 'claude', 'denied_dirs': ['.claude'],
                'state_dirs': {'policy': 'private-temp-only'}}
    return {'executable': 'opencode'}


def _set(target, name, value, path, changes):
    if name not in target or not _same(target[name], value):
        target[name] = copy.deepcopy(value)
        changes.append(path)


def _apply_routes(current, routes_input, roles_input=None):
    """Return the planned document and the sorted changed field names."""
    document = (copy.deepcopy(current) if current is not None
                else _new_routes_document())
    changes = []
    routes = document['routes']
    agy_input = routes_input['agy']
    agy = routes['agy']
    for name in ('default_model', 'default_effort'):
        _set(agy, name, agy_input[name], 'routes.agy.' + name, changes)
    for name, value in agy_input.get('limits', {}).items():
        _set(agy, name, value, 'routes.agy.' + name, changes)
    gw_input = routes_input.get('gw-agent')
    if gw_input is not None:
        gw = routes.get('gw-agent')
        if type(gw) is not dict or type(gw.get('profile')) is not dict:
            # Adding a route is never planned.
            raise UserConfigPlanError(USER_CONFIG_PLAN_ROUTE_ABSENT)
        for name, value in gw_input['profile'].items():
            _set(gw['profile'], name, value,
                 'routes.gw-agent.profile.' + name, changes)
    for name in ('claude', 'opencode'):
        route_input = routes_input.get(name)
        if route_input is None:
            continue
        route = routes.get(name)
        if route is None:
            route = _new_route_entry(name)
            routes[name] = route
        elif type(route) is not dict:
            raise RouteError(ROUTE_CONFIG_INVALID)
        for field in ('default_model', 'default_effort'):
            _set(route, field, route_input[field],
                 'routes.' + name + '.' + field, changes)
        for field, value in route_input.get('limits', {}).items():
            _set(route, field, value, 'routes.' + name + '.' + field, changes)
    if roles_input is not None:
        roles = document.get('roles')
        if roles is None:
            missing = next((role for role in _ROLE_NAMES if role not in roles_input),
                           None)
            if missing is not None:
                raise _input_invalid('roles.' + missing)
            roles = {}
            document['roles'] = roles
        elif type(roles) is not dict:
            raise RouteError(ROUTE_CONFIG_INVALID)
        for role, role_input in roles_input.items():
            entry = roles.get(role)
            if entry is None:
                entry = {}
                roles[role] = entry
            elif type(entry) is not dict:
                raise RouteError(ROUTE_CONFIG_INVALID)
            _set(entry, 'default_model', role_input['default_model'],
                 'roles.' + role + '.default_model', changes)
            if 'timeout' in role_input:
                _set(entry, 'timeout', role_input['timeout'],
                     'roles.' + role + '.timeout', changes)
    return document, tuple(sorted(changes))


def _plan_routes(directory, routes_input, roles_input=None):
    existing = _read_routes(directory)
    if existing is None:
        document, _changes = _apply_routes(None, routes_input, roles_input)
        planned = _planner_bytes(document)
        _check_routes_size(planned)
        _route_loader_check(planned)
        return PlannedFile(ROUTES_FILE, 'absent', 'create', None,
                           _sha256(planned), planned)
    raw, current = existing
    document, changes = _apply_routes(current, routes_input, roles_input)
    if not changes:
        digest = _sha256(raw)
        return PlannedFile(ROUTES_FILE, 'present', 'keep', digest, digest, raw)
    planned = _planner_bytes(document)
    _check_routes_size(planned)
    _route_loader_check(planned)
    return PlannedFile(ROUTES_FILE, 'present', 'update', _sha256(raw),
                       _sha256(planned), planned, changes,
                       _planner_bytes(current) != raw)


# -- single-AI mode user setting ---------------------------------------------

def _is_home_config_dir(directory, home):
    """Return whether ``directory`` is the home's ``.config/llmtool`` directory."""
    expected = Path(home) / '.config' / 'llmtool'
    return (os.path.realpath(os.fspath(directory)) ==
            os.path.realpath(os.fspath(expected)))


def _read_user_setting_file(directory, filename):
    """Return the existing setting bytes, or ``None`` when absent.

    The directory and file are judged by the real per-user override resolver
    and reader, with the same limit and refusal code as the routes override.
    """
    limit = resource_locator.MAX_RESOURCE_BYTES
    path = config_override._check_user_override(directory, filename, limit)
    if path is None:
        return None
    try:
        raw = resource_locator._read_regular_file(
            path, USER_OVERRIDE_INVALID_CODE, limit)
    except ResourceLocatorError as error:
        raise ConfigOverrideError(error.code) from None
    if raw is None:
        raise ConfigOverrideError(USER_OVERRIDE_INVALID_CODE)
    return raw


def _plan_optional_setting_file(directory, filename, planned, changed_key):
    """Plan an optional user setting file from its planned bytes."""
    current = _read_user_setting_file(directory, filename)
    if current is None:
        return PlannedFile(filename, 'absent', 'create', None,
                           _sha256(planned), planned)
    if current == planned:
        digest = _sha256(current)
        return PlannedFile(filename, 'present', 'keep', digest,
                           digest, current)
    return PlannedFile(filename, 'present', 'update',
                       _sha256(current), _sha256(planned), planned,
                       (changed_key,), False)


def _plan_single_ai_mode(directory, enabled):
    """Plan the user setting file holding exactly the boolean ``enabled``."""
    planned = _planner_bytes({SINGLE_AI_MODE_KEY: enabled})
    return _plan_optional_setting_file(
        directory, SINGLE_AI_MODE_FILE, planned, SINGLE_AI_MODE_KEY)


# -- formal review user setting ----------------------------------------------

def _plan_formal_review(directory, value):
    """Plan the user setting file holding exactly the reader's ``value``."""
    planned = _planner_bytes({FORMAL_REVIEW_KEY: value})
    return _plan_optional_setting_file(
        directory, FORMAL_REVIEW_FILE, planned, FORMAL_REVIEW_KEY)


# -- reviewers user setting --------------------------------------------------

def _reviewer_reader_check(raw):
    """Judge planned reviewers bytes with ``reviewer_setting.reviewers``."""
    read_fd, write_fd = os.pipe()
    feeder = threading.Thread(target=_feed, args=(write_fd, raw), daemon=True)
    try:
        feeder.start()
    except BaseException:
        os.close(write_fd)
        os.close(read_fd)
        raise
    try:
        reviewer_setting.reviewers(
            reviewer_setting.KINDS[0],
            path=_FD_DIRECTORY + '/' + str(read_fd))
    except LLMToolError:
        raise _input_invalid(REVIEWERS_KEY) from None
    finally:
        os.close(read_fd)
        feeder.join(_FEED_JOIN_SECONDS)


def _plan_reviewers(directory, reviewers_input):
    """Plan ``reviewers.json`` after judging its bytes with the real reader."""
    document = {'schema_version': 1}
    for kind in reviewer_setting.KINDS:
        if kind in reviewers_input:
            document[kind] = list(reviewers_input[kind])
    planned = _planner_bytes(document)
    _reviewer_reader_check(planned)
    return _plan_optional_setting_file(
        directory, REVIEWERS_FILE, planned, REVIEWERS_KEY)


# -- digest and text ---------------------------------------------------------

def _plan_digest(command, format_version, input_sha256, directory_identity,
                 files):
    """SHA-256 of the compact, key-sorted JSON of hashes and names only.

    ``files`` is a sequence of ``(name, current_sha256 or None,
    planned_sha256)``.
    """
    payload = {
        'command': command,
        'format_version': format_version,
        'input_sha256': input_sha256,
        'config_dir_identity': directory_identity,
        'files': [{'name': name, 'current_sha256': current,
                   'planned_sha256': planned}
                  for name, current, planned in files],
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True,
                         separators=(',', ':')).encode('ascii')
    return _sha256(encoded)


def _render(config_dir_from, files, digest):
    lines = [
        COMMAND,
        'format_version=' + str(PLAN_FORMAT_VERSION),
        'config_dir_from=' + config_dir_from,
    ]
    for item in files:
        line = 'file={} state={} action={}'.format(item.name, item.state,
                                                  item.action)
        if item.action == 'update':
            line += ' changes={} reformat={}'.format(
                ','.join(item.changed_fields),
                'yes' if item.reformats_existing else 'no')
        lines.append(line)
    lines.append('plan_digest=' + digest)
    return '\n'.join(lines)


def _build_plan(input_bytes, document, env, home):
    directory, config_dir_from = _resolve_directory(env, home)
    has_single_ai_mode = SINGLE_AI_MODE_KEY in document
    has_reviewers = REVIEWERS_KEY in document
    has_places = PLACES_KEY in document
    has_deployment = DEPLOYMENT_KEY in document
    has_remote_checks = REMOTE_CHECKS_KEY in document
    has_formal_review = FORMAL_REVIEW_KEY in document
    if has_single_ai_mode and not _is_home_config_dir(directory, home):
        raise UserConfigPlanError(USER_CONFIG_PLAN_SINGLE_AI_MODE_DIR_MISMATCH)
    if has_reviewers and not _is_home_config_dir(directory, home):
        raise UserConfigPlanError(USER_CONFIG_PLAN_REVIEWERS_DIR_MISMATCH)
    if ((has_places or has_deployment or has_remote_checks) and
            not _is_home_config_dir(directory, home)):
        raise UserConfigPlanError(
            USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH)
    if has_formal_review and not _is_home_config_dir(directory, home):
        raise UserConfigPlanError(USER_CONFIG_PLAN_FORMAL_REVIEW_DIR_MISMATCH)
    policy = _plan_policy(directory, document['policy'], document['repository'])
    routes = _plan_routes(directory, document['developer_routes'],
                          document.get('roles'))
    files = [policy, routes]
    if has_single_ai_mode:
        files.append(_plan_single_ai_mode(
            directory, document[SINGLE_AI_MODE_KEY]))
    if has_reviewers:
        files.append(_plan_reviewers(directory, document[REVIEWERS_KEY]))
    if has_places or has_deployment or has_remote_checks:
        files.extend(user_config_places_plan.plan_extra_files(directory, document))
    if CODEX_KEY in document or CLAUDE_KEY in document:
        files.append(user_config_codex_plan.plan_config_file(
            directory,
            codex_section=document.get(CODEX_KEY),
            claude_section=document.get(CLAUDE_KEY)))
    if has_formal_review:
        files.append(_plan_formal_review(
            directory, document[FORMAL_REVIEW_KEY]))
    files = tuple(files)
    digest = _plan_digest(
        COMMAND, PLAN_FORMAT_VERSION, _sha256(input_bytes),
        _directory_identity(directory),
        [(item.name, item.current_sha256, item.planned_sha256) for item in files])
    return UserConfigPlan(files, config_dir_from, digest,
                          _render(config_dir_from, files, digest))


# -- public entry --------------------------------------------------------------

_KNOWN_ERRORS = (UserConfigPlanError, ConfigOverrideError, RouteError)


def _passthrough(error):
    """Return ``error`` when it is a known refusal with a code in the closed set."""
    if isinstance(error, _KNOWN_ERRORS):
        code = getattr(error, 'code', None)
        if type(code) is str and code in PASSTHROUGH_CODES:
            return error
    return None


def build_user_config_plan(input_bytes, *, env, home):
    """Return the read-only plan, or raise one fixed refusal.

    ``input_bytes`` is the input document (strict JSON, at most
    ``MAX_INPUT_BYTES``, nesting at most ``MAX_INPUT_DEPTH``, exactly the keys
    of ``INPUT_DECLARATION``).  ``env`` is the environment mapping and
    ``home`` the absolute home path; the directory is resolved as the real
    per-user override resolver resolves it.  Nothing is written.

    This function alone decides what leaves: a known refusal whose code is in
    ``PASSTHROUGH_CODES`` leaves unchanged; anything else, including a known
    error type with another code, leaves as ``USER_CONFIG_PLAN_FAILED``.
    """
    try:
        document = _validate_input(input_bytes)
        return _build_plan(input_bytes, document, env, home)
    except Exception as error:
        try:
            known = _passthrough(error)
        except Exception:
            known = None
        if known is not None:
            raise known from None
        raise UserConfigPlanError(USER_CONFIG_PLAN_FAILED) from None


__all__ = [
    'CLAUDE_FILE',
    'CLAUDE_KEY',
    'CODEX_FILE',
    'CODEX_KEY',
    'COMMAND',
    'FORMAL_REVIEW_FILE',
    'FORMAL_REVIEW_KEY',
    'FORMAL_REVIEW_VALUES',
    'GW_AGENT_PROFILE_DECLARATION',
    'INPUT_DECLARATION',
    'MAX_INPUT_BYTES',
    'MAX_INPUT_DEPTH',
    'PASSTHROUGH_CODES',
    'DEPLOYMENT_FILE',
    'DEPLOYMENT_KEY',
    'PLACES_FILE',
    'PLACES_KEY',
    'REMOTE_CHECKS_FILE',
    'REMOTE_CHECKS_KEY',
    'PLAN_FORMAT_VERSION',
    'PLANNED_FILES',
    'PlannedFile',
    'ROLE_MODELS_DECLARATION',
    'ROUTE_LIMITS_DECLARATION',
    'REVIEWERS_FILE',
    'REVIEWERS_KEY',
    'SINGLE_AI_MODE_FILE',
    'SINGLE_AI_MODE_KEY',
    'USER_CONFIG_PLAN_CODEX_ENTRY_BY_HAND',
    'USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND',
    'USER_CONFIG_PLAN_FORMAL_REVIEW_DIR_MISMATCH',
    'USER_CONFIG_PLAN_REVIEWERS_DIR_MISMATCH',
    'USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH',
    'USER_CONFIG_PLAN_PLACES_DIR_MISMATCH',
    'USER_CONFIG_PLAN_DEPLOYMENT_DIR_MISMATCH',
    'USER_CONFIG_PLAN_EXTRA_DIR_MISMATCH',
    'USER_CONFIG_PLAN_LOCAL_SETTINGS_DIR_MISMATCH',
    'USER_CONFIG_PLAN_FAILED',
    'UserConfigPlan',
    'UserConfigPlanError',
    'build_user_config_plan',
]

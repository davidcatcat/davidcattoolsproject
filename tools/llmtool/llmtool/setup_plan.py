"""Read-only plan of the setup wizard: readiness, user config and registration.

Issue #3094 (A13.4 setup wizard), S-1 first slice.  ``build_setup_plan``
composes the plan forms that already exist on ``main`` and restates none of
their rules:

* readiness comes from ``doctor.collect_doctor_components`` (or any caller
  supplied equivalent returning the same component mappings);
* the per-user configuration plan comes from
  ``user_config_plan.build_user_config_plan``;
* the project registration plan comes from
  ``project_register_plan.build_register_plan``.

Every operation is optional.  Omitting its input reports the step as not
requested.  A requested operation either contributes its own plan and digest,
or its own refusal code unchanged.  Automatic readiness that cannot be bound
to the supplied context is the one exception: it is refused with the
composition's fixed ``SETUP_PLAN_FAILED`` code.  The steps are always reported
in the fixed order of ``STEP_ORDER``, so one refused step never hides the
others.

The result is appliable only when no requested step refused and, when
readiness is requested, no required readiness component failed.

The whole result carries one combined digest over the ordered step names and
their plan digests or refusal codes.  Nothing is written: no file, directory
or lock is created by this module, and the process environment is left
unchanged.  Automatic readiness delegates to the existing doctor checks, which
may start a subprocess (the optional GitHub CLI check); this module starts no
process of its own.  Automatic readiness is reported only when the supplied
home and environment are the ambient context those checks read; otherwise the
step is refused rather than describing a different context.  There is no apply
form, no command registration and no prompt.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sys

from . import doctor, project_register_plan, user_config_plan

COMMAND = 'setup plan'
PLAN_FORMAT_VERSION = 1

STEP_READINESS = 'readiness'
STEP_USER_CONFIG = 'user-config'
STEP_PROJECT_REGISTER = 'project-register'
STEP_ORDER = (STEP_READINESS, STEP_USER_CONFIG, STEP_PROJECT_REGISTER)

STATUS_NOT_REQUESTED = 'not-requested'
STATUS_PLANNED = 'planned'
STATUS_REFUSED = 'refused'

#: Fixed code for an unexpected fault in this composition or for automatic
#: readiness that cannot be bound to the supplied context.  Operation refusals
#: keep their own code and never reach this value.
SETUP_PLAN_FAILED = 'SETUP_PLAN_FAILED'

#: ``llmtool.trust`` raises its fixed codes as plain string literals (for
#: example ``TRUST_ANCESTOR_INVALID``) rather than declared constants, so they
#: are recognised by that module's fixed namespace, never by a value.
_TRUST_MODULE = 'llmtool.trust'
_TRUST_CODE_PREFIX = 'TRUST_'

_READY = 'ready'
_NOT_READY = 'not-ready'
_REQUIRED = 'required'
_FAIL = 'FAIL'
_CODE_CHARS = frozenset(
    'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-')


def _declared_codes(module):
    """Return the identifier-shaped codes a module declares as uppercase data."""
    codes = set()
    for name, value in vars(module).items():
        if not name.isupper():
            continue
        if type(value) is str:
            candidates = (value,)
        elif isinstance(value, frozenset) and 'CODE' in name:
            candidates = value
        else:
            continue
        codes.update(item for item in candidates
                     if (type(item) is str and item and
                         set(item) <= _CODE_CHARS))
    return frozenset(codes)


_PROJECT_REGISTER_CODES = _declared_codes(project_register_plan)

#: Fixed refusal codes the registration planner's call chain raises through the
#: shared ``TrustError`` class from modules other than ``project_register_plan``.
#: ``project_register_plan`` declares only the codes it raises itself, and the
#: exception class belongs to ``llmtool.trust``, so these delegated codes are
#: listed as a closed set.  They are never inferred from an exception message,
#: an input value or an arbitrary ``PROJECT_`` prefix; anything else stays
#: ``SETUP_PLAN_FAILED``.
_PROJECT_REGISTER_DELEGATED_CODES = frozenset((
    'PROJECT_INPUT_REQUIRED',   # draft builder: missing config field
    'PROJECT_IDENTITY_STALE',   # project_identity: mutation preflight
))


def _is_operation_refusal(error):
    """Return True only for a refusal type defined by an llmtool operation."""
    module = type(error).__module__
    return type(module) is str and module.startswith('llmtool.')


def _code_of(error, codes, module_codes=False):
    """Return one fixed refusal code, never a message or a value.

    An operation's own code is kept unchanged only when the exception is a
    refusal type defined by an llmtool operation and its code is one that
    operation declares (or one of the closed delegated codes supplied by the
    caller).  A trust refusal keeps its own fixed ``TRUST_`` code
    even though ``llmtool.trust`` declares those codes as plain literals.  Any
    other exception, and any other identifier (for example a value carried in
    from an input document or a file), becomes ``SETUP_PLAN_FAILED`` so no
    arbitrary text can reach a refusal.
    """
    code = getattr(error, 'code', None)
    if (not _is_operation_refusal(error) or type(code) is not str or
            not 1 <= len(code) <= 64 or not set(code) <= _CODE_CHARS):
        return SETUP_PLAN_FAILED
    if code in codes:
        return code
    if module_codes:
        if (type(error).__module__ == _TRUST_MODULE and
                code.startswith(_TRUST_CODE_PREFIX)):
            return code
        module = sys.modules.get(type(error).__module__)
        if module is not None and code in _declared_codes(module):
            return code
    return SETUP_PLAN_FAILED


def _sha256(text):
    return hashlib.sha256(text.encode('ascii')).hexdigest()


@dataclass(frozen=True)
class ReadinessPlan:
    """The readiness components, their overall state and their own digest."""

    components: tuple
    overall: str
    plan_digest: str


@dataclass(frozen=True)
class SetupStep:
    """One requested operation, reported by name with exactly one result.

    ``status`` is ``not-requested`` (no plan, digest or code), ``planned``
    (the operation's own plan and digest, no code) or ``refused`` (the
    operation's own code, no plan or digest).
    """

    name: str
    status: str
    plan: object | None = None
    plan_digest: str | None = None
    code: str | None = None

    def __post_init__(self):
        if self.status == STATUS_NOT_REQUESTED:
            valid = (self.plan is None and self.plan_digest is None and
                     self.code is None)
        elif self.status == STATUS_PLANNED:
            valid = (self.plan is not None and
                     type(self.plan_digest) is str and self.plan_digest and
                     self.code is None)
        elif self.status == STATUS_REFUSED:
            valid = (self.plan is None and self.plan_digest is None and
                     type(self.code) is str and self.code)
        else:
            valid = False
        if not valid:
            raise ValueError('invalid setup step result')


@dataclass(frozen=True)
class SetupPlan:
    """The ordered steps, whether the whole plan is appliable, and its digest."""

    steps: tuple
    appliable: bool
    plan_digest: str


def _not_requested(name):
    return SetupStep(name, STATUS_NOT_REQUESTED)


def _refused(name, code):
    return SetupStep(name, STATUS_REFUSED, code=code)


def _component_copy(component):
    if not isinstance(component, Mapping):
        raise TypeError('a readiness component must be a mapping')
    return dict(component)


def _readiness_plan(source):
    """Build the readiness plan from doctor components supplied by ``source``."""
    components = source() if callable(source) else source
    components = tuple(_component_copy(item) for item in components)
    required_failed = any(
        item.get('requiredness') == _REQUIRED and item.get('status') == _FAIL
        for item in components)
    overall = _NOT_READY if required_failed else _READY
    payload = json.dumps(
        {'operation': STEP_READINESS, 'format_version': PLAN_FORMAT_VERSION,
         'components': components},
        sort_keys=True, separators=(',', ':'), ensure_ascii=True, default=str)
    return ReadinessPlan(components, overall, _sha256(payload))


def _matches_ambient_context(home, env):
    """Return True when ``home`` and ``env`` are the context doctor reads.

    ``doctor.collect_doctor_components`` takes no context parameters: it reads
    ``Path.home()`` and the process environment (``PATH`` for executable
    lookup and the inherited environment of the GitHub CLI subprocess).
    Automatic readiness is therefore offered only when the caller supplies
    exactly that ambient context.  Any other context, or one that cannot be
    compared, gives a readiness refusal rather than a plan for a different
    context.
    """
    if not isinstance(env, Mapping):
        return False
    try:
        requested_home = os.path.normpath(os.fspath(home))
        ambient_home = os.path.normpath(os.fspath(Path.home()))
        supplied_env = dict(env)
        ambient_env = dict(os.environ)
    except Exception:
        return False
    return requested_home == ambient_home and supplied_env == ambient_env


def _readiness_step(source, *, context_matches=True):
    # A caller-supplied source is an explicit observation the caller binds to
    # the requested context.  Automatic doctor collection is ambient, so it is
    # used only when the supplied context matches what doctor will read.
    if not context_matches:
        return _refused(STEP_READINESS, SETUP_PLAN_FAILED)
    try:
        plan = _readiness_plan(source)
        return SetupStep(STEP_READINESS, STATUS_PLANNED, plan, plan.plan_digest)
    except Exception:
        # Readiness refusal is a component state, not a coded exception.  A
        # source that raises is an unexpected fault, so no code from it is
        # trusted or reported.
        return _refused(STEP_READINESS, SETUP_PLAN_FAILED)


def _user_config_step(input_bytes, env, home):
    try:
        plan = user_config_plan.build_user_config_plan(
            input_bytes, env=env, home=home)
        return SetupStep(STEP_USER_CONFIG, STATUS_PLANNED, plan,
                         plan.plan_digest)
    except Exception as error:
        return _refused(STEP_USER_CONFIG,
                        _code_of(error, user_config_plan.PASSTHROUGH_CODES))


def _project_request(request):
    """Return ``(key, config_path, options)`` from a registration request."""
    if isinstance(request, Mapping):
        options = dict(request)
        key = options.pop('key')
        config_path = options.pop('config_path', None)
        if config_path is None:
            config_path = options.pop('config', None)
        else:
            options.pop('config', None)
        return key, config_path, options
    if isinstance(request, (tuple, list)) and len(request) == 2:
        return request[0], request[1], {}
    raise ValueError('a project registration request is a mapping or a pair')


def _project_register_step(request, home):
    try:
        key, config_path, options = _project_request(request)
        plan = project_register_plan.build_register_plan(
            key, config_path, home=home, **options)
        return SetupStep(STEP_PROJECT_REGISTER, STATUS_PLANNED, plan,
                         plan.plan_digest)
    except Exception as error:
        return _refused(
            STEP_PROJECT_REGISTER,
            _code_of(
                error,
                _PROJECT_REGISTER_CODES | _PROJECT_REGISTER_DELEGATED_CODES,
                module_codes=True))


def _combined_digest(steps):
    """SHA-256 over the ordered names and their digests or refusal codes."""
    payload = {
        'command': COMMAND,
        'format_version': PLAN_FORMAT_VERSION,
        'steps': [
            {'name': step.name, 'plan_digest': step.plan_digest,
             'code': step.code}
            for step in steps
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True,
                         separators=(',', ':')).encode('ascii')
    return hashlib.sha256(encoded).hexdigest()


def build_setup_plan(*, home, env, readiness=None, user_config=None,
                     project_register=None):
    """Return the ordered setup plan, or a per-step refusal, writing nothing.

    ``readiness`` is ``True`` to use ``doctor.collect_doctor_components`` (only
    when ``home`` and ``env`` are the ambient context those checks read; any
    other context is refused), a callable returning the readiness component
    mappings, or such an iterable directly.  ``user_config`` is the input
    document bytes for ``user_config_plan.build_user_config_plan``.
    ``project_register`` is a mapping with ``key`` and ``config_path`` (any
    other keys are passed as keyword arguments to
    ``project_register_plan.build_register_plan``) or a ``(key, config_path)``
    pair.  Each argument is optional; omitting it reports that step as not
    requested.

    ``home`` is passed to the user-config and registration plans, and ``env``
    to the user-config plan.  Automatic readiness is the existing doctor
    collection, which reads ``Path.home()`` and the process environment; this
    module does not change that environment, so automatic readiness is used
    only when ``home`` and ``env`` are exactly that ambient context.  A
    different context, or one that cannot be compared, refuses the readiness
    step with ``SETUP_PLAN_FAILED``.  A caller-supplied readiness callable or
    iterable is an observation the caller binds to the requested context.  The
    result is appliable only when no requested step refused and no required
    readiness component failed.  Every requested step is reported, even when
    another one refused.
    """
    steps = []
    if readiness is None or readiness is False:
        steps.append(_not_requested(STEP_READINESS))
    elif readiness is True:
        steps.append(_readiness_step(
            doctor.collect_doctor_components,
            context_matches=_matches_ambient_context(home, env)))
    else:
        steps.append(_readiness_step(readiness))
    if user_config is None:
        steps.append(_not_requested(STEP_USER_CONFIG))
    else:
        steps.append(_user_config_step(user_config, env, home))
    if project_register is None:
        steps.append(_not_requested(STEP_PROJECT_REGISTER))
    else:
        steps.append(_project_register_step(project_register, home))

    readiness_ok = True
    for step in steps:
        if step.name == STEP_READINESS and step.status == STATUS_PLANNED:
            readiness_ok = step.plan.overall == _READY
            break
    appliable = (readiness_ok and
                 all(step.status != STATUS_REFUSED for step in steps))
    return SetupPlan(tuple(steps), appliable, _combined_digest(steps))


__all__ = [
    'COMMAND',
    'PLAN_FORMAT_VERSION',
    'ReadinessPlan',
    'SETUP_PLAN_FAILED',
    'STATUS_NOT_REQUESTED',
    'STATUS_PLANNED',
    'STATUS_REFUSED',
    'STEP_ORDER',
    'STEP_PROJECT_REGISTER',
    'STEP_READINESS',
    'STEP_USER_CONFIG',
    'SetupPlan',
    'SetupStep',
    'build_setup_plan',
]

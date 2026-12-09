"""Read-only setup plan: the existing plan forms composed in one order (#3094).

``build_setup_plan`` is the plan-first setup orchestrator, as a library.  It
adds no rule of its own: each step calls one existing operation and reports
that operation's own result unchanged.

Steps, always reported in this fixed order (``STEP_ORDER``):

1. ``user_config``: ``user_config_plan.build_user_config_plan`` on the input
   document bytes, with the supplied environment and home.
2. ``project_register``: ``project_register_plan.build_register_plan`` on a
   ``ProjectRegisterRequest`` (key, config file path and the optional
   injectable readers that function takes), with the supplied home.  Its
   process-starting defaults (the ``project_observers`` readers, the
   ``git check-ref-format`` check and ``trust.verify_repository``) would run
   a program, possibly one named by the input document, with the process
   environment and credentials, not the supplied ones.  So when the request
   does not supply one of them, the step refuses with this module's
   ``SETUP_PLAN_READERS_UNSCOPED`` at the point it would be used, instead of
   running it; the checks before that point keep their own codes.
3. ``readiness``: ``doctor.doctor_readiness`` for the supplied home and
   environment, the complete ``doctor --json`` result.

Each step has its name and exactly one of:

* ``not_requested``: its input was not given;
* ``planned``: the operation's own plan and its own digest (the user config
  and registration plan digests; for readiness, the SHA-256 of the compact,
  key-sorted JSON of the readiness result, which has no digest of its own);
* ``refused``: the operation's own refusal code, unchanged.  A code is passed
  on only when it is in that operation's public fixed set
  (``user_config_plan.PASSTHROUGH_CODES``,
  ``project_register_plan.REGISTER_PLAN_REFUSAL_CODES``); anything else is
  ``SETUP_PLAN_STEP_FAILED``.  No message, value or path is kept, so no value
  from an input document or an existing file can appear in a refusal.

One refused step never hides another: every requested step is run and
reported.  The whole plan is not appliable when any requested step refused or
when a requested readiness result does not establish readiness: its
``overall`` is not exactly ``'ready'`` (doctor's own complete decision, which
includes an unverified gh auth status, ``GH_AUTH_NOT_RUN``, for a supplied
home), or it has a ``required`` component whose status is ``FAIL``, or it is
malformed.  The readiness step itself stays ``planned`` with its report and
digest unchanged; only the plan's ``appliable`` reflects the gate.

Combined digest: SHA-256 over the compact, key-sorted JSON of the plan format
version and, per step in order, its name, its state and its digest (planned)
or its refusal code (refused).  It changes exactly when one of those changes.

Nothing is written: no file or directory is created (the per-user
configuration directory included), no process environment variable or
working directory is changed.  There is no apply, no command and no prompt
here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable, Optional

from . import doctor, project_register_plan, user_config_plan

PLAN_FORMAT_VERSION = 1

STEP_USER_CONFIG = 'user_config'
STEP_PROJECT_REGISTER = 'project_register'
STEP_READINESS = 'readiness'
STEP_ORDER = (STEP_USER_CONFIG, STEP_PROJECT_REGISTER, STEP_READINESS)

NOT_REQUESTED = 'not_requested'
PLANNED = 'planned'
REFUSED = 'refused'
STEP_STATES = frozenset((NOT_REQUESTED, PLANNED, REFUSED))

# Codes this module defines.
SETUP_PLAN_STEP_FAILED = 'SETUP_PLAN_STEP_FAILED'
SETUP_PLAN_INPUT_INVALID = 'SETUP_PLAN_INPUT_INVALID'
SETUP_PLAN_READERS_UNSCOPED = 'SETUP_PLAN_READERS_UNSCOPED'
OWN_CODES = frozenset((SETUP_PLAN_STEP_FAILED, SETUP_PLAN_INPUT_INVALID,
                       SETUP_PLAN_READERS_UNSCOPED))


class SetupPlanError(ValueError):
    """A refusal of the setup plan call itself: one fixed ``code``, no value."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ProjectRegisterRequest:
    """The inputs of ``project_register_plan.build_register_plan``.

    ``key`` and ``config_path`` are its positional inputs; every other field
    is its keyword argument of the same name (None keeps that function's
    default).
    """

    key: Optional[str]
    config_path: Any
    readers: Any = None
    load_legacy: Optional[Callable] = None
    verify_legacy_repository: Optional[Callable] = None
    permission_probes: Optional[Mapping] = None
    list_project_entries: Optional[Callable] = None
    stat_identity: Optional[Callable] = None
    check_ref_format: Optional[Callable] = None


@dataclass(frozen=True)
class SetupStep:
    """One step: its name, state and exactly one of plan+digest or code."""

    name: str
    state: str
    plan: Any = None
    digest: Optional[str] = None
    code: Optional[str] = None


@dataclass(frozen=True)
class SetupPlan:
    """The ordered steps, whether the plan may be applied, and its digest."""

    steps: tuple
    appliable: bool
    plan_digest: str

    def step(self, name):
        for item in self.steps:
            if item.name == name:
                return item
        raise KeyError(name)


def _sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True,
                      separators=(',', ':')).encode('ascii')


def _not_requested(name):
    return SetupStep(name, NOT_REQUESTED)


def _refused(name, error, codes):
    """The operation's own code when it is in its fixed set, else ours."""
    code = getattr(error, 'code', None)
    if type(code) is not str or code not in codes:
        code = SETUP_PLAN_STEP_FAILED
    return SetupStep(name, REFUSED, code=code)


def _planned(name, plan, digest):
    if type(digest) is not str or not digest:
        return SetupStep(name, REFUSED, code=SETUP_PLAN_STEP_FAILED)
    return SetupStep(name, PLANNED, plan=plan, digest=digest)


def _user_config_step(input_bytes, env, home):
    if input_bytes is None:
        return _not_requested(STEP_USER_CONFIG)
    try:
        plan = user_config_plan.build_user_config_plan(
            input_bytes, env=env, home=os.fspath(home))
    except Exception as error:
        return _refused(STEP_USER_CONFIG, error,
                        user_config_plan.PASSTHROUGH_CODES)
    return _planned(STEP_USER_CONFIG, plan, getattr(plan, 'plan_digest', None))


class _UnscopedReaders(Exception):
    """Raised when a default observer reader would be made (internal)."""


class _UnscopedDefaults:
    """Stand-ins for every process-starting default of ``build_register_plan``.

    Security findings F1 (v92) and F1 (v93).  These defaults of
    ``build_register_plan`` start a program with the process environment, not
    the supplied one, and the program can be named by the input document
    (``tools.git``):

    * the observer readers (``project_observers``), which also use the
      process GitHub credentials;
    * ``check_ref_format`` (``git check-ref-format --branch``), which runs
      before any observation;
    * ``verify_legacy_repository`` (``trust.verify_repository``), which runs
      Git in the legacy root.

    They cannot be bound to the supplied scope here, so when the request does
    not supply one, its stand-in refuses: no program is started and the step
    is refused with ``SETUP_PLAN_READERS_UNSCOPED``.  The checks that run
    before (key, config file, registry, trust schema) still give their own
    codes.  One instance is made per call, so concurrent calls never share
    the ``used`` mark.
    """

    def __init__(self):
        self.used = False

    def _refuse(self, *_args, **_kwargs):
        self.used = True
        raise _UnscopedReaders()

    make_git_reader = _refuse
    make_origin_urls_reader = _refuse
    make_repository_reader = _refuse
    make_github_user_reader = _refuse
    verify_legacy_repository = _refuse

    def check_ref_format(self, _branch, _project):
        # build_register_plan turns any reader exception into its own schema
        # refusal, so the stand-in records the refusal and declines; the step
        # then reports SETUP_PLAN_READERS_UNSCOPED.  Nothing is executed.
        self.used = True
        return False


def _project_register_step(request, home):
    if request is None:
        return _not_requested(STEP_PROJECT_REGISTER)
    if not isinstance(request, ProjectRegisterRequest):
        return SetupStep(STEP_PROJECT_REGISTER, REFUSED,
                         code=SETUP_PLAN_INPUT_INVALID)
    unscoped = _UnscopedDefaults()
    readers = unscoped if request.readers is None else request.readers
    check_ref_format = (unscoped.check_ref_format
                        if request.check_ref_format is None
                        else request.check_ref_format)
    verify_legacy_repository = (unscoped.verify_legacy_repository
                                if request.verify_legacy_repository is None
                                else request.verify_legacy_repository)
    try:
        # The home is passed as a string, exactly as ``project register``
        # passes it: the trust checks accept only a normalized absolute
        # ``str`` home and refuse anything else with TRUST_HOME_INVALID.
        plan = project_register_plan.build_register_plan(
            request.key, request.config_path, home=os.fspath(home),
            readers=readers,
            load_legacy=request.load_legacy,
            verify_legacy_repository=verify_legacy_repository,
            permission_probes=request.permission_probes,
            list_project_entries=request.list_project_entries,
            stat_identity=request.stat_identity,
            check_ref_format=check_ref_format)
    except Exception as error:
        if unscoped.used or isinstance(error, _UnscopedReaders):
            return SetupStep(STEP_PROJECT_REGISTER, REFUSED,
                             code=SETUP_PLAN_READERS_UNSCOPED)
        return _refused(STEP_PROJECT_REGISTER, error,
                        project_register_plan.REGISTER_PLAN_REFUSAL_CODES)
    if unscoped.used:
        # A stand-in was consulted but the plan still completed: fail closed.
        return SetupStep(STEP_PROJECT_REGISTER, REFUSED,
                         code=SETUP_PLAN_READERS_UNSCOPED)
    return _planned(STEP_PROJECT_REGISTER, plan,
                    getattr(plan, 'plan_digest', None))


def readiness_digest(report):
    """SHA-256 of the compact, key-sorted JSON of one readiness result."""
    return _sha256(_canonical(report))


def _readiness_step(requested, env, home):
    if not requested:
        return _not_requested(STEP_READINESS)
    try:
        report = doctor.doctor_readiness(home=home, environ=env)
        digest = readiness_digest(report)
    except Exception as error:
        # doctor_readiness has no public refusal codes; nothing is passed on.
        return _refused(STEP_READINESS, error, frozenset())
    return _planned(STEP_READINESS, report, digest)


def readiness_blocks(report):
    """True unless the readiness result establishes readiness (fail closed).

    Security finding F1 (v94).  It blocks when ``overall`` is missing or is
    not exactly ``'ready'`` (so doctor's own not-ready decision, including an
    unverified gh auth status for a supplied home, is never discarded), when
    a ``required`` component has status ``FAIL``, or when the result is
    malformed.
    """
    try:
        if report.get('overall') != 'ready':
            return True
        return any(item['requiredness'] == 'required' and item['status'] == 'FAIL'
                   for item in report['components'])
    except (AttributeError, KeyError, TypeError):
        return True


def combined_digest(steps):
    """SHA-256 over the plan format version and, per ordered step, its name,
    state and digest (planned) or refusal code (refused)."""
    payload = {
        'format_version': PLAN_FORMAT_VERSION,
        'steps': [
            {'name': item.name, 'state': item.state,
             'digest': item.digest, 'code': item.code}
            for item in steps
        ],
    }
    return _sha256(_canonical(payload))


def build_setup_plan(*, home, env, user_config_input=None,
                     project_register=None, readiness=False):
    """Return the read-only setup plan for the requested operations.

    ``home`` is the absolute home path and ``env`` the environment mapping;
    every step receives these (a private copy of ``env``), never the process
    values.  ``user_config_input`` (bytes), ``project_register`` (a
    ``ProjectRegisterRequest``) and ``readiness`` (True) each request one
    step; a step not requested is reported ``not_requested``.

    Raises ``SetupPlanError(SETUP_PLAN_INPUT_INVALID)`` only when ``home`` is
    not an absolute path, ``env`` is not a mapping or ``readiness`` is not a
    bool.  Every step refusal is reported in its step, never raised.
    """
    if (not isinstance(home, (str, os.PathLike)) or
            not os.path.isabs(os.fspath(home)) or
            not isinstance(env, Mapping) or type(readiness) is not bool):
        raise SetupPlanError(SETUP_PLAN_INPUT_INVALID)
    home = Path(os.fspath(home))
    env = dict(env)
    steps = (
        _user_config_step(user_config_input, dict(env), home),
        _project_register_step(project_register, home),
        _readiness_step(readiness, dict(env), home),
    )
    blocked = any(item.state == REFUSED for item in steps)
    readiness_step = steps[2]
    if readiness_step.state == PLANNED and readiness_blocks(readiness_step.plan):
        blocked = True
    return SetupPlan(steps, not blocked, combined_digest(steps))


__all__ = [
    'NOT_REQUESTED',
    'OWN_CODES',
    'PLANNED',
    'PLAN_FORMAT_VERSION',
    'ProjectRegisterRequest',
    'REFUSED',
    'SETUP_PLAN_INPUT_INVALID',
    'SETUP_PLAN_READERS_UNSCOPED',
    'SETUP_PLAN_STEP_FAILED',
    'STEP_ORDER',
    'STEP_PROJECT_REGISTER',
    'STEP_READINESS',
    'STEP_USER_CONFIG',
    'SetupPlan',
    'SetupPlanError',
    'SetupStep',
    'build_setup_plan',
    'combined_digest',
    'readiness_blocks',
    'readiness_digest',
]

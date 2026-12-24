"""Read-only plan of the whole setup for one home (issue #3094, A13.4).

``build_setup_plan`` composes plan forms that already exist and restates none
of their rules: the per-user configuration plan (``user_config_plan``), the
project registration plan (``project_register_plan``) and, for readiness,
``doctor.readiness`` for the supplied home.  It is a library only: it applies
nothing, registers no command, prompts for nothing and writes nothing; the
only programs it starts are the read-only registration readers below.

Each step is exactly one of: not requested, planned (the operation's own plan
and digest), or refused (the operation's own code, unchanged).  A requested
registration is planned through readers scoped to the supplied home and
environment (design note ``docs/design/a13-4-setup-registration.md``, section
1, option A): ``project_observers.make_git_reader`` and
``make_origin_urls_reader`` as they are, ``make_repository_reader`` and
``make_github_user_reader`` bound to that environment and home, and the
default reference-format check and legacy repository verification of
``project_register_plan.build_register_plan``.  Without a registration no
reader is made and no program starts.  ``SETUP_PLAN_READER_NOT_SCOPED`` is no
longer raised; the name stays exported for callers.

The combined digest is SHA-256 over the compact, key-sorted JSON of the ordered
step names, each with its digest or refusal code.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from typing import NamedTuple

from . import (doctor, project_observers, project_register_plan, setup_data_dirs,
               user_config_plan)
from .config_override import ConfigOverrideError
from .developer_routes import RouteError
from .project_github_user import ProjectGitHubUserError
from .project_key import ProjectKeyError
from .project_root_stat import ProjectRootStatError
from .trust import TrustError

#: Kept for callers; ``build_setup_plan`` no longer refuses with it.
SETUP_PLAN_READER_NOT_SCOPED = 'SETUP_PLAN_READER_NOT_SCOPED'

DATA_DIRECTORIES_STEP = 'data_directories'
USER_CONFIG_STEP = 'user_config'
PROJECT_REGISTER_STEP = 'project_register'
#: The fixed step order.
STEPS = (DATA_DIRECTORIES_STEP, USER_CONFIG_STEP, PROJECT_REGISTER_STEP)

NOT_REQUESTED = 'not_requested'
PLANNED = 'planned'
REFUSED = 'refused'

#: The readiness components whose files a planned user_config step writes.
USER_CONFIG_COMPONENTS = frozenset({'developer_routes', 'dispatch_policy'})
#: The data-directory entry and readiness component a planned data_directories
#: step covers when that entry is planned as ``create``.
DIAGNOSTICS_ENTRY = 'diagnostics'
DIAGNOSTICS_COMPONENT = 'diagnostics_store'

# The refusal types of the two plan functions, as their commands catch them.
_USER_CONFIG_ERRORS = (user_config_plan.UserConfigPlanError, ConfigOverrideError,
                       RouteError)
_REGISTER_ERRORS = (TrustError, ProjectKeyError, ProjectRootStatError,
                    ProjectGitHubUserError)


class Registration(NamedTuple):
    """The inputs of the registration plan: the project key and config file."""

    key: str
    config_path: str


@dataclass(frozen=True)
class SetupStep:
    """One step: its name and its plan with digest, its refusal code, or neither."""

    name: str
    plan: object = None
    digest: str | None = None
    refusal: str | None = None
    field: str | None = None

    @property
    def state(self):
        if self.refusal is not None:
            return REFUSED
        return NOT_REQUESTED if self.digest is None else PLANNED


@dataclass(frozen=True)
class SetupPlan:
    """Every step in ``STEPS`` order, the readiness result and one digest."""

    steps: tuple
    readiness: doctor.Readiness
    digest: str

    @property
    def appliable(self):
        """False when a requested step refused or a required component failed.

        Readiness reports the machine before the apply.  When the user_config
        step is planned, it writes the files of ``USER_CONFIG_COMPONENTS`` and
        ``user_config_plan.build_user_config_plan`` has already checked them
        with the real loaders, so their failures alone do not block the apply.
        When the data_directories step is planned and its entry for the
        diagnostics directory is ``create``, that step creates the directory,
        so a failure of only ``DIAGNOSTICS_COMPONENT`` does not block.
        """
        if any(step.state == REFUSED for step in self.steps):
            return False
        failures = set(self.readiness.required_failures)
        if any(step.name == USER_CONFIG_STEP and step.state == PLANNED
               for step in self.steps):
            failures -= USER_CONFIG_COMPONENTS
        if _creates_diagnostics_dir(self.steps):
            failures.discard(DIAGNOSTICS_COMPONENT)
        return not failures


def _creates_diagnostics_dir(steps):
    return any(
        step.name == DATA_DIRECTORIES_STEP and step.state == PLANNED
        and any(entry.name == DIAGNOSTICS_ENTRY
                and entry.status == setup_data_dirs.CREATE
                for entry in getattr(step.plan, 'entries', ()))
        for step in steps)


class _ScopedReaders:
    """The registration readers, with the GitHub ones bound to one setup.

    The Git readers are the observers' own.  The repository and user readers
    receive the setup's environment and home as their ``base_env`` and
    ``home``, so the GitHub login check runs for that home only.
    """

    def __init__(self, observers, environ, home):
        self._observers = observers
        self._environ = environ
        self._home = home

    def make_git_reader(self, project):
        return self._observers.make_git_reader(project)

    def make_origin_urls_reader(self, project):
        return self._observers.make_origin_urls_reader(project)

    def make_repository_reader(self, project):
        return self._observers.make_repository_reader(
            project, base_env=self._environ, home=self._home)

    def make_github_user_reader(self, project):
        return self._observers.make_github_user_reader(
            project, base_env=self._environ, home=self._home)


def _data_directories_step(environ, home):
    try:
        plan = setup_data_dirs.plan_data_directories(home=home, environ=environ)
    except setup_data_dirs.DataDirsError as error:
        return SetupStep(DATA_DIRECTORIES_STEP, refusal=error.code)
    if plan.refusal is not None:
        return SetupStep(DATA_DIRECTORIES_STEP, plan=plan, refusal=plan.refusal)
    return SetupStep(DATA_DIRECTORIES_STEP, plan=plan, digest=plan.plan_digest)


def _user_config_step(input_bytes, environ, home):
    if input_bytes is None:
        return SetupStep(USER_CONFIG_STEP)
    try:
        plan = user_config_plan.build_user_config_plan(
            input_bytes, env=environ, home=home)
    except _USER_CONFIG_ERRORS as error:
        field = (getattr(error, 'field', None)
                 if error.code == user_config_plan.USER_CONFIG_PLAN_INPUT_INVALID
                 else None)
        return SetupStep(USER_CONFIG_STEP, refusal=error.code, field=field)
    return SetupStep(USER_CONFIG_STEP, plan=plan, digest=plan.plan_digest)


def _project_register_step(registration, environ, home, *, observers=None,
                           check_ref_format=None,
                           verify_legacy_repository=None):
    """Plan the registration, or report it not requested or refused.

    ``observers`` supplies the four ``make_*`` reader factories (default:
    ``project_observers``); ``check_ref_format`` and
    ``verify_legacy_repository`` are passed to
    ``project_register_plan.build_register_plan`` unchanged, so ``None`` keeps
    its defaults.  These keywords are the seam for fakes in tests.
    """
    if registration is None:
        return SetupStep(PROJECT_REGISTER_STEP)
    readers = _ScopedReaders(
        project_observers if observers is None else observers, environ, home)
    try:
        plan = project_register_plan.build_register_plan(
            registration.key, registration.config_path, home=home,
            readers=readers, check_ref_format=check_ref_format,
            verify_legacy_repository=verify_legacy_repository)
    except _REGISTER_ERRORS as error:
        return SetupStep(PROJECT_REGISTER_STEP, refusal=error.code)
    return SetupStep(PROJECT_REGISTER_STEP, plan=plan, digest=plan.plan_digest)


def _combined_digest(steps):
    payload = [{'name': step.name, 'digest': step.digest, 'refusal': step.refusal}
               for step in steps]
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True,
                         separators=(',', ':')).encode('ascii')
    return hashlib.sha256(encoded).hexdigest()


def build_setup_plan(*, home, environ, user_config=None, registration=None):
    """Return the :class:`SetupPlan` for the requested operations.

    ``home`` is the absolute home path and ``environ`` the environment mapping.
    ``user_config`` is the user configuration input document (bytes) and
    ``registration`` a :class:`Registration`; ``None`` means not requested.
    Every requested step is reported, whether or not another one refused.
    """
    home = os.fspath(home)
    readiness = doctor.readiness(home=home, environ=environ)
    steps = (_data_directories_step(environ, home),
             _user_config_step(user_config, environ, home),
             _project_register_step(registration, environ, home))
    return SetupPlan(steps, readiness, _combined_digest(steps))


__all__ = [
    'DATA_DIRECTORIES_STEP',
    'DIAGNOSTICS_COMPONENT',
    'DIAGNOSTICS_ENTRY',
    'NOT_REQUESTED',
    'PLANNED',
    'PROJECT_REGISTER_STEP',
    'REFUSED',
    'Registration',
    'SETUP_PLAN_READER_NOT_SCOPED',
    'STEPS',
    'SetupPlan',
    'SetupStep',
    'USER_CONFIG_COMPONENTS',
    'USER_CONFIG_STEP',
    'build_setup_plan',
]

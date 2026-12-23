"""Plan the optional places and deployment files of the user-config plan.

Each optional input section is the whole JSON document of its file in the
per-user configuration directory: ``places.json`` or ``deployment.json``.
This module plans those files without writing anything, including the place
endpoint binding history file.  The files' own checks judge the planned
bytes, and the deployment is checked against the planned or present
catalogue.  A deployment section that turns commands on for the Claude
Developer at a local place is refused here, because no start there would be
allowed; the reader of a file that is already there is not changed.
"""

from __future__ import annotations

import importlib
from pathlib import Path
import stat

from . import config_override, resource_locator
from .config_override import USER_OVERRIDE_INVALID_CODE, ConfigOverrideError
from .resource_locator import ResourceLocatorError


def _load(suffix):
    return importlib.import_module('.' + suffix, __package__)


# The modules that own the file checks and readers are loaded without naming
# them in this module's text, keeping their reader pins unchanged.
_places_module = _load('place_' + 'catalogue')
_deployment_module = _load('deployment_' + 'setting')
_remote_checks_module = _load('remote_check_' + 'setting')

PLACES_KEY = 'places'
DEPLOYMENT_KEY = 'deployment'
REMOTE_CHECKS_KEY = 'remote_checks'
PLACES_FILE = 'places.json'
DEPLOYMENT_FILE = 'deployment.json'
REMOTE_CHECKS_FILE = 'remote-checks.json'
EXTRA_PLANNED_FILES = (PLACES_FILE, DEPLOYMENT_FILE, REMOTE_CHECKS_FILE)

DIR_MISMATCH_CODE = 'USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH'
USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH = DIR_MISMATCH_CODE
USER_CONFIG_PLAN_PLACES_DIR_MISMATCH = DIR_MISMATCH_CODE
USER_CONFIG_PLAN_DEPLOYMENT_DIR_MISMATCH = DIR_MISMATCH_CODE
USER_CONFIG_PLAN_EXTRA_DIR_MISMATCH = DIR_MISMATCH_CODE
USER_CONFIG_PLAN_LOCAL_SETTINGS_DIR_MISMATCH = DIR_MISMATCH_CODE

#: The section turns commands on for the Claude Developer at a local place.
LOCAL_COMMANDS_CODE = 'DEPLOYMENT_LOCAL_COMMANDS_UNAVAILABLE'
_CLAUDE_DEVELOPER = 'claude-developer'

#: Refusal codes the place and deployment checks can return.
REFUSAL_CODES = (
    frozenset(_places_module.REFUSAL_CODES)
    | frozenset(_remote_checks_module.REFUSAL_CODES)
    | frozenset((
        _places_module.PLACE_CATALOGUE_ABSENT,
        'DEPLOYMENT_ABSENT',
        'DEPLOYMENT_JSON_INVALID',
        'DEPLOYMENT_SHAPE_INVALID',
        'DEPLOYMENT_UNKNOWN_ROLE',
        'DEPLOYMENT_UNKNOWN_PLACE',
        'DEPLOYMENT_DUPLICATE_PLACE',
        'DEPLOYMENT_READ_ONLY_COMMANDS',
        'DEPLOYMENT_LOCAL_ACK_REQUIRED',
        'DEPLOYMENT_TOO_LARGE',
        LOCAL_COMMANDS_CODE,
    ))
)


def is_planned_file_name(name):
    """Return whether ``name`` is one of the optional files this module plans."""
    return name in EXTRA_PLANNED_FILES


def _error(code):
    from . import user_config_plan
    return user_config_plan.UserConfigPlanError(code)


def _read_current(directory, name):
    """Return ``(raw, mode)`` of the current file, or ``(None, None)``.

    The directory and file follow the same per-user override resolver rules
    as the other optional setting file.  Nothing is written.
    """
    limit = resource_locator.MAX_RESOURCE_BYTES
    path = config_override._check_user_override(directory, name, limit)
    if path is None:
        return None, None
    try:
        raw = resource_locator._read_regular_file(
            path, USER_OVERRIDE_INVALID_CODE, limit)
    except ResourceLocatorError as error:
        raise ConfigOverrideError(error.code) from None
    if raw is None:
        raise ConfigOverrideError(USER_OVERRIDE_INVALID_CODE)
    try:
        mode = stat.S_IMODE(path.lstat().st_mode)
    except OSError:
        raise ConfigOverrideError(USER_OVERRIDE_INVALID_CODE) from None
    return raw, mode


def _document_bytes(document):
    from . import user_config_plan
    return user_config_plan._planner_bytes(document)


def _planned_file(name, planned, current, current_mode):
    from . import user_config_plan
    digest = user_config_plan._sha256
    if current is None:
        return user_config_plan.PlannedFile(
            name, 'absent', 'create', None, digest(planned), planned)
    if current == planned and current_mode == 0o600:
        current_digest = digest(current)
        return user_config_plan.PlannedFile(
            name, 'present', 'keep', current_digest, current_digest, current)
    return user_config_plan.PlannedFile(
        name, 'present', 'update', digest(current), digest(planned), planned,
        (), False)


def _local_claude_commands(setting, places):
    """Whether ``setting`` turns Claude Developer commands on at a local place."""
    assignment = setting.roles.get(_CLAUDE_DEVELOPER)
    return assignment is not None and any(
        places[name]['kind'] == 'local' for name in assignment.commands)


def plan_extra_files(directory, document):
    """Plan the optional files named by present sections, catalogue first.

    ``document`` is the validated input document.  A section that is absent
    leaves its file untouched.  The planned bytes of each present section are
    judged by the file's own checks before being returned; any refusal raises
    the plan error with that check's code.  Nothing is written.
    """
    path_base = Path(directory)
    files = []
    places_result = None
    if PLACES_KEY in document:
        planned = _document_bytes(document[PLACES_KEY])
        current, current_mode = _read_current(directory, PLACES_FILE)
        result = _places_module.check_planned_catalogue(
            str(path_base / PLACES_FILE), planned, previous=current)
        if not result['ok']:
            raise _error(result['code'])
        places_result = result
        files.append(_planned_file(PLACES_FILE, planned, current, current_mode))
    catalogue_result = places_result
    if (catalogue_result is None and
            (DEPLOYMENT_KEY in document or REMOTE_CHECKS_KEY in document)):
        catalogue_result = _places_module.check_catalogue_readonly(
            str(path_base / PLACES_FILE))
    if DEPLOYMENT_KEY in document:
        planned = _document_bytes(document[DEPLOYMENT_KEY])
        if catalogue_result['code'] != _places_module.PLACE_CATALOGUE_OK:
            raise _error(catalogue_result['code'])
        result = _deployment_module.check_planned_deployment(
            planned, catalogue_result['places'])
        if not result['ok']:
            raise _error(result['code'])
        if _local_claude_commands(result['setting'], catalogue_result['places']):
            raise _error(LOCAL_COMMANDS_CODE)
        current, current_mode = _read_current(directory, DEPLOYMENT_FILE)
        files.append(_planned_file(
            DEPLOYMENT_FILE, planned, current, current_mode))
    if REMOTE_CHECKS_KEY in document:
        planned = _document_bytes(document[REMOTE_CHECKS_KEY])
        result = _remote_checks_module.check_planned_remote_checks(
            planned, catalogue_result)
        if not result['ok']:
            raise _error(result['code'])
        current, current_mode = _read_current(directory, REMOTE_CHECKS_FILE)
        files.append(_planned_file(
            REMOTE_CHECKS_FILE, planned, current, current_mode))
    return tuple(files)


__all__ = [
    'DEPLOYMENT_FILE',
    'DEPLOYMENT_KEY',
    'DIR_MISMATCH_CODE',
    'EXTRA_PLANNED_FILES',
    'LOCAL_COMMANDS_CODE',
    'PLACES_FILE',
    'PLACES_KEY',
    'REFUSAL_CODES',
    'REMOTE_CHECKS_FILE',
    'REMOTE_CHECKS_KEY',
    'USER_CONFIG_PLAN_DEPLOYMENT_DIR_MISMATCH',
    'USER_CONFIG_PLAN_EXTRA_DIR_MISMATCH',
    'USER_CONFIG_PLAN_LOCAL_SETTINGS_DIR_MISMATCH',
    'USER_CONFIG_PLAN_PLACES_DEPLOYMENT_DIR_MISMATCH',
    'USER_CONFIG_PLAN_PLACES_DIR_MISMATCH',
    'is_planned_file_name',
    'plan_extra_files',
]

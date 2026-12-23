"""Plan the optional Codex Developer section of the user-config plan.

The Codex Developer takes its model and effort from ``config.yaml`` in the
per-user configuration directory.  When the input has the section and that
file is absent, the plan creates it with only the profile the Codex Developer
reads.  A present ``config.yaml`` is never changed: it is kept when its Codex
Developer already gives the asked model and effort, and otherwise the plan
refuses with ``USER_CONFIG_PLAN_CODEX_ENTRY_BY_HAND``.

The readers and checks of ``config``, ``role_config``, ``developer_routes``
and ``codex_direct_developer`` judge the content, in the order
``task_submission_cli._codex_developer_profile`` uses them.  Those readers
need a regular file, so the planned bytes (never a user's file) go through an
unnamed temporary file; nothing is written in the configuration directory.
"""

from __future__ import annotations

import copy
from pathlib import Path
import tempfile

from . import codex_direct_developer, config, config_override, resource_locator, role_config
from .config_override import USER_OVERRIDE_INVALID_CODE, ConfigOverrideError
from .developer_routes import model_family
from .errors import LLMToolError
from .providers import client_type
from .resource_locator import ResourceLocatorError

CODEX_KEY = 'codex_developer'
CODEX_FILE = 'config.yaml'
#: The profile and role name the Codex Developer reads in ``config.yaml``.
PROFILE_NAME = 'codex-developer'

CODEX_ENTRY_BY_HAND_CODE = 'USER_CONFIG_PLAN_CODEX_ENTRY_BY_HAND'
CODEX_ENTRY_BY_HAND_TEXT = (
    'config.yaml is present and is not changed by setup; make its Codex '
    'Developer entry by hand as the install guide shows')

_LABEL = 'user config'
_PROVIDER_TYPE = 'codex-cli'
_FAMILY = 'codex'


def _by_hand():
    from . import user_config_plan
    return user_config_plan.UserConfigPlanError(
        CODEX_ENTRY_BY_HAND_CODE, CODEX_ENTRY_BY_HAND_TEXT)


def _codex_settings(user):
    """Return the ``(model, effort)`` the Codex Developer takes from ``user``.

    ``user`` is a mapping read by ``config._read_yaml``.  Anything the real
    checks refuse raises ``LLMToolError``.  One-shot environment overrides are
    not part of the file and are not read.
    """
    loaded = copy.deepcopy(config.DEFAULTS)
    config._apply_user(loaded, user)
    if PROFILE_NAME not in user.get('providers', {}):
        raise LLMToolError('the Codex Developer profile is not defined')
    loaded['active_provider'] = PROFILE_NAME
    config._validate(loaded)
    provider = config.selected_provider(loaded)
    client_type(provider['type']).validate_ready(provider)

    accounts, roles = role_config.validate_role_config(user)
    role = roles.get(PROFILE_NAME, {})
    role_provider = role.get('provider')
    if role.get('account') is not None:
        account = accounts[role['account']]
        role_config._validate_account_dir(account['config_dir'])
        role_provider = account['kind']
    if (provider['type'] != _PROVIDER_TYPE or
            role_provider not in (None, role_config.ROLE_PROVIDERS[PROFILE_NAME])):
        raise LLMToolError('the Codex Developer profile has another provider')
    model = role.get('model') or provider['model']
    effort = (role.get('effort') or
              provider['provider_options'].get('reasoning_effort', 'high'))
    codex_direct_developer.validate_profile(model, effort)
    if model_family(model) != _FAMILY:
        raise LLMToolError('the Codex Developer model is of another family')
    return model, effort


def _planned_bytes(model, effort):
    document = {'providers': {PROFILE_NAME: {
        'type': _PROVIDER_TYPE,
        'model': model,
        'provider_options': {'reasoning_effort': effort},
    }}}
    return config.yaml_module().safe_dump(
        document, sort_keys=False).encode('utf-8')


def _read_planned(raw):
    """Read exactly ``raw`` with the real YAML reader of ``config``."""
    with tempfile.TemporaryFile() as stream:
        stream.write(raw)
        stream.flush()
        # Where /dev/fd shares the file offset, the reader starts here.
        stream.seek(0)
        return config._read_yaml(Path('/dev/fd') / str(stream.fileno()), _LABEL)


def _current_bytes(directory):
    """Return the bytes of the present file, or ``None`` when absent."""
    limit = config.CONFIG_LIMIT
    path = config_override._check_user_override(directory, CODEX_FILE, limit)
    if path is None:
        return None
    raw = resource_locator._read_regular_file(
        path, USER_OVERRIDE_INVALID_CODE, limit)
    if raw is None:
        raise ConfigOverrideError(USER_OVERRIDE_INVALID_CODE)
    return raw


def plan_codex_file(directory, section):
    """Plan ``config.yaml`` for the validated input ``section``.

    A model or effort the real checks refuse gives the plan's fixed input
    refusal.  Nothing is written in ``directory``.
    """
    from . import user_config_plan
    asked = (section['model'], section['effort'])
    planned = _planned_bytes(*asked)
    try:
        accepted = _codex_settings(_read_planned(planned)) == asked
    except LLMToolError:
        accepted = False
    if not accepted:
        raise user_config_plan._input_invalid()

    digest = user_config_plan._sha256
    try:
        current = _current_bytes(directory)
        if current is None:
            return user_config_plan.PlannedFile(
                CODEX_FILE, 'absent', 'create', None, digest(planned), planned)
        # The user's file is read in place, never copied; the second read
        # shows that the judged content is the content in the digest.
        given = _codex_settings(
            config._read_yaml(Path(directory) / CODEX_FILE, _LABEL))
        same = given == asked and _current_bytes(directory) == current
    except (LLMToolError, ResourceLocatorError):
        same = False
    if not same:
        raise _by_hand()
    current_digest = digest(current)
    return user_config_plan.PlannedFile(
        CODEX_FILE, 'present', 'keep', current_digest, current_digest, current)


__all__ = [
    'CODEX_ENTRY_BY_HAND_CODE',
    'CODEX_ENTRY_BY_HAND_TEXT',
    'CODEX_FILE',
    'CODEX_KEY',
    'PROFILE_NAME',
    'plan_codex_file',
]

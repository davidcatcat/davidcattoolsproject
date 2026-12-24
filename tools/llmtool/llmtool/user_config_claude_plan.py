"""Plan the optional Claude account section of the user-config plan.

The section names a ``claude`` account folder and the Claude roles that point
to it.  When ``config.yaml`` is absent the shared planner puts one account of
the kind ``claude`` and the named roles into the file.  A present
``config.yaml`` is never changed: it is kept when every named role already
names an account of the kind ``claude`` with this folder, and otherwise the
plan refuses with ``USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND``.

The real YAML reader of ``config`` and ``role_config`` judge the folder and
the content; setup neither creates nor reads inside the folder.
"""

from __future__ import annotations

from . import role_config
from .errors import LLMToolError

CLAUDE_KEY = 'claude_account'
CLAUDE_FILE = 'config.yaml'
ACCOUNT_NAME = 'claude'
ACCOUNT_KIND = 'claude'
#: The three Claude roles ``role_config`` knows.
CLAUDE_ROLES = tuple(
    name for name, provider in role_config.ROLE_PROVIDERS.items()
    if provider == ACCOUNT_KIND)

CLAUDE_ENTRY_BY_HAND_CODE = 'USER_CONFIG_PLAN_CLAUDE_ENTRY_BY_HAND'
CLAUDE_ENTRY_BY_HAND_TEXT = (
    'config.yaml is present and is not changed by setup; make its Claude '
    'account entry by hand as the install guide shows')


def _input_invalid(field=None):
    from . import user_config_plan
    return user_config_plan._input_invalid(field)


def check_section(section):
    """Validate the input section, including the real account-folder check."""
    if type(section) is not dict or set(section) - {'config_dir', 'roles'}:
        raise _input_invalid(CLAUDE_KEY)
    if 'config_dir' not in section:
        raise _input_invalid(CLAUDE_KEY + '.config_dir')
    if 'roles' not in section:
        raise _input_invalid(CLAUDE_KEY + '.roles')
    config_dir = section['config_dir']
    roles = section['roles']
    if type(config_dir) is not str:
        raise _input_invalid(CLAUDE_KEY + '.config_dir')
    if type(roles) is not list or not roles:
        raise _input_invalid(CLAUDE_KEY + '.roles')
    seen = set()
    for role in roles:
        if type(role) is not str or role not in CLAUDE_ROLES or role in seen:
            raise _input_invalid(CLAUDE_KEY + '.roles')
        seen.add(role)
    try:
        role_config._validate_account_dir(config_dir)
    except LLMToolError:
        raise _input_invalid(CLAUDE_KEY + '.config_dir') from None
    return section


def planned_document(section):
    """Return the accounts and roles parts ``config.yaml`` needs."""
    return {
        'accounts': {
            ACCOUNT_NAME: {
                'kind': ACCOUNT_KIND,
                'config_dir': section['config_dir'],
            },
        },
        'roles': {
            role: {'account': ACCOUNT_NAME}
            for role in section['roles']
        },
    }


def matches(user, section):
    """Return whether ``user`` already gives every named role this account."""
    accounts, roles = role_config.validate_role_config(user)
    for name in section['roles']:
        entry = roles.get(name)
        if type(entry) is not dict or 'account' not in entry:
            return False
        account = accounts.get(entry['account'])
        if type(account) is not dict or account.get('kind') != ACCOUNT_KIND:
            return False
        config_dir = role_config._validate_account_dir(account.get('config_dir'))
        if config_dir != section['config_dir']:
            return False
    return True


__all__ = [
    'ACCOUNT_KIND',
    'ACCOUNT_NAME',
    'CLAUDE_ENTRY_BY_HAND_CODE',
    'CLAUDE_ENTRY_BY_HAND_TEXT',
    'CLAUDE_FILE',
    'CLAUDE_KEY',
    'CLAUDE_ROLES',
    'check_section',
    'matches',
    'planned_document',
]

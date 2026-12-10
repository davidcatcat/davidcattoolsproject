"""Which of llmtool's worktree operations TreeGuard does (issue #3989).

The user's choice is one small JSON setting, handed to this module as
text rather than read from a file::

    {"schema_version": 1,
     "operations": ["create", "retire"]}

It names, of the four worktree operations -- create, retire, rebind and
reconcile -- the ones TreeGuard does; the ones it does not name stay with
llmtool. With no setting TreeGuard does none. The module is pure: it
takes the setting text and reads nothing else; nothing calls it yet.

A setting that is malformed, or that names anything that is not one of
the four operations, is refused with the stable reason
TREEGUARD_SETTING_INVALID and hands nothing over: the user's choice is
never guessed.
"""

import json

OPERATIONS = ('create', 'retire', 'rebind', 'reconcile')
MAX_CHARS = 4096
SETTING_INVALID = 'TREEGUARD_SETTING_INVALID'


class TreeGuardSettingRefused(Exception):
    """The setting text is not exactly the TreeGuard worktree setting."""

    reason = SETTING_INVALID

    def __init__(self):
        super().__init__(
            'the TreeGuard worktree setting is not valid; '
            'TreeGuard does none of the worktree operations')


def operations(setting_text=None):
    """For each worktree operation, whether TreeGuard does it.

    ``setting_text`` is the user's setting as JSON text, or ``None``
    when the user gave no setting. With no setting TreeGuard does none
    of the four operations, so every answer is False. A valid setting is
    ``{"schema_version": 1, "operations": [...]}`` naming at least one of
    OPERATIONS, and exactly those are True.

    A text that is malformed, too long, or names anything that is not one
    of the four operations is refused: TreeGuardSettingRefused with the
    stable reason SETTING_INVALID is raised and nothing is handed over.
    """
    if setting_text is None:
        return dict.fromkeys(OPERATIONS, False)
    if type(setting_text) is not str or len(setting_text) > MAX_CHARS:
        _refuse()
    try:
        value = json.loads(setting_text, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        _refuse()
    if (type(value) is not dict
            or type(value.get('schema_version')) is not int
            or value['schema_version'] != 1
            or set(value) != {'schema_version', 'operations'}):
        _refuse()
    named = value['operations']
    if (type(named) is not list or not named
            or any(type(name) is not str or name not in OPERATIONS
                   for name in named)
            or len(set(named)) != len(named)):
        _refuse()
    return {name: name in named for name in OPERATIONS}


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError('duplicate key')
    return value


def _refuse():
    raise TreeGuardSettingRefused() from None
"""Developer route compatibility answers and host entry checks.

Runtime selection uses places.json and deployment.json. The old per-route
files are retired and never read; their refusal codes stay stable.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import remote_developer_run

ROUTE_MAC = 'mac'
ROUTE_REMOTE = 'remote'

ROUTE_SETTING_MAC = 'ROUTE_SETTING_MAC'
ROUTE_SETTING_REMOTE = 'ROUTE_SETTING_REMOTE'

ROUTE_SETTING_PATH_INVALID = 'ROUTE_SETTING_PATH_INVALID'
ROUTE_SETTING_NOT_REGULAR = 'ROUTE_SETTING_NOT_REGULAR'
ROUTE_SETTING_CHANGED = 'ROUTE_SETTING_CHANGED'
ROUTE_SETTING_NOT_OWNED = 'ROUTE_SETTING_NOT_OWNED'
ROUTE_SETTING_UNREADABLE = 'ROUTE_SETTING_UNREADABLE'
ROUTE_SETTING_TOO_LARGE = 'ROUTE_SETTING_TOO_LARGE'
ROUTE_SETTING_JSON_INVALID = 'ROUTE_SETTING_JSON_INVALID'
ROUTE_SETTING_SHAPE_INVALID = 'ROUTE_SETTING_SHAPE_INVALID'
ROUTE_SETTING_HOST_ENTRY_INVALID = 'ROUTE_SETTING_HOST_ENTRY_INVALID'
ROUTE_SETTING_HOST_REPEATED = 'ROUTE_SETTING_HOST_REPEATED'
SETTINGS_FILES_RETIRED = 'SETTINGS_FILES_RETIRED'
RETIRED_MESSAGE = (
    'The old route and test host settings files are no longer read; '
    'places.json and deployment.json are needed (see '
    'docs/guides/settings-pair-move-procedure.md) before retrying.')

REFUSAL_CODES = frozenset((
    SETTINGS_FILES_RETIRED,
    ROUTE_SETTING_PATH_INVALID,
    ROUTE_SETTING_NOT_REGULAR,
    ROUTE_SETTING_CHANGED,
    ROUTE_SETTING_NOT_OWNED,
    ROUTE_SETTING_UNREADABLE,
    ROUTE_SETTING_TOO_LARGE,
    ROUTE_SETTING_JSON_INVALID,
    ROUTE_SETTING_SHAPE_INVALID,
    ROUTE_SETTING_HOST_ENTRY_INVALID,
    ROUTE_SETTING_HOST_REPEATED,
))


class _Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _mac() -> dict[str, Any]:
    return {'ok': True, 'code': ROUTE_SETTING_MAC, 'route': ROUTE_MAC, 'host_entry': None}


def _refusal(code: str) -> dict[str, Any]:
    return {'ok': False, 'code': code, 'route': None, 'host_entry': None}


def _checked_path(path: Any) -> str:
    if isinstance(path, Path):
        path = str(path)
    if type(path) is not str or not path or '\x00' in path or not os.path.isabs(path):
        raise _Refused(ROUTE_SETTING_PATH_INVALID)
    return path


def _checked_entry(entry: Any) -> dict[str, Any]:
    """Return a fresh copy of one host entry, as written, once it is valid.

    The copy can be handed to run_remote_developer, which validates it again.
    """
    try:
        remote_developer_run._validate_host_entry(entry)
    except remote_developer_run._InvalidInput:
        raise _Refused(ROUTE_SETTING_HOST_ENTRY_INVALID) from None
    copied = {key: value for key, value in entry.items()}
    copied['config_dirs'] = dict(entry['config_dirs'])
    return copied


def _checked_entries(value: Any) -> list[dict[str, Any]]:
    """Return every named host entry in order, or refuse the whole setting."""
    if type(value) is not list or not value:
        raise _Refused(ROUTE_SETTING_SHAPE_INVALID)
    entries = [_checked_entry(entry) for entry in value]
    # The remote run counts a host's places under this same casefolded name.
    if len({entry['host'].casefold() for entry in entries}) != len(entries):
        raise _Refused(ROUTE_SETTING_HOST_REPEATED)
    return entries


def read_route_setting(path: str | Path, *, several_hosts: bool = False,
                       full_to_mac: bool = False,
                       remote_commands: bool = False) -> dict[str, Any]:
    """Compatibility answer for callers that ask for one route by path."""
    from . import developer_place_selection
    try:
        name = Path(_checked_path(path)).name
    except _Refused as exc:
        return _refusal(exc.code)
    route = 'opencode' if name == 'opencode-route.json' else 'claude'
    choice = developer_place_selection.select(route, path)
    code = choice.error or choice.first.refusal
    if code:
        result = _refusal(code)
        if code == SETTINGS_FILES_RETIRED:
            result['message'] = RETIRED_MESSAGE
        return result
    if not choice.entries:
        return _mac()
    if (choice.several and not several_hosts) or (choice.overflow_to_local and not full_to_mac):
        return _refusal(ROUTE_SETTING_SHAPE_INVALID)
    result = dict(ok=True, code=ROUTE_SETTING_REMOTE, route=ROUTE_REMOTE,
                  host_entry=choice.entries[0])
    if choice.several:
        result['host_entries'] = list(choice.entries)
    if choice.overflow_to_local:
        result['full_to_mac'] = True
    if remote_commands:
        result['remote_commands'] = choice.first.enabled
    return result

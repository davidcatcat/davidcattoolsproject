"""Developer route compatibility answers and legacy-format validation.

Runtime selection uses places.json and deployment.json. Pair validation calls
read_legacy_route_setting for the old per-route formats, including the
single-host, several-host, overflow and command options. Its bounded reader
checks type and ownership before opening and never follows a symlink.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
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

MAX_SETTING_BYTES = 64 * 1024
# A valid setting nests at most four levels (setting, host_entries, entry,
# config_dirs).
MAX_JSON_DEPTH = 16

_MAC_KEYS = frozenset(('route',))
_REMOTE_KEYS = frozenset(('route', 'host_entry'))
_SEVERAL_HOSTS_KEYS = frozenset(('route', 'host_entries'))
_FULL_TO_MAC_KEY = 'full_to_mac'
_FULL_TO_MAC_VALUES = {'on': True, 'off': False}
_REMOTE_COMMANDS_KEY = 'remote_commands'
_REMOTE_COMMANDS_VALUES = {'on': True, 'off': False}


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


def _read_bytes(path: str) -> bytes | None:
    """Return the file bytes, or ``None`` when nothing is at ``path``."""
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise _Refused(ROUTE_SETTING_UNREADABLE) from None
    # A symlink (to a FIFO or to anything else), a FIFO, a directory, a
    # socket or a device is refused before any open, so nothing can block.
    if not stat.S_ISREG(before.st_mode):
        raise _Refused(ROUTE_SETTING_NOT_REGULAR)

    flags = (os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK |
             getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOCTTY', 0))
    try:
        fd = os.open(path, flags)
    except OSError:
        # The path was a regular file at lstat time; whatever is there now
        # (gone, swapped for a symlink, permission refused) is not read and
        # never treated as "no setting".
        raise _Refused(ROUTE_SETTING_UNREADABLE) from None
    try:
        try:
            info = os.fstat(fd)
        except OSError:
            raise _Refused(ROUTE_SETTING_UNREADABLE) from None
        if not stat.S_ISREG(info.st_mode):
            raise _Refused(ROUTE_SETTING_NOT_REGULAR)
        if (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino):
            raise _Refused(ROUTE_SETTING_CHANGED)
        if info.st_uid != os.getuid():
            raise _Refused(ROUTE_SETTING_NOT_OWNED)
        if info.st_size > MAX_SETTING_BYTES:
            raise _Refused(ROUTE_SETTING_TOO_LARGE)
        chunks: list[bytes] = []
        total = 0
        while True:
            try:
                chunk = os.read(fd, MAX_SETTING_BYTES + 1 - total)
            except OSError:
                raise _Refused(ROUTE_SETTING_UNREADABLE) from None
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_SETTING_BYTES:
                raise _Refused(ROUTE_SETTING_TOO_LARGE)
        return b''.join(chunks)
    finally:
        os.close(fd)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _reject_constant(_name: str) -> Any:
    raise ValueError('non-finite number')


def _check_depth(text: str) -> None:
    """Refuse JSON nested deeper than ``MAX_JSON_DEPTH`` before parsing.

    The parser's own recursion guard depends on the Python version (newer
    versions measure the C stack, so deep nesting within the size bound can
    parse), so the bound is enforced here and is the same everywhere.
    """
    depth = 0
    in_string = False
    escaped = False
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
            if depth > MAX_JSON_DEPTH:
                raise _Refused(ROUTE_SETTING_JSON_INVALID)
        elif char in ']}':
            depth -= 1


def _parse(raw: bytes) -> Any:
    try:
        text = raw.decode('utf-8', errors='strict')
    except UnicodeError:
        raise _Refused(ROUTE_SETTING_JSON_INVALID) from None
    _check_depth(text)
    try:
        return json.loads(text, object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise _Refused(ROUTE_SETTING_JSON_INVALID) from None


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


def _full_to_mac(value: Any) -> dict[str, Any]:
    """Return the result's own part for this value, or refuse the setting."""
    if type(value) is not str or value not in _FULL_TO_MAC_VALUES:
        raise _Refused(ROUTE_SETTING_SHAPE_INVALID)
    return {'full_to_mac': True} if _FULL_TO_MAC_VALUES[value] else {}


def _remote_commands(value: Any) -> dict[str, Any]:
    """Return the result's own part for this value, or refuse the setting."""
    if type(value) is not str or value not in _REMOTE_COMMANDS_VALUES:
        raise _Refused(ROUTE_SETTING_SHAPE_INVALID)
    return {'remote_commands': _REMOTE_COMMANDS_VALUES[value]}


def _selection(data: Any, several_hosts: bool, full_to_mac: bool,
               remote_commands: bool = False) -> dict[str, Any]:
    if type(data) is not dict:
        raise _Refused(ROUTE_SETTING_SHAPE_INVALID)
    keys = frozenset(data)
    route = data.get('route')
    stated: dict[str, Any] = {}
    if full_to_mac and route == ROUTE_REMOTE and _FULL_TO_MAC_KEY in keys:
        stated = _full_to_mac(data[_FULL_TO_MAC_KEY])
        keys -= {_FULL_TO_MAC_KEY}
    if remote_commands and _REMOTE_COMMANDS_KEY in keys:
        stated = {**stated, **_remote_commands(data[_REMOTE_COMMANDS_KEY])}
        keys -= {_REMOTE_COMMANDS_KEY}
    if route == ROUTE_MAC and type(route) is str and keys == _MAC_KEYS:
        return {**_mac(), **stated}
    if route == ROUTE_REMOTE and type(route) is str and keys == _REMOTE_KEYS:
        return {
            'ok': True,
            'code': ROUTE_SETTING_REMOTE,
            'route': ROUTE_REMOTE,
            'host_entry': _checked_entry(data['host_entry']),
            **stated,
        }
    if (several_hosts and route == ROUTE_REMOTE and type(route) is str and
            keys == _SEVERAL_HOSTS_KEYS):
        entries = _checked_entries(data['host_entries'])
        return {
            'ok': True,
            'code': ROUTE_SETTING_REMOTE,
            'route': ROUTE_REMOTE,
            'host_entry': entries[0],
            'host_entries': entries,
            **stated,
        }
    raise _Refused(ROUTE_SETTING_SHAPE_INVALID)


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


def read_legacy_route_setting(path: str | Path, *, several_hosts: bool = False,
                              full_to_mac: bool = False,
                              remote_commands: bool = False) -> dict[str, Any]:
    """Read the route setting at the absolute ``path``.

    Returns ``{'ok', 'code', 'route', 'host_entry'}``. ``ok`` is True only
    for ``ROUTE_SETTING_MAC`` (no file, or an exact Mac selection) and
    ``ROUTE_SETTING_REMOTE`` (one valid host entry). Every refusal has
    ``ok`` False, a code from ``REFUSAL_CODES`` and ``route`` None.

    With ``several_hosts`` the form that names several hosts is accepted too;
    its result also has ``host_entries``, every entry in order (``host_entry``
    is the first). Without it that form is refused.

    With ``full_to_mac`` a remote form may also carry that value; a result has
    ``full_to_mac`` True only when it is on. Without it the value is refused.

    With ``remote_commands`` any form may also carry that value (#4159); a
    result then has ``remote_commands`` True (on) or False (off), and none
    when the setting does not state it. Without it the value is refused.
    """
    try:
        checked = _checked_path(path)
        raw = _read_bytes(checked)
        if raw is None:
            return _mac()
        return _selection(_parse(raw), several_hosts, full_to_mac, remote_commands)
    except _Refused as exc:
        return _refusal(exc.code)

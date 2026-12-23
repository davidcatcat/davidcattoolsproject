"""Read the user's per-project remote-check setting (#2793).

A project may declare a check with mode ``remote``. Such a check runs only on
a host that the user owns and reaches over SSH, said in the user's own
settings for that project; the repository of a project never names a host.
This module reads that setting; the caller that uses it comes later.

The setting is ``remote-checks.json``, beside ``places.json`` in the user's
llmtool settings folder. It is a JSON object keyed by project key. Each value
has exactly ``place_id`` and ``repo_path``: the id of an SSH place in the
user's place catalogue, and the absolute path of the project's repository on
that host. No other keys are allowed. For example, with made-up names::

    {
      "example-project": {
        "place_id": "build-one",
        "repo_path": "/srv/example-project"
      }
    }

``read_remote_check_setting`` reads the file afresh on every call. It returns
not set when there is no file or no entry for the named project, found with
the place's id, user and host and the entry's repository path, or a fixed
refusal code. A mistake in any entry refuses the whole file. The repository
path recorded on the place itself belongs to another repository and is never
used instead of the entry. There is no default host or path, and this module
never chooses another place for a project. Not set is not permission to run
the check elsewhere.

The file is opened with the checks ``places.json`` uses: a non-link regular
file of this user with mode 0600, a before-open lstat and an after-open fstat
of the same inode, and a byte bound. This module writes nothing, starts no
program and uses no network. Reading the catalogue may record the ids it
reads, as it does for other catalogue readers.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
from typing import Any

from . import place_catalogue
from .project_key import ProjectKeyError, check_key

SETTING_NAME = 'remote-checks.json'
CATALOGUE_NAME = 'places.json'

REMOTE_CHECK_SETTING_FOUND = 'REMOTE_CHECK_SETTING_FOUND'
REMOTE_CHECK_SETTING_NOT_SET = 'REMOTE_CHECK_SETTING_NOT_SET'
REMOTE_CHECK_SETTING_ABSENT = REMOTE_CHECK_SETTING_NOT_SET

REMOTE_CHECK_SETTING_PATH_INVALID = 'REMOTE_CHECK_SETTING_PATH_INVALID'
REMOTE_CHECK_SETTING_NOT_REGULAR = 'REMOTE_CHECK_SETTING_NOT_REGULAR'
REMOTE_CHECK_SETTING_CHANGED = 'REMOTE_CHECK_SETTING_CHANGED'
REMOTE_CHECK_SETTING_NOT_OWNED = 'REMOTE_CHECK_SETTING_NOT_OWNED'
REMOTE_CHECK_SETTING_MODE_INVALID = 'REMOTE_CHECK_SETTING_MODE_INVALID'
REMOTE_CHECK_SETTING_UNREADABLE = 'REMOTE_CHECK_SETTING_UNREADABLE'
REMOTE_CHECK_SETTING_TOO_LARGE = 'REMOTE_CHECK_SETTING_TOO_LARGE'
REMOTE_CHECK_SETTING_JSON_INVALID = 'REMOTE_CHECK_SETTING_JSON_INVALID'
REMOTE_CHECK_SETTING_KEY_REPEATED = 'REMOTE_CHECK_SETTING_KEY_REPEATED'
REMOTE_CHECK_SETTING_SHAPE_INVALID = 'REMOTE_CHECK_SETTING_SHAPE_INVALID'
REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID = 'REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID'
REMOTE_CHECK_SETTING_REPO_PATH_INVALID = 'REMOTE_CHECK_SETTING_REPO_PATH_INVALID'
REMOTE_CHECK_SETTING_CATALOGUE_MISSING = 'REMOTE_CHECK_SETTING_CATALOGUE_MISSING'
REMOTE_CHECK_SETTING_CATALOGUE_REFUSED = 'REMOTE_CHECK_SETTING_CATALOGUE_REFUSED'
REMOTE_CHECK_SETTING_PLACE_UNKNOWN = 'REMOTE_CHECK_SETTING_PLACE_UNKNOWN'
REMOTE_CHECK_SETTING_PLACE_KIND_INVALID = 'REMOTE_CHECK_SETTING_PLACE_KIND_INVALID'

REFUSAL_CODES = frozenset((
    REMOTE_CHECK_SETTING_PATH_INVALID,
    REMOTE_CHECK_SETTING_NOT_REGULAR,
    REMOTE_CHECK_SETTING_CHANGED,
    REMOTE_CHECK_SETTING_NOT_OWNED,
    REMOTE_CHECK_SETTING_MODE_INVALID,
    REMOTE_CHECK_SETTING_UNREADABLE,
    REMOTE_CHECK_SETTING_TOO_LARGE,
    REMOTE_CHECK_SETTING_JSON_INVALID,
    REMOTE_CHECK_SETTING_KEY_REPEATED,
    REMOTE_CHECK_SETTING_SHAPE_INVALID,
    REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID,
    REMOTE_CHECK_SETTING_REPO_PATH_INVALID,
    REMOTE_CHECK_SETTING_CATALOGUE_MISSING,
    REMOTE_CHECK_SETTING_CATALOGUE_REFUSED,
    REMOTE_CHECK_SETTING_PLACE_UNKNOWN,
    REMOTE_CHECK_SETTING_PLACE_KIND_INVALID,
))

MAX_SETTING_BYTES = 64 * 1024
MAX_JSON_DEPTH = 16

_ENTRY_KEYS = frozenset(('place_id', 'repo_path'))


class _Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def default_path() -> Path:
    return place_catalogue.default_path().with_name(SETTING_NAME)


def setting_path(home: str | Path | None = None) -> Path:
    base = Path(home) if home is not None else Path.home()
    return base / '.config' / 'llmtool' / SETTING_NAME


def _refusal(code: str) -> dict[str, Any]:
    return {'ok': False, 'code': code, 'place': None, 'repo_path': None}


def _not_set() -> dict[str, Any]:
    return {'ok': True, 'code': REMOTE_CHECK_SETTING_NOT_SET,
            'place': None, 'repo_path': None}


def _checked_path(path: Any) -> str:
    if isinstance(path, Path):
        path = str(path)
    if (type(path) is not str or not path or '\x00' in path or
            not os.path.isabs(path)):
        raise _Refused(REMOTE_CHECK_SETTING_PATH_INVALID)
    return path


def _read_bytes(path: str) -> bytes | None:
    """Return the file bytes, or None when nothing is at path."""
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise _Refused(REMOTE_CHECK_SETTING_UNREADABLE) from None
    if not stat.S_ISREG(before.st_mode):
        raise _Refused(REMOTE_CHECK_SETTING_NOT_REGULAR)

    flags = (os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK |
             getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOCTTY', 0))
    try:
        fd = os.open(path, flags)
    except OSError:
        raise _Refused(REMOTE_CHECK_SETTING_UNREADABLE) from None
    try:
        try:
            info = os.fstat(fd)
        except OSError:
            raise _Refused(REMOTE_CHECK_SETTING_UNREADABLE) from None
        if not stat.S_ISREG(info.st_mode):
            raise _Refused(REMOTE_CHECK_SETTING_NOT_REGULAR)
        if (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino):
            raise _Refused(REMOTE_CHECK_SETTING_CHANGED)
        if info.st_uid != os.getuid():
            raise _Refused(REMOTE_CHECK_SETTING_NOT_OWNED)
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise _Refused(REMOTE_CHECK_SETTING_MODE_INVALID)
        if info.st_size > MAX_SETTING_BYTES:
            raise _Refused(REMOTE_CHECK_SETTING_TOO_LARGE)
        chunks: list[bytes] = []
        total = 0
        while True:
            try:
                chunk = os.read(fd, MAX_SETTING_BYTES + 1 - total)
            except OSError:
                raise _Refused(REMOTE_CHECK_SETTING_UNREADABLE) from None
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_SETTING_BYTES:
                raise _Refused(REMOTE_CHECK_SETTING_TOO_LARGE)
        return b''.join(chunks)
    finally:
        os.close(fd)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _Refused(REMOTE_CHECK_SETTING_KEY_REPEATED)
        result[key] = value
    return result


def _reject_constant(_name: str) -> Any:
    raise ValueError('non-finite number')


def _check_depth(text: str) -> None:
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
                raise _Refused(REMOTE_CHECK_SETTING_JSON_INVALID)
        elif char in ']}':
            depth -= 1


def _parse_json(raw: bytes) -> Any:
    try:
        text = raw.decode('utf-8', errors='strict')
    except UnicodeError:
        raise _Refused(REMOTE_CHECK_SETTING_JSON_INVALID) from None
    _check_depth(text)
    try:
        return json.loads(text, object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant)
    except _Refused:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise _Refused(REMOTE_CHECK_SETTING_JSON_INVALID) from None


def _checked_repo_path(value: Any) -> str:
    try:
        return place_catalogue._checked_remote_path(
            value, REMOTE_CHECK_SETTING_REPO_PATH_INVALID)
    except place_catalogue._Refused:
        raise _Refused(REMOTE_CHECK_SETTING_REPO_PATH_INVALID) from None


def _checked_entries(data: Any) -> dict[str, dict[str, str]]:
    if type(data) is not dict:
        raise _Refused(REMOTE_CHECK_SETTING_SHAPE_INVALID)
    entries: dict[str, dict[str, str]] = {}
    for project, entry in data.items():
        try:
            check_key(project)
        except ProjectKeyError:
            raise _Refused(REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID) from None
        if type(entry) is not dict or set(entry) != _ENTRY_KEYS:
            raise _Refused(REMOTE_CHECK_SETTING_SHAPE_INVALID)
        place_id = entry['place_id']
        if type(place_id) is not str:
            raise _Refused(REMOTE_CHECK_SETTING_SHAPE_INVALID)
        entries[project] = {
            'place_id': place_id,
            'repo_path': _checked_repo_path(entry['repo_path']),
        }
    return entries


def _checked_against_catalogue(
        entries: dict[str, dict[str, str]],
        catalogue_path: str | Path) -> dict[str, dict[str, Any]]:
    if not entries:
        return {}
    result = place_catalogue.read_place_catalogue(catalogue_path)
    return _resolved_against_catalogue_result(entries, result)


def read_remote_check_setting(project: str, path: str | Path | None = None, *,
                              catalogue_path: str | Path | None = None
                              ) -> dict[str, Any]:
    """Read the remote-check setting for project, afresh on every call.

    Returns ``{'ok', 'code', 'place', 'repo_path'}``. The answer is found
    with ``REMOTE_CHECK_SETTING_FOUND`` and the place's id, user and host plus
    the entry's repository path, not set with ``REMOTE_CHECK_SETTING_NOT_SET``
    and no place or path, or a refusal with ``ok`` False and a code from
    ``REFUSAL_CODES``. ``path`` is the setting file; None reads the default
    beside ``places.json``. ``catalogue_path`` defaults beside the setting.
    """
    try:
        try:
            check_key(project)
        except ProjectKeyError:
            raise _Refused(REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID) from None
        checked_setting = _checked_path(
            default_path() if path is None else path)
        raw = _read_bytes(checked_setting)
        if raw is None:
            return _not_set()
        entries = _checked_entries(_parse_json(raw))
        checked_catalogue = (
            Path(checked_setting).with_name(CATALOGUE_NAME)
            if catalogue_path is None else catalogue_path
        )
        resolved = _checked_against_catalogue(entries, checked_catalogue)
        if project not in resolved:
            return _not_set()
        chosen = resolved[project]
        return {
            'ok': True,
            'code': REMOTE_CHECK_SETTING_FOUND,
            'place': dict(chosen['place']),
            'repo_path': chosen['repo_path'],
        }
    except _Refused as exc:
        return _refusal(exc.code)


remote_check_setting_for = read_remote_check_setting

REMOTE_CHECK_SETTING_OK = 'REMOTE_CHECK_SETTING_OK'


def _resolved_against_catalogue_result(
        entries: dict[str, dict[str, str]],
        result: Any) -> dict[str, dict[str, Any]]:
    if not entries:
        return {}
    if type(result) is not dict or not result.get('ok'):
        raise _Refused(REMOTE_CHECK_SETTING_CATALOGUE_REFUSED)
    if result.get('code') == place_catalogue.PLACE_CATALOGUE_ABSENT:
        raise _Refused(REMOTE_CHECK_SETTING_CATALOGUE_MISSING)
    places = result.get('places')
    if type(places) is not dict:
        raise _Refused(REMOTE_CHECK_SETTING_CATALOGUE_REFUSED)
    resolved: dict[str, dict[str, Any]] = {}
    for project, entry in entries.items():
        place = places.get(entry['place_id'])
        if type(place) is not dict:
            raise _Refused(REMOTE_CHECK_SETTING_PLACE_UNKNOWN)
        if place.get('kind') != 'ssh':
            raise _Refused(REMOTE_CHECK_SETTING_PLACE_KIND_INVALID)
        resolved[project] = {
            'place': {
                'id': place['id'],
                'user': place['user'],
                'host': place['host'],
            },
            'repo_path': entry['repo_path'],
        }
    return resolved


def check_planned_remote_checks(raw: bytes,
                                catalogue: dict[str, Any]) -> dict[str, Any]:
    """Judge planned setting bytes against a checked catalogue, writing nothing.

    ``catalogue`` is the result of a catalogue check (planned or read-only):
    ``{'ok', 'code', 'places'}``.  The setting's own size, strict JSON, shape,
    project-key and repository-path checks are used, and an entry whose place
    is absent or is not an ``ssh`` place is refused with the setting's code.
    An empty document is accepted without reading the catalogue, as the
    reader does.  Returns ``{'ok', 'code', 'entries'}``.
    """
    try:
        if type(raw) is not bytes:
            raise _Refused(REMOTE_CHECK_SETTING_JSON_INVALID)
        if len(raw) > MAX_SETTING_BYTES:
            raise _Refused(REMOTE_CHECK_SETTING_TOO_LARGE)
        entries = _checked_entries(_parse_json(raw))
        resolved = _resolved_against_catalogue_result(entries, catalogue)
        return {'ok': True, 'code': REMOTE_CHECK_SETTING_OK,
                'entries': resolved}
    except _Refused as exc:
        return {'ok': False, 'code': exc.code, 'entries': None}


def check_remote_check_setting_readonly(
        path: str | Path | None = None, *,
        catalogue_path: str | Path | None = None) -> dict[str, Any]:
    """Read and check the setting without writing anything.

    Reads the setting bytes afresh and judges them with
    ``check_planned_remote_checks`` against the catalogue checked read-only,
    so the place-id history is never recorded or written. Returns
    ``{'ok', 'code', 'entries'}``; a missing file gives
    ``REMOTE_CHECK_SETTING_NOT_SET`` with empty entries.
    """
    try:
        checked_setting = _checked_path(
            default_path() if path is None else path)
        raw = _read_bytes(checked_setting)
        if raw is None:
            return {'ok': True, 'code': REMOTE_CHECK_SETTING_NOT_SET,
                    'entries': {}}
        checked_catalogue = (
            Path(checked_setting).with_name(CATALOGUE_NAME)
            if catalogue_path is None else catalogue_path
        )
        catalogue = place_catalogue.check_catalogue_readonly(checked_catalogue)
        return check_planned_remote_checks(raw, catalogue)
    except _Refused as exc:
        return {'ok': False, 'code': exc.code, 'entries': None}

"""Read and check the user-level place catalogue (#4195).

The catalogue describes each place once, in ``places.json``. A place has an
``id``, a ``kind`` (``local``, ``ssh`` or ``ci``), and, for every route it can
run, the route's executable and a sign-in reference: an account to directory
map, one directory, or, for ``gw-agent``, the name of an environment variable.
The reference is never a credential value. Each route entry may state
``confinement`` as ``place`` or ``route``; an entry without it is read as unable
to confine a run with commands.

The file is owner-only (mode 0600) and is read with the checks the route setting
uses: an ``lstat`` before any open, a non-blocking ``O_NOFOLLOW`` open, the same
inode, the user's ownership, and a byte bound. Anything malformed is refused
with a fixed code and never falls back. A missing file is its own answer.

An id, once bound to an endpoint, stays bound to it. The binding is kept in
``place-id-endpoints.json`` beside the catalogue, which only grows, as the
remote test host names do. The reader starts no process, opens no sign-in
directory and makes no network connection.
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
from typing import Any

from .developer_routes.base import RouteError
from . import remote_run_process

# Host, user and remote-path checks are the remote run's own, unchanged. Its
# pin records the modules that name it, so this reader imports it plainly.

PLACE_CATALOGUE_OK = 'PLACE_CATALOGUE_OK'
PLACE_CATALOGUE_ABSENT = 'PLACE_CATALOGUE_ABSENT'

PLACE_CATALOGUE_PATH_INVALID = 'PLACE_CATALOGUE_PATH_INVALID'
PLACE_CATALOGUE_NOT_REGULAR = 'PLACE_CATALOGUE_NOT_REGULAR'
PLACE_CATALOGUE_CHANGED = 'PLACE_CATALOGUE_CHANGED'
PLACE_CATALOGUE_NOT_OWNED = 'PLACE_CATALOGUE_NOT_OWNED'
PLACE_CATALOGUE_MODE_INVALID = 'PLACE_CATALOGUE_MODE_INVALID'
PLACE_CATALOGUE_UNREADABLE = 'PLACE_CATALOGUE_UNREADABLE'
PLACE_CATALOGUE_TOO_LARGE = 'PLACE_CATALOGUE_TOO_LARGE'
PLACE_CATALOGUE_JSON_INVALID = 'PLACE_CATALOGUE_JSON_INVALID'
PLACE_CATALOGUE_SHAPE_INVALID = 'PLACE_CATALOGUE_SHAPE_INVALID'
PLACE_CATALOGUE_ID_INVALID = 'PLACE_CATALOGUE_ID_INVALID'
PLACE_CATALOGUE_DUPLICATE_ID = 'PLACE_CATALOGUE_DUPLICATE_ID'
PLACE_CATALOGUE_KIND_INVALID = 'PLACE_CATALOGUE_KIND_INVALID'
PLACE_CATALOGUE_PLACE_INVALID = 'PLACE_CATALOGUE_PLACE_INVALID'
PLACE_CATALOGUE_ROUTE_INVALID = 'PLACE_CATALOGUE_ROUTE_INVALID'
PLACE_CATALOGUE_ENDPOINT_CHANGED = 'PLACE_CATALOGUE_ENDPOINT_CHANGED'
PLACE_CATALOGUE_HISTORY_INVALID = 'PLACE_CATALOGUE_HISTORY_INVALID'
PLACE_CATALOGUE_HISTORY_UNWRITABLE = 'PLACE_CATALOGUE_HISTORY_UNWRITABLE'

REFUSAL_CODES = frozenset((
    PLACE_CATALOGUE_PATH_INVALID,
    PLACE_CATALOGUE_NOT_REGULAR,
    PLACE_CATALOGUE_CHANGED,
    PLACE_CATALOGUE_NOT_OWNED,
    PLACE_CATALOGUE_MODE_INVALID,
    PLACE_CATALOGUE_UNREADABLE,
    PLACE_CATALOGUE_TOO_LARGE,
    PLACE_CATALOGUE_JSON_INVALID,
    PLACE_CATALOGUE_SHAPE_INVALID,
    PLACE_CATALOGUE_ID_INVALID,
    PLACE_CATALOGUE_DUPLICATE_ID,
    PLACE_CATALOGUE_KIND_INVALID,
    PLACE_CATALOGUE_PLACE_INVALID,
    PLACE_CATALOGUE_ROUTE_INVALID,
    PLACE_CATALOGUE_ENDPOINT_CHANGED,
    PLACE_CATALOGUE_HISTORY_INVALID,
    PLACE_CATALOGUE_HISTORY_UNWRITABLE,
))

MAX_CATALOGUE_BYTES = 64 * 1024
MAX_JSON_DEPTH = 16
MAX_PLACES = 64
MAX_ROUTES = 8
MAX_CAPACITY = 1024

PLACE_HISTORY_NAME = 'place-id-endpoints.json'
HISTORY_MAX_BYTES = 64 * 1024
HISTORY_MAX_IDS = 999

_ID = re.compile(r'[a-z][a-z0-9-]{0,31}\Z')
_ENV_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}\Z')
_PROFILE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')

_KINDS = frozenset(('local', 'ssh', 'ci'))
_ROUTES = frozenset(('claude', 'opencode', 'agy', 'codex', 'gw-agent'))
_GATEWAY_ROUTE = 'gw-agent'
_CONFINEMENTS = frozenset(('place', 'route'))

_COMMON_KEYS = frozenset(('id', 'kind', 'capacity', 'routes'))
_SSH_REQUIRED_KEYS = frozenset((
    'id', 'kind', 'host', 'user', 'repo_path', 'python', 'capacity', 'routes',
))
_SSH_OPTION_KEYS = frozenset(('ssh_config', 'connect_timeout', 'keepalive_interval'))
_CI_KEYS = frozenset(('id', 'kind', 'workflow'))
_ROUTE_KEYS = frozenset(('executable', 'signin', 'confinement'))
_GATEWAY_KEYS = frozenset((
    'executable', 'signin_env', 'package_path', 'profile', 'confinement',
))

_SSH_OPTION_BOUNDS = {
    'connect_timeout': (1, 120),
    'keepalive_interval': (5, 300),
}


class _Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def default_path() -> Path:
    return Path.home() / '.config' / 'llmtool' / 'places.json'


def history_path_for(catalogue_path: str | Path) -> Path:
    return Path(catalogue_path).parent / PLACE_HISTORY_NAME


def _refusal(code: str) -> dict[str, Any]:
    return {'ok': False, 'code': code, 'places': {}}


def _checked_path(path: Any) -> str:
    if isinstance(path, Path):
        path = str(path)
    if type(path) is not str or not path or '\x00' in path or not os.path.isabs(path):
        raise _Refused(PLACE_CATALOGUE_PATH_INVALID)
    return path


def _read_bytes(path: str) -> bytes | None:
    """Return the file bytes, or ``None`` when nothing is at ``path``."""
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise _Refused(PLACE_CATALOGUE_UNREADABLE) from None
    if not stat.S_ISREG(before.st_mode):
        raise _Refused(PLACE_CATALOGUE_NOT_REGULAR)

    flags = (os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK |
             getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOCTTY', 0))
    try:
        fd = os.open(path, flags)
    except OSError:
        raise _Refused(PLACE_CATALOGUE_UNREADABLE) from None
    try:
        try:
            info = os.fstat(fd)
        except OSError:
            raise _Refused(PLACE_CATALOGUE_UNREADABLE) from None
        if not stat.S_ISREG(info.st_mode):
            raise _Refused(PLACE_CATALOGUE_NOT_REGULAR)
        if (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino):
            raise _Refused(PLACE_CATALOGUE_CHANGED)
        if info.st_uid != os.getuid():
            raise _Refused(PLACE_CATALOGUE_NOT_OWNED)
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise _Refused(PLACE_CATALOGUE_MODE_INVALID)
        if info.st_size > MAX_CATALOGUE_BYTES:
            raise _Refused(PLACE_CATALOGUE_TOO_LARGE)
        chunks: list[bytes] = []
        total = 0
        while True:
            try:
                chunk = os.read(fd, MAX_CATALOGUE_BYTES + 1 - total)
            except OSError:
                raise _Refused(PLACE_CATALOGUE_UNREADABLE) from None
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_CATALOGUE_BYTES:
                raise _Refused(PLACE_CATALOGUE_TOO_LARGE)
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


def _check_depth(text: str, code: str) -> None:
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
                raise _Refused(code)
        elif char in ']}':
            depth -= 1


def _parse_json(raw: bytes, code: str) -> Any:
    try:
        text = raw.decode('utf-8', errors='strict')
    except UnicodeError:
        raise _Refused(code) from None
    _check_depth(text, code)
    try:
        return json.loads(text, object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise _Refused(code) from None


def _checked_remote_path(value: Any, code: str) -> str:
    try:
        return remote_run_process._validate_remote_path(
            value, allow_slash_only=False)
    except RouteError:
        raise _Refused(code) from None


def _checked_host(value: Any) -> str:
    try:
        return remote_run_process._validate_host(value)
    except RouteError:
        raise _Refused(PLACE_CATALOGUE_PLACE_INVALID) from None


def _checked_user(value: Any) -> str:
    try:
        return remote_run_process._validate_user(value)
    except RouteError:
        raise _Refused(PLACE_CATALOGUE_PLACE_INVALID) from None


def _checked_workflow(value: Any) -> str:
    if (type(value) is not str or not value or len(value) > 512 or
            value.startswith('/') or '\\' in value or
            any(ord(char) < 0x20 or ord(char) == 0x7f for char in value)):
        raise _Refused(PLACE_CATALOGUE_PLACE_INVALID)
    parts = value.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise _Refused(PLACE_CATALOGUE_PLACE_INVALID)
    return value


def _checked_signin(value: Any) -> str | dict[str, str]:
    if type(value) is dict:
        if not value or len(value) > MAX_ROUTES * 8:
            raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
        checked: dict[str, str] = {}
        for account, directory in value.items():
            if (type(account) is not str or not account or len(account) > 128 or
                    any(ord(char) < 0x20 or 0x7f <= ord(char) <= 0x9f
                        for char in account)):
                raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
            checked[account] = _checked_remote_path(
                directory, PLACE_CATALOGUE_ROUTE_INVALID)
        return checked
    return _checked_remote_path(value, PLACE_CATALOGUE_ROUTE_INVALID)


def _checked_route(name: str, entry: Any) -> dict[str, Any]:
    if type(entry) is not dict:
        raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
    if name == _GATEWAY_ROUTE:
        if not {'executable', 'signin_env', 'package_path', 'profile'} <= set(entry):
            raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
        if not set(entry) <= _GATEWAY_KEYS:
            raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
        signin_env = entry['signin_env']
        if type(signin_env) is not str or _ENV_NAME.fullmatch(signin_env) is None:
            raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
        profile = entry['profile']
        if type(profile) is not str or _PROFILE.fullmatch(profile) is None:
            raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
        route: dict[str, Any] = {
            'executable': _checked_remote_path(
                entry['executable'], PLACE_CATALOGUE_ROUTE_INVALID),
            'signin_env': signin_env,
            'package_path': _checked_remote_path(
                entry['package_path'], PLACE_CATALOGUE_ROUTE_INVALID),
            'profile': profile,
        }
    else:
        if not {'executable', 'signin'} <= set(entry):
            raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
        if not set(entry) <= _ROUTE_KEYS:
            raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
        route = {
            'executable': _checked_remote_path(
                entry['executable'], PLACE_CATALOGUE_ROUTE_INVALID),
            'signin': _checked_signin(entry['signin']),
        }
    confinement = entry.get('confinement')
    if 'confinement' in entry and confinement not in _CONFINEMENTS:
        raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
    route['confinement'] = confinement
    # An entry that names neither boundary cannot confine a run with commands.
    route['can_confine_commands'] = confinement in _CONFINEMENTS
    return route


def _checked_routes(value: Any) -> dict[str, dict[str, Any]]:
    if type(value) is not dict or not value or len(value) > MAX_ROUTES:
        raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
    routes: dict[str, dict[str, Any]] = {}
    for name, entry in value.items():
        if type(name) is not str or name not in _ROUTES:
            raise _Refused(PLACE_CATALOGUE_ROUTE_INVALID)
        routes[name] = _checked_route(name, entry)
    return routes


def _checked_capacity(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= MAX_CAPACITY:
        raise _Refused(PLACE_CATALOGUE_PLACE_INVALID)
    return value


def _checked_place(value: Any) -> dict[str, Any]:
    if type(value) is not dict:
        raise _Refused(PLACE_CATALOGUE_PLACE_INVALID)
    place_id = value.get('id')
    if type(place_id) is not str or _ID.fullmatch(place_id) is None:
        raise _Refused(PLACE_CATALOGUE_ID_INVALID)
    kind = value.get('kind')
    if type(kind) is not str or kind not in _KINDS:
        raise _Refused(PLACE_CATALOGUE_KIND_INVALID)

    if kind == 'ci':
        if set(value) != _CI_KEYS:
            raise _Refused(PLACE_CATALOGUE_PLACE_INVALID)
        return {
            'id': place_id,
            'kind': kind,
            'workflow': _checked_workflow(value['workflow']),
        }

    if kind == 'local':
        if set(value) != _COMMON_KEYS:
            raise _Refused(PLACE_CATALOGUE_PLACE_INVALID)
        return {
            'id': place_id,
            'kind': kind,
            'capacity': _checked_capacity(value['capacity']),
            'routes': _checked_routes(value['routes']),
        }

    if (not _SSH_REQUIRED_KEYS <= set(value) or
            not set(value) <= _SSH_REQUIRED_KEYS | _SSH_OPTION_KEYS):
        raise _Refused(PLACE_CATALOGUE_PLACE_INVALID)
    ssh_config = value.get('ssh_config', False)
    if type(ssh_config) is not bool:
        raise _Refused(PLACE_CATALOGUE_PLACE_INVALID)
    for key, (low, high) in _SSH_OPTION_BOUNDS.items():
        if key in value and (type(value[key]) is not int or
                             not low <= value[key] <= high):
            raise _Refused(PLACE_CATALOGUE_PLACE_INVALID)
    return {
        'id': place_id,
        'kind': kind,
        'host': _checked_host(value['host']),
        'user': _checked_user(value['user']),
        'ssh_config': ssh_config,
        'connect_timeout': value.get('connect_timeout'),
        'keepalive_interval': value.get('keepalive_interval'),
        'repo_path': _checked_remote_path(
            value['repo_path'], PLACE_CATALOGUE_PLACE_INVALID),
        'python': _checked_remote_path(
            value['python'], PLACE_CATALOGUE_PLACE_INVALID),
        'capacity': _checked_capacity(value['capacity']),
        'routes': _checked_routes(value['routes']),
    }


def _checked_catalogue(data: Any) -> dict[str, dict[str, Any]]:
    if type(data) is not dict or set(data) != {'places'}:
        raise _Refused(PLACE_CATALOGUE_SHAPE_INVALID)
    entries = data['places']
    if type(entries) is not list or len(entries) > MAX_PLACES:
        raise _Refused(PLACE_CATALOGUE_SHAPE_INVALID)
    places: dict[str, dict[str, Any]] = {}
    for entry in entries:
        place = _checked_place(entry)
        if place['id'] in places:
            raise _Refused(PLACE_CATALOGUE_DUPLICATE_ID)
        places[place['id']] = place
    return places


def _endpoint(place: dict[str, Any]) -> list[str]:
    kind = place['kind']
    if kind == 'ssh':
        return ['ssh', place['host'], place['user']]
    if kind == 'ci':
        return ['ci', place['workflow']]
    return ['local']


def _valid_endpoint(endpoint: Any) -> bool:
    if type(endpoint) is not list or not all(
            type(part) is str and part for part in endpoint):
        return False
    kind = endpoint[0] if endpoint else None
    if kind == 'local':
        return len(endpoint) == 1
    if kind == 'ci':
        if len(endpoint) != 2:
            return False
        try:
            _checked_workflow(endpoint[1])
        except _Refused:
            return False
        return True
    if kind == 'ssh':
        if len(endpoint) != 3:
            return False
        try:
            remote_run_process._validate_host(endpoint[1])
            remote_run_process._validate_user(endpoint[2])
        except RouteError:
            return False
        return True
    return False


def _check_history_file(info: os.stat_result) -> None:
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
            stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or
            info.st_size > HISTORY_MAX_BYTES):
        raise _Refused(PLACE_CATALOGUE_HISTORY_INVALID)


def _read_history(path: Path) -> dict[str, list[str]]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK |
                     os.O_CLOEXEC)
    except FileNotFoundError:
        return {}
    except OSError:
        raise _Refused(PLACE_CATALOGUE_HISTORY_INVALID) from None
    try:
        try:
            _check_history_file(os.fstat(fd))
        except OSError:
            raise _Refused(PLACE_CATALOGUE_HISTORY_INVALID) from None
        raw = b''
        while len(raw) <= HISTORY_MAX_BYTES:
            try:
                chunk = os.read(fd, HISTORY_MAX_BYTES + 1 - len(raw))
            except OSError:
                raise _Refused(PLACE_CATALOGUE_HISTORY_INVALID) from None
            if not chunk:
                break
            raw += chunk
    finally:
        os.close(fd)
    if not raw or len(raw) > HISTORY_MAX_BYTES:
        raise _Refused(PLACE_CATALOGUE_HISTORY_INVALID)
    data = _parse_json(raw, PLACE_CATALOGUE_HISTORY_INVALID)
    if (type(data) is not dict or set(data) != {'format', 'places'} or
            type(data['format']) is not int or data['format'] != 1 or
            type(data['places']) is not dict or
            len(data['places']) > HISTORY_MAX_IDS):
        raise _Refused(PLACE_CATALOGUE_HISTORY_INVALID)
    names: dict[str, list[str]] = {}
    for place_id, endpoint in data['places'].items():
        if (_ID.fullmatch(place_id) is None or not _valid_endpoint(endpoint)):
            raise _Refused(PLACE_CATALOGUE_HISTORY_INVALID)
        names[place_id] = list(endpoint)
    return names


def _write_history(path: Path, names: dict[str, list[str]]) -> None:
    data = json.dumps({'format': 1, 'places': names}, sort_keys=True,
                      separators=(',', ':')).encode('utf-8')
    if len(data) > HISTORY_MAX_BYTES or len(names) > HISTORY_MAX_IDS:
        raise _Refused(PLACE_CATALOGUE_HISTORY_INVALID)
    temporary = path.with_name(
        '.%s.%s' % (PLACE_HISTORY_NAME, secrets.token_hex(8)))
    try:
        fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temporary, path)
    except _Refused:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise _Refused(PLACE_CATALOGUE_HISTORY_UNWRITABLE) from None


def _check_endpoint_bindings(names: dict[str, list[str]],
                             places: dict[str, dict[str, Any]]) -> None:
    for place_id, place in places.items():
        endpoint = _endpoint(place)
        if place_id in names and names[place_id] != endpoint:
            raise _Refused(PLACE_CATALOGUE_ENDPOINT_CHANGED)


def _checked_existing_endpoints(raw: bytes | None) -> dict[str, list[str]]:
    """Return endpoints of an existing catalogue document, ignoring bad bytes."""
    if raw is None:
        return {}
    try:
        places = _checked_catalogue(_parse_json(raw, PLACE_CATALOGUE_JSON_INVALID))
    except _Refused:
        return {}
    return {place_id: _endpoint(place) for place_id, place in places.items()}


def _bind_place_ids(catalogue_path: str, places: dict[str, dict[str, Any]]) -> None:
    if not places:
        return
    path = history_path_for(catalogue_path)
    lock_path = path.with_name(PLACE_HISTORY_NAME + '.lock')
    try:
        lock = os.open(
            lock_path,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
    except OSError:
        raise _Refused(PLACE_CATALOGUE_HISTORY_UNWRITABLE) from None
    try:
        try:
            info = os.fstat(lock)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()):
                raise _Refused(PLACE_CATALOGUE_HISTORY_UNWRITABLE)
            if stat.S_IMODE(info.st_mode) != 0o600:
                os.fchmod(lock, 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError:
            raise _Refused(PLACE_CATALOGUE_HISTORY_UNWRITABLE) from None
        names = _read_history(path)
        added: dict[str, list[str]] = {}
        for place_id, place in places.items():
            endpoint = _endpoint(place)
            if place_id in names:
                if names[place_id] != endpoint:
                    raise _Refused(PLACE_CATALOGUE_ENDPOINT_CHANGED)
            else:
                added[place_id] = endpoint
        if added:
            _write_history(path, {**names, **added})
    finally:
        os.close(lock)


def check_planned_catalogue(path: str | Path, raw: bytes, *,
                            previous: bytes | None = None) -> dict[str, Any]:
    """Check planned catalogue bytes without writing the catalogue or history.

    The planned bytes pass the catalogue's own size, strict JSON and field
    checks. Endpoint bindings are checked read-only against the history file
    and, when given, the previous catalogue bytes. Nothing is created.
    """
    try:
        checked = _checked_path(path)
        if len(raw) > MAX_CATALOGUE_BYTES:
            raise _Refused(PLACE_CATALOGUE_TOO_LARGE)
        places = _checked_catalogue(
            _parse_json(raw, PLACE_CATALOGUE_JSON_INVALID))
        names = _read_history(history_path_for(checked))
        _check_endpoint_bindings(names, places)
        _check_endpoint_bindings(_checked_existing_endpoints(previous), places)
        return {'ok': True, 'code': PLACE_CATALOGUE_OK, 'places': places}
    except _Refused as exc:
        return _refusal(exc.code)


def check_catalogue_readonly(path: str | Path) -> dict[str, Any]:
    """Read and check the catalogue like the reader does, without binding ids.

    The history file is only read; no lock or history write is performed.
    """
    try:
        checked = _checked_path(path)
        raw = _read_bytes(checked)
        if raw is None:
            return {'ok': True, 'code': PLACE_CATALOGUE_ABSENT, 'places': {}}
        places = _checked_catalogue(
            _parse_json(raw, PLACE_CATALOGUE_JSON_INVALID))
        names = _read_history(history_path_for(checked))
        _check_endpoint_bindings(names, places)
        return {'ok': True, 'code': PLACE_CATALOGUE_OK, 'places': places}
    except _Refused as exc:
        return _refusal(exc.code)


def read_place_catalogue(path: str | Path | None = None) -> dict[str, Any]:
    """Read and check the catalogue at ``path`` (default: user places.json).

    Returns ``{'ok', 'code', 'places'}``. ``ok`` is True with
    ``PLACE_CATALOGUE_OK`` and the checked places by id, or with
    ``PLACE_CATALOGUE_ABSENT`` and no places when there is no file. Every
    refusal has ``ok`` False and a code from ``REFUSAL_CODES``.
    """
    try:
        checked = _checked_path(default_path() if path is None else path)
        raw = _read_bytes(checked)
        if raw is None:
            return {'ok': True, 'code': PLACE_CATALOGUE_ABSENT, 'places': {}}
        places = _checked_catalogue(
            _parse_json(raw, PLACE_CATALOGUE_JSON_INVALID))
        _bind_place_ids(checked, places)
        return {'ok': True, 'code': PLACE_CATALOGUE_OK, 'places': places}
    except _Refused as exc:
        return _refusal(exc.code)

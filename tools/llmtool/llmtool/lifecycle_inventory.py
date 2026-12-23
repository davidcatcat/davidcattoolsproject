"""Read-only inventory of per-user llmtool configuration files.

Reports the presence, schema version, and readability/refusal state of each
per-user file in the directory returned by
``user_config_paths.user_config_dir``.  Performs no writes, prints nothing,
returns no file contents or values other than the integer ``schema_version``,
and reads nothing outside that directory.
"""

from __future__ import annotations

from dataclasses import dataclass
import errno
import json
import os
from posixpath import join as posix_join
import stat
from typing import Mapping

from . import config as llmtool_config
from . import remote_check_setting
from . import user_config_places_plan, user_config_plan
from .user_config_paths import user_config_dir

__all__ = (
    'CONFIG_FILE',
    'DEPLOYMENT_FILE',
    'FORMAL_REVIEW_FILE',
    'GATEWAY_PROFILES_FILE',
    'MAX_FILE_BYTES',
    'OWNER_ANCHORS_FILE',
    'PER_USER_FILES',
    'PLACES_FILE',
    'POLICY_FILE',
    'REGISTRY_FILE',
    'REMOTE_CHECK_SETTING_FILE',
    'REVIEWERS_FILE',
    'ROUTES_FILE',
    'SINGLE_AI_MODE_FILE',
    'STATE_ABSENT',
    'STATE_REFUSED',
    'STATE_UNREADABLE',
    'STATE_UNVERSIONED',
    'STATE_VERSIONED',
    'TRUST_FILE',
    'VALIDATED_READ_CACHE_FILE',
    'PerUserFileStatus',
    'inventory_per_user_files',
    'inventory_trust_file',
)

CONFIG_FILE = 'config.yaml'
POLICY_FILE = user_config_plan.POLICY_FILE
ROUTES_FILE = user_config_plan.ROUTES_FILE
SINGLE_AI_MODE_FILE = user_config_plan.SINGLE_AI_MODE_FILE
PLACES_FILE = user_config_places_plan.PLACES_FILE
DEPLOYMENT_FILE = user_config_places_plan.DEPLOYMENT_FILE
REGISTRY_FILE = 'registry.json'
OWNER_ANCHORS_FILE = 'owner-anchors.json'
REVIEWERS_FILE = 'reviewers.json'
FORMAL_REVIEW_FILE = 'formal-review.json'
VALIDATED_READ_CACHE_FILE = 'validated-read-cache.json'
GATEWAY_PROFILES_FILE = 'gateway-profiles.json'
REMOTE_CHECK_SETTING_FILE = remote_check_setting.SETTING_NAME
TRUST_FILE = 'trust.json'

PER_USER_FILES = (
    CONFIG_FILE,
    POLICY_FILE,
    ROUTES_FILE,
    SINGLE_AI_MODE_FILE,
    PLACES_FILE,
    DEPLOYMENT_FILE,
    REGISTRY_FILE,
    OWNER_ANCHORS_FILE,
    REVIEWERS_FILE,
    FORMAL_REVIEW_FILE,
    VALIDATED_READ_CACHE_FILE,
    GATEWAY_PROFILES_FILE,
    REMOTE_CHECK_SETTING_FILE,
)

STATE_ABSENT = 'absent'
STATE_VERSIONED = 'versioned'
STATE_UNVERSIONED = 'unversioned'
STATE_UNREADABLE = 'unreadable'
STATE_REFUSED = 'refused'

MAX_FILE_BYTES = llmtool_config.CONFIG_LIMIT
_MAX_JSON_DEPTH = 64


@dataclass(frozen=True)
class PerUserFileStatus:
    """Read-only status of one per-user file in the configuration directory."""

    name: str
    path: str
    state: str
    schema_version: int | None = None


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _refuse_constant(_name):
    raise ValueError('non-finite constant')


def _json_depth_within(text: str, limit: int) -> bool:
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
            if depth > limit:
                return False
        elif char in ']}':
            depth = max(0, depth - 1)
    return True


def _is_owned_by_current_user(info: os.stat_result) -> bool:
    if not hasattr(os, 'geteuid'):
        return True
    return info.st_uid == os.geteuid()


def _check_directory(config_dir: str) -> str | None:
    """Return None when ``config_dir`` is usable, ``STATE_ABSENT`` if missing,
    or ``STATE_REFUSED`` / ``STATE_UNREADABLE`` if invalid."""
    try:
        info = os.lstat(config_dir)
    except FileNotFoundError:
        return STATE_ABSENT
    except NotADirectoryError:
        return STATE_REFUSED
    except OSError:
        return STATE_REFUSED
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return STATE_REFUSED
    if not _is_owned_by_current_user(info):
        return STATE_REFUSED
    return None


def _read_regular_bytes(path: str) -> tuple[str, bytes | None]:
    """Safely read up to ``MAX_FILE_BYTES`` from a regular, user-owned file."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return STATE_ABSENT, None
    except NotADirectoryError:
        return STATE_REFUSED, None
    except OSError:
        return STATE_REFUSED, None

    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return STATE_REFUSED, None
    if not _is_owned_by_current_user(info):
        return STATE_REFUSED, None
    if info.st_size > MAX_FILE_BYTES:
        return STATE_UNREADABLE, None

    flags = (
        os.O_RDONLY
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_NONBLOCK', 0)
        | getattr(os, 'O_CLOEXEC', 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENXIO):
            return STATE_REFUSED, None
        return STATE_UNREADABLE, None

    try:
        finfo = os.fstat(fd)
        if not stat.S_ISREG(finfo.st_mode) or not _is_owned_by_current_user(finfo):
            return STATE_REFUSED, None
        if finfo.st_size > MAX_FILE_BYTES:
            return STATE_UNREADABLE, None

        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, MAX_FILE_BYTES + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_FILE_BYTES:
                return STATE_UNREADABLE, None
        return 'ok', b''.join(chunks)
    except OSError:
        return STATE_UNREADABLE, None
    finally:
        os.close(fd)


def _classify_mapping(document) -> tuple[str, int | None]:
    if type(document) is not dict:
        return STATE_UNREADABLE, None
    if 'schema_version' not in document:
        return STATE_UNVERSIONED, None
    version = document['schema_version']
    if type(version) is int:
        return STATE_VERSIONED, version
    return STATE_UNREADABLE, None


def _inspect_json_bytes(raw: bytes) -> tuple[str, int | None]:
    if raw.startswith(b'\xef\xbb\xbf'):
        return STATE_UNREADABLE, None
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        return STATE_UNREADABLE, None
    if not _json_depth_within(text, _MAX_JSON_DEPTH):
        return STATE_UNREADABLE, None
    try:
        document = json.loads(
            text,
            object_pairs_hook=_unique_pairs,
            parse_constant=_refuse_constant,
        )
    except (ValueError, RecursionError):
        return STATE_UNREADABLE, None
    return _classify_mapping(document)


def _inspect_yaml_bytes(raw: bytes) -> tuple[str, int | None]:
    yaml = llmtool_config.yaml_module()

    class _StrictLoader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise ValueError('YAML aliases are not supported')
            return super().compose_node(parent, index)

        def construct_mapping(self, node, deep=False):
            result = {}
            for key_node, value_node in node.value:
                key = self.construct_object(key_node, deep=deep)
                if not isinstance(key, str) or key in result:
                    raise ValueError('keys must be unique strings')
                result[key] = self.construct_object(value_node, deep=deep)
            return result

    try:
        text = raw.decode('utf-8')
        document = yaml.load(text, Loader=_StrictLoader)
    except (yaml.YAMLError, UnicodeError, RecursionError, ValueError):
        return STATE_UNREADABLE, None
    if document is None:
        return STATE_UNVERSIONED, None
    return _classify_mapping(document)


def _inspect_file(name: str, path: str) -> PerUserFileStatus:
    read_status, raw = _read_regular_bytes(path)
    if read_status != 'ok':
        return PerUserFileStatus(name=name, path=path, state=read_status)
    assert raw is not None
    if name == CONFIG_FILE:
        state, version = _inspect_yaml_bytes(raw)
    else:
        state, version = _inspect_json_bytes(raw)
    return PerUserFileStatus(
        name=name,
        path=path,
        state=state,
        schema_version=version,
    )


def _inventory_name_in_dir(
    config_dir: str,
    dir_state: str | None,
    name: str,
) -> PerUserFileStatus:
    path = posix_join(config_dir, name)
    if dir_state is not None:
        return PerUserFileStatus(name=name, path=path, state=dir_state)
    return _inspect_file(name, path)


def inventory_per_user_files(
    env: Mapping[str, str],
    home: str | os.PathLike[str],
) -> tuple[PerUserFileStatus, ...]:
    """Return the read-only inventory of per-user llmtool files.

    Resolves the per-user configuration directory via
    ``user_config_paths.user_config_dir`` for ``env`` and ``home``, then
    inspects each file in ``PER_USER_FILES`` without writing, printing, or
    returning any file content or value other than the integer
    ``schema_version``.
    """
    config_dir = user_config_dir(env, os.fspath(home))
    dir_state = _check_directory(config_dir)
    return tuple(
        _inventory_name_in_dir(config_dir, dir_state, name)
        for name in PER_USER_FILES
    )


def inventory_trust_file(
    env: Mapping[str, str],
    home: str | os.PathLike[str],
) -> PerUserFileStatus:
    """Return the read-only status of the per-user legacy ``trust.json`` file.

    Resolves the per-user configuration directory via
    ``user_config_paths.user_config_dir`` for ``env`` and ``home``, then
    inspects ``TRUST_FILE`` with the same state and ``schema_version``
    rules as ``inventory_per_user_files``, returning no file content or
    value other than the integer ``schema_version``.
    """
    config_dir = user_config_dir(env, os.fspath(home))
    dir_state = _check_directory(config_dir)
    return _inventory_name_in_dir(config_dir, dir_state, TRUST_FILE)

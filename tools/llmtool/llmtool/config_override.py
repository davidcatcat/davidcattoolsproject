"""Resolve per-user configuration overrides before shipped defaults.

A13.4 packaging rules: a valid per-user file in the user configuration
directory overrides the shipped default, while an invalid per-user file
refuses fail-closed without falling back to the shipped default.
"""

from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path, PurePosixPath
import stat

from .resource_locator import (
    AMBIGUOUS_RESOURCE_CODE,
    MAX_RESOURCE_BYTES,
    ResourceLocatorError,
    _read_regular_file,
    _validate_resource_name,
    locate_resource,
)
from .user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
    UserConfigDirError,
    user_config_dir,
)

__all__ = (
    'ConfigOverrideError',
    'DEFAULT_MISSING_CODE',
    'INVALID_ENV_CODE',
    'SHIPPED_DEFAULT',
    'USER_OVERRIDE',
    'USER_OVERRIDE_INVALID_CODE',
    'resolve_config_resource',
)

USER_OVERRIDE = 'USER_OVERRIDE'
SHIPPED_DEFAULT = 'SHIPPED_DEFAULT'

USER_OVERRIDE_INVALID_CODE = 'USER_OVERRIDE_INVALID'
DEFAULT_MISSING_CODE = 'CONFIG_RESOURCE_MISSING'
INVALID_ENV_CODE = 'CONFIG_ENV_INVALID'


class ConfigOverrideError(ResourceLocatorError):
    """Raised when configuration override resolution refuses fail-closed."""

    def __init__(self, code):
        super().__init__(code, 'configuration override lookup refused; details omitted')


def _normalize_home(home):
    if not isinstance(home, (str, os.PathLike)):
        raise ConfigOverrideError(INVALID_ENV_CODE)
    home_fspath = os.fspath(home)
    if type(home_fspath) is not str or not home_fspath:
        raise ConfigOverrideError(INVALID_ENV_CODE)
    if not PurePosixPath(home_fspath).is_absolute():
        raise ConfigOverrideError(INVALID_ENV_CODE)
    return home_fspath


def _resolve_user_config_dir(env, home):
    if not isinstance(env, Mapping):
        raise ConfigOverrideError(INVALID_ENV_CODE)
    home_str = _normalize_home(home)
    if XDG_CONFIG_HOME_ENV in env:
        raw_xdg = env[XDG_CONFIG_HOME_ENV]
        if raw_xdg is not None and type(raw_xdg) is not str:
            raise ConfigOverrideError(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)
    try:
        config_dir_str = user_config_dir(env, home_str)
    except UserConfigDirError as exc:
        raise ConfigOverrideError(exc.code) from None
    if not PurePosixPath(config_dir_str).is_absolute():
        raise ConfigOverrideError(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)
    return Path(config_dir_str)


def _check_user_override(config_dir, resource_name, max_bytes):
    """Return ``Path`` if a valid per-user override exists, or ``None`` if absent.

    Refuses with ``ConfigOverrideError(USER_OVERRIDE_INVALID_CODE)`` when the
    user config directory or override entry exists but is not a valid regular,
    non-symlink file within ``max_bytes``.
    """
    try:
        dir_stat = config_dir.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise ConfigOverrideError(USER_OVERRIDE_INVALID_CODE) from None

    if stat.S_ISLNK(dir_stat.st_mode) or not stat.S_ISDIR(dir_stat.st_mode):
        raise ConfigOverrideError(USER_OVERRIDE_INVALID_CODE)

    override_path = config_dir / resource_name
    try:
        raw = _read_regular_file(override_path, USER_OVERRIDE_INVALID_CODE, max_bytes)
    except ResourceLocatorError as exc:
        raise ConfigOverrideError(exc.code) from None

    if raw is None:
        return None
    return override_path


def resolve_config_resource(
    env,
    home,
    resource_name,
    candidate_dirs,
    *,
    missing_code=DEFAULT_MISSING_CODE,
    ambiguous_code=AMBIGUOUS_RESOURCE_CODE,
    max_bytes=MAX_RESOURCE_BYTES,
):
    """Resolve one configuration resource from user override or shipped defaults.

    Takes an explicit ``env`` mapping, a ``home`` path, ``resource_name``, and
    ordered ``candidate_dirs`` for shipped defaults. Returns ``(path, source)``
    where ``source`` is ``USER_OVERRIDE`` or ``SHIPPED_DEFAULT``.
    """
    if type(missing_code) is not str or not missing_code:
        raise ValueError('missing_code must be a non-empty string')
    if type(ambiguous_code) is not str or not ambiguous_code:
        raise ValueError('ambiguous_code must be a non-empty string')
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError('max_bytes must be a non-negative integer')
    if not _validate_resource_name(resource_name):
        raise ConfigOverrideError(missing_code)

    config_dir = _resolve_user_config_dir(env, home)
    override_path = _check_user_override(config_dir, resource_name, max_bytes)
    if override_path is not None:
        return override_path, USER_OVERRIDE

    shipped_path = locate_resource(
        resource_name,
        candidate_dirs,
        missing_code,
        ambiguous_code=ambiguous_code,
        max_bytes=max_bytes,
    )
    return shipped_path, SHIPPED_DEFAULT

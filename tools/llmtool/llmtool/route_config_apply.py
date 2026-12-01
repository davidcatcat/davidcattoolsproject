"""Preview and apply per-user developer routes overrides.

Supports a two-step setup wizard flow:
1. ``preview_route_config`` validates a proposed route mapping with the strict
   loader, computes canonical JSON bytes and their sha256 digest, resolves the
   active configuration source, and produces a unified diff without writing.
2. ``apply_route_config`` re-validates and checks the confirmed sha256 digest,
   creates a missing user configuration directory as owner-only, and writes the
   per-user file atomically when its contents differ.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import difflib
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile

from .config_override import (
    INVALID_ENV_CODE,
    SHIPPED_DEFAULT,
    USER_OVERRIDE,
    USER_OVERRIDE_INVALID_CODE,
    ConfigOverrideError,
    resolve_config_resource,
)
from .developer_routes import RouteError, load_route_config
from .project_atomic_write import (
    ProjectWriteError,
    create_project_directory,
    write_project_file,
)
from .user_config_paths import (
    CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE,
    XDG_CONFIG_HOME_ENV,
    UserConfigDirError,
    user_config_dir,
)

__all__ = (
    'DEVELOPER_ROUTES_RESOURCE',
    'ROUTE_CONFIG_DIGEST_MISMATCH_CODE',
    'ROUTE_CONFIG_INVALID_CODE',
    'RouteConfigApplyError',
    'RouteConfigApplyResult',
    'RouteConfigPreview',
    'apply_route_config',
    'preview_route_config',
)

DEVELOPER_ROUTES_RESOURCE = 'developer-routes.json'
ROUTE_CONFIG_INVALID_CODE = 'ROUTE_CONFIG_INVALID'
ROUTE_CONFIG_DIGEST_MISMATCH_CODE = 'ROUTE_CONFIG_DIGEST_MISMATCH'


class RouteConfigApplyError(Exception):
    """Raised when route configuration preview or apply refuses fail-closed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RouteConfigPreview:
    """Result of previewing a proposed per-user developer routes override."""

    canonical_bytes: bytes
    sha256: str
    source: str
    diff: str


@dataclass(frozen=True)
class RouteConfigApplyResult:
    """Result of applying a confirmed per-user developer routes override."""

    path: Path
    sha256: str
    source: str
    wrote: bool


def _default_candidate_dirs() -> tuple[Path, ...]:
    return (Path(__file__).resolve().parents[1],)


def _resolve_env_and_home(
    env: Mapping[str, str] | None,
    home: str | os.PathLike[str] | None,
) -> tuple[Mapping[str, str], str | os.PathLike[str]]:
    resolved_env: Mapping[str, str] = os.environ if env is None else env
    if not isinstance(resolved_env, Mapping):
        raise RouteConfigApplyError(INVALID_ENV_CODE)
    if home is None:
        env_home = resolved_env.get('HOME')
        resolved_home: str | os.PathLike[str] = (
            env_home if type(env_home) is str and env_home else Path.home()
        )
    else:
        resolved_home = home
    return resolved_env, resolved_home


def _resolve_user_config_dir(
    env: Mapping[str, str],
    home: str | os.PathLike[str],
) -> Path:
    if not isinstance(home, (str, os.PathLike)):
        raise RouteConfigApplyError(INVALID_ENV_CODE)
    home_str = os.fspath(home)
    if type(home_str) is not str or not home_str or not os.path.isabs(home_str):
        raise RouteConfigApplyError(INVALID_ENV_CODE)
    if XDG_CONFIG_HOME_ENV in env:
        raw_xdg = env[XDG_CONFIG_HOME_ENV]
        if raw_xdg is not None and type(raw_xdg) is not str:
            raise RouteConfigApplyError(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)
    try:
        config_dir_str = user_config_dir(env, home_str)
    except UserConfigDirError as exc:
        raise RouteConfigApplyError(exc.code) from None
    if not os.path.isabs(config_dir_str):
        raise RouteConfigApplyError(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)
    return Path(config_dir_str)


def _plain_json_value(value: object) -> object:
    if isinstance(value, Mapping):
        plain: dict[object, object] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise RouteConfigApplyError(ROUTE_CONFIG_INVALID_CODE)
            plain[key] = _plain_json_value(item)
        return plain
    if isinstance(value, list):
        return [_plain_json_value(item) for item in value]
    if isinstance(value, tuple):
        raise RouteConfigApplyError(ROUTE_CONFIG_INVALID_CODE)
    return value


def _canonicalize_and_validate(document: Mapping[str, object]) -> bytes:
    if not isinstance(document, Mapping):
        raise RouteConfigApplyError(ROUTE_CONFIG_INVALID_CODE)
    plain = _plain_json_value(document)
    try:
        canonical_text = json.dumps(
            plain,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        ) + '\n'
    except (TypeError, ValueError):
        raise RouteConfigApplyError(ROUTE_CONFIG_INVALID_CODE) from None
    canonical_bytes = canonical_text.encode('utf-8')

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir) / DEVELOPER_ROUTES_RESOURCE
        descriptor = os.open(
            tmp_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_CLOEXEC', 0),
            0o600,
        )
        try:
            with os.fdopen(descriptor, 'wb', closefd=True) as stream:
                stream.write(canonical_bytes)
        except OSError:
            raise RouteConfigApplyError(ROUTE_CONFIG_INVALID_CODE) from None
        try:
            load_route_config(tmp_path)
        except RouteError:
            raise RouteConfigApplyError(ROUTE_CONFIG_INVALID_CODE) from None
    return canonical_bytes


def _read_regular_file_bytes(path: Path) -> bytes:
    flags = (
        os.O_RDONLY
        | getattr(os, 'O_NONBLOCK', 0)
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_CLOEXEC', 0)
    )
    descriptor = os.open(path, flags)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE)
        with os.fdopen(descriptor, 'rb', closefd=True) as stream:
            descriptor = -1
            return stream.read()
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _ensure_owner_only_config_dir(config_dir: Path) -> None:
    try:
        dir_stat = config_dir.lstat()
    except FileNotFoundError:
        dir_stat = None
    except OSError:
        raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE) from None

    if dir_stat is not None:
        if stat.S_ISLNK(dir_stat.st_mode) or not stat.S_ISDIR(dir_stat.st_mode):
            raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE)
        return

    parent = config_dir.parent
    try:
        parent_stat = parent.lstat()
    except FileNotFoundError:
        try:
            os.makedirs(parent, mode=0o700, exist_ok=True)
        except OSError:
            raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE) from None
    except OSError:
        raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE) from None
    else:
        if not stat.S_ISDIR(parent_stat.st_mode):
            raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE)

    try:
        create_project_directory(config_dir)
    except ProjectWriteError as exc:
        raise RouteConfigApplyError(exc.code) from None


def _fsync_directory(directory: Path) -> None:
    flags = (
        os.O_RDONLY
        | getattr(os, 'O_DIRECTORY', 0)
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_CLOEXEC', 0)
    )
    descriptor = os.open(directory, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _verify_existing_regular_target(
    target_path: Path,
    expected_stat: os.stat_result,
) -> None:
    flags = (
        os.O_RDONLY
        | getattr(os, 'O_NONBLOCK', 0)
        | getattr(os, 'O_NOFOLLOW', 0)
        | getattr(os, 'O_CLOEXEC', 0)
    )
    try:
        descriptor = os.open(target_path, flags)
    except OSError:
        raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE) from None
    try:
        info = os.fstat(descriptor)
    except OSError:
        raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE) from None
    finally:
        os.close(descriptor)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_ino != expected_stat.st_ino
        or info.st_dev != expected_stat.st_dev
    ):
        raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE)


def _write_target_via_project_helper(
    config_dir: Path,
    target_path: Path,
    raw: bytes,
    expected_target_stat: os.stat_result | None,
) -> None:
    staging_path = config_dir / (
        '.' + DEVELOPER_ROUTES_RESOURCE + '.' + secrets.token_hex(12)
    )
    try:
        write_project_file(staging_path, raw)
    except ProjectWriteError as exc:
        raise RouteConfigApplyError(exc.code) from None

    try:
        if expected_target_stat is None:
            try:
                os.link(staging_path, target_path)
            except FileExistsError:
                raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE) from None
            except OSError:
                raise RouteConfigApplyError('PROJECT_WRITE_FAILED') from None
            try:
                os.unlink(staging_path)
                _fsync_directory(config_dir)
            except OSError:
                raise RouteConfigApplyError('PROJECT_WRITE_FAILED') from None
        else:
            _verify_existing_regular_target(target_path, expected_target_stat)
            try:
                os.replace(staging_path, target_path)
                _fsync_directory(config_dir)
            except OSError:
                raise RouteConfigApplyError('PROJECT_WRITE_FAILED') from None
    finally:
        try:
            staging_path.unlink()
        except OSError:
            pass


def preview_route_config(
    document: Mapping[str, object],
    *,
    env: Mapping[str, str] | None = None,
    home: str | os.PathLike[str] | None = None,
    candidate_dirs: tuple[str | os.PathLike[str], ...] | list[str | os.PathLike[str]] | None = None,
) -> RouteConfigPreview:
    """Validate *document* and preview a per-user developer routes override.

    Returns canonical JSON bytes, their sha256 hex digest, the active source
    (``USER_OVERRIDE`` or ``SHIPPED_DEFAULT``), and a unified diff against the
    currently active file. Writes nothing to the user configuration directory.
    """
    resolved_env, resolved_home = _resolve_env_and_home(env, home)
    dirs = _default_candidate_dirs() if candidate_dirs is None else candidate_dirs
    canonical_bytes = _canonicalize_and_validate(document)
    digest = hashlib.sha256(canonical_bytes).hexdigest()

    try:
        current_path, source = resolve_config_resource(
            resolved_env,
            resolved_home,
            DEVELOPER_ROUTES_RESOURCE,
            dirs,
        )
    except ConfigOverrideError as exc:
        raise RouteConfigApplyError(exc.code) from None

    try:
        current_text = _read_regular_file_bytes(current_path).decode('utf-8')
    except (OSError, UnicodeError):
        raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE) from None

    proposed_text = canonical_bytes.decode('utf-8')
    diff = ''.join(
        difflib.unified_diff(
            current_text.splitlines(keepends=True),
            proposed_text.splitlines(keepends=True),
            fromfile=source,
            tofile='PROPOSED',
        )
    )
    return RouteConfigPreview(
        canonical_bytes=canonical_bytes,
        sha256=digest,
        source=source,
        diff=diff,
    )


def apply_route_config(
    confirmed_sha256: str,
    document: Mapping[str, object],
    *,
    env: Mapping[str, str] | None = None,
    home: str | os.PathLike[str] | None = None,
    candidate_dirs: tuple[str | os.PathLike[str], ...] | list[str | os.PathLike[str]] | None = None,
) -> RouteConfigApplyResult:
    """Apply a confirmed per-user developer routes override atomically.

    Recomputes the preview, refuses if *confirmed_sha256* does not match,
    creates a missing user configuration directory as owner-only, refuses a
    symlink or non-regular existing file, and is a no-op when repeated with
    the same canonical contents.
    """
    if type(confirmed_sha256) is not str or not confirmed_sha256:
        raise RouteConfigApplyError(ROUTE_CONFIG_DIGEST_MISMATCH_CODE)

    resolved_env, resolved_home = _resolve_env_and_home(env, home)
    preview = preview_route_config(
        document,
        env=resolved_env,
        home=resolved_home,
        candidate_dirs=candidate_dirs,
    )
    if not hmac.compare_digest(confirmed_sha256, preview.sha256):
        raise RouteConfigApplyError(ROUTE_CONFIG_DIGEST_MISMATCH_CODE)

    config_dir = _resolve_user_config_dir(resolved_env, resolved_home)
    _ensure_owner_only_config_dir(config_dir)
    target_path = config_dir / DEVELOPER_ROUTES_RESOURCE

    try:
        target_stat = target_path.lstat()
    except FileNotFoundError:
        target_stat = None
    except OSError:
        raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE) from None

    if target_stat is not None:
        if stat.S_ISLNK(target_stat.st_mode) or not stat.S_ISREG(target_stat.st_mode):
            raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE)
        try:
            existing_bytes = _read_regular_file_bytes(target_path)
        except OSError:
            raise RouteConfigApplyError(USER_OVERRIDE_INVALID_CODE) from None
        if existing_bytes == preview.canonical_bytes:
            return RouteConfigApplyResult(
                path=target_path,
                sha256=preview.sha256,
                source=preview.source,
                wrote=False,
            )

    _write_target_via_project_helper(
        config_dir,
        target_path,
        preview.canonical_bytes,
        target_stat,
    )

    return RouteConfigApplyResult(
        path=target_path,
        sha256=preview.sha256,
        source=preview.source,
        wrote=True,
    )

"""Stdlib-only reader for the per-user Owner-controlled anchors file."""

from __future__ import annotations

import errno
import json
import os
from pathlib import PurePosixPath
import pwd
import re
import stat
import sys

__all__ = (
    "ANCHORS_FILENAME",
    "CODE_ANCESTOR_INVALID",
    "CODE_CHANGED_DURING_READ",
    "CODE_DIRECTORY_NOT_PRIVATE",
    "CODE_FIELD_INVALID",
    "CODE_HOME_INVALID",
    "CODE_IDENTITY_INVALID",
    "CODE_INSIDE_WORKTREE",
    "CODE_INVALID",
    "CODE_LINK",
    "CODE_MISSING",
    "CODE_NOT_OWNED",
    "CODE_NOT_REGULAR_FILE",
    "CODE_READABLE_BY_OTHERS",
    "CODE_TOO_LARGE",
    "CODE_UNREADABLE",
    "CODE_UNSUPPORTED_PLATFORM",
    "CODE_VERSION_UNSUPPORTED",
    "CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE",
    "GitHubLogins",
    "GwAgentPolicy",
    "MAX_ANCHORS_BYTES",
    "MAX_JSON_NESTING",
    "OwnerAnchors",
    "OwnerAnchorsError",
    "load_owner_anchors",
)

ANCHORS_FILENAME = "owner-anchors.json"
MAX_ANCHORS_BYTES = 16 * 1024
MAX_JSON_NESTING = 32
SCHEMA_VERSION = 1

_DEFAULT_RELATIVE_CONFIG_DIR = ".config/llmtool"
_XDG_CONFIG_HOME_ENV = "XDG_CONFIG_HOME"
_GITHUB_LOGIN_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_HAS_DIR_FD_SUPPORT = (
    os.name == "posix"
    and hasattr(os, "O_DIRECTORY")
    and hasattr(os, "O_NOFOLLOW")
)

CODE_MISSING = "OWNER_ANCHORS_MISSING"
CODE_NOT_REGULAR_FILE = "OWNER_ANCHORS_NOT_REGULAR_FILE"
CODE_LINK = "OWNER_ANCHORS_LINK"
CODE_NOT_OWNED = "OWNER_ANCHORS_NOT_OWNED"
CODE_READABLE_BY_OTHERS = "OWNER_ANCHORS_READABLE_BY_OTHERS"
CODE_TOO_LARGE = "OWNER_ANCHORS_TOO_LARGE"
CODE_INVALID = "OWNER_ANCHORS_INVALID"
CODE_VERSION_UNSUPPORTED = "OWNER_ANCHORS_VERSION_UNSUPPORTED"
CODE_FIELD_INVALID = "OWNER_ANCHORS_FIELD_INVALID"

CODE_ANCESTOR_INVALID = "OWNER_ANCHORS_ANCESTOR_INVALID"
CODE_DIRECTORY_NOT_PRIVATE = "OWNER_ANCHORS_DIRECTORY_NOT_PRIVATE"
CODE_INSIDE_WORKTREE = "OWNER_ANCHORS_INSIDE_WORKTREE"
CODE_CHANGED_DURING_READ = "OWNER_ANCHORS_CHANGED_DURING_READ"
CODE_UNREADABLE = "OWNER_ANCHORS_UNREADABLE"
CODE_UNSUPPORTED_PLATFORM = "OWNER_ANCHORS_UNSUPPORTED_PLATFORM"
CODE_IDENTITY_INVALID = "OWNER_ANCHORS_IDENTITY_INVALID"
CODE_HOME_INVALID = "OWNER_ANCHORS_HOME_INVALID"
CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE = "OWNER_ANCHORS_XDG_CONFIG_HOME_NOT_ABSOLUTE"

_TOP_REQUIRED_KEYS = frozenset({"schema_version", "github_logins", "gw_agent_policy"})
_TOP_ALLOWED_KEYS = frozenset(
    {"schema_version", "github_logins", "gw_agent_policy", "retain_release_issues"}
)
_LOGINS_KEYS = frozenset({"owner", "ai"})
_POLICY_REQUIRED_KEYS = frozenset({"issue_number"})
_POLICY_ALLOWED_KEYS = frozenset({"issue_number", "comment_id"})


class OwnerAnchorsError(Exception):
    """Sanitized anchors rejection; ``code`` is the only diagnostic detail."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class _FrozenRecord:
    """Base for immutable anchor value objects without dataclass module-lookup."""

    __slots__ = ()

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return tuple(getattr(self, slot) for slot in self.__slots__) == tuple(
            getattr(other, slot) for slot in other.__slots__
        )

    def __hash__(self) -> int:
        return hash((type(self), *(getattr(self, slot) for slot in self.__slots__)))

    def __repr__(self) -> str:
        fields = ", ".join(f"{slot}={getattr(self, slot)!r}" for slot in self.__slots__)
        return f"{type(self).__name__}({fields})"


class GitHubLogins(_FrozenRecord):
    """Validated GitHub account logins from ``owner-anchors.json``."""

    __slots__ = ("owner", "ai")

    def __init__(self, owner: str, ai: str) -> None:
        object.__setattr__(self, "owner", owner)
        object.__setattr__(self, "ai", ai)


class GwAgentPolicy(_FrozenRecord):
    """Validated ``gw_agent_policy`` anchors from ``owner-anchors.json``."""

    __slots__ = ("issue_number", "comment_id")

    def __init__(self, issue_number: int, comment_id: int | None = None) -> None:
        object.__setattr__(self, "issue_number", issue_number)
        object.__setattr__(self, "comment_id", comment_id)


class OwnerAnchors(_FrozenRecord):
    """Immutable validated contents of ``owner-anchors.json``."""

    __slots__ = (
        "schema_version",
        "github_logins",
        "gw_agent_policy",
        "retain_release_issues",
    )

    def __init__(
        self,
        schema_version: int,
        github_logins: GitHubLogins,
        gw_agent_policy: GwAgentPolicy,
        retain_release_issues: tuple[int, ...] | None = None,
    ) -> None:
        object.__setattr__(self, "schema_version", schema_version)
        object.__setattr__(self, "github_logins", github_logins)
        object.__setattr__(self, "gw_agent_policy", gw_agent_policy)
        object.__setattr__(self, "retain_release_issues", retain_release_issues)


def _fail(code: str) -> None:
    raise OwnerAnchorsError(code)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _constant(_value):
    raise ValueError("invalid constant")


def _check_json_nesting(text: str) -> None:
    """Reject excessive structural nesting independently of json's recursion limit."""
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > MAX_JSON_NESTING:
                raise ValueError("excessive nesting")
        elif char in "]}":
            depth = max(0, depth - 1)


def _is_positive_int(value: object, maximum: int) -> bool:
    return type(value) is int and 1 <= value <= maximum


def _is_valid_login(value: object) -> bool:
    return type(value) is str and _GITHUB_LOGIN_PATTERN.fullmatch(value) is not None


def _resolve_config_dir(env, home: str) -> str:
    raw = env.get(_XDG_CONFIG_HOME_ENV)
    if raw is None:
        return os.path.join(home, _DEFAULT_RELATIVE_CONFIG_DIR)
    if type(raw) is not str or not raw or not PurePosixPath(raw).is_absolute():
        _fail(CODE_XDG_CONFIG_HOME_NOT_ABSOLUTE)
    if os.path.normpath(raw) != raw or os.path.realpath(raw) != raw:
        _fail(CODE_ANCESTOR_INVALID)
    return raw


def _check_directory(fd: int, uid: int, private: bool = False) -> None:
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode):
        _fail(CODE_ANCESTOR_INVALID)
    if private:
        if info.st_uid != uid or (stat.S_IMODE(info.st_mode) & 0o077) != 0:
            _fail(CODE_DIRECTORY_NOT_PRIVATE)
    elif (
        info.st_uid not in (0, uid)
        or (
            stat.S_IMODE(info.st_mode) & 0o022
            and not (info.st_uid == 0 and (info.st_mode & stat.S_ISVTX))
        )
    ):
        _fail(CODE_ANCESTOR_INVALID)


def _file_identity(info: os.stat_result):
    return (
        info.st_dev,
        info.st_ino,
        info.st_uid,
        info.st_mode,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _read_anchors_bytes(config_dir: str, uid: int) -> bytes:
    if not _HAS_DIR_FD_SUPPORT:
        _fail(CODE_UNSUPPORTED_PLATFORM)
    components = [part for part in config_dir.strip("/").split("/") if part]
    if not components:
        _fail(CODE_ANCESTOR_INVALID)

    flags_dir = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    flags_file = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        fd = os.open("/", flags_dir)
    except OSError:
        _fail(CODE_ANCESTOR_INVALID)
    open_fds = [fd]
    try:
        _check_directory(fd, uid, private=False)
        for index, part in enumerate(components):
            try:
                child = os.open(part, flags_dir, dir_fd=fd)
            except FileNotFoundError:
                _fail(CODE_MISSING)
            except OSError:
                _fail(CODE_ANCESTOR_INVALID)
            open_fds.append(child)
            os.close(fd)
            open_fds.remove(fd)
            fd = child
            is_private = index == len(components) - 1
            _check_directory(fd, uid, private=is_private)
            try:
                os.stat(".git", dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            except OSError:
                _fail(CODE_ANCESTOR_INVALID)
            else:
                _fail(CODE_INSIDE_WORKTREE)

        try:
            file_fd = os.open(ANCHORS_FILENAME, flags_file, dir_fd=fd)
        except FileNotFoundError:
            _fail(CODE_MISSING)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                _fail(CODE_LINK)
            if exc.errno == errno.EISDIR:
                _fail(CODE_NOT_REGULAR_FILE)
            _fail(CODE_UNREADABLE)
        open_fds.append(file_fd)

        before = os.fstat(file_fd)
        if not stat.S_ISREG(before.st_mode):
            _fail(CODE_NOT_REGULAR_FILE)
        if before.st_nlink != 1:
            _fail(CODE_LINK)
        if before.st_uid != uid:
            _fail(CODE_NOT_OWNED)
        if stat.S_IMODE(before.st_mode) & 0o077:
            _fail(CODE_READABLE_BY_OTHERS)
        if before.st_size > MAX_ANCHORS_BYTES:
            _fail(CODE_TOO_LARGE)
        if before.st_size < 1:
            _fail(CODE_INVALID)

        raw = os.read(file_fd, MAX_ANCHORS_BYTES + 1)
        if len(raw) > MAX_ANCHORS_BYTES:
            _fail(CODE_TOO_LARGE)

        after = os.fstat(file_fd)
        try:
            path_info = os.stat(ANCHORS_FILENAME, dir_fd=fd, follow_symlinks=False)
        except OSError:
            _fail(CODE_CHANGED_DURING_READ)
        if (
            len(raw) != before.st_size
            or _file_identity(before) != _file_identity(after)
            or _file_identity(before) != _file_identity(path_info)
        ):
            _fail(CODE_CHANGED_DURING_READ)
        return raw
    except OwnerAnchorsError:
        raise
    except (TypeError, NotImplementedError):
        _fail(CODE_UNSUPPORTED_PLATFORM)
    except OSError:
        _fail(CODE_ANCESTOR_INVALID)
    finally:
        for item in reversed(open_fds):
            try:
                os.close(item)
            except OSError:
                pass


def _validate_and_build(value: object) -> OwnerAnchors:
    if type(value) is not dict:
        _fail(CODE_INVALID)

    keys = set(value)
    if not (_TOP_REQUIRED_KEYS <= keys and keys <= _TOP_ALLOWED_KEYS):
        _fail(CODE_FIELD_INVALID)

    version = value["schema_version"]
    if type(version) is not int or version != SCHEMA_VERSION:
        _fail(CODE_VERSION_UNSUPPORTED)

    logins_raw = value["github_logins"]
    if type(logins_raw) is not dict:
        _fail(CODE_INVALID)
    if set(logins_raw) != _LOGINS_KEYS:
        _fail(CODE_FIELD_INVALID)
    owner = logins_raw["owner"]
    ai = logins_raw["ai"]
    if not _is_valid_login(owner) or not _is_valid_login(ai) or owner == ai:
        _fail(CODE_INVALID)

    policy_raw = value["gw_agent_policy"]
    if type(policy_raw) is not dict:
        _fail(CODE_INVALID)
    policy_keys = set(policy_raw)
    if not (
        _POLICY_REQUIRED_KEYS <= policy_keys
        and policy_keys <= _POLICY_ALLOWED_KEYS
    ):
        _fail(CODE_FIELD_INVALID)
    issue_number = policy_raw["issue_number"]
    if not _is_positive_int(issue_number, 10**9):
        _fail(CODE_INVALID)
    comment_id = policy_raw.get("comment_id")
    if comment_id is not None and not _is_positive_int(comment_id, 10**18):
        _fail(CODE_INVALID)

    retain_release = None
    if "retain_release_issues" in value:
        issues_raw = value["retain_release_issues"]
        if (
            type(issues_raw) is not list
            or not 1 <= len(issues_raw) <= 8
            or not all(_is_positive_int(item, 10**9) for item in issues_raw)
            or len(set(issues_raw)) != len(issues_raw)
        ):
            _fail(CODE_INVALID)
        retain_release = tuple(issues_raw)

    return OwnerAnchors(
        schema_version=version,
        github_logins=GitHubLogins(owner=owner, ai=ai),
        gw_agent_policy=GwAgentPolicy(
            issue_number=issue_number,
            comment_id=comment_id,
        ),
        retain_release_issues=retain_release,
    )


def load_owner_anchors(
    home: str | None = None,
    *,
    env=None,
    _allow_root: bool = False,
) -> OwnerAnchors:
    """Load and validate ``owner-anchors.json``, failing closed."""
    if os.name != "posix" or sys.platform.startswith("win"):
        _fail(CODE_UNSUPPORTED_PLATFORM)
    if (
        not hasattr(os, "getuid")
        or not hasattr(os, "geteuid")
        or os.getuid() != os.geteuid()
        or (os.geteuid() == 0 and not _allow_root)
    ):
        _fail(CODE_IDENTITY_INVALID)
    uid = os.geteuid()

    if env is None:
        effective_env = os.environ if home is None else {}
    else:
        effective_env = env

    if home is None:
        try:
            home = pwd.getpwuid(uid).pw_dir
        except (KeyError, OSError):
            _fail(CODE_HOME_INVALID)

    if (
        type(home) is not str
        or not os.path.isabs(home)
        or os.path.normpath(home) != home
        or os.path.realpath(home) != home
    ):
        _fail(CODE_HOME_INVALID)

    config_dir = _resolve_config_dir(effective_env, home)
    raw = _read_anchors_bytes(config_dir, uid)
    if len(raw) > MAX_ANCHORS_BYTES:
        _fail(CODE_TOO_LARGE)
    if raw.startswith(b"\xef\xbb\xbf"):
        _fail(CODE_INVALID)
    try:
        text = raw.decode("utf-8")
        _check_json_nesting(text)
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
    except (UnicodeError, ValueError, RecursionError):
        _fail(CODE_INVALID)
    return _validate_and_build(value)

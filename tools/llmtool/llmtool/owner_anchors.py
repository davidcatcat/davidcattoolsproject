"""Owner-only owner-anchors.json loader and read-only preflight.

This module is deliberately stdlib-only (no relative or package imports) so
both ``llmtool`` and standalone callers such as ``llmtool_monitor.py`` can
load it directly by file path. Importing it performs no filesystem I/O.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import re
import stat
import sys
from typing import Optional

MAX_ANCHORS_BYTES = 16 * 1024
MAX_JSON_NESTING = 32
_ANCHORS_CACHE: Optional[OwnerAnchors] = None
_HAS_DIR_FD_SUPPORT = (
    os.name == "posix" and hasattr(os, "O_DIRECTORY") and
    hasattr(os, "O_NOFOLLOW")
)
_GITHUB_LOGIN_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_TOP_LEVEL_REQUIRED = frozenset({"schema_version", "github_logins"})
_TOP_LEVEL_ALLOWED = _TOP_LEVEL_REQUIRED | frozenset({"gw_agent_policy", "retain_release_issues"})
_GW_AGENT_POLICY_ALLOWED = frozenset({"issue", "comment_id"})


class OwnerAnchorsError(Exception):
    """Sanitized owner-anchors rejection; ``code`` is the only diagnostic detail."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class _FrozenRecord:
    """Minimal immutable value object without dataclass import-time side effects."""

    __slots__ = ()

    def __setattr__(self, name: str, value) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")


class GitHubLogins(_FrozenRecord):
    __slots__ = ("owner", "ai")

    def __init__(self, owner: str, ai: str):
        object.__setattr__(self, "owner", owner)
        object.__setattr__(self, "ai", ai)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, GitHubLogins) and (self.owner, self.ai) == (other.owner, other.ai)

    def __repr__(self) -> str:
        return f"GitHubLogins(owner={self.owner!r}, ai={self.ai!r})"


class GwAgentPolicy(_FrozenRecord):
    __slots__ = ("issue", "comment_id")

    def __init__(self, issue: int, comment_id: Optional[int] = None):
        object.__setattr__(self, "issue", issue)
        object.__setattr__(self, "comment_id", comment_id)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, GwAgentPolicy) and (self.issue, self.comment_id) == (other.issue, other.comment_id)

    def __repr__(self) -> str:
        return f"GwAgentPolicy(issue={self.issue!r}, comment_id={self.comment_id!r})"


class OwnerAnchors(_FrozenRecord):
    __slots__ = ("schema_version", "github_logins", "gw_agent_policy", "retain_release_issues", "sha256")

    def __init__(
        self,
        schema_version: int,
        github_logins: GitHubLogins,
        gw_agent_policy: Optional[GwAgentPolicy],
        retain_release_issues: Optional[tuple[int, ...]] = None,
        sha256: str = "",
    ):
        object.__setattr__(self, "schema_version", schema_version)
        object.__setattr__(self, "github_logins", github_logins)
        object.__setattr__(self, "gw_agent_policy", gw_agent_policy)
        object.__setattr__(self, "retain_release_issues", retain_release_issues)
        object.__setattr__(self, "sha256", sha256)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, OwnerAnchors) and (
            self.schema_version,
            self.github_logins,
            self.gw_agent_policy,
            self.retain_release_issues,
            self.sha256,
        ) == (
            other.schema_version,
            other.github_logins,
            other.gw_agent_policy,
            other.retain_release_issues,
            other.sha256,
        )

    def __repr__(self) -> str:
        return (
            f"OwnerAnchors(schema_version={self.schema_version!r}, "
            f"github_logins={self.github_logins!r}, "
            f"gw_agent_policy={self.gw_agent_policy!r}, "
            f"retain_release_issues={self.retain_release_issues!r}, "
            f"sha256={self.sha256!r})"
        )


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


def _absolute_normalized(value) -> bool:
    return type(value) is str and os.path.isabs(value) and os.path.normpath(value) == value


def _list(value, minimum: int, maximum: int, predicate) -> bool:
    return (type(value) is list and minimum <= len(value) <= maximum and
            all(predicate(item) for item in value) and len(set(value)) == len(value))


def _check_directory(fd: int, uid: int, code: str, private: bool = False):
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode):
        _fail(code)
    if private:
        if info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
            _fail("OWNER_ANCHORS_DIRECTORY_NOT_PRIVATE")
    elif (info.st_uid not in (0, uid) or
          (stat.S_IMODE(info.st_mode) & 0o022 and not
           (info.st_uid == 0 and (info.st_mode & stat.S_ISVTX)))):
        _fail(code)
    return info


def _read_anchors_bytes(home: str, uid: int) -> bytes:
    if not _HAS_DIR_FD_SUPPORT:
        _fail("OWNER_ANCHORS_UNSUPPORTED_PLATFORM")
    flags_dir = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    flags_file = (os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) |
                  getattr(os, "O_CLOEXEC", 0))
    try:
        fd = os.open("/", flags_dir)
    except OSError:
        _fail("OWNER_ANCHORS_ANCESTOR_INVALID")
    open_fds = [fd]
    try:
        _check_directory(fd, uid, "OWNER_ANCHORS_ANCESTOR_INVALID")
        components = [part for part in home.strip("/").split("/") if part] + [".config", "llmtool"]
        for index, part in enumerate(components):
            try:
                child = os.open(part, flags_dir, dir_fd=fd)
            except FileNotFoundError:
                _fail("OWNER_ANCHORS_MISSING")
            except OSError:
                _fail("OWNER_ANCHORS_ANCESTOR_INVALID")
            open_fds.append(child)
            os.close(fd)
            open_fds.remove(fd)
            fd = child
            is_private = index == len(components) - 1
            _check_directory(fd, uid, "OWNER_ANCHORS_ANCESTOR_INVALID", is_private)
            try:
                os.stat(".git", dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            except OSError:
                _fail("OWNER_ANCHORS_ANCESTOR_INVALID")
            else:
                _fail("OWNER_ANCHORS_INSIDE_WORKTREE")

        try:
            file_fd = os.open("owner-anchors.json", flags_file, dir_fd=fd)
        except FileNotFoundError:
            _fail("OWNER_ANCHORS_MISSING")
        except OSError:
            _fail("OWNER_ANCHORS_FILE_NOT_PRIVATE")
        open_fds.append(file_fd)
        before = os.fstat(file_fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != uid or
                stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1):
            _fail("OWNER_ANCHORS_FILE_NOT_PRIVATE")
        if before.st_size < 1 or before.st_size > MAX_ANCHORS_BYTES:
            _fail("OWNER_ANCHORS_TOO_LARGE")
        raw = os.read(file_fd, MAX_ANCHORS_BYTES + 1)
        after = os.fstat(file_fd)
        try:
            path_info = os.stat("owner-anchors.json", dir_fd=fd, follow_symlinks=False)
        except OSError:
            _fail("OWNER_ANCHORS_CHANGED_DURING_READ")
        identity = lambda info: (info.st_dev, info.st_ino, info.st_uid, info.st_mode,
                                 info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if (len(raw) != before.st_size or identity(before) != identity(after) or
                identity(before) != identity(path_info)):
            _fail("OWNER_ANCHORS_CHANGED_DURING_READ")
        return raw
    except OwnerAnchorsError:
        raise
    except (TypeError, NotImplementedError):
        _fail("OWNER_ANCHORS_UNSUPPORTED_PLATFORM")
    except OSError:
        _fail("OWNER_ANCHORS_ANCESTOR_INVALID")
    finally:
        for item in reversed(open_fds):
            try:
                os.close(item)
            except OSError:
                pass


def _validate_schema(value) -> OwnerAnchors:
    if type(value) is not dict:
        _fail("OWNER_ANCHORS_SCHEMA_INVALID")
    keys = set(value)
    if not (_TOP_LEVEL_REQUIRED <= keys <= _TOP_LEVEL_ALLOWED):
        _fail("OWNER_ANCHORS_SCHEMA_INVALID")

    version = value["schema_version"]
    if type(version) is not int or version != 1:
        _fail("OWNER_ANCHORS_SCHEMA_VERSION_UNSUPPORTED")

    logins = value["github_logins"]
    if type(logins) is not dict or set(logins) != {"owner", "ai"}:
        _fail("OWNER_ANCHORS_SCHEMA_INVALID")
    owner = logins["owner"]
    ai = logins["ai"]
    if (type(owner) is not str or type(ai) is not str or
            owner == ai or
            _GITHUB_LOGIN_PATTERN.fullmatch(owner) is None or
            _GITHUB_LOGIN_PATTERN.fullmatch(ai) is None):
        _fail("GITHUB_IDENTITY_INVALID")

    policy = None
    if "gw_agent_policy" in value:
        raw_policy = value["gw_agent_policy"]
        if type(raw_policy) is not dict:
            _fail("OWNER_ANCHORS_SCHEMA_INVALID")
        policy_keys = set(raw_policy)
        if "issue" not in policy_keys or not (policy_keys <= _GW_AGENT_POLICY_ALLOWED):
            _fail("OWNER_ANCHORS_SCHEMA_INVALID")
        issue = raw_policy["issue"]
        if type(issue) is not int or not 1 <= issue <= 10**9:
            _fail("OWNER_ANCHORS_SCHEMA_INVALID")
        comment_id = None
        if "comment_id" in raw_policy:
            comment_id = raw_policy["comment_id"]
            if type(comment_id) is not int or not 1 <= comment_id <= 10**15:
                _fail("OWNER_ANCHORS_SCHEMA_INVALID")
        policy = GwAgentPolicy(issue=issue, comment_id=comment_id)

    retain_release = None
    if "retain_release_issues" in value:
        raw_issues = value["retain_release_issues"]
        if not _list(raw_issues, 1, 8, lambda item: type(item) is int and 1 <= item <= 10**9):
            _fail("OWNER_ANCHORS_SCHEMA_INVALID")
        retain_release = tuple(raw_issues)

    return OwnerAnchors(
        schema_version=1,
        github_logins=GitHubLogins(owner=owner, ai=ai),
        gw_agent_policy=policy,
        retain_release_issues=retain_release,
    )


def load_owner_anchors(home: Optional[str] = None, *, _allow_root: bool = False) -> OwnerAnchors:
    """Load and validate the current owner's owner-anchors.json, failing closed."""
    global _ANCHORS_CACHE
    use_process_cache = home is None
    if use_process_cache and _ANCHORS_CACHE is not None:
        return _ANCHORS_CACHE
    if os.name != "posix" or sys.platform.startswith("win"):
        _fail("OWNER_ANCHORS_UNSUPPORTED_PLATFORM")
    if (not hasattr(os, "getuid") or not hasattr(os, "geteuid") or
            os.getuid() != os.geteuid() or (os.geteuid() == 0 and not _allow_root)):
        _fail("OWNER_ANCHORS_IDENTITY_INVALID")
    uid = os.geteuid()
    if home is None:
        try:
            home = pwd.getpwuid(uid).pw_dir
        except (KeyError, OSError):
            _fail("OWNER_ANCHORS_HOME_INVALID")
    if not _absolute_normalized(home) or os.path.realpath(home) != home:
        _fail("OWNER_ANCHORS_HOME_INVALID")

    raw = _read_anchors_bytes(home, uid)
    if len(raw) > MAX_ANCHORS_BYTES:
        _fail("OWNER_ANCHORS_TOO_LARGE")
    if raw.startswith(b"\xef\xbb\xbf"):
        _fail("OWNER_ANCHORS_MALFORMED")
    try:
        text = raw.decode("utf-8")
        _check_json_nesting(text)
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
    except (UnicodeError, ValueError, RecursionError):
        _fail("OWNER_ANCHORS_MALFORMED")

    parsed = _validate_schema(value)
    digest = hashlib.sha256(raw).hexdigest()
    result = OwnerAnchors(
        schema_version=parsed.schema_version,
        github_logins=parsed.github_logins,
        gw_agent_policy=parsed.gw_agent_policy,
        retain_release_issues=parsed.retain_release_issues,
        sha256=digest,
    )
    if use_process_cache:
        _ANCHORS_CACHE = result
    return result


def preflight(home: Optional[str] = None) -> tuple[int, str]:
    """Run a read-only check and return ``(exit_code, status_code)`` without values or paths."""
    try:
        load_owner_anchors(home=home)
    except OwnerAnchorsError as exc:
        return 1, exc.code
    return 0, "OK"


class _SilentArgumentError(Exception):
    """Raised when CLI argument parsing fails without echoing input."""


class _SilentArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _SilentArgumentError()


def main(argv: Optional[list[str]] = None) -> int:
    """Run the read-only preflight CLI; return 0 for OK and 1 on any error."""
    parser = _SilentArgumentParser(
        prog="python -m llmtool.owner_anchors",
        description="Read-only preflight check for owner-anchors.json.",
        add_help=False,
        allow_abbrev=False,
    )
    parser.add_argument("--home", default=None, help="Override home directory for preflight.")
    try:
        args = parser.parse_args(argv)
    except _SilentArgumentError:
        print("OWNER_ANCHORS_ARGS_INVALID")
        return 1
    exit_code, status = preflight(home=args.home)
    print(status)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

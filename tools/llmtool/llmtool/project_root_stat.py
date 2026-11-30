"""Device and inode identity of a project root and its ``.git`` directory.

Both observations use :func:`os.lstat`, so a symbolic link is never followed.
A refusal raises :class:`ProjectRootStatError` carrying exactly one fixed code
and no path or value, and no partial identity is returned.
"""

from __future__ import annotations

import os
import stat

PROJECT_ROOT_STALE = "PROJECT_ROOT_STALE"
PROJECT_IDENTITY_UNVERIFIED = "PROJECT_IDENTITY_UNVERIFIED"

_ROOT_KEYS = frozenset({"device", "inode"})
_IDENTITY_KEYS = frozenset({"canonical_root", "git_dir"})


class ProjectRootStatError(ValueError):
    """Sanitized root-identity refusal; ``code`` is the only detail."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _directory_identity(path, code):
    try:
        observed = os.lstat(path)
    except (OSError, ValueError):
        raise ProjectRootStatError(code) from None
    if not stat.S_ISDIR(observed.st_mode):
        raise ProjectRootStatError(code)
    return {"device": observed.st_dev, "inode": observed.st_ino}


def _observed_identity(canonical_root, code):
    if type(canonical_root) is not str or not canonical_root:
        raise ProjectRootStatError(code)
    return {
        "canonical_root": _directory_identity(canonical_root, code),
        "git_dir": _directory_identity(os.path.join(canonical_root, ".git"), code),
    }


def _checked_recorded(recorded, code):
    if type(recorded) is not dict or set(recorded) != _IDENTITY_KEYS:
        raise ProjectRootStatError(code)
    checked = {}
    for name in ("canonical_root", "git_dir"):
        part = recorded[name]
        if type(part) is not dict or set(part) != _ROOT_KEYS:
            raise ProjectRootStatError(code)
        identity = {}
        for key in ("device", "inode"):
            number = part[key]
            if type(number) is not int or number < 0:
                raise ProjectRootStatError(code)
            identity[key] = number
        checked[name] = identity
    return checked


def observe_root_identity(canonical_root):
    """Return the observed identity or refuse with ``PROJECT_IDENTITY_UNVERIFIED``."""
    return _observed_identity(canonical_root, PROJECT_IDENTITY_UNVERIFIED)


def compare_root_identity(canonical_root, recorded_identity):
    """Return the identity when it matches ``recorded_identity``.

    A malformed record, an unsafe root or ``.git`` path, or any device or inode
    difference refuses with ``PROJECT_ROOT_STALE``.
    """
    expected = _checked_recorded(recorded_identity, PROJECT_ROOT_STALE)
    observed = _observed_identity(canonical_root, PROJECT_ROOT_STALE)
    if observed != expected:
        raise ProjectRootStatError(PROJECT_ROOT_STALE)
    return observed


__all__ = [
    "PROJECT_IDENTITY_UNVERIFIED",
    "PROJECT_ROOT_STALE",
    "ProjectRootStatError",
    "compare_root_identity",
    "observe_root_identity",
]

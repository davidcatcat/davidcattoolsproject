"""Name the filesystem type that holds a path (issue #2787 R0).

The answer feeds :func:`treeguard.platform_support.check_support`.  Anything
that cannot be established is the empty string, which that check refuses.
"""

from __future__ import annotations

import ctypes
import os
import platform
import re

_MOUNTINFO = "/proc/self/mountinfo"
# struct statfs on macOS with 64-bit inodes: f_fstypename[16] at byte 72.
_DARWIN_TYPE = slice(72, 88)
# Linux calls the type "overlay"; the support check documents "overlayfs".
_ALIASES = {"overlay": "overlayfs"}


def _darwin_type(path: str) -> str:
    libc = ctypes.CDLL(None)
    # Intel exports the 64-bit-inode layout under this name; Apple silicon
    # has only that layout, under the plain name.
    name = "statfs" if platform.machine() == "arm64" else "statfs$INODE64"
    buffer = ctypes.create_string_buffer(4096)
    if getattr(libc, name)(os.fsencode(path), buffer) != 0:
        return ""
    return buffer.raw[_DARWIN_TYPE].split(b"\0", 1)[0].decode("ascii", "replace")


def type_from_mountinfo(text: str, path: str) -> str:
    """Return the type of the mount holding ``path``; "" when none matches."""
    best, found = -1, ""
    for line in text.splitlines():
        before, sep, after = line.partition(" - ")
        fields, types = before.split(), after.split()
        if not sep or len(fields) < 5 or not types:
            continue
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])
        prefix = mount.rstrip("/") + "/"
        # A later mount on the same point covers the earlier one.
        if (path + "/").startswith(prefix) and len(prefix) >= best:
            best, found = len(prefix), types[0]
    return _ALIASES.get(found, found)


def filesystem_type(path: str) -> str:
    """Return the filesystem type name for an existing ``path``, or ""."""
    try:
        real = os.path.realpath(path)
        if platform.system() == "Darwin":
            return _darwin_type(real)
        with open(_MOUNTINFO, encoding="utf-8", errors="surrogateescape") as handle:
            return type_from_mountinfo(handle.read(), real)
    except (OSError, AttributeError):
        return ""

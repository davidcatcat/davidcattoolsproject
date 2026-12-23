"""Name the folder whose write rights cause a refusal (issue #2793).

On many Linux systems a new folder may be written to by the user's group.
llmtool refuses such a folder on the way to its own files with
``DATA_DIR_WRITABLE`` (``setup_data_dirs``) or ``TRUST_ANCESTOR_INVALID``
(``project_files_read``).  This module finds that folder and builds one line
that names it in the form ``~/.config`` with the command that takes the write
right away from group and others.

There is a line only when the folder below the home folder that is refused
first belongs to the user and may be written to by group or others.  Every
other cause gives ``None``: a link, a folder of another user, a folder outside
the home folder, or a name that a shell could read in a special way.  Only
folder rights are read, nothing is changed, and no function here raises.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat

from .project_paths import registry_paths

_GROUP_OR_OTHERS_WRITE = 0o022
# Printable ASCII that no shell reads in a special way inside a path.
_PLAIN_NAME = re.compile(r'[A-Za-z0-9._+@%,:=-]+')
# The registry folder does not depend on the key; any valid key will do.
_ANY_KEY = 'a'


def _writable_folder(path, home):
    """Return the first refused folder from ``home`` down to ``path``.

    The result is relative to ``home``, and ``None`` when that folder is
    refused for another reason than its write rights or none is refused.
    """
    parts = Path(path).relative_to(home).parts
    if '..' in parts:
        return None
    current = Path(home)
    for index, part in enumerate(parts):
        current = current / part
        info = os.lstat(current)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            return None
        if info.st_mode & _GROUP_OR_OTHERS_WRITE:
            return parts[:index + 1]
    return None


def _trusted(path):
    """The rule of ``trust._check_directory`` for a folder not kept private."""
    info = os.lstat(path)
    return (stat.S_ISDIR(info.st_mode) and
            info.st_uid in (0, os.geteuid()) and
            (not info.st_mode & _GROUP_OR_OTHERS_WRITE or
             (info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX))))


def data_folder_line(path, home):
    """Return the line for the data folder ``path`` refused as writable.

    ``path`` itself counts too: the same command puts it right.
    """
    try:
        parts = _writable_folder(path, home)
        if parts is None or not all(map(_PLAIN_NAME.fullmatch, parts)):
            return None
        name = '/'.join(('~',) + parts)
        return ('llmtool: the folder ' + name + ' may be written to by group '
                'or others; to take that right away: chmod go-w ' + name)
    except Exception:
        return None


def registry_line(home):
    """Return the line for a ``TRUST_ANCESTOR_INVALID`` of the registry.

    The registry readers also judge the home folder and every folder above
    it.  When one of those is refused, it is the cause and there is no line.
    """
    try:
        folder = Path(registry_paths(home, _ANY_KEY)[1]).parent.parent
        if _trusted(folder) or not all(map(_trusted, folder.parents)):
            return None
        return data_folder_line(folder, home)
    except Exception:
        return None


def write_line(line, stream):
    """Write ``line`` to ``stream``; a failure never replaces the refusal."""
    if line is None:
        return
    try:
        stream.write(line + '\n')
        stream.flush()
    except Exception:
        pass


__all__ = ['data_folder_line', 'registry_line', 'write_line']

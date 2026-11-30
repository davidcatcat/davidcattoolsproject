"""Suggest a project workspace layout from a home path and a project key.

Pure function: no file system access, no side effects. It never creates
anything and never checks any disk state; the result is a suggestion only.

All path handling is done with ``posixpath`` (pure string functions), so
the behaviour is identical on every platform.
"""

import posixpath

# Fixed refusal code for every invalid input; it never names the value.
INVALID_LAYOUT_INPUT = 'INVALID_LAYOUT_INPUT'

# 1..64 lowercase letters, digits and hyphens, first and last an alnum.
_KEY_MIN_LENGTH = 1
_KEY_MAX_LENGTH = 64
_KEY_MIDDLE = set('abcdefghijklmnopqrstuvwxyz0123456789-')
_KEY_END = set('abcdefghijklmnopqrstuvwxyz0123456789')
_WORKSPACES_SEGMENT = '.local'
_WORKSPACES_SUBDIR = 'share'
_WORKSPACES_NAME = 'llmtool-dev-workspaces'
_TASKS_DIR = 'tasks'


def suggest_workspace_layout(home, key):
    """Return ``(workspace_root, tasks_root)`` for a valid ``home`` and ``key``.

    ``home`` must be an absolute, normalized path and must not be the
    filesystem root. ``key`` must be 1 to 64 characters of lowercase
    letters, digits and hyphens, starting and ending with a letter or
    digit. The workspace root is ``home`` + ``.local/share/``
    ``llmtool-dev-workspaces`` + the key; the tasks root is the ``tasks``
    directory directly under the workspace root, a strict child of it.

    Any other input raises ``ValueError(INVALID_LAYOUT_INPUT)``.
    """
    if not _valid_home(home):
        raise ValueError(INVALID_LAYOUT_INPUT)
    if not _valid_key(key):
        raise ValueError(INVALID_LAYOUT_INPUT)
    workspace_root = posixpath.join(home, _WORKSPACES_SEGMENT,
                                    _WORKSPACES_SUBDIR,
                                    _WORKSPACES_NAME, key)
    tasks_root = posixpath.join(workspace_root, _TASKS_DIR)
    return workspace_root, tasks_root


def _valid_home(home):
    """True iff ``home`` is an absolute, normalized non-root path string."""
    if not isinstance(home, str):
        return False
    if not home.startswith('/'):
        return False
    if posixpath.normpath(home) != home:
        return False
    if home.rstrip('/') == '':
        # the filesystem root itself
        return False
    return True


def _valid_key(key):
    """True iff ``key`` matches the project key character and length rules."""
    if not isinstance(key, str):
        return False
    if not (_KEY_MIN_LENGTH <= len(key) <= _KEY_MAX_LENGTH):
        return False
    if key[0] not in _KEY_END or key[-1] not in _KEY_END:
        return False
    return all(ch in _KEY_MIDDLE for ch in key[1:-1])

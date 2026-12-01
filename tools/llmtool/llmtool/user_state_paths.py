"""Resolve the per-user llmtool state directory and external D6 state paths.

Q3 ruling: an installed llmtool keeps per-user state and external-project
D6 bootstrap reports and retention directories under a per-user state
directory, never inside the target repository. :func:`user_state_dir` and
:func:`d6_state_paths` are pure functions of explicit inputs: they read no
process environment, perform no I/O and touch no filesystem.
"""

from pathlib import PurePosixPath
from posixpath import join
from typing import NamedTuple

from llmtool.project_key import check_key

__all__ = (
    'BOOTSTRAP_REPORT_FILENAME',
    'CODE_STATE_DIR_NOT_ABSOLUTE',
    'CODE_TASK_ID_INVALID',
    'CODE_XDG_STATE_HOME_NOT_ABSOLUTE',
    'D6StatePaths',
    'RETENTION_DIRNAME',
    'UserStateDirError',
    'XDG_STATE_HOME_ENV',
    'd6_state_paths',
    'user_state_dir',
)

#: Environment variable name that may override the state home.
XDG_STATE_HOME_ENV = 'XDG_STATE_HOME'

#: Fixed code raised when a set XDG state home value is relative or empty.
CODE_XDG_STATE_HOME_NOT_ABSOLUTE = 'xdg-state-home-not-absolute'

#: Fixed code raised when an explicit state directory is relative or empty.
CODE_STATE_DIR_NOT_ABSOLUTE = 'state-dir-not-absolute'

#: Fixed code raised when a task id is not one safe path segment.
CODE_TASK_ID_INVALID = 'task-id-invalid'

#: Fallback directory used under the home path when the variable is unset.
_DEFAULT_RELATIVE = '.local/state/llmtool'

#: Filename of the D6 bootstrap report under the task state directory.
BOOTSTRAP_REPORT_FILENAME = '.d6-bootstrap-report.json'

#: Subdirectory name for D6 retention state under the task state directory.
RETENTION_DIRNAME = 'retention'


class UserStateDirError(ValueError):
    """An invalid state-directory, XDG state home or task-id input.

    The fixed ``code`` attribute carries one of
    ``CODE_XDG_STATE_HOME_NOT_ABSOLUTE``, ``CODE_STATE_DIR_NOT_ABSOLUTE`` or
    ``CODE_TASK_ID_INVALID``. Input values are never included in the
    exception message.
    """

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class D6StatePaths(NamedTuple):
    """Resolved D6 state paths for an external project task."""

    bootstrap_report_path: str
    retention_dir: str


def _is_absolute(value):
    """Return True when ``value`` is an absolute POSIX path string."""
    return (
        type(value) is str
        and '\0' not in value
        and PurePosixPath(value).is_absolute()
    )


def _check_task_id(task_id):
    """Refuse ``task_id`` unless it is one safe POSIX path segment."""
    if (
        type(task_id) is not str
        or not task_id
        or task_id in ('.', '..')
        or '/' in task_id
        or '\\' in task_id
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in task_id)
        or PurePosixPath(task_id).parts != (task_id,)
    ):
        raise UserStateDirError(CODE_TASK_ID_INVALID)
    return task_id


def user_state_dir(env, home):
    """Return the per-user llmtool state directory as a string.

    ``env`` is a mapping from environment variable names to string values
    and ``home`` is the home path string. When ``env`` carries an absolute
    ``XDG_STATE_HOME`` value, that value is returned unchanged. When the
    value is relative, empty or not a ``str``, ``UserStateDirError`` is
    raised with ``CODE_XDG_STATE_HOME_NOT_ABSOLUTE``. When the variable is
    not set at all, the directory is ``.local/state/llmtool`` under
    ``home``. The inputs are used as given; no I/O is performed.
    """
    if XDG_STATE_HOME_ENV not in env:
        return join(home, _DEFAULT_RELATIVE)
    raw = env[XDG_STATE_HOME_ENV]
    if _is_absolute(raw):
        return raw
    raise UserStateDirError(CODE_XDG_STATE_HOME_NOT_ABSOLUTE)


def d6_state_paths(state_dir, project_key, task_id):
    """Return ``D6StatePaths`` for an external project task under ``state_dir``.

    Validates ``state_dir`` as an absolute POSIX path string, ``project_key``
    with :func:`llmtool.project_key.check_key` and ``task_id`` as one safe
    path segment. Returns ``D6StatePaths(bootstrap_report_path, retention_dir)``
    rooted at ``<state_dir>/projects/<project_key>/d6/<task_id>``. Performs
    no I/O.
    """
    if not _is_absolute(state_dir):
        raise UserStateDirError(CODE_STATE_DIR_NOT_ABSOLUTE)
    checked_key = check_key(project_key)
    checked_task = _check_task_id(task_id)
    task_state_dir = join(state_dir, 'projects', checked_key, 'd6', checked_task)
    return D6StatePaths(
        bootstrap_report_path=join(task_state_dir, BOOTSTRAP_REPORT_FILENAME),
        retention_dir=join(task_state_dir, RETENTION_DIRNAME),
    )

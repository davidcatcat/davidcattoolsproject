"""CLI handler for per-user llmtool lifecycle operations (Issue #2793).

Provides the ``lifecycle`` command with four explicit actions over the
per-user lifecycle modules:

- ``inventory``: print one line per per-user file from
  ``lifecycle_inventory.inventory_per_user_files`` with its name, path,
  state, and integer ``schema_version`` when versioned.
- ``backup``: run ``lifecycle_backup.create_backup_set`` and print the new
  backup set's path.
- ``check``: verify one backup set folder with
  ``lifecycle_backup.check_backup_set``, print its status code, and exit 0
  only for ``OK``.
- ``restore``: require one backup set folder, run
  ``lifecycle_restore.restore_backup_set``, and print the path of the
  pre-restore backup set it created.

Every shown text passes through a printable filter; no file content other
than the integer ``schema_version`` is printed.  Fixed error codes from
the lifecycle modules are printed on standard error as ``llmtool: <code>``
with exit 1; any other error prints ``llmtool: LLMTOOL_LIFECYCLE_FAILED``
with exit 1.
"""

from __future__ import annotations

import os
from posixpath import dirname
import sys

from . import (
    config,
    config_dir_agreement,
    lifecycle_backup,
    lifecycle_inventory,
    lifecycle_restore,
)
from .user_config_paths import UserConfigDirError, user_config_dir

COMMAND = 'lifecycle'
LIFECYCLE_FAILED = 'LLMTOOL_LIFECYCLE_FAILED'
PROJECTS_LIST_KEPT_LINE = 'the list of projects was kept'

_ACTIONS = ('inventory', 'backup', 'check', 'restore')


def add_lifecycle_parser(subparsers):
    """Register ``lifecycle`` and its four actions on ``subparsers``."""
    parser = subparsers.add_parser(
        COMMAND,
        help='Inspect, back up, verify, and restore per-user llmtool files',
    )
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser(
        'inventory',
        help='List per-user configuration files, states, and schema versions',
    )
    actions.add_parser(
        'backup',
        help='Create a backup set of present per-user configuration files',
    )
    check_parser = actions.add_parser(
        'check',
        help='Verify a backup set folder read-only',
    )
    check_parser.add_argument(
        'backup_dir',
        help='Path to the backup set folder to check',
    )
    restore_parser = actions.add_parser(
        'restore',
        help='Restore per-user configuration files from an explicit backup set folder',
    )
    restore_parser.add_argument(
        'backup_dir',
        help='Path to the backup set folder to restore',
    )
    return parser


def _printable(text):
    """Return ``text`` with every non-printable character shown as ``?``."""
    return ''.join(char if char.isprintable() else '?' for char in str(text))


def _format_inventory_line(entry):
    """Format one ``PerUserFileStatus`` entry without exposing file content."""
    detail = _printable(entry.state)
    if (
        entry.state == lifecycle_inventory.STATE_VERSIONED
        and type(entry.schema_version) is int
    ):
        detail += ', schema_version=' + str(entry.schema_version)
    return (
        _printable(entry.name)
        + ': '
        + _printable(entry.path)
        + ' ('
        + detail
        + ')'
    )


def _format_agreement_line(config_path, result, environ, home):
    """Format the config directory resolver agreement line."""
    line = 'config_dir_agreement: ' + _printable(result)
    if result == config_dir_agreement.DIFFER:
        line += (
            ' (config_dir='
            + _printable(dirname(str(config_path)))
            + ', user_config_dir='
            + _printable(user_config_dir(environ, home))
            + ')'
        )
    return line


def _run_action(args, *, home, environ):
    action = getattr(args, 'action', None)
    if action not in _ACTIONS:
        raise ValueError('unknown lifecycle action')

    if action == 'inventory':
        entries = lifecycle_inventory.inventory_per_user_files(environ, home)
        lines = [_format_inventory_line(entry) for entry in entries]
        config_path = config.user_config_path(home)
        result = config_dir_agreement.config_dir_agreement(
            config_path, environ, home
        )
        lines.append(_format_agreement_line(config_path, result, environ, home))
        return lines, 0

    if action == 'backup':
        backup_path = lifecycle_backup.create_backup_set(environ, home)
        return [_printable(os.fspath(backup_path))], 0

    backup_dir = getattr(args, 'backup_dir', None)
    if backup_dir is None:
        raise ValueError('missing backup_dir')

    if action == 'check':
        code = lifecycle_backup.check_backup_set(backup_dir)
        status = 0 if code == lifecycle_backup.CHECK_OK else 1
        return [_printable(code)], status

    pre_restore_backup, kept_registry = (
        lifecycle_restore.restore_backup_set_with_report(
            environ, home, backup_dir
        )
    )
    lines = [_printable(os.fspath(pre_restore_backup))]
    if kept_registry:
        lines.append(PROJECTS_LIST_KEPT_LINE)
    return lines, 0


def run_lifecycle(args=None, *, home=None, environ=None):
    """Run the requested lifecycle action and return an exit status."""
    try:
        if environ is None:
            environ = os.environ
        if home is None:
            home = os.path.expanduser('~')
        lines, status = _run_action(args, home=home, environ=environ)
    except (
        UserConfigDirError,
        lifecycle_backup.LifecycleBackupError,
        lifecycle_restore.LifecycleRestoreError,
    ) as exc:
        code = (
            exc.code
            if isinstance(getattr(exc, 'code', None), str) and exc.code
            else LIFECYCLE_FAILED
        )
        print('llmtool: ' + _printable(code), file=sys.stderr)
        return 1
    except Exception:
        print('llmtool: ' + LIFECYCLE_FAILED, file=sys.stderr)
        return 1
    if lines:
        sys.stdout.write('\n'.join(lines) + '\n')
    return status


__all__ = (
    'COMMAND',
    'LIFECYCLE_FAILED',
    'PROJECTS_LIST_KEPT_LINE',
    'add_lifecycle_parser',
    'run_lifecycle',
)

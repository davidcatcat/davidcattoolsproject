"""Read-only uninstall report for the current user (A13.6).

``llmtool uninstall-report`` prints the llmtool version, the install state
(``source_freshness.install_state``), one line per standard per-user
directory from ``setup_data_dirs.plan_data_directories`` with its name, path
and presence, one line per per-user llmtool file from
``lifecycle_inventory.inventory_per_user_files`` and
``lifecycle_inventory.inventory_trust_file`` with its name, path and
state (and its integer schema version when versioned), where the install
metadata file is looked for and whether it is present, and a closing line.

It writes, moves and deletes nothing, starts no process, prints no file
contents or values other than the integer schema version, and reads no
credential, token or sign-in content. Any unexpected failure prints only
``LLMTOOL_UNINSTALL_REPORT_FAILED`` and exits nonzero.
"""

import os
from pathlib import Path
import re
import sys

import llmtool

from . import lifecycle_inventory, setup_data_dirs, source_freshness

COMMAND = 'uninstall-report'
UNINSTALL_REPORT_FAILED = 'LLMTOOL_UNINSTALL_REPORT_FAILED'

_ARTIFACT_CODE = re.compile(r'LLMTOOL_ARTIFACT_[A-Z0-9_]{1,64}\Z')
_REFUSAL_CODE = re.compile(r'[A-Z0-9_]{1,64}\Z')

CLOSING_LINE = (
    'npm uninstall removes only the llmtool package tree and its command link; '
    'every item listed above is kept. Nothing was changed.')


def add_uninstall_report_parser(subparsers):
    """Register ``uninstall-report``; it takes no options."""
    return subparsers.add_parser(
        COMMAND, help='Show what an npm uninstall keeps for this user; changes nothing')


def _printable(text):
    """Return ``text`` with every non-printable character shown as ``?``."""
    return ''.join(char if char.isprintable() else '?' for char in str(text))


def _install_state_line():
    state = source_freshness.install_state()
    if state is None:
        label = 'source checkout'
    elif state == 'FRESH':
        label = 'installed artifact (verified)'
    elif type(state) is str and _ARTIFACT_CODE.match(state):
        label = state
    else:
        label = 'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN'
    return 'install state: ' + label


def _directory_lines(home, environ):
    plan = setup_data_dirs.plan_data_directories(home=home, environ=environ)
    lines = []
    for entry in plan.entries:
        path = entry.path
        if entry.status == setup_data_dirs.PRESENT:
            presence = 'present'
        elif entry.status == setup_data_dirs.CREATE:
            presence = 'absent'
        else:
            presence = 'present' if os.path.lexists(path) else 'absent'
            refusal = entry.refusal
            if type(refusal) is not str or not _REFUSAL_CODE.match(refusal):
                refusal = setup_data_dirs.DATA_DIR_UNAVAILABLE
            presence += ', ' + refusal
        lines.append('directory ' + _printable(entry.name) + ': ' +
                     _printable(os.fspath(path)) + ' (' + presence + ')')
    return lines


def _per_user_file_lines(home, environ):
    # Raises (for example UserConfigDirError) are left to run_uninstall_report.
    entries = list(lifecycle_inventory.inventory_per_user_files(environ, home))
    entries.append(lifecycle_inventory.inventory_trust_file(environ, home))
    lines = []
    for entry in entries:
        state = _printable(entry.state)
        if (entry.state == lifecycle_inventory.STATE_VERSIONED and
                type(entry.schema_version) is int):
            state += ', schema version ' + str(entry.schema_version)
        lines.append('file ' + _printable(entry.name) + ': ' +
                     _printable(os.fspath(entry.path)) + ' (' + state + ')')
    return lines


def _metadata_line():
    # The two places source_freshness._artifact_status looks, in its order.
    package_dir = Path(llmtool.__file__).resolve().parent
    name = source_freshness._METADATA_NAME
    candidates = (package_dir / name, package_dir.parent / name)
    found = next((path for path in candidates if os.path.lexists(path)), None)
    if found is not None:
        return 'install metadata: present at ' + _printable(os.fspath(found))
    return ('install metadata: absent (looked at ' +
            ', '.join(_printable(os.fspath(path)) for path in candidates) + ')')


def build_report(*, home, environ):
    """Return the report lines.

    Reads only names, paths, presence and schema versions.
    """
    lines = ['llmtool version: ' + _printable(llmtool.__version__),
             _install_state_line()]
    lines.extend(_directory_lines(home, environ))
    lines.extend(_per_user_file_lines(home, environ))
    lines.append(_metadata_line())
    lines.append(CLOSING_LINE)
    return lines


def run_uninstall_report(args=None, *, home=None, environ=None):
    """Print the report and return 0, or print the fixed code and return 1."""
    try:
        if environ is None:
            environ = os.environ
        if home is None:
            home = os.path.expanduser('~')
        lines = build_report(home=home, environ=environ)
    except Exception:
        print('llmtool: ' + UNINSTALL_REPORT_FAILED, file=sys.stderr)
        return 1
    sys.stdout.write('\n'.join(lines) + '\n')
    return 0


__all__ = [
    'CLOSING_LINE',
    'COMMAND',
    'UNINSTALL_REPORT_FAILED',
    'add_uninstall_report_parser',
    'build_report',
    'run_uninstall_report',
]

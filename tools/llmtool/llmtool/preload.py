"""Load the whole llmtool package at the start of a long-running command (#1019).

The installed checkout can be fast-forwarded while a command runs. Right after
the fresh-source check the CLI imports every package module, so a later lazy
import gets the code already in memory instead of the new file on disk.

The package source digest is taken before and after loading. A load failure or
a digest change refuses the command with ``LLMTOOL_PRELOAD_FAILED``, so a
half-loaded run never happens.

Not covered: scripts read from disk by path at call time, and child processes
started by a command.
"""

import hashlib
import importlib
import os
from pathlib import Path

from .errors import LLMToolError


PRELOAD_FAILED = 'LLMTOOL_PRELOAD_FAILED'

_PACKAGE = __package__
_PACKAGE_DIR = Path(__file__).resolve().parent

_REMOTE_TEST_PART = 'source part executed only through llmtool.remote_test'
# Module names relative to the package, each with the reason it is never loaded
# by this step. Every ``__main__`` module of a subpackage is excluded too.
EXCLUDED = {
    '__main__': 'process entry module: importing it runs the command line and exits',
    'entrypoint': 'process entry module: the product startup boundary',
    'owner_ask_stop_hook': 'hook script: importing it can change the module search path',
    'remote_test_part1': _REMOTE_TEST_PART,
    'remote_test_part2': _REMOTE_TEST_PART,
    'remote_test_part3': _REMOTE_TEST_PART,
    'remote_test_part4': _REMOTE_TEST_PART,
}


def _walk_error(error):
    raise error


def _source_files():
    """Every Python source file under the package directory, in a stable order."""
    files = []
    for directory, folders, names in os.walk(_PACKAGE_DIR, onerror=_walk_error):
        folders[:] = [folder for folder in folders if folder != '__pycache__']
        files.extend(Path(directory, name) for name in names
                     if name.endswith('.py') and not name.startswith('.'))
    return sorted(files, key=lambda path: path.relative_to(_PACKAGE_DIR).as_posix())


def source_digest():
    """SHA-256 over the relative name and content of every package source file."""
    digest = hashlib.sha256()
    for path in _source_files():
        name = path.relative_to(_PACKAGE_DIR).as_posix()
        content = hashlib.sha256(path.read_bytes()).hexdigest()
        digest.update(os.fsencode(name) + b'\0' + content.encode('ascii') + b'\n')
    return digest.hexdigest()


def module_names():
    """Full names of the modules this step loads, in name order."""
    found = []
    for path in _source_files():
        parts = path.relative_to(_PACKAGE_DIR).with_suffix('').parts
        if not all(part.isidentifier() for part in parts):
            continue
        # Only regular subpackages: each parent directory has an __init__.py.
        if not all(_PACKAGE_DIR.joinpath(*parts[:depth], '__init__.py').is_file()
                   for depth in range(1, len(parts))):
            continue
        if parts[-1] == '__init__':
            parts = parts[:-1]
        if not parts or parts[-1] == '__main__' or '.'.join(parts) in EXCLUDED:
            continue
        found.append('.'.join((_PACKAGE, *parts)))
    return sorted(found)


def _refusal():
    error = LLMToolError(PRELOAD_FAILED)
    error.completion_code = PRELOAD_FAILED
    return error


def preload_package():
    """Load every package module, or refuse with ``LLMTOOL_PRELOAD_FAILED``."""
    try:
        before = source_digest()
        for name in module_names():
            importlib.import_module(name)
        after = source_digest()
    except (Exception, SystemExit) as exc:
        raise _refusal() from exc
    if before != after:
        raise _refusal()

"""Load the whole llmtool package before a long-running command acts (#1019).

Fast-forwarding the installed checkout while a command runs must not make that
command mix old and new code, so every module is imported up front. The package
source digest is taken before and after loading; a load failure or a digest
change refuses the command, so a half-loaded run never happens.

Not covered: a change made before the first digest, files read from disk by path
at call time, and child processes started by the command.
"""

import hashlib
import importlib
from pathlib import Path
import re

import llmtool

from .errors import LLMToolError


PRELOAD_FAILED = 'LLMTOOL_PRELOAD_FAILED'

# Module names relative to the package; this step never imports them.
_EXCLUDED_MODULES = {
    'entrypoint': 'process entry module: the product startup boundary',
    'owner_ask_stop_hook': ('Stop-hook entry whose loading imports sibling scripts '
                            'and can change the module search path'),
}
_MAIN_REASON = 'process entry module: loading it runs the command line and exits'
_REMOTE_TEST_PART = re.compile(r'remote_test_part[0-9]+\Z')
_REMOTE_TEST_PART_REASON = 'source part loaded only through llmtool.remote_test'


def exclusion_reason(name):
    """Why the package-relative module ``name`` is never loaded here, or None."""
    if name.rpartition('.')[2] == '__main__':
        return _MAIN_REASON
    if _REMOTE_TEST_PART.match(name):
        return _REMOTE_TEST_PART_REASON
    return _EXCLUDED_MODULES.get(name)


def _source_files(root):
    """Every ``.py`` file of the package at ``root`` and of its subpackages."""
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            if path.is_dir():
                if path.name.isidentifier() and (path / '__init__.py').is_file():
                    pending.append(path)
            elif path.suffix == '.py' and path.is_file():
                yield path


def source_digest(root):
    """SHA-256 over the relative path and content of every package source file."""
    digest = hashlib.sha256()
    for relative, path in sorted(
            (path.relative_to(root).as_posix(), path) for path in _source_files(root)):
        for part in (relative.encode('utf-8'), path.read_bytes()):
            # Length-prefixed, so a path and its content cannot run together.
            digest.update(len(part).to_bytes(8, 'big'))
            digest.update(part)
    return digest.hexdigest()


def module_names(root):
    """Package-relative names of the modules to load, in name order."""
    names = []
    for path in _source_files(root):
        parts = list(path.relative_to(root).with_suffix('').parts)
        if parts[-1] == '__init__':
            parts.pop()
        if not parts or not all(part.isidentifier() for part in parts):
            continue  # the package itself, or a file no import statement can name
        name = '.'.join(parts)
        if exclusion_reason(name) is None:
            names.append(name)
    return sorted(names)


def _refusal():
    error = LLMToolError(PRELOAD_FAILED)
    error.completion_code = PRELOAD_FAILED
    return error


def preload_package(package=None):
    """Load every module of ``package`` (default llmtool); return their names.

    Raises ``LLMToolError(LLMTOOL_PRELOAD_FAILED)`` when the source cannot be
    read, a module does not load, or the source digest changes during loading.
    """
    package = llmtool if package is None else package
    try:
        root = Path(package.__file__).parent
        before = source_digest(root)
        names = module_names(root)
        for name in names:
            importlib.import_module(package.__name__ + '.' + name)
        after = source_digest(root)
    except (Exception, SystemExit):
        # The cause is dropped: only the stable code is ever printed.
        raise _refusal() from None
    if after != before:
        raise _refusal()
    return names

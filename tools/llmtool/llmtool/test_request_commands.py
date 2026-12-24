"""Build the ordered commands of an advisory test request for a Task (#4199).

This module is pure data construction: it reads no file of the Task's work,
starts no subprocess, uses no network and writes nothing. The test
request of a remote Developer run uses it, through ``test_request_offer``.
"""

import re

from . import test_profile

__all__ = ['test_request_commands']

_MODULE = re.compile(r'test_[a-z0-9_]{1,80}\Z')

_ENV_COMMANDS = (
    (['python3', '-m', 'venv', 'venv'], '.'),
    (['venv/bin/python', '-m', 'pip', 'install', '-r',
      'tools/llmtool/requirements-ci.txt'], '.'),
    (['venv/bin/python', '-m', 'pip', 'install', '--no-deps', '-e',
      'tools/llmtool'], '.'),
)


def _admitted_profile():
    """Return the live default TestProfile, or None when it is unusable."""
    try:
        profile = test_profile.default_profile()
        if type(profile) is not test_profile.TestProfile or not profile.entries:
            return None
        for pattern, kind in profile.entries:
            if (type(pattern) is not re.Pattern
                    or not isinstance(pattern.pattern, str)
                    or not isinstance(kind, str)
                    or kind not in ('unittest', 'script')):
                return None
    except Exception:
        return None
    return profile


def _module_stem(profile, path):
    """Return the module stem when the profile admits path as unittest."""
    if profile.kind_for(path) != 'unittest':
        return None
    name = path.rsplit('/', 1)[-1]
    if not name.endswith('.py') or _MODULE.fullmatch(name[:-3]) is None:
        return None
    return name[:-3]


def _declared_modules(profile, task):
    """Return sorted admitted test module stems from the Task's read/write lists."""
    if type(task) is not dict:
        return ()
    developer = task.get('developer')
    if type(developer) is not dict:
        return ()
    stems = set()
    for field in ('read_paths', 'write_paths'):
        paths = developer.get(field)
        if type(paths) is not list:
            continue
        for path in paths:
            if type(path) is str:
                stem = _module_stem(profile, path)
                if stem is not None:
                    stems.add(stem)
    return tuple(sorted(stems))


def test_request_commands(task):
    """Return ordered test-request commands for ``task``, or ``None``.

    Each command is ``{'argv': [...], 'cwd': '...'}`` with ``cwd`` relative to
    the fresh test directory. Returns ``None`` when ``task`` is not a Task
    mapping with declared unittest modules or when the test profile is
    unusable.
    """
    profile = _admitted_profile()
    if profile is None:
        return None
    modules = _declared_modules(profile, task)
    if not modules:
        return None
    commands = [{'argv': list(argv), 'cwd': cwd} for argv, cwd in _ENV_COMMANDS]
    for module in modules:
        commands.append({
            'argv': ['../../venv/bin/python', '-m', 'unittest', 'discover',
                     '-s', 'tests', '-p', f'{module}.py'],
            'cwd': 'tools/llmtool',
        })
    return commands

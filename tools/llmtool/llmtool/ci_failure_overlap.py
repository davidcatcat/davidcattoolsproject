"""#2124: do failing CI test modules overlap a PR's changes? Pure.

Called by ``task_advance._ci_failure_overlap_status`` and
``hosted_ci_repair.failure_for_task``.

A counted CI repair should start only when a failing test module relates to the
PR. The caller gives module names (``test_x`` or ``.../test_x.py``), the PR's
changed paths and the Task's declared test modules. Malformed input is UNKNOWN,
so the caller can hold for a PM decision instead of guessing.
"""
import re

from . import main_incident_graph

OVERLAP, NO_OVERLAP, UNKNOWN = 'OVERLAP', 'NO_OVERLAP', 'UNKNOWN'
_MODULE = re.compile(r'test_[A-Za-z0-9_]{1,120}')
_LLMTOOL_SOURCE_PREFIX = 'tools/llmtool/llmtool/'

# #3914: failing tests known to read repository files as text. A PR that
# changes one of the files such a test reads can break it, so the failing
# module counts as related to the PR.
_FIXTURE_CHECK_TEST_PREFIXES = ('tools/llmtool/tests/', 'scripts/')
_OWNER_GUARD_SOURCE_PREFIXES = (_LLMTOOL_SOURCE_PREFIX, 'tools/llmtool/scripts/')


def _module_name(value):
    """'test_x', 'test_x.py' or 'a/b/test_x.py' -> 'test_x'; anything else None."""
    if type(value) is not str:
        return None
    name = value.rsplit('/', 1)[-1]
    if name.endswith('.py'):
        name = name[:-3]
    return name if _MODULE.fullmatch(name) else None


def _valid_changed_path(path):
    """A changed path must be a non-blank file path, not a directory path."""
    return (type(path) is str and bool(path.strip()) and
            not path.rstrip().endswith('/'))


def _changed_llmtool_modules(changed_paths):
    """Dotted names (``llmtool.x``) of the changed llmtool package modules."""
    found = set()
    for path in changed_paths:
        path = path.strip()
        if path.startswith(_LLMTOOL_SOURCE_PREFIX) and path.endswith('.py'):
            name = main_incident_graph.module_name(path)
            # The bare package (``llmtool/__init__.py``) is not a dependency by itself.
            if name is not None and name.startswith('llmtool.'):
                found.add(name)
    return found


def _reads_changed(failing, changed_paths):
    """True when a failing module reads files as text and the PR changed one.

    #3914: ``test_fixture_check`` reads the test files, and
    ``test_owner_literal_guard`` reads the llmtool source files. Those tests
    can fail because of a change to any such file, not only to their own
    stem or imports, so the failing module relates to the PR.
    """
    failing = set(failing)
    for path in changed_paths:
        path = path.strip()
        if not path.endswith('.py'):
            continue
        if path.rsplit('/', 1)[-1].startswith('test_'):
            if 'test_fixture_check' in failing and any(
                    path.startswith(prefix)
                    for prefix in _FIXTURE_CHECK_TEST_PREFIXES):
                return True
        if 'test_owner_literal_guard' in failing and any(
                path.startswith(prefix)
                for prefix in _OWNER_GUARD_SOURCE_PREFIXES):
            return True
    return False


def _depends_on_changed(failing, changed_paths, dependencies):
    """True when a failing module's dependency set holds a changed llmtool module.

    ``dependencies`` maps a test module name to the dotted module names it may
    import. Any other shape or entry is ignored, never a guess.
    """
    if type(dependencies) is not dict or not dependencies:
        return False
    changed = _changed_llmtool_modules(changed_paths)
    if not changed:
        return False
    for key, names in dependencies.items():
        if _module_name(key) not in failing:
            continue
        if type(names) not in (list, tuple, set, frozenset):
            continue
        if any(type(name) is str and name in changed for name in names):
            return True
    return False


def overlap(failing_modules, changed_paths, declared_modules=(), dependencies=None):
    """Return OVERLAP, NO_OVERLAP or UNKNOWN for one red required check.

    OVERLAP when a failing module is declared by the Task, is itself a changed
    file, or tests a changed source file of the same stem (``x.py`` with
    ``test_x`` or ``test_x_<suffix>``). An empty or malformed failing list,
    declared module or changed path is UNKNOWN.

    #3251: optional ``dependencies`` maps a failing test module to the dotted
    module names its source imports. A failing module that imports a changed
    llmtool module (``tools/llmtool/llmtool/x.py`` is ``llmtool.x``) is also
    OVERLAP. Without it, or with an empty or malformed map, the result is the
    same as before. It never turns an UNKNOWN into anything else.

    #3914: ``test_fixture_check`` reads the test files and
    ``test_owner_literal_guard`` reads the llmtool source files, so a failing
    ``test_fixture_check`` is also OVERLAP when the PR changes a test file
    (``test_*.py``) in ``tools/llmtool/tests`` or ``scripts``, and a failing
    ``test_owner_literal_guard`` when it changes a Python file of
    ``tools/llmtool/llmtool`` or ``tools/llmtool/scripts``.
    """
    if (type(failing_modules) not in (list, tuple) or not failing_modules or
            type(changed_paths) not in (list, tuple) or
            type(declared_modules) not in (list, tuple)):
        return UNKNOWN
    failing = [_module_name(item) for item in failing_modules]
    declared = [_module_name(item) for item in declared_modules]
    if None in failing or None in declared:
        return UNKNOWN
    if not all(_valid_changed_path(path) for path in changed_paths):
        return UNKNOWN
    exact = set(declared)
    prefixes = []
    for path in changed_paths:
        name = path.rsplit('/', 1)[-1]
        if name.endswith('.py'):
            stem = name[:-3]
            if not stem:
                continue
            if stem.startswith('test_'):
                exact.add(stem)
            else:
                exact.add('test_' + stem)
                prefixes.append('test_' + stem + '_')
    if exact & set(failing):
        return OVERLAP
    if any(mod.startswith(prefix) for mod in failing for prefix in prefixes):
        return OVERLAP
    if _reads_changed(set(failing), changed_paths):
        return OVERLAP
    if _depends_on_changed(set(failing), changed_paths, dependencies):
        return OVERLAP
    return NO_OVERLAP

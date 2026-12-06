"""#3662: test modules that pin a production definition a Task changes.

The function here is pure apart from the injected repository reader.  It reads
the production module at the base and the result head, works out which
function, method, class or module-level value definitions differ, and returns
the test modules at the result head that reference a differing name.

A result is complete or explicitly incomplete.  A production module that
cannot be parsed, a test module that cannot be read, a test module that holds a
changed name in its text and cannot be parsed, a reader error or a search that
reaches its deadline returns ``INCOMPLETE``; no partial list is ever presented
as complete.
"""

import ast
import re
import time

from .read_scope_advice import PRECISE_SEARCH_MAX_SECONDS

# One fixed code for a pinned set that could not be computed completely.
INCOMPLETE = 'PINNED_TESTS_INCOMPLETE'


class _Incomplete(Exception):
    """The pinned set cannot be proved complete."""


def _revision(value):
    """True for a full lowercase 40-character git revision."""
    return (type(value) is str and len(value) == 40 and
            all(char in '0123456789abcdef' for char in value))


def _dump(node):
    return ast.dump(node, annotate_fields=True, include_attributes=False)


def _target_names(target):
    """Names assigned by an assignment target, in source order."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names = []
        for item in target.elts:
            names.extend(_target_names(item))
        return names
    return []


def _class_signature(node):
    """A class identity that excludes method bodies.

    A changed method body changes only that method's identity.  A changed class
    header, class-level value or class-level statement changes the class
    identity as well; method names and bodies do not, so a method change pins
    the method name only.
    """
    members = []
    for child in node.body:
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Methods are their own definitions; they do not change the class.
            continue
        if isinstance(child, ast.ClassDef):
            members.append(('class', child.name, _class_signature(child)))
        elif isinstance(child, (ast.Assign, ast.AnnAssign)):
            members.append(('value', _dump(child)))
        else:
            members.append(('statement', _dump(child)))
    return (tuple(_dump(item) for item in node.decorator_list),
            tuple(_dump(item) for item in node.bases),
            tuple(_dump(item) for item in node.keywords),
            tuple(members))


def _definitions(source):
    """Return {definition key: identity} for one module source, or {} for None."""
    if source is None:
        return {}
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, TypeError):
        raise _Incomplete() from None
    found = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found[('function', node.name)] = _dump(node)
        elif isinstance(node, ast.ClassDef):
            found[('class', node.name)] = _class_signature(node)
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found[('method', node.name, child.name)] = _dump(child)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                for name in _target_names(target):
                    found[('value', name)] = _dump(node)
        elif isinstance(node, ast.AnnAssign):
            for name in _target_names(node.target):
                found[('value', name)] = _dump(node)
    return found


def _references(source):
    """Identifier-like names one test source references, or raise _Incomplete."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, TypeError):
        raise _Incomplete() from None
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.rsplit('.', 1)[-1])
                if alias.asname:
                    names.add(alias.asname)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.name.rsplit('.', 1)[-1])
                if alias.asname:
                    names.add(alias.asname)
    return names


def _name_finder(names):
    """Return a function telling whether a text can hold one of ``names``.

    A reference to a name is an identifier or an import of that name, and both
    spell the name out in the text as a whole word.  Parsing every test module
    of a large repository took longer than the whole search deadline, so a
    module whose text holds no changed name as a whole word is left unparsed:
    it cannot pin one.  The shortcut is taken for plain ASCII text only, where
    the written identifier and the parsed one are the same characters; any
    other text is always parsed.
    """
    pattern = re.compile(
        r'(?<![A-Za-z0-9_])(?:' + '|'.join(sorted(map(re.escape, names))) +
        r')(?![A-Za-z0-9_])')

    def can_name(source):
        return not source.isascii() or pattern.search(source) is not None

    return can_name


def _read_source(read, revision, path):
    """Read one path at one revision; None when absent; raise on any doubt."""
    try:
        value = read(revision, path)
    except (FileNotFoundError, KeyError):
        return None
    except Exception:
        raise _Incomplete() from None
    if value is None:
        return None
    if type(value) is bytes:
        try:
            value = value.decode('utf-8')
        except UnicodeDecodeError:
            raise _Incomplete() from None
    if type(value) is not str:
        raise _Incomplete()
    return value


def pinned_test_modules(*, base, head, list_files, read, test_module,
                        is_test_path=None, changed_paths=None, deadline=None,
                        clock=None):
    """Return (test modules, None) or (None, INCOMPLETE) for one base and head.

    ``read(revision, path)`` returns the file text, ``None`` when the path is
    absent, and raises when it cannot be read.  ``list_files(revision)`` returns
    the repository paths at that revision.  ``test_module(path)`` returns the
    module identifier when the path is a result-head test module the test
    profile admits, else ``None``; ``is_test_path(path)`` keeps test files out
    of the production-module set and defaults to ``test_module(path) is not
    None``.  ``changed_paths`` may name the paths to compare; when omitted the
    two file lists are compared.

    Only definitions that differ are searched.  Only test modules present at
    ``head`` and admitted by ``test_module`` can be returned.  The search ends
    at ``deadline`` (monotonic seconds, default the read-scope advice deadline).
    """
    if not _revision(base) or not _revision(head) or base == head:
        # Nothing to compare: the pinned set is complete and empty.
        return (), None
    clock = time.monotonic if clock is None else clock
    if deadline is None:
        deadline = clock() + PRECISE_SEARCH_MAX_SECONDS
    is_test = ((lambda path: test_module(path) is not None)
               if is_test_path is None else is_test_path)

    def check_deadline():
        if clock() >= deadline:
            raise _Incomplete()

    try:
        if changed_paths is None:
            paths = set()
            for revision in (base, head):
                check_deadline()
                try:
                    listed = list_files(revision)
                except Exception:
                    raise _Incomplete() from None
                if listed is None:
                    raise _Incomplete()
                for path in listed:
                    if type(path) is str:
                        paths.add(path)
            candidates = sorted(paths)
        else:
            if type(changed_paths) not in (list, tuple, set, frozenset):
                raise _Incomplete()
            candidates = sorted({path for path in changed_paths if type(path) is str})

        changed_names = set()
        for path in candidates:
            if not path.endswith('.py'):
                continue
            try:
                is_test_file = is_test(path)
            except Exception:
                raise _Incomplete() from None
            if is_test_file:
                continue
            check_deadline()
            before = _read_source(read, base, path)
            after = _read_source(read, head, path)
            if before == after:
                continue
            check_deadline()
            old = _definitions(before)
            new = _definitions(after)
            for key in set(old) | set(new):
                if old.get(key) != new.get(key):
                    changed_names.add(key[-1])
        if not changed_names:
            # The comparison itself may have reached the deadline.
            check_deadline()
            return (), None

        check_deadline()
        try:
            files = list_files(head)
        except Exception:
            raise _Incomplete() from None
        if files is None:
            raise _Incomplete()
        found = set()
        can_name = _name_finder(changed_names)
        for path in files:
            if type(path) is not str:
                raise _Incomplete()
            try:
                module = test_module(path)
            except Exception:
                raise _Incomplete() from None
            if module is None:
                continue
            check_deadline()
            source = _read_source(read, head, path)
            if source is None:
                raise _Incomplete()
            if not can_name(source):
                continue
            if _references(source) & changed_names:
                found.add(module)
        # Parsing the last test module may have reached the deadline.
        check_deadline()
        return tuple(sorted(found)), None
    except _Incomplete:
        return None, INCOMPLETE


# Stable short names for callers that read the pinned set under either spelling.
pinned_modules = pinned_test_modules
find_pinned_tests = pinned_test_modules

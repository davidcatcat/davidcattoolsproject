"""#3662: test modules that pin a production definition a Task changes.

The function here is pure apart from the injected repository reader.  It reads
the production module at the base and the result head, works out which
function, method, class or module-level value definitions differ, and returns
the test modules at the result head that reference a differing name and mention
the changed module or a module that leads to it (see ``_carriers``).

A result is complete or explicitly incomplete.  A production module whose
result-head source does not parse while its base parses (or is absent) pins
every test module that names it (#3781).  A production module that cannot be
parsed at the base, a test module that cannot be read, a test module that holds a
changed name in its text and cannot be parsed, a reader error or a search that
reaches its deadline returns ``INCOMPLETE``; no partial list is ever presented
as complete.
"""

import ast
import re
import sys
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


def _references(source, *, exclude_stdlib=True):
    """Identifier-like names one test source references, or raise _Incomplete."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, TypeError):
        raise _Incomplete() from None
    # Keep the actual alias node so even a second identical import counts
    # as a competing binding. Only direct, unaliased imports qualify.
    plain = {alias.name: alias for stmt in tree.body if isinstance(stmt, ast.Import)
             for alias in stmt.names
             if not alias.asname and alias.name in sys.stdlib_module_names
             } if exclude_stdlib else {}
    names = set()
    pending = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                plain.pop(node.id, None)
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id in plain:
                pending.setdefault(node.value.id, set()).add(node.attr)
            else:
                names.add(node.attr)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add(alias.name.rsplit('.', 1)[-1])
                if alias.asname:
                    names.add(alias.asname)
                bound = alias.asname or alias.name.split('.', 1)[0]
                if bound == '*':
                    plain.clear()
                elif plain.get(bound) is not alias:
                    plain.pop(bound, None)
        elif plain:
            # Bindings represented as strings, including pattern captures
            # and type parameters. Import aliases were handled above.
            if isinstance(node, ast.arg):
                plain.pop(node.arg, None)
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                for name in node.names:
                    plain.pop(name, None)
            elif not isinstance(node, ast.alias):
                plain.pop(getattr(node, 'name', None), None)
                plain.pop(getattr(node, 'rest', None), None)
    # A competing binding anywhere, even after the access, keeps the pin.
    for receiver, attributes in pending.items():
        if receiver not in plain:
            names.update(attributes)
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


_WORD = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


# A whole word in the sense of _name_finder: a maximal run of these characters.
# Splitting a text once into its words and testing set membership gives the
# same answer as one whole-word pattern search per name, without reading the
# text again for every changed name (#3735 follow-up: one search per changed
# name over every test module took about 30 s for a Task changing many names).
_TOKEN = re.compile(r'[A-Za-z0-9_]+')


def _words(source):
    """Every whole word of ``source``, as a set."""
    return set(_TOKEN.findall(source))


def _stem(path):
    """The module name a path is imported by, or None when it has none."""
    parts = path.split('/')
    base = parts[-1][:-3]
    if base == '__init__':
        base = parts[-2] if len(parts) > 1 else ''
    return base if _WORD.fullmatch(base) else None


_STATEMENT_FIELDS = ('body', 'orelse', 'finalbody', 'handlers', 'cases')


def _imported_names(text):
    """Return {module name: names imported from it} for one source, or None.

    Only ``from <module> import <names>`` statements count, wherever they
    stand (module level, a function, a branch); ``*`` is kept as a name.
    ``None`` means the source cannot be parsed.
    """
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, TypeError, RecursionError, MemoryError):
        return None
    found = {}
    stack = [tree]
    while stack:
        node = stack.pop()
        for field in _STATEMENT_FIELDS:
            for child in getattr(node, field, None) or ():
                if isinstance(child, ast.ImportFrom):
                    if child.module:
                        names = found.setdefault(child.module.rsplit('.', 1)[-1], set())
                        names.update(alias.name for alias in child.names)
                elif isinstance(child, ast.AST):
                    stack.append(child)
    return found


def _carriers(files, changed_by_path, read, head, test_module, check_deadline):
    """Return {(changed path, name): module names a pinning test must mention}.

    Matching by name alone pinned every test that used a common name such as
    ``remove`` or ``__init__`` when an unrelated module defined it: one new
    module pinned 76 test modules, more than one exact-head test run can hold.
    A test reaches a changed definition by its name through the changed module
    or through a module that hands that name on, so a test pinning a changed
    name must also mention one of those module names.

    Module B hands a name of module A on when B imports that name (or ``*``)
    from A, or when B's text holds A's file name, which is how a module made
    of several source parts loads them; and so on outward from B.  A module
    that mentions A and cannot be parsed counts as handing every name on.
    ``None`` means the module names could not be worked out for certain (an
    unreadable file or a changed path with no module name); the caller then
    matches by name alone, as before.
    """
    starts = {}
    for path in changed_by_path:
        stem = _stem(path)
        if stem is None:
            return None
        starts[path] = stem
    sources = []
    for path in files:
        if type(path) is not str or not path.endswith('.py'):
            continue
        try:
            if test_module(path) is not None:
                continue
        except Exception:
            raise _Incomplete() from None
        stem = _stem(path)
        if stem is None:
            continue
        check_deadline()
        try:
            text = _read_source(read, head, path)
        except _Incomplete:
            return None
        if text is not None:
            sources.append((stem, text, set(_WORD.findall(text))))
    imported = {}

    def hands_on(index, module, name):
        stem, text, words = sources[index]
        if module not in words:
            return False
        if module + '.py' in text:
            return True
        if index not in imported:
            check_deadline()
            imported[index] = _imported_names(text)
        names = imported[index]
        if names is None:
            return True
        taken = names.get(module, ())
        return name in taken or '*' in taken

    carriers = {}
    for path, start in starts.items():
        for name in changed_by_path[path]:
            seen, frontier = {start}, [start]
            while frontier:
                module = frontier.pop()
                for index, (stem, _text, _words) in enumerate(sources):
                    if stem not in seen and hands_on(index, module, name):
                        seen.add(stem)
                        frontier.append(stem)
            carriers[path, name] = frozenset(seen)
    return carriers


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
        changed_by_path = {}
        # #3781: module names whose result-head source does not parse.
        broken = set()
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
            try:
                new = _definitions(after)
            except _Incomplete:
                # #3781: the result head broke a module whose base parses (or
                # which is new).  Every test that names the module fails to
                # import it, so those tests are the complete pinned set for
                # it; stopping here instead left the Task with no test run, no
                # review and so no repair.  A base that does not parse still
                # leaves the set incomplete (raised above).
                stem = _stem(path)
                if stem is None:
                    raise _Incomplete() from None
                broken.add(stem)
                continue
            for key in set(old) | set(new):
                if old.get(key) != new.get(key):
                    changed_names.add(key[-1])
                    changed_by_path.setdefault(path, set()).add(key[-1])
        if not changed_names and not broken:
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
        if changed_names:
            carriers = _carriers(files, changed_by_path, read, head, test_module,
                                 check_deadline)
            groups = [(name, None if carriers is None else carriers[path, name])
                      for path, names in sorted(changed_by_path.items())
                      for name in sorted(names)]
            can_name_any = _name_finder(changed_names)
        else:
            groups = []
            can_name_any = None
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
            if broken and not broken.isdisjoint(_words(source)):
                # #3781: it names a module the result head broke.
                found.add(module)
                continue
            references = None
            if can_name_any is None or not can_name_any(source):
                continue
            # A non-ASCII text is always parsed for a name (see _name_finder);
            # the carrier test is a plain whole-word test for any text.
            plain = source.isascii()
            words = _words(source)
            for name, carried_by in groups:
                if plain and name not in words:
                    continue
                if carried_by is not None and words.isdisjoint(carried_by):
                    continue
                if references is None:
                    # Preserve the name-only fallback for uncertain carriers.
                    references = _references(source, exclude_stdlib=carriers is not None)
                if name in references:
                    found.add(module)
                    break
        # Parsing the last test module may have reached the deadline.
        check_deadline()
        return tuple(sorted(found)), None
    except _Incomplete:
        return None, INCOMPLETE


# Stable short names for callers that read the pinned set under either spelling.
pinned_modules = pinned_test_modules
find_pinned_tests = pinned_test_modules

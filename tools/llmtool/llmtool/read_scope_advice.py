"""#2503: advisory scope checks before a Developer dispatch or repair.

A Developer reads only its read_paths. When the goal, an acceptance item, a
repair's review findings or an AI Debug (RCA) report names a repository file
that is not in read_paths, the Developer stops (AGY answers BLOCKED) or works
from incomplete code (#2494). These checks only list such problems as advice
items. They never block a dispatch: the caller shows the list to the PM and
records it on the Task with the PM's optional reason.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import time
from datetime import datetime, timezone

# Same path shape as tools/llmtool/scripts/spec_preflight.py REPO_PATH_PATTERN.
REPO_PATH_PATTERN = re.compile(
    r"(?<![a-zA-Z0-9_./-])"
    r"((?:tools|scripts|docs|\.claude)/[a-zA-Z0-9_/-]+(?:\.[a-zA-Z0-9_/-]+)*\.(?:py|md|json))"
    r"(?![a-zA-Z0-9_/-]|\.[a-zA-Z0-9])"
)
READ_MISSING = 'READ_MISSING'
MAX_ITEMS = 64
MAX_PATH_CHARS = 256
MAX_NOTE_CHARS = 300
MAX_REASON_CHARS = 500
MAX_ENTRIES = 16
MAX_TEXT_CHARS = 512 * 1024


def _texts(sources):
    items = []
    for source in sources:
        if source is None:
            continue
        if type(source) is str:
            items.append(source)
        elif type(source) in (list, tuple):
            items.extend(_texts(source))
        else:
            items.append(json.dumps(source, ensure_ascii=False, sort_keys=True, default=str))
    return [text[:MAX_TEXT_CHARS] for text in items]


def named_paths(*sources):
    """Repository paths named in the given texts, in first-seen order, without duplicates."""
    found = []
    for text in _texts(sources):
        for path in REPO_PATH_PATTERN.findall(text):
            path = path.strip('/')
            if (path not in found and len(path) <= MAX_PATH_CHARS and
                    '..' not in path.split('/')):
                found.append(path)
    return found


def missing_read_paths(*, texts, read_paths, write_paths, exists):
    """Sorted paths named in texts that exist (per exists()) and are in neither read nor write."""
    allowed = {path.strip('/') for path in list(read_paths or []) + list(write_paths or [])
               if type(path) is str}
    return sorted(path for path in named_paths(texts)
                  if path not in allowed and exists(path))[:MAX_ITEMS]


# #3202: a finding often names a file by a short repository path such as
# "developer_routes/base.py" or "llmtool/foo.py:12". Any token with at least one
# slash and a .py, .md or .json suffix is a candidate; it is resolved only
# against the files tracked at one commit and never guessed.
SHORT_PATH_PATTERN = re.compile(
    r"(?<![a-zA-Z0-9_./-])"
    r"((?:[a-zA-Z0-9_.-]+/)+[a-zA-Z0-9_.-]+\.(?:py|md|json))"
    r"(?![a-zA-Z0-9_/-]|\.[a-zA-Z0-9])"
)


def resolve_named_paths(texts, tracked):
    """#3202: resolve repository paths named in texts against tracked files.

    tracked is the list of repository-relative files at one commit. A full
    path resolves to itself; a short path resolves when exactly one tracked
    file ends with "/<short path>". Returns (resolved, ambiguous): resolved
    tracked paths and the short paths with more than one match, each in
    first-seen order without duplicates. A token that matches nothing is
    ignored. No path is ever guessed.
    """
    files = [path for path in tracked if type(path) is str and path]
    known = set(files)
    resolved, ambiguous = [], []
    for text in _texts([texts]):
        for token in SHORT_PATH_PATTERN.findall(text):
            token = token.strip('/')
            if (not token or len(token) > MAX_PATH_CHARS or
                    '..' in token.split('/') or token.startswith('./')):
                continue
            if token in known:
                matches = [token]
            else:
                matches = [path for path in files if path.endswith('/' + token)]
            if len(matches) == 1:
                if matches[0] not in resolved:
                    resolved.append(matches[0])
            elif len(matches) > 1 and token not in ambiguous:
                ambiguous.append(token)
    return resolved[:MAX_ITEMS], ambiguous[:MAX_ITEMS]


def git_tracked_files(root, commit):
    """Repository-relative files tracked at commit in root; raises OSError on failure."""
    result = subprocess.run(
        ['git', '-C', str(root), 'ls-tree', '-r', '-z', '--name-only', commit],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=30, check=False)
    if result.returncode != 0:
        raise OSError('git ls-tree failed')
    return [name for name in result.stdout.decode('utf-8', 'surrogateescape').split('\0')
            if name]


def git_exists(root, commit='HEAD'):
    """exists() for missing_read_paths: the path is a file at commit in root."""
    def exists(path):
        try:
            result = subprocess.run(
                ['git', '-C', str(root), 'cat-file', '-e', f'{commit}:{path}'],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0
    return exists


def item(kind, path=None, note=None):
    return {'kind': kind, 'path': path, 'note': note}


def entry(items, reason, source_sha=None):
    """One TaskStore read_scope_advice entry."""
    return {'at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'items': list(items)[:MAX_ITEMS], 'pm_reason': reason, 'source_sha': source_sha}


def warning(items):
    lines = ['SCOPE_ADVICE (#2503): the dispatch continues; fix the spec and resend, or pass '
             '--read-scope-reason to record why it proceeds.']
    for value in items:
        text = '- ' + value['kind']
        if value.get('path'):
            text += ' ' + value['path']
        if value.get('note'):
            text += ': ' + value['note']
        lines.append(text)
    return '\n'.join(lines)


# --- #2503 PR-5: companion-file advice -------------------------------------

COMPANION_WRITE = 'COMPANION_WRITE'
COMPANION_READ = 'COMPANION_READ'
TEST_REFERENCES_WRITE = 'TEST_REFERENCES_WRITE'
TEST_REFERENCES_MORE = 'TEST_REFERENCES_MORE'
# #2602u: a test outside write that directly exercises a changed name.
TEST_LOCKS_CHANGE = 'TEST_LOCKS_CHANGE'
TEST_REFERENCES_CAPPED = 'TEST_REFERENCES_CAPPED'
# TestProfileError.CODE: the fixed code for an unusable profile.  It carries no
# input value, so the refusal never echoes caller data.
TEST_PROFILE_INVALID = 'TEST_PROFILE_INVALID'
GUIDANCE_DRIFT_JSON = 'tools/llmtool/guidance-drift.json'
GUIDANCE_DRIFT_CHECK = 'tools/llmtool/scripts/guidance_drift_check.py'
_HASHED_GUIDANCE = ('CLAUDE.md', 'AGENTS.md')
MAX_TESTS_PER_PATH = 8
_WORD_END = '([^A-Za-z0-9_]|$)'
_REGEX_META = re.compile(r'[\\^$.|?*+()\[\]{}]')
_RUNNER_KINDS = ('unittest', 'script')


def _profile_entries(profile):
    """Validated (pattern, kind) entries from a TestProfile, or None when invalid.

    ``None`` asks for the project default.  An invalid profile is never
    replaced by the historical fixed locations: the caller gets one fixed
    refusal item instead of advice from a profile it did not supply.
    """
    if profile is None:
        from .test_profile import default_profile
        try:
            profile = default_profile()
        except Exception:
            return None
    try:
        entries = tuple(profile.entries)
    except Exception:
        return None
    if not entries:
        return None
    for entry in entries:
        if not isinstance(entry, (tuple, list)) or len(entry) != 2:
            return None
        pattern, kind = entry
        if not isinstance(pattern, re.Pattern) or not isinstance(pattern.pattern, str):
            return None
        if not isinstance(kind, str) or kind not in _RUNNER_KINDS:
            return None
    return entries


def _literal_path_parts(pattern):
    """(repository root, literal file-name prefix) before the first regex metacharacter."""
    literal = _REGEX_META.split(pattern.pattern, 1)[0]
    directory, _, prefix = literal.rpartition('/')
    return (directory.strip('/') or '.'), prefix


def _top_level_branches(source):
    """The pattern's ``|`` branches outside groups and character classes."""
    branches = []
    start = 0
    depth = 0
    escaped = False
    in_class = False
    for index, char in enumerate(source):
        if escaped:
            escaped = False
        elif char == '\\':
            escaped = True
        elif in_class:
            if char == ']':
                in_class = False
        elif char == '[':
            in_class = True
        elif char == '(':
            depth += 1
        elif char == ')':
            depth = max(0, depth - 1)
        elif char == '|' and depth == 0:
            branches.append(source[start:index])
            start = index + 1
    branches.append(source[start:])
    return branches


def _literal_root(source):
    """The repository directory before the source's first regex metacharacter."""
    literal = _REGEX_META.split(source, 1)[0]
    return literal.rpartition('/')[0].strip('/') or '.'


def _test_search_paths(entries):
    """Repository directories to git-grep, from each pattern's literal prefix.

    Every top-level branch can name its own directory, so each is searched.
    A case-insensitive pattern can name a directory in any case, which a git
    pathspec cannot express, so it searches the repository root; the result
    filter still applies the whole pattern.
    """
    paths = []
    for pattern, _kind in entries:
        if pattern.flags & re.IGNORECASE:
            roots = ['.']
        else:
            roots = [_literal_root(branch)
                     for branch in _top_level_branches(pattern.pattern)]
            if '.' in roots:
                roots = ['.']
        for root in roots:
            if root not in paths:
                paths.append(root)
    return paths


def _entries_are_default(entries):
    """True when entries are the registry default, whose legacy path shapes apply."""
    try:
        # The registry constant, not default_profile(): a replaced default must
        # not bring the legacy shapes along.
        from .test_profile import _DEFAULT_PROFILE
        default = tuple((pattern.pattern, pattern.flags, kind)
                        for pattern, kind in _DEFAULT_PROFILE.entries)
    except Exception:
        return False
    return tuple((pattern.pattern, pattern.flags, kind)
                 for pattern, kind in entries) == default


def _is_test_path(entries, path, *, legacy=False):
    """True when a found path is one of the profile's test paths.

    The fixed locations the default profile replaces covered every file under a
    ``tests`` directory and matched ``test_*.py`` files by name.  Both legacy
    shapes stay accepted for the default profile only, so it returns the same
    items as before without widening a caller-supplied profile.
    """
    for pattern, kind in entries:
        if pattern.fullmatch(path) is not None:
            return True
        if not legacy:
            continue
        root, prefix = _literal_path_parts(pattern)
        root_prefix = '' if root == '.' else root + '/'
        if not path.startswith(root_prefix):
            continue
        name = path[len(root_prefix):]
        if prefix == 'test_' and name.startswith('test_') and name.endswith('.py'):
            return True
        if kind == 'unittest' and root.rsplit('/', 1)[-1] == 'tests':
            return True
    return False


def _is_rule_json(path):
    """A tools/llmtool/<name>.json rule file; guidance_drift_check.py holds its strict schema."""
    parts = path.split('/')
    return (len(parts) == 3 and parts[:2] == ['tools', 'llmtool'] and
            parts[2].endswith('.json') and not parts[2].startswith('.'))


def companion_items(*, read_paths, write_paths):
    """Fixed pairings (#2503 PR-5 a): files that change or must be read together."""
    read = set(read_paths or [])
    write = set(write_paths or [])
    items = []
    if write & set(_HASHED_GUIDANCE) and GUIDANCE_DRIFT_JSON not in write:
        items.append(item(COMPANION_WRITE, GUIDANCE_DRIFT_JSON,
                          'records the CLAUDE.md/AGENTS.md hash; without it HASH_STALE'))
    rule_files = sorted(path for path in write
                        if _is_rule_json(path) and path != GUIDANCE_DRIFT_JSON)
    if rule_files and GUIDANCE_DRIFT_CHECK not in read | write:
        items.append(item(COMPANION_READ, GUIDANCE_DRIFT_CHECK,
                          ('holds the strict schema for ' + ', '.join(rule_files))[:MAX_NOTE_CHARS]))
    return items


def blocking_companion_read_paths(items, *, read_paths=(), write_paths=()):
    """#3282: companion paths from COMPANION_READ items outside read and write."""
    allowed = {path.strip('/') for path in list(read_paths or []) + list(write_paths or [])
               if type(path) is str}
    paths = []
    for entry in items or ():
        if type(entry) is not dict or entry.get('kind') != COMPANION_READ:
            continue
        path = entry.get('path')
        if type(path) is str and path and path.strip('/') not in allowed and path not in paths:
            paths.append(path)
    return paths


def _ere(text):
    return re.sub(r'([.^$*+?()\[\]{}|\\])', r'\\\1', text)


def reference_patterns(path):
    """git grep -E patterns (POSIX ERE, no \\b) that reference the file at path."""
    name = path.rsplit('/', 1)[-1]
    patterns = ['(^|[^A-Za-z0-9_.-])' + _ere(name) + _WORD_END]
    if name.endswith('.py'):
        leaf = name[:-3]
        parts = path[:-3].split('/')
        patterns.append('(import|from) (.*[^A-Za-z0-9_.])?' + _ere(leaf) + _WORD_END)
        if parts[:3] == ['tools', 'llmtool', 'llmtool']:
            patterns.append(_ere('.'.join(['llmtool'] + parts[3:])) + _WORD_END)
    return patterns


def _module_referencing_tests_bounded(*, root, commit, read_paths, write_paths, test_entries,
                                      test_paths, runner=None, max_greps=None, deadline=None,
                                      legacy=False):
    """Test files at commit that reference a written file but are in neither read nor write.

    The search locations come from the profile entries, and a result counts
    only when it is one of the profile's test paths.  Bounded: at most one git
    grep per written non-test .py/.json file, at most MAX_TESTS_PER_PATH results
    each. When max_greps or deadline is set, stops once the aggregate budget is
    spent and reports whether the fallback was partial.
    """
    run = runner or subprocess.run
    known = set(read_paths or []) | set(write_paths or [])
    found = {}
    more = []
    greps = 0
    partial = False
    for path in sorted(set(write_paths or [])):
        name = path.rsplit('/', 1)[-1]
        if not name.endswith(('.py', '.json')) or name.startswith('test_') or '/tests/' in path:
            continue
        if max_greps is not None and greps >= max_greps:
            partial = True
            break
        call_timeout = PRECISE_CALL_TIMEOUT_SECONDS
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                partial = True
                break
            call_timeout = min(PRECISE_CALL_TIMEOUT_SECONDS, remaining)
        argv = ['git', '-C', str(root), 'grep', '-l', '-E']
        for pattern in reference_patterns(path):
            argv += ['-e', pattern]
        argv += [commit, '--', *test_paths]
        greps += 1
        try:
            result = run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         timeout=call_timeout, check=False)
        except Exception:
            if deadline is not None and time.monotonic() >= deadline:
                partial = True
                break
            continue
        if getattr(result, 'returncode', 2) not in (0, 1):
            continue
        names = []
        for line in (result.stdout or '').splitlines():
            test = line[len(commit) + 1:] if line.startswith(commit + ':') else line
            if (test and test not in known and test != path and
                    _is_test_path(test_entries, test, legacy=legacy)):
                names.append(test)
        leaf = name.rsplit('.', 1)[0]
        # Tests named after the file come first; the rest follow by name.
        ranked = sorted(set(names), key=lambda test: (leaf not in test.rsplit('/', 1)[-1], test))
        for test in ranked[:MAX_TESTS_PER_PATH]:
            found.setdefault(test, path)
        if len(ranked) > MAX_TESTS_PER_PATH:
            more.append(item(TEST_REFERENCES_MORE, path,
                             '%d more test files reference it; shown: the first %d'
                             % (len(ranked) - MAX_TESTS_PER_PATH, MAX_TESTS_PER_PATH)))
    items = [item(TEST_REFERENCES_WRITE, test,
                  ('references ' + source + '; it may pin the old behaviour')[:MAX_NOTE_CHARS])
             for test, source in sorted(found.items())] + more
    return items, partial


def _capped_fallback_result(*, root, commit, read_paths, write_paths, test_entries,
                            test_paths, runner=None, max_greps, deadline, reason=None,
                            legacy=False):
    fallback, partial = _module_referencing_tests_bounded(
        root=root, commit=commit, read_paths=read_paths, write_paths=write_paths,
        test_entries=test_entries, test_paths=test_paths,
        runner=runner, max_greps=max_greps, deadline=deadline, legacy=legacy)
    if reason is None and not partial:
        return fallback
    if reason is not None:
        suffix = ('partial module-level list (budget exhausted)'
                  if partial else 'using module-level list')
        note = ('precise test search was capped (%s); %s'
                % (reason, suffix))[:MAX_NOTE_CHARS]
    else:
        note = ('module-level test search was capped (budget exhausted); '
                'partial module-level list')[:MAX_NOTE_CHARS]
    return [item(TEST_REFERENCES_CAPPED, None, note)] + fallback[:max(0, MAX_ITEMS - 1)]


# --- #2602u: list only the tests that exercise the names a spec changes ------

MAX_PRECISE_IDENTIFIERS = 16  # Bound per-dispatch identifier fan-out from spec texts (CWE-400).
MAX_PRECISE_GREPS = 16  # Bound git grep subprocess count per precise search (CWE-400).
PRECISE_SEARCH_MAX_SECONDS = 15.0  # Bound total elapsed time of precise search (CWE-400).
PRECISE_CALL_TIMEOUT_SECONDS = 20  # Per-call timeout cap for precise search git calls (CWE-400).


class _PreciseSearchCapped(Exception):
    def __init__(self, reason, *, deadline=None, greps=0):
        super().__init__(reason)
        self.reason = reason
        self.deadline = deadline
        self.greps = greps


def _check_deadline(deadline, *, greps=0):
    if deadline is not None and time.monotonic() >= deadline:
        raise _PreciseSearchCapped(
            'time limit %.1fs reached' % PRECISE_SEARCH_MAX_SECONDS,
            deadline=deadline, greps=greps)

_CHANGE_VERB = re.compile(
    r'\b(?:add|adjust|change|edit|extend|fix|introduce|modify|move|refactor|'
    r'remove|rename|replace|update)\b', re.IGNORECASE)
_CODE_NAME = re.compile(r'`\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:\([^`]*\))?\s*`')
_CALL_NAME = re.compile(r'(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*)\s*\(')
_IDENTIFIER = re.compile(r'(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]{2,})(?![A-Za-z0-9_])')
_DEFINED_NAME = re.compile(
    r'^[ \t]*(?:async[ \t]+)?(?:def|class)[ \t]+([A-Za-z_][A-Za-z0-9_]*)', re.MULTILINE)
_ASSIGNED_NAME = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)[ \t]*=', re.MULTILINE)
# After a change verb these are prose, not names the spec is changing.
_STOP_WORDS = frozenset('''
    add adjusted after and are before change changed changes editing edits for
    from function functions into item items its kind kinds list lists module
    modules new not note notes only path paths test tests text texts the their
    them then this to update updated updates use used using value values when
    with
'''.split())


# #3349: an upper-case refusal code is a string literal, never a defined name.
# It is searched as text. Route codes are the route name upper-cased, an
# underscore and a suffix (developer_routes/base.py _route_code), so a code with
# a route prefix is also searched under any other route prefix.
_CODE_WORD = re.compile(r'(?<![A-Za-z0-9_])([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)(?![A-Za-z0-9_])')
_ROUTE_PREFIXES = ('GW_AGENT_', 'OPENCODE_', 'CLAUDE_', 'AGY_', 'FAKE_')


_CODE_QUOTES = ('`', '"', "'")


def _is_code_shaped(text, match):
    """True when the upper-case word is written as a code, not as prose.

    A code carries a route prefix (CLAUDE_, AGY_, ...) or is set off in
    backticks or quotes.  An unquoted upper-case compound without a route
    prefix is prose and is not searched.
    """
    code = match.group(1)
    if _code_suffix(code) is not None:
        return True
    before = text[match.start() - 1] if match.start() > 0 else ''
    after = text[match.end()] if match.end() < len(text) else ''
    return before in _CODE_QUOTES and after == before


def _code_names(text):
    """Upper-case codes in one text, in first-seen order.

    A code has at least one underscore, so plain upper-case prose words are
    never searched; a word made only of advice stop words stays out as well,
    and so does an upper-case compound that is neither route-prefixed nor
    quoted.
    """
    found = []
    for match in _CODE_WORD.finditer(text):
        code = match.group(1)
        if code in found or len(code) > MAX_PATH_CHARS:
            continue
        if all(part.lower() in _STOP_WORDS for part in code.split('_')):
            continue
        if not _is_code_shaped(text, match):
            continue
        found.append(code)
    return found


def _code_suffix(code):
    """The part of a route code after its route prefix, or None for any other name."""
    for prefix in _ROUTE_PREFIXES:
        if code.startswith(prefix):
            rest = code[len(prefix):]
            if '_' in rest:
                return rest
    return None


def _name_pattern(name, *, callable_name, defined):
    """git grep -E pattern that finds a test using the name."""
    if callable_name:
        # A function or class is exercised by a call, not by an import alone.
        return '(^|[^A-Za-z0-9_])' + _ere(name) + '[[:space:]]*\\('
    suffix = None if defined else _code_suffix(name)
    if suffix is not None:
        return ('(^|[^A-Za-z0-9_])(GW_AGENT_|[A-Z][A-Z0-9]*_)?' + _ere(suffix) +
                '([^A-Za-z0-9_]|$)')
    return '(^|[^A-Za-z0-9_])' + _ere(name) + '([^A-Za-z0-9_]|$)'


def _module_sources(run, root, commit, write_paths, *, deadline=None):
    """Sources at commit of the written non-test Python modules; {} on any read error."""
    sources = {}
    for path in sorted(set(write_paths or [])):
        name = path.rsplit('/', 1)[-1]
        if not name.endswith('.py') or name.startswith('test_') or '/tests/' in path:
            continue
        call_timeout = PRECISE_CALL_TIMEOUT_SECONDS
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _PreciseSearchCapped(
                    'time limit %.1fs reached' % PRECISE_SEARCH_MAX_SECONDS,
                    deadline=deadline)
            call_timeout = min(PRECISE_CALL_TIMEOUT_SECONDS, remaining)
        try:
            result = run(['git', '-C', str(root), 'show', '%s:%s' % (commit, path)],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         timeout=call_timeout, check=False)
        except subprocess.TimeoutExpired:
            _check_deadline(deadline)
            raise
        _check_deadline(deadline)
        if getattr(result, 'returncode', 2) != 0:
            continue
        sources[path] = result.stdout or ''
    return sources


def _defined_names(sources):
    """Names defined in the given module sources; paths by name, plus the callable names."""
    definitions = {}
    callable_names = set()

    def add(name, path):
        paths = definitions.setdefault(name, [])
        if path not in paths:
            paths.append(path)

    for path, source in sources.items():
        for match in _DEFINED_NAME.finditer(source or ''):
            name = match.group(1)
            callable_names.add(name)
            add(name, path)
        for match in _ASSIGNED_NAME.finditer(source or ''):
            add(match.group(1), path)
    return definitions, callable_names


def _candidate_names(text, definitions):
    """Names in one text that are defined in a written module, in first-seen order."""
    found = []

    def add(name):
        if name in definitions and name not in found:
            found.append(name)

    for match in _CODE_NAME.finditer(text):
        add(match.group(1))
    for match in _CALL_NAME.finditer(text):
        add(match.group(1))
    for verb in _CHANGE_VERB.finditer(text):
        for match in _IDENTIFIER.finditer(text[verb.end():verb.end() + 80]):
            name = match.group(1)
            if name.lower() not in _STOP_WORDS:
                add(name)
    return found


def _precise_referencing_tests(*, root, commit, read_paths, write_paths, texts, test_entries,
                               test_paths, runner=None, budget=None, legacy=False):
    """Tests that directly exercise names the spec texts change; None when no name is found.

    The search locations and the accepted test paths both come from the
    profile entries.  Any error propagates to referencing_tests(), which keeps
    the module-level list.
    """
    run = runner or subprocess.run
    given = [text for text in _texts(texts) if text.strip()]
    if not given:
        return None
    if budget is None:
        budget = {'deadline': time.monotonic() + PRECISE_SEARCH_MAX_SECONDS, 'greps': 0}
    deadline = budget['deadline']
    definitions, callable_names = _defined_names(
        _module_sources(run, root, commit, write_paths, deadline=deadline))
    names = []
    for text in given:
        for name in _candidate_names(text, definitions):
            if name not in names:
                names.append(name)
    for text in given:
        for code in _code_names(text):
            if code not in names:
                names.append(code)
    if not names:
        return None
    if len(names) > MAX_PRECISE_IDENTIFIERS:
        raise _PreciseSearchCapped(
            'identifier limit %d reached (%d matched)' % (MAX_PRECISE_IDENTIFIERS, len(names)),
            deadline=deadline)
    write = {path.strip('/') for path in write_paths or [] if type(path) is str}
    read = {path.strip('/') for path in read_paths or [] if type(path) is str}
    found = {}
    more = []
    greps = 0
    matched_any = False
    for name in names:
        if greps >= MAX_PRECISE_GREPS:
            raise _PreciseSearchCapped(
                'git grep limit %d reached' % MAX_PRECISE_GREPS,
                deadline=deadline, greps=greps)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _PreciseSearchCapped(
                'time limit %.1fs reached' % PRECISE_SEARCH_MAX_SECONDS,
                deadline=deadline, greps=greps)
        defined = name in definitions
        # A code that is no defined name is searched as text, and a test already
        # in read or write is not flagged for it.
        # A defined upper-case code (module-level constant) is a code too (#3349).
        code_only = not defined or _CODE_WORD.fullmatch(name) is not None
        pattern = _name_pattern(name, callable_name=name in callable_names, defined=defined)
        argv = ['git', '-C', str(root), 'grep', '-l', '-E', '-e', pattern,
                commit, '--', *test_paths]
        greps += 1
        budget['greps'] = greps
        try:
            result = run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         timeout=min(PRECISE_CALL_TIMEOUT_SECONDS, remaining), check=False)
        except subprocess.TimeoutExpired:
            _check_deadline(deadline, greps=greps)
            raise
        _check_deadline(deadline, greps=greps)
        if getattr(result, 'returncode', 2) not in (0, 1):
            raise RuntimeError('git grep failed for ' + name)
        tests = []
        for line in (result.stdout or '').splitlines():
            test = line[len(commit) + 1:] if line.startswith(commit + ':') else line
            if (test and test not in tests and
                    _is_test_path(test_entries, test, legacy=legacy)):
                tests.append(test)
        tests.sort()
        matched_any = matched_any or bool(tests)
        if code_only:
            tests = [test for test in tests if test not in write and test not in read]
        for test in tests[:MAX_TESTS_PER_PATH]:
            if test not in write:
                found.setdefault(test, [])
                if name not in found[test]:
                    found[test].append(name)
        if len(tests) > MAX_TESTS_PER_PATH:
            more.append(item(TEST_REFERENCES_MORE, (definitions.get(name) or [None])[0],
                             ('%d test files directly exercise %s; shown: the first %d'
                              % (len(tests), name, MAX_TESTS_PER_PATH))[:MAX_NOTE_CHARS]))
    if not matched_any and not any(name in definitions for name in names):
        # Only codes that no test uses: keep the module-level list.
        return None
    return [item(TEST_LOCKS_CHANGE, test,
                 ('may lock the behaviour the acceptance changes; it belongs in write under '
                  'the locked-test rule; directly exercises ' +
                  ', '.join(found[test]))[:MAX_NOTE_CHARS])
            for test in sorted(found)] + more


def referencing_tests(*, root, commit, read_paths, write_paths, runner=None, texts=None,
                      profile=None):
    """Test files to show the PM for the files being written.

    Test locations and the accepted test paths come from ``profile`` (the
    project default when omitted).  An invalid profile returns one fixed
    ``TEST_PROFILE_INVALID`` refusal item and does not fall back to the
    historical fixed locations, so no test advice comes from a profile the
    caller did not supply.

    Without texts (the historical input) this returns the module-level reference
    list under the aggregate budget. With texts (the goal and acceptance), it
    returns only tests that directly exercise names the texts change, and falls
    back to the module-level list under the same aggregate budget when the
    precise search is capped, finds no changed name, or errors. The advice stays
    fail-open either way.
    """
    entries = _profile_entries(profile)
    if entries is None:
        return [item(TEST_PROFILE_INVALID, None,
                     'TestProfile is invalid; test search refused '
                     '(fixed locations are not used)')]
    test_paths = _test_search_paths(entries)
    legacy = _entries_are_default(entries)
    deadline = time.monotonic() + PRECISE_SEARCH_MAX_SECONDS
    budget = {'deadline': deadline, 'greps': 0}
    if texts is not None:
        try:
            precise = _precise_referencing_tests(
                root=root, commit=commit, read_paths=read_paths, write_paths=write_paths,
                texts=texts, test_entries=entries, test_paths=test_paths,
                runner=runner, budget=budget, legacy=legacy)
            if precise is not None:
                return precise
        except _PreciseSearchCapped as exc:
            remaining_greps = max(0, MAX_PRECISE_GREPS - exc.greps)
            return _capped_fallback_result(
                root=root, commit=commit, read_paths=read_paths, write_paths=write_paths,
                test_entries=entries, test_paths=test_paths,
                runner=runner, max_greps=remaining_greps, deadline=exc.deadline,
                reason=exc.reason, legacy=legacy)
        except Exception:
            pass
    remaining_greps = max(0, MAX_PRECISE_GREPS - budget['greps'])
    return _capped_fallback_result(
        root=root, commit=commit, read_paths=read_paths, write_paths=write_paths,
        test_entries=entries, test_paths=test_paths,
        runner=runner, max_greps=remaining_greps, deadline=budget['deadline'],
        legacy=legacy)


# --- #2503 PR-6: route capability and size advice ----------------------------

ROUTE_PATH_DENIED = 'ROUTE_PATH_DENIED'
ROUTE_NO_SHELL = 'ROUTE_NO_SHELL'
READ_FILE_TOO_LARGE = 'READ_FILE_TOO_LARGE'
READ_TOTAL_TOO_LARGE = 'READ_TOTAL_TOO_LARGE'
WRITE_FILE_TOO_LONG = 'WRITE_FILE_TOO_LONG'
_SHELL_ASK = re.compile(
    r"\b(?:run|execute|invoke)\b[^.\n]{0,60}?\b(?:tests?|pytest|unittest|make|commands?|"
    r"scripts?|shell|bash)\b|\bgit\s+(?:commit|push|add|checkout|rebase|merge|stash|reset|switch)\b",
    re.IGNORECASE)
# "Do not run tests" is a limit, not an ask.
_NEGATED = re.compile(r"\b(?:not|never|no|don't|do not|without|nor)\b[^.\n]*$", re.IGNORECASE)


def route_path_items(provider, paths, *, validate=None):
    """read/write paths the route's own path validator refuses (#2503 PR-6 a)."""
    if provider != 'opencode':
        return []
    if validate is None:
        from .action_contract import _path as validate
    items = []
    for path in sorted(set(paths or [])):
        try:
            validate(path)
        except Exception:
            items.append(item(ROUTE_PATH_DENIED, path,
                              'OpenCode refuses this path (action_contract path rule)'))
    return items


def _allows_shell(value):
    """True if an OpenCode permission envelope allows a shell-like action anywhere."""
    if type(value) is dict:
        if (value.get('effect') == 'allow' and
                value.get('action') in ('bash', 'shell', 'command', 'exec', '*')):
            return True
        return any(_allows_shell(item) for item in value.values())
    if type(value) in (list, tuple):
        return any(_allows_shell(item) for item in value)
    return False


def route_has_shell(provider):
    """Shell/Git ability from the route's own tool configuration; None when unknown."""
    try:
        if provider == 'claude':
            from .developer_routes.claude import ClaudeRoute
            argv = ClaudeRoute.build_argv(None, 'claude',
                                          {'model': 'm', 'effort': 'medium', 'prompt': 'p'})
            return 'Bash' in argv[argv.index('--tools') + 1].split(',')
        if provider == 'gw-agent':
            from .developer_routes.gw_agent import _AUDIT_TOOLS
            return any(name in _AUDIT_TOOLS for name in ('shell', 'bash', 'run_command'))
        if provider == 'opencode':
            from .opencode_direct_developer import configuration
            return _allows_shell(configuration(read_paths=['a.py'], write_paths=['a.py']))
    except Exception:
        return None
    return None


def _commands_on_at_all_listed_places(provider):
    """True when deployment.json turns commands on at every listed place for provider's role."""
    try:
        import importlib
        from .worker_dispatch import worker_key_for
        role = worker_key_for(provider)
        if not role:
            return False
        reader = importlib.import_module('.deployment_' + 'setting', __package__ or 'llmtool')
        result = reader.read_deployment_setting()
        if (not isinstance(result, dict) or not result.get('ok') or
                result.get('code') != 'DEPLOYMENT_OK'):
            return False
        setting = result.get('setting')
        if setting is None:
            return False
        assignment = setting.assignment(role)
        return bool(assignment.places) and all(
            place in assignment.commands for place in assignment.places)
    except Exception:
        return False


def shell_items(provider, texts):
    """The spec asks for a shell, test or Git step the route cannot do (#2503 PR-6 b)."""
    if route_has_shell(provider) is not False:
        return []
    for text in _texts(texts):
        match = next((found for found in _SHELL_ASK.finditer(text)
                      if not _NEGATED.search(text[max(0, found.start() - 24):found.start()])),
                     None)
        if match:
            if _commands_on_at_all_listed_places(provider):
                return []
            return [item(ROUTE_NO_SHELL, None,
                         (provider + ' has no shell or Git; the spec asks: ' +
                          match.group(0))[:MAX_NOTE_CHARS])]
    return []


def route_size_limits(provider):
    """The route's existing configured limits; {} when it has none (no new numbers)."""
    if provider == 'gw-agent':
        import importlib.util
        from pathlib import Path
        path = Path(__file__).resolve().parents[1] / 'scripts' / 'spec_preflight.py'
        spec = importlib.util.spec_from_file_location('_llmtool_spec_preflight_limits', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return {'write_file_lines': module.large_file_lines()}
    return {}


def size_items(provider, root, read_paths, write_paths, *, limits=None):
    """Files over the route's configured limits (#2503 PR-6 c)."""
    from pathlib import Path
    limits = route_size_limits(provider) if limits is None else limits
    if not limits:
        return []
    items, total = [], 0

    def data(path):
        try:
            file = Path(root) / path
            return file.read_bytes() if file.is_file() and not file.is_symlink() else None
        except OSError:
            return None

    for path in sorted(set(read_paths or [])):
        content = data(path)
        if content is None:
            continue
        total += len(content)
        limit = limits.get('read_file_bytes')
        if type(limit) is int and len(content) > limit:
            items.append(item(READ_FILE_TOO_LARGE, path,
                              '%d bytes > route limit %d' % (len(content), limit)))
    limit = limits.get('read_total_bytes')
    if type(limit) is int and total > limit:
        items.append(item(READ_TOTAL_TOO_LARGE, None,
                          'read total %d bytes > route limit %d' % (total, limit)))
    limit = limits.get('write_file_lines')
    if type(limit) is int:
        for path in sorted(set(write_paths or [])):
            content = data(path)
            if content is not None and content.count(b'\n') > limit:
                items.append(item(WRITE_FILE_TOO_LONG, path,
                                  '%d lines > route guide %d (policy.json)'
                                  % (content.count(b'\n'), limit)))
    return items


# --- #3548: input-format advice for a spec that adds a test file ------------

INPUT_FORMAT_MODULE = 'INPUT_FORMAT_MODULE'
INPUT_FORMAT_DOC = 'INPUT_FORMAT_DOC'
# Stable aliases for callers that read the kinds under a longer name.
INPUT_FORMAT_IMPORT = INPUT_FORMAT_MODULE
INPUT_FORMAT_DOCUMENT = INPUT_FORMAT_DOC
INPUT_FORMAT_MODULE_NOTE = (
    'imported by an existing test of the module under test; it defines that test input format')
INPUT_FORMAT_DOC_NOTE = (
    'design document under docs that names the module under test')
_LLMTOOL_PACKAGE = 'tools/llmtool/llmtool/'


def _path_words(name):
    """Lower-case word parts of a module or test stem, without digits."""
    return [part for part in re.split(r'[^A-Za-z0-9]+', name.lower())
            if part and not part.isdigit()]


def _llmtool_module_path(parts):
    """The repository path of an imported ``llmtool`` module, or None."""
    parts = list(parts)
    if len(parts) < 2 or parts[0] != 'llmtool':
        return None
    if any(part in ('', '.', '..') for part in parts):
        return None
    return _LLMTOOL_PACKAGE + '/'.join(parts[1:]) + '.py'


def _tracked_llmtool_modules(tracked):
    """Tracked production modules in the llmtool package."""
    return [path for path in tracked
            if type(path) is str and path.startswith(_LLMTOOL_PACKAGE) and
            path.endswith('.py') and '/tests/' not in path]


def _new_test_paths(write_paths, tracked, entries, legacy):
    """Written test paths that are not files at the recorded commit."""
    return [path for path in sorted(write_paths)
            if path not in tracked and path.endswith('.py') and
            _is_test_path(entries, path, legacy=legacy)]


def _stem_module_matches(test_path, modules):
    """(first word position, word count, path) for modules named by a test file.

    A module matches when every word of its stem is a word of the test stem.
    The first position lets a module named first in a test file (the usual
    ``test_<module>_<feature>.py`` shape) win over a later word.
    """
    stem = test_path.rsplit('/', 1)[-1][:-3]
    if stem.startswith('test_'):
        stem = stem[len('test_'):]
    words = _path_words(stem)
    word_set = set(words)
    if not word_set:
        return []
    matches = []
    for path in modules:
        module_words = _path_words(path.rsplit('/', 1)[-1][:-3])
        if module_words and set(module_words) <= word_set:
            start = min(words.index(word) for word in module_words if word in word_set)
            matches.append((start, len(set(module_words)), path))
    return matches


def _doc_patterns(module_path):
    """git grep -E patterns for docs that name the module."""
    stem = module_path.rsplit('/', 1)[-1][:-3]
    patterns = list(reference_patterns(module_path))
    bare = '(^|[^A-Za-z0-9_])' + _ere(stem) + _WORD_END
    if bare not in patterns:
        patterns.append(bare)
    return patterns


def _grep_paths(run, root, commit, patterns, paths, deadline, budget):
    """Files in paths whose content matches the patterns; [] on any failure."""
    if not paths or budget['greps'] >= MAX_PRECISE_GREPS:
        return []
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return []
    argv = ['git', '-C', str(root), 'grep', '-l', '-E']
    for pattern in patterns:
        argv += ['-e', pattern]
    argv += [commit, '--', *paths]
    budget['greps'] += 1
    try:
        result = run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                     timeout=min(PRECISE_CALL_TIMEOUT_SECONDS, remaining), check=False)
    except Exception:
        return []
    if getattr(result, 'returncode', 2) not in (0, 1):
        return []
    found = []
    for line in (result.stdout or '').splitlines():
        path = line[len(commit) + 1:] if line.startswith(commit + ':') else line
        if path and path not in found:
            found.append(path)
    return found


def _source_at(run, root, commit, path, deadline):
    """The file's source at commit, or None on any failure."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        result = run(['git', '-C', str(root), 'show', '%s:%s' % (commit, path)],
                     stdin=subprocess.DEVNULL, capture_output=True, text=True,
                     timeout=min(PRECISE_CALL_TIMEOUT_SECONDS, remaining), check=False)
    except Exception:
        return None
    if getattr(result, 'returncode', 2) != 0:
        return None
    return result.stdout or ''


def _imported_llmtool_modules(source, tracked):
    """Tracked llmtool modules imported by one source, in first-seen order."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    found = []

    def add(parts):
        path = _llmtool_module_path(parts)
        if (path is not None and len(path) <= MAX_PATH_CHARS and path in tracked and
                path.startswith(_LLMTOOL_PACKAGE) and path not in found):
            found.append(path)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == 'llmtool' or alias.name.startswith('llmtool.'):
                    add(alias.name.split('.'))
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                continue
            if node.module != 'llmtool' and not node.module.startswith('llmtool.'):
                continue
            parts = node.module.split('.')
            add(parts)
            for alias in node.names:
                if alias.name != '*':
                    add(parts + alias.name.split('.'))
    return found


def _input_format_items(*, root, read_paths, write_paths, texts=None, commit='HEAD', runner=None):
    entries = _profile_entries(None)
    if entries is None:
        return []
    read = {path.strip('/') for path in read_paths or [] if type(path) is str}
    write = {path.strip('/') for path in write_paths or [] if type(path) is str}
    tracked = git_tracked_files(root, commit)
    tracked_set = set(tracked)
    legacy = _entries_are_default(entries)
    new_tests = _new_test_paths(write, tracked_set, entries, legacy)
    if not new_tests:
        return []
    modules = _tracked_llmtool_modules(tracked)
    module_set = set(modules)
    text_candidates = named_paths(texts)
    resolved, _ambiguous = resolve_named_paths(texts, tracked)
    text_modules = []
    for path in text_candidates + resolved:
        if path in module_set and path not in text_modules:
            text_modules.append(path)
    write_modules = [path for path in sorted(write) if path in module_set]
    selected = []
    for test in new_tests:
        matches = _stem_module_matches(test, modules)
        if matches:
            for allowed in (set(text_modules), set(write_modules) | read):
                preferred = [match for match in matches if match[2] in allowed]
                if preferred:
                    matches = preferred
                    break
            matches.sort(key=lambda match: (match[0], -match[1], match[2]))
            first = matches[0][0]
            at_first = [match for match in matches if match[0] == first]
            longest = max(match[1] for match in at_first)
            picked = [match[2] for match in at_first if match[1] == longest]
        else:
            picked = text_modules or write_modules
        for path in picked:
            if path not in selected:
                selected.append(path)
    if not selected:
        return []
    run = runner or subprocess.run
    deadline = time.monotonic() + PRECISE_SEARCH_MAX_SECONDS
    budget = {'greps': 0}
    test_paths = _test_search_paths(entries)
    module_items, doc_items = [], []
    for module_path in selected:
        tests = _grep_paths(run, root, commit, reference_patterns(module_path),
                            test_paths, deadline, budget)
        tests = sorted(test for test in tests
                       if _is_test_path(entries, test, legacy=legacy))
        for test in tests[:MAX_TESTS_PER_PATH]:
            source = _source_at(run, root, commit, test, deadline)
            if source is None:
                continue
            for imported in _imported_llmtool_modules(source, tracked_set):
                if imported in read or imported in write:
                    continue
                if not any(value['path'] == imported for value in module_items):
                    module_items.append(item(INPUT_FORMAT_MODULE, imported,
                                             INPUT_FORMAT_MODULE_NOTE))
        for doc in _grep_paths(run, root, commit, _doc_patterns(module_path),
                              ['docs'], deadline, budget):
            if (doc.startswith('docs/') and doc.endswith('.md') and
                    len(doc) <= MAX_PATH_CHARS and doc not in read and doc not in write and
                    not any(value['path'] == doc for value in doc_items)):
                doc_items.append(item(INPUT_FORMAT_DOC, doc, INPUT_FORMAT_DOC_NOTE))
    return (sorted(module_items, key=lambda value: value['path']) +
            sorted(doc_items, key=lambda value: value['path']))


def input_format_items(*, root, read_paths, write_paths, texts=None, commit='HEAD', runner=None):
    """#3548: input-format files for a spec whose write adds a test file.

    For a new test file in write, the advice names the llmtool modules that an
    existing test of the module under test imports and the docs that name that
    module, when they are in neither read nor write. It is advice only and never
    raises: a failed lookup returns no new items.
    """
    try:
        return _input_format_items(root=root, read_paths=read_paths, write_paths=write_paths,
                                   texts=texts, commit=commit, runner=runner)
    except Exception:
        return []


# --- #3349: the same advice items for a spec, before it is delegated --------

def spec_advice_items(*, root, read_paths, write_paths, texts, provider=None, commit='HEAD'):
    """Advisory scope items for a spec (the delegate-time checks); never raises.

    Each check is fail-open on its own, and the result is deduplicated by kind
    and path and bounded by MAX_ITEMS, as at delegate time.
    """
    read = [path for path in read_paths or [] if type(path) is str]
    write = [path for path in write_paths or [] if type(path) is str]
    items = []

    def add(check):
        try:
            items.extend(check())
        except Exception:
            pass

    add(lambda: [item(READ_MISSING, path, 'named in the spec, findings or RCA but not in read')
                 for path in missing_read_paths(texts=texts, read_paths=read, write_paths=write,
                                                exists=git_exists(root, commit))])
    add(lambda: companion_items(read_paths=read, write_paths=write))
    add(lambda: referencing_tests(root=root, commit=commit, read_paths=read,
                                  write_paths=write, texts=texts))
    add(lambda: input_format_items(root=root, read_paths=read, write_paths=write,
                                   texts=texts, commit=commit))
    add(lambda: route_path_items(provider, read + write))
    add(lambda: shell_items(provider, texts))
    add(lambda: size_items(provider, root, read, write))
    seen, unique = set(), []
    for value in items:
        key = (value['kind'], value['path'])
        if key not in seen:
            seen.add(key)
            unique.append(value)
    return unique[:MAX_ITEMS]

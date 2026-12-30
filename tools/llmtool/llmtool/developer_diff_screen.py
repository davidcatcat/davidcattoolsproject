"""Developer diff screen: the shared output screen plus one Python release (#981).

Only the Developer diff gate uses this module. It runs the unchanged shared
screen (test_output_excerpts) over the exact added-line text. When that screen
refuses, a keyword-assignment match is released only if Python syntax proves it
is plain code, never a hardcoded value:

* the match lies on an added line of a ``.py`` target file;
* the new-side lines before its block are known and end outside every string
  (see below);
* the contiguous new-side block of added lines holding it parses with ``ast``;
* the keyword is exactly an assignment target, an annotated target, a walrus
  target, a parameter or a keyword argument, and its value is a name,
  attribute or call with no string or bytes literal anywhere in it, or has no
  value at all (``None``) or an empty text (``''`` or ``b''``) (a bare
  annotation has no value; any annotation must itself be literal-free).

Scheme words (#5182): a program that calls an API writes an authorization
scheme word and takes the value from a variable. Such a match is released only
if Python syntax proves one of two forms:

* a text of exactly the scheme word and one space, joined by ``+`` to a value;
* a formatted text of exactly the scheme word, one space and one inserted
  value, with no conversion and no format instruction.

The value is a name, attribute or call with no text, bytes or number anywhere
in it. A form that is itself an operand of a further operator is not proven,
because more text could be joined to it. The file, block and complete-file
rules below apply unchanged, with one addition: a block that starts inside
open brackets proves no scheme word, because an unchanged line after it could
continue the text. Only the complete new file can prove that one.

Checks that assign nothing (#5182): a name before a colon or an equals sign
is not always an assignment. Such a match is released only if Python syntax
proves one of three forms. A written value here is a text, bytes or a number:

* the name, or an attribute with that name, stands directly before the colon
  that ends the header of an ``if``, ``elif``, ``while``, ``for`` or ``with``
  statement. It is not proven when the name is compared or joined there with a
  written value, when ``with ... as`` binds it to an expression that holds one,
  or when the first statement of the body is a bare written value or assigns
  one (see below);
* the name or attribute stands directly before ``==``, and every other part of
  that comparison is a name, attribute or call with no written value anywhere
  in it, or ``None`` or an empty text;
* the name is the last parameter of a ``lambda``, without a default, and the
  body holds no written value (``None`` or an empty text may be the body). A
  lambda that is itself called on the spot is not proven, because the call
  gives the parameter its value; one handed to a function as an argument is.

A block that starts inside open brackets proves none of these forms either,
for the reason given above; the complete new file still can.

The first statement of a header's body counts for the header's name. If it is
an assignment (plain, annotated or augmented, to any target, unpacking
included) and its value holds a written value anywhere, the name before the
colon is not proven. ``None`` and an empty text do not count as written, and
only the value counts: an entry with a written key that receives a plain
variable keeps the proof. A sensitive name that such an assignment itself
assigns to is also a match of its own and is judged as before.

Quoted dictionary keys (#5182): code that builds request headers or a request
body writes a sensitive-sounding name as a key and takes the value from a
variable. Such a match is released only if Python syntax proves all of this:

* it lies in the key of an entry of a dictionary display (not a comprehension),
  which may stand anywhere an expression may stand;
* the key is one plain text literal, without a prefix or an escape, made only
  of ASCII letters, hyphens and underscores;
* the value of that same entry is a name, attribute or call with no text, bytes
  or number anywhere in it, or ``None`` or an empty text.

The other entries are not part of the proof and are judged on their own. An
entry stands whole inside its dictionary's braces, so a block that starts
inside open brackets can prove this form: no line outside it can add to it.

Each release removes only that one proven match. Every other shared pattern
(private key, cloud key, provider keys, JWT, URL userinfo) and every other
scheme word and keyword match still refuses. Keyword text in any other string
literal, f-string or comment has no proving syntax node, so it stays refused.

Strings opened before the block: a block is parsed on its own, so the release
also proves that the block does not start inside a string opened earlier in
the file. The new-side lines before the block are rebuilt from the diff's
hunks plus the file's unchanged lines and tokenized. The release stands only
if they end outside every string, f-string and t-string. If they end inside
open brackets, the brackets are closed and the lines are tokenized again. A
string that is still open would absorb the closers and still fail. A comment
cannot reach past its own line, so it cannot cover an added line. Unchanged
lines come from the diff alone only when no unchanged line comes before the
block's hunk (the file's first lines or a new file). Otherwise they come from
the caller's pre-image source, and every context and removed line must match
that source at its stated position. If those lines are unavailable or do not
match, the match stays refused.

Partial statements (#3989): an added line that is not a whole statement alone
(a changed function header whose body is unchanged, one argument line inside
an existing call) has no block proof. Such a match gets a second, file-wide
chance: the complete new file is rebuilt from the diff and the file's earlier
lines (the pre-image, or no lines for a new file) and parsed as a whole. The
match is released only if that tree shows the name on the added line, at that
exact position, in one of the same roles with one of the same values as the
block proof. Earlier lines that are unavailable or do not match the diff, or a
complete file that does not parse, leave the match refused. The value is
judged in the whole tree, so a literal on an unchanged line still refuses.

Fail closed: a malformed diff, an unknown file type, a block that does not
parse, a prefix that is unknown or does not tokenize, any parser error, or any
unexpected state keeps the shared result. No decision depends on value
length, letter case or entropy.
"""

import ast
import bisect
import io
import os
import re
import tokenize
import warnings

from .test_output_excerpts import _SENSITIVE, _emitted_sensitive, _sensitive_jwt, _sensitive_url

_DIFF_HEADER = re.compile(r'diff --git a/([^\r\n]+) b/([^\r\n]+)')
# str.splitlines() breaks at these, but Git and the Python tokenizer do not.
_FOREIGN_BREAKS = frozenset('\x0b\x0c\x1c\x1d\x1e\x85  ')
_KEYWORDS = (r'(api[_-]?key|password|passwd|token|secret|access[_-]?token|'
             r'client[_-]?secret|aws_secret_access_key)')
# The unquoted keyword alternative of the shared pattern. A shared match is
# releasable only if its whole text is this form or one of the next two;
# anything else stays refused.
_KEYWORD_FORM = re.compile(_KEYWORDS + r'\s*([:=])', re.IGNORECASE)
# The same alternative at the end of a quoted dictionary key. The opening quote
# is absent when more of the key stands before the keyword.
_KEY_FORM = re.compile(r'["\']?' + _KEYWORDS + r'["\']\s*(:)', re.IGNORECASE)
_KEY_END = re.compile(_KEYWORDS, re.IGNORECASE)
_KEY_TEXT = re.compile(r'[A-Za-z_-]+')
# The scheme-word alternative of the shared pattern, with exactly one space.
_SCHEME_FORM = re.compile(r'(bearer|basic)( )\S+', re.IGNORECASE | re.ASCII)
# The source of a text literal that starts with a scheme word and one space.
_SCHEME_LITERAL = re.compile(
    rb'(?:[ru]|fr?|rf)?(?:"""|\'\'\'|"|\')(bearer|basic)( )', re.IGNORECASE)
_STRING_NODES = frozenset(('JoinedStr', 'TemplateStr', 'Interpolation'))
# The values that count as written in a check or a scheme-word form.
_WRITTEN = (str, bytes, int, float, complex)
_HUNK_RANGE = re.compile(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?')
_OPENERS = {'(': ')', '[': ']', '{': '}'}
_CLOSERS = frozenset(_OPENERS.values())
_STRING_STARTS = frozenset(getattr(tokenize, name) for name in ('FSTRING_START', 'TSTRING_START')
                           if hasattr(tokenize, name))
_STRING_ENDS = frozenset(getattr(tokenize, name) for name in ('FSTRING_END', 'TSTRING_END')
                         if hasattr(tokenize, name))


def developer_diff_sensitive(value, added, patch_paths, sources=None, persistence=None):
    """Return True when the Developer diff must be refused as sensitive.

    ``added`` is the exact added-line text the shared screen sees, and
    ``patch_paths`` is the strict diff parser. ``sources`` is None or a
    callable returning one path's pre-image text. It is called only when a
    release needs proof and only for ``.py`` files the diff modifies.

    ``persistence`` is None or the pending Developer record whose artifact is
    exactly this diff. When it is given, the task store's own write decision
    for that artifact is consulted first, through the store's existing
    functions, so a later change to the store screen moves both screens
    together. A store refusal is never released by the sources here. The result
    is otherwise the shared screen result unless every shared match is a proven
    Python release.
    """
    if persistence is not None:
        try:
            from .task_store import _artifact_refused_at_write
            if _artifact_refused_at_write(persistence):
                return True
        except Exception:
            return True
    if not _emitted_sensitive(added):
        return False
    try:
        return not _all_released(value, added, patch_paths, sources)
    except Exception:
        return True


FILE_UNKNOWN = 'FILE_UNKNOWN'
AT_BASE, NOT_AT_BASE, BASE_UNKNOWN = 'AT_BASE', 'NOT_AT_BASE', 'BASE_UNKNOWN'
BASE_STATES = frozenset((AT_BASE, NOT_AT_BASE, BASE_UNKNOWN))


def hit_places(value, hits, write_paths, base_text):
    """Map each (rule, output line) hit to its (changed file, base state) (#4057).

    ``base_text(path)`` returns a file's text at the Task's base ('' when the
    base has no such file) and raises when it cannot tell. A file is named only
    when it is one of the Task's ``write_paths``, so a path the Developer made
    up is never repeated. The base state says whether the line the hit starts
    on is, as a whole, also a line of that file at the base. Anything that
    cannot be determined keeps its fixed unknown value; no line text is
    returned. This is information only and takes no part in the screen.
    """
    places = {tuple(hit): (FILE_UNKNOWN, BASE_UNKNOWN) for hit in hits}
    try:
        lines, bases = _added_line_files(value), {}
        for hit in places:
            path, text = lines.get(hit[1], (None, None))
            if (path is None or path not in write_paths or not path.isprintable() or
                    _emitted_sensitive(path)):
                continue
            if path not in bases:
                try:
                    bases[path] = frozenset(base_text(path).splitlines())
                except Exception:
                    bases[path] = None
            known = bases[path]
            places[hit] = (path, BASE_UNKNOWN if known is None else
                           AT_BASE if text in known else NOT_AT_BASE)
    except Exception:
        pass
    return places


def _added_line_files(value):
    """Map each 1-based output line that is an added line to (path or None, text)."""
    added, path, in_hunk = {}, None, False
    for number, line in enumerate(value.splitlines(), 1):
        if line.startswith('diff --git '):
            header = _DIFF_HEADER.fullmatch(line)
            path = header[1] if header is not None and header[1] == header[2] else None
            in_hunk = False
        elif line.startswith('@@ '):
            in_hunk = True
        elif in_hunk and line.startswith('+'):
            added[number] = (path, line[1:])
    return added


def _all_released(value, added, patch_paths, sources=None):
    if (type(value) is not str or type(added) is not str
            or any(char in _FOREIGN_BREAKS for char in value)
            or '\r' in value.replace('\r\n', '')):
        return False
    try:
        paths = patch_paths(value)
    except Exception:
        return False
    layout = _layout(value, paths)
    if '\n'.join(layout[0]) != added:
        return False
    escaped, origin = _escaped(added)
    if escaped != added.encode('ascii', 'backslashreplace').decode('ascii'):
        return False
    texts = [(added, None)] if origin is None else [(added, None), (escaped, origin)]
    for text, _ in texts:
        if _sensitive_jwt(text) or _sensitive_url(text):
            return False
    proofs = {}
    # Pre-image lines per path, read at most once and only when a proof needs
    # them, and the complete new file's proof per path, built at most once.
    origins = (paths, sources, {}, {})
    for text, mapping in texts:
        # Visit every match start, not only non-overlapping ones.
        position = 0
        while True:
            match = _SENSITIVE.search(text, position)
            if match is None:
                break
            if not _released(layout, proofs, added, match, mapping, origins):
                return False
            position = match.start() + 1
    return True


def _layout(value, paths):
    """Mirror the shared added-line walk, recording file and block per line.

    Each block also gets a head: its file's hunk events and how many of them
    come before the block, so the new-side lines above it can be rebuilt.
    """
    lines, entries, blocks, heads = [], [], [], []
    path, in_hunk, previous, block, events = None, False, None, None, []
    for line in value.splitlines():
        if line.startswith('diff --git '):
            header = _DIFF_HEADER.fullmatch(line)
            path = (header[1] if header is not None and header[1] == header[2]
                    and header[1] in paths else None)
            in_hunk, block, events = False, None, []
        elif line.startswith('@@ '):
            in_hunk, block = True, None
            events.append(('@', _hunk_range(line)))
        elif (not in_hunk and line.startswith('+++ ') and previous is not None and
              previous.startswith('--- ')):
            pass
        elif in_hunk and line.startswith('+'):
            if block is None:
                block = len(blocks)
                blocks.append([])
                heads.append((path, events, len(events)))
            # The last item is this line's index among its file's hunk events.
            entries.append((path, block, len(blocks[block]), len(events)))
            blocks[block].append(line[1:])
            lines.append(line[1:])
            events.append(('+', line[1:]))
        elif not (in_hunk and line.startswith('-')):
            # Removed lines are absent from the new side, so added lines on
            # either side of them stay one new-side block. Anything else ends it.
            block = None
            if in_hunk and line.startswith(' '):
                events.append((' ', line[1:]))
            elif in_hunk and not line.startswith('\\'):
                events.append(('?', None))
        else:
            events.append(('-', line[1:]))
        previous = line
    starts, offset = [], 0
    for line in lines:
        starts.append(offset)
        offset += len(line) + 1
    return lines, starts, entries, blocks, heads


def _hunk_range(line):
    """Return (old lines before, new lines before) a hunk, or None."""
    hunk = _HUNK_RANGE.fullmatch(line)
    if hunk is None:
        return None
    old_start, new_start = int(hunk.group(1)), int(hunk.group(3))
    old_count, new_count = int(hunk.group(2) or '1'), int(hunk.group(4) or '1')
    # A zero-count range names the line after which the hunk applies.
    return (old_start - 1 if old_count else old_start,
            new_start - 1 if new_count else new_start)


def _old_lines(path, operation, sources):
    """Return a path's pre-image lines, [] for a new file, or None if unknown."""
    if operation == 'new':
        return []
    if operation != 'modified' or sources is None:
        return None
    try:
        text = sources(path)
    except Exception:
        return None
    if type(text) is not str:
        return None
    old = text.split('\n')
    if old[-1] == '':
        old.pop()
    return old


def _new_side_prefix(events, upto, old):
    """Rebuild the new-side lines before a block, or None if they are unknown.

    ``old`` is the pre-image as lines. When it is None, only the diff's own
    lines are available, so no unchanged line may precede any hunk.
    """
    walked = _walk(events, upto, old)
    return None if walked is None else walked[0]


def _new_file(events, old):
    """Rebuild a file's complete new side from all its events and its pre-image.

    Return (lines, rows), where rows maps each added line's event index to its
    0-based line in the new file, or None when the lines are unknown or do not
    match the diff.
    """
    if old is None:
        return None
    walked = _walk(events, len(events), old)
    if walked is None:
        return None
    new, rows, cursor = walked
    if cursor > len(old):
        return None
    return new + old[cursor:], rows


def _walk(events, upto, old):
    """Apply the first ``upto`` events; return (new lines, added rows, cursor)."""
    new, rows, cursor = [], {}, 0
    for index, (kind, item) in enumerate(events[:upto]):
        if kind == '@':
            if item is None:
                return None
            old_before, new_before = item
            if old_before < cursor:
                return None
            if old_before > cursor:
                if old is None or old_before > len(old):
                    return None
                new.extend(old[cursor:old_before])
                cursor = old_before
            if len(new) != new_before:
                return None
        elif kind in (' ', '-'):
            if old is not None and (cursor >= len(old) or old[cursor] != item):
                return None
            if kind == ' ':
                new.append(item)
            cursor += 1
        elif kind == '+':
            rows[index] = len(new)
            new.append(item)
        else:
            return None
    return new, rows, cursor


def _cached_old(path, origins):
    paths, sources, cache, _files = origins
    if path not in cache:
        cache[path] = _old_lines(path, paths.get(path), sources)
    return cache[path]


def _open_before(head, origins):
    """Return the open brackets before a block, or None if it has no proof.

    A list (empty at the start of a statement) means that the lines before the
    block provably end outside every string.
    """
    path, events, upto = head
    paths, sources = origins[0], origins[1]
    old = _cached_old(path, origins)
    if sources is not None and old is None and paths.get(path) != 'new':
        return None  # A source was promised for this file and is unavailable.
    prefix = _new_side_prefix(events, upto, old)
    if prefix is None:
        return None
    if not prefix:
        return []
    source = ''.join(line + '\n' for line in prefix)
    if '\r' in source or '\0' in source:
        return None
    stack = []
    state = _tokens_close(source, stack)
    if state is not False:
        return [] if state is True else None
    if not stack:
        return None
    # The prefix may end inside open brackets. Close them and tokenize again.
    # A string still open would absorb the closers and still be unterminated.
    closers = ''.join(_OPENERS[opener] for opener in reversed(stack))
    return stack if _tokens_close(source + closers + '\n', []) is True else None


def _tokens_close(source, stack):
    """Tokenize ``source``; record open brackets on ``stack``.

    Return True when every token, string and f-/t-string closes, False when
    tokenizing stops with a TokenError outside any f-/t-string, and None for
    any other error.
    """
    depth = 0
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            for token in tokenize.generate_tokens(io.StringIO(source).readline):
                if token.type == tokenize.ERRORTOKEN:
                    return None
                if token.type in _STRING_STARTS:
                    depth += 1
                elif token.type in _STRING_ENDS:
                    depth -= 1
                elif token.type == tokenize.OP and depth == 0:
                    if token.string in _OPENERS:
                        stack.append(token.string)
                    elif token.string in _CLOSERS:
                        if not stack or _OPENERS[stack.pop()] != token.string:
                            return None
    except tokenize.TokenError:
        return False if depth == 0 else None
    except Exception:
        return None
    return True if depth == 0 and not stack else None


def _escaped(text):
    """Return the shared screen's ASCII view and its map to original indexes."""
    if text.isascii():
        return text, None
    pieces, origin = [], []
    for index, char in enumerate(text):
        if char.isascii():
            pieces.append(char)
            origin.append(index)
        else:
            piece = char.encode('ascii', 'backslashreplace').decode('ascii')
            pieces.append(piece)
            origin.extend([None] * len(piece))
    return ''.join(pieces), origin


def _released(layout, proofs, added, match, mapping, origins):
    form = (_KEYWORD_FORM.fullmatch(match.group(0))
            or _KEY_FORM.fullmatch(match.group(0))
            or _SCHEME_FORM.fullmatch(match.group(0)))
    if form is None:
        return False
    keyword, delimiter = form.group(1), form.group(2)
    start = match.start() + form.start(1)
    if mapping is not None:
        span = mapping[start:start + len(keyword)]
        if (len(span) != len(keyword) or None in span
                or span != list(range(span[0], span[0] + len(keyword)))):
            return False
        start = span[0]
    if added[start:start + len(keyword)] != keyword:
        return False
    lines, starts, entries, blocks, heads = layout
    index = bisect.bisect_right(starts, start) - 1
    if index < 0:
        return False
    column = start - starts[index]
    if lines[index][column:column + len(keyword)] != keyword:
        return False
    path, block, row, event = entries[index]
    if path is None or not path.endswith('.py'):
        return False
    if block not in proofs:
        # A block that may start inside an earlier string has no proof at all.
        opened = _open_before(heads[block], origins)
        proofs[block] = (None if opened is None else
                         _block_proofs(blocks[block], closed=not opened))
    proof = proofs[block]
    if proof is not None:
        indent, positions = proof
        line = blocks[block][row]
        if column >= indent and line.strip(' \t'):
            offset = len(line[indent:column].encode('utf-8'))
            if positions.get((row + 1, offset)) == (keyword, delimiter):
                return True
    # No block proof: the added line may be part of a statement whose other
    # lines are unchanged. Only the complete new file can prove it (#3989).
    return _file_released(heads[block], event, lines[index], column, keyword,
                          delimiter, origins)


def _file_released(head, event, line, column, keyword, delimiter, origins):
    """True only if the complete new file proves this one added-line match."""
    proof = _file_proof(head, origins)
    if proof is None:
        return False
    new, rows, positions = proof
    row = rows.get(event)
    if row is None or new[row] != line or not line.strip(' \t'):
        return False
    if line[column:column + len(keyword)] != keyword:
        return False
    offset = len(line[:column].encode('utf-8'))
    return positions.get((row + 1, offset)) == (keyword, delimiter)


def _file_proof(head, origins):
    """Parse a file's complete new side once; return (lines, rows, positions) or None."""
    path, events, _upto = head
    files = origins[3]
    # One entry per file section of the diff: a path repeated in a second
    # section has its own events and never reuses another section's rows.
    key = (path, id(events))
    if key not in files:
        files[key] = None
        built = _new_file(events, _cached_old(path, origins))
        if built is not None:
            new, rows = built
            source = ''.join(item + '\n' for item in new)
            if '\r' not in source and '\0' not in source:
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter('ignore')
                        tree = ast.parse(source)
                    files[path] = (new, rows, _proven_positions(tree, source))
                except Exception:
                    files[path] = None
    return files[path]


def _block_proofs(lines, closed):
    """Parse one added block; return its indent and proven positions.

    ``closed`` is False when the block starts inside open brackets: a line
    outside the block may then continue its first or last expression, so no
    scheme word and no check counts.
    """
    indents = [line[:len(line) - len(line.lstrip(' \t'))]
               for line in lines if line.strip(' \t')]
    if not indents:
        return None
    prefix = os.path.commonprefix(indents)
    source = '\n'.join(line[len(prefix):] if line.strip(' \t') else ''
                       for line in lines) + '\n'
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            tree = ast.parse(source)
        return len(prefix), _proven_positions(tree, source if closed else None)
    except Exception:
        return None


def _proven_positions(tree, source):
    """Map (line, byte column) to each proven name, key word or scheme word.

    ``source`` is the parsed text, or None to prove no scheme word or check.
    """
    positions = {}
    lines = None if source is None else source.encode('utf-8').split(b'\n')
    # The flags say that the node's value is an operand of a further operator,
    # and that it is called on the spot.
    pending = [(tree, False, False)]
    while pending:
        node, operand, called = pending.pop()
        if lines is not None and not operand:
            scheme = _scheme_word(node, lines)
            if scheme is not None:
                positions[scheme[0]] = scheme[1]
        if type(node).__name__ in _STRING_NODES:
            continue  # Code inside an f-string or t-string is string text here.
        roles = list(_roles(node))
        if lines is not None and not (called and isinstance(node, ast.Lambda)):
            roles.extend(_checks(node))
        for line, offset, name, delimiter in roles:
            key = (line, offset)
            if positions.get(key, (name, delimiter)) != (name, delimiter):
                positions[key] = None
            else:
                positions[key] = (name, delimiter)
        passes = isinstance(node, (ast.IfExp, ast.BoolOp, ast.NamedExpr))
        operand = isinstance(node, ast.BinOp) or (operand and passes)
        function = node.func if isinstance(node, ast.Call) else None
        pending.extend((child, operand, child is function or (called and passes))
                       for child in ast.iter_child_nodes(node))
    return positions


def _scheme_word(node, lines):
    """Return ((line, byte column), (word, ' ')) for a proven form, else None."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        text, value = node.left, node.right
    elif (isinstance(node, ast.JoinedStr) and len(node.values) == 2
          and isinstance(node.values[1], ast.FormattedValue)
          and node.values[1].conversion == -1 and node.values[1].format_spec is None):
        text, value = node.values[0], node.values[1].value
    else:
        return None
    if (not isinstance(text, ast.Constant) or type(text.value) is not str
            or not isinstance(value, (ast.Name, ast.Attribute, ast.Call))
            or not _literal_free(value, _WRITTEN)):
        return None
    # Both forms start with their text. Python before 3.12 gives no exact place
    # for a part of a formatted text, so the place comes from the source.
    literal = _SCHEME_LITERAL.match(lines[node.lineno - 1], node.col_offset)
    if literal is None or text.value != (literal[1] + literal[2]).decode('ascii'):
        return None
    return (node.lineno, literal.start(1)), (literal[1].decode('ascii'), ' ')


def _roles(node):
    """Yield (line, byte column, identifier, delimiter) for proven roles."""
    if isinstance(node, ast.Assign):
        if _plain(node.value):
            for target in node.targets:
                yield from _target(target, '=')
    elif isinstance(node, ast.AnnAssign):
        if (_literal_free(node.annotation)
                and (node.value is None or _plain(node.value))):
            yield from _target(node.target, ':')
    elif isinstance(node, ast.NamedExpr):
        if _plain(node.value):
            yield from _target(node.target, ':')
    elif isinstance(node, ast.arguments):
        positional = [*node.posonlyargs, *node.args]
        if len(node.defaults) > len(positional):
            return
        defaults = [None] * (len(positional) - len(node.defaults)) + list(node.defaults)
        pairs = [*zip(positional, defaults), *zip(node.kwonlyargs, node.kw_defaults)]
        pairs.extend((item, None) for item in (node.vararg, node.kwarg) if item is not None)
        for argument, default in pairs:
            if argument.annotation is not None:
                if (_literal_free(argument.annotation)
                        and (default is None or _plain(default))):
                    yield argument.lineno, argument.col_offset, argument.arg, ':'
            elif default is not None and _plain(default):
                yield argument.lineno, argument.col_offset, argument.arg, '='
    elif isinstance(node, ast.keyword):
        line, offset = getattr(node, 'lineno', None), getattr(node, 'col_offset', None)
        if node.arg is not None and line is not None and offset is not None and _plain(node.value):
            yield line, offset, node.arg, '='
    elif isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            if _unwritten(value):
                yield from _key(key)


def _key(node):
    """Yield each place in a plain dictionary key where a keyword ends the key."""
    if (not isinstance(node, ast.Constant) or type(node.value) is not str
            or _KEY_TEXT.fullmatch(node.value) is None
            # Two quotes and nothing else: a prefix, an escape, a triple quote
            # or a second part would make the source longer than the text.
            or node.end_lineno != node.lineno
            or node.end_col_offset - node.col_offset != len(node.value) + 2):
        return
    # The shared pattern can match one key twice, once from a word inside it.
    for index in range(len(node.value)):
        if _KEY_END.fullmatch(node.value, index):
            yield node.lineno, node.col_offset + 1 + index, node.value[index:], ':'


def _checks(node):
    """Yield the same items as _roles for a proven form that assigns nothing."""
    if isinstance(node, (ast.If, ast.While)):
        yield from _header_end(node.test, node.body)
    elif isinstance(node, (ast.For, ast.AsyncFor)):
        yield from _header_end(node.iter, node.body)
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        item = node.items[-1]
        if item.optional_vars is None:
            yield from _header_end(item.context_expr, node.body)
        elif _literal_free(item.context_expr, _WRITTEN):
            yield from _header_end(item.optional_vars, node.body)
    elif isinstance(node, ast.Compare):
        parts = [node.left, *node.comparators]
        for index, operator in enumerate(node.ops):
            if (isinstance(operator, ast.Eq)
                    and all(_unwritten(part) for part in parts if part is not parts[index])):
                yield from _target(parts[index], '=')
    elif isinstance(node, ast.Lambda):
        last = _last_parameter(node.args)
        if last is not None and (_empty(node.body) or _literal_free(node.body, _WRITTEN)):
            yield last.lineno, last.col_offset, last.arg, ':'


def _header_end(node, body):
    """Yield the name or attribute that ends a statement header's expression."""
    first = body[0]
    if (isinstance(first, ast.Expr) and not _literal_free(first.value, _WRITTEN)
            and not isinstance(first.value, (ast.Call, ast.Await, ast.Yield, ast.YieldFrom))):
        return  # ``name: "text"`` reads as a value for the name.
    if (isinstance(first, (ast.Assign, ast.AnnAssign, ast.AugAssign))
            and first.value is not None and _holds_written(first.value)):
        return
    end = (node.end_lineno, node.end_col_offset)
    while not isinstance(node, (ast.Name, ast.Attribute)):
        if type(node).__name__ in _STRING_NODES:
            return
        # The part that ends where the whole ends; a bracket at the end has none.
        last = [child for child in ast.iter_child_nodes(node)
                if (getattr(child, 'end_lineno', None),
                    getattr(child, 'end_col_offset', None)) == end]
        if len(last) != 1:
            return
        if isinstance(node, (ast.Compare, ast.BinOp)):
            for part in ast.iter_child_nodes(node):
                if part is not last[0] and not _empty(part) and not _literal_free(part, _WRITTEN):
                    return
        node = last[0]
    yield from _target(node, ':')


def _last_parameter(arguments):
    """Return a lambda's last parameter if it has no default, else None."""
    if arguments.kwarg is not None:
        return arguments.kwarg
    if arguments.kwonlyargs:
        return arguments.kwonlyargs[-1] if arguments.kw_defaults[-1] is None else None
    if arguments.vararg is not None:
        return arguments.vararg
    # A default is always given to the last positional parameters.
    return arguments.args[-1] if arguments.args and not arguments.defaults else None


def _target(node, delimiter):
    if isinstance(node, ast.Name):
        yield node.lineno, node.col_offset, node.id, delimiter
    elif (isinstance(node, ast.Attribute) and node.end_lineno is not None
          and node.end_col_offset is not None):
        # An attribute node ends exactly at the end of its attribute name.
        yield (node.end_lineno, node.end_col_offset - len(node.attr.encode('utf-8')),
               node.attr, delimiter)


def _plain(node):
    """True for code values, and for None or an empty text that hides nothing."""
    return _empty(node) or (
        isinstance(node, (ast.Name, ast.Attribute, ast.Call)) and _literal_free(node))


def _unwritten(node):
    """Like _plain, but a number anywhere in the value counts as written too."""
    return _empty(node) or (isinstance(node, (ast.Name, ast.Attribute, ast.Call))
                            and _literal_free(node, _WRITTEN))


def _empty(node):
    """True for None or an empty text."""
    return isinstance(node, ast.Constant) and (node.value is None or (
        isinstance(node.value, (str, bytes)) and not node.value))


def _holds_written(node):
    """True if a text, bytes or number stands anywhere in it, except an empty text."""
    return any(type(item).__name__ in _STRING_NODES or (
        isinstance(item, ast.Constant) and type(item.value) in _WRITTEN and not _empty(item))
        for item in ast.walk(node))


def _literal_free(node, kinds=(str, bytes)):
    for item in ast.walk(node):
        if type(item).__name__ in _STRING_NODES:
            return False
        if isinstance(item, ast.Constant) and type(item.value) in kinds:
            return False
    return True

"""R9 - Reconcile (issue #2787): parse `git worktree list --porcelain -z`.

Pure parser: turns the NUL-separated porcelain text printed by
``git worktree list --porcelain -z`` into plain records.  It never
runs Git, never reads or writes files, and never consults the
environment.  It depends only on the Python standard library and on no
other TreeGuard module.  Running Git and comparing the entries against
registry records are later slices.

Input format (one field per porcelain line, fields NUL-separated, the
final field followed by a trailing NUL; each ``worktree`` field begins
a new entry)::

    worktree /path/to/main
    HEAD <sha>
    branch refs/heads/main
    bare
    locked
    reason: <text>
    prunable
    reason: <text>

Every entry that carries a ``HEAD`` line also carries exactly one of
``branch`` / ``detached``; a ``reason`` line immediately follows the
``locked`` or ``prunable`` line that refers to it.
"""

import re

__all__ = [
    'AttributeBeforeWorktree',
    'DuplicatedAttribute',
    'EmptyPath',
    'IncompleteEntry',
    'InvalidHEAD',
    'MalformedPorcelain',
    'MisplacedReason',
    'UnknownAttribute',
    'WorktreeEntry',
    'parse_worktree_list',
]

# A 40-character short SHA, or a full 64-character SHA, lower-case only.
_SHA_RE = re.compile(r'\A[0-9a-f]{40}([0-9a-f]{24})?\Z')

# An attribute is a bare word, optionally followed by a space-separated
# value (``branch refs/heads/x``) or a ``: ``-separated value
# (``reason: text``).  Values may contain anything, including colons.
_LINE_RE = re.compile(r'\A([A-Za-z_]+)(:( .*))?( .*)?\Z')

_WORKTREE_ATTR = 'worktree'
_HEAD_ATTR = 'HEAD'
_BRANCH_ATTR = 'branch'
_DETACHED_ATTR = 'detached'
_BARE_ATTR = 'bare'
_LOCK_ATTR = 'locked'
_PRUNABLE_ATTR = 'prunable'
_REASON_ATTR = 'reason'


class MalformedPorcelain(ValueError):
    """The input is not ``git worktree list --porcelain -z`` output."""

    REASON = 'MALFORMED_PORCELAIN'

    @property
    def reason(self):
        """The stable upper-case reason string for this refusal."""
        return self.REASON


class AttributeBeforeWorktree(MalformedPorcelain):
    """An attribute line appeared before any ``worktree`` line."""

    REASON = 'ATTRIBUTE_BEFORE_WORKTREE'


class UnknownAttribute(MalformedPorcelain):
    """An attribute the parser does not know."""

    REASON = 'UNKNOWN_ATTRIBUTE'


class DuplicatedAttribute(MalformedPorcelain):
    """The same attribute appears twice inside one worktree entry."""

    REASON = 'DUPLICATED_ATTRIBUTE'


class EmptyPath(MalformedPorcelain):
    """A ``worktree`` or ``branch`` attribute carries no value."""

    REASON = 'EMPTY_PATH'


class InvalidHEAD(MalformedPorcelain):
    """A ``HEAD`` value is not 40 or 64 lower-case hexadecimal characters."""

    REASON = 'INVALID_HEAD'


class IncompleteEntry(MalformedPorcelain):
    """A worktree entry is missing the lines that complete it."""

    REASON = 'INCOMPLETE_ENTRY'


class MisplacedReason(MalformedPorcelain):
    """A ``reason`` line does not directly follow ``locked``/``prunable``."""

    REASON = 'MISPLACED_REASON'


class WorktreeEntry(object):
    """One worktree as printed by ``git worktree list --porcelain -z``.

    Attributes:
        path: worktree path from the ``worktree`` line.
        head: HEAD object name (40 or 64 lower-case hex), or None.
        branch: branch reference from the ``branch`` line, or None.
        detached: True if a ``detached`` line was present.
        bare: True if a ``bare`` line was present.
        locked: True if a ``locked`` line was present.
        lock_reason: reason text for the ``locked`` line, or None.
        prunable: True if a ``prunable`` line was present.
        prunable_reason: reason text for the ``prunable`` line, or None.
    """

    __slots__ = (
        'path',
        'head',
        'branch',
        'detached',
        'bare',
        'locked',
        'lock_reason',
        'prunable',
        'prunable_reason',
    )

    def __init__(self, path, head=None, branch=None, detached=False,
                 bare=False, locked=False, lock_reason=None,
                 prunable=False, prunable_reason=None):
        self.path = path
        self.head = head
        self.branch = branch
        self.detached = detached
        self.bare = bare
        self.locked = locked
        self.lock_reason = lock_reason
        self.prunable = prunable
        self.prunable_reason = prunable_reason

    def __repr__(self):
        return 'WorktreeEntry(%s)' % (
            ', '.join('%s=%r' % (name, getattr(self, name))
                      for name in self.__slots__))

    def __eq__(self, other):
        if isinstance(other, WorktreeEntry) is False:
            return NotImplemented
        return (self.path, self.head, self.branch, self.detached,
                self.bare, self.locked, self.lock_reason, self.prunable,
                self.prunable_reason) == (
            other.path, other.head, other.branch, other.detached,
            other.bare, other.locked, other.lock_reason, other.prunable,
            other.prunable_reason)


def _parse_line(line):
    """Split one porcelain line into (attribute, value).

    Raises:
        MalformedPorcelain: the line is not ``attribute``,
            ``attribute value`` or ``attribute: value``.
    """
    match = _LINE_RE.match(line)
    if match is None:
        raise MalformedPorcelain(
            'malformed porcelain: %s' % MalformedPorcelain.REASON)
    if match.group(2) is not None:
        # ``attribute: value`` (the space after the colon belongs to the
        # separator, not to the value).
        return match.group(1), match.group(3)[1:]
    if match.group(4) is not None:
        return match.group(1), match.group(4)[1:]
    return match.group(1), ''


def _fail(cls):
    raise cls('malformed porcelain: %s' % cls.REASON)


def _finalize(entry):
    """Refuse an entry that lacks its branch/detached state line."""
    if entry.head is not None and entry.branch is None \
            and not entry.detached:
        _fail(IncompleteEntry)


def parse_worktree_list(text):
    """Parse ``git worktree list --porcelain -z`` output.

    Args:
        text: the NUL-separated porcelain text, as a plain ``str``.

    Returns:
        A list of :class:`WorktreeEntry` in input order.

    Raises:
        TypeError: ``text`` is not a ``str``.
        MalformedPorcelain (or one of its subclasses, each carrying its
            own stable upper-case ``REASON`` string): for an attribute
            before any ``worktree`` line, an unknown attribute, a
            repeated attribute inside one entry, an empty path, a
            ``HEAD`` value that is not 40 or 64 lower-case hexadecimal
            characters, an entry missing its ``branch``/``detached``
            line, and an unterminated final entry.
    """
    if isinstance(text, (bytes, bytearray, memoryview)):
        raise TypeError('expected str, got %s' % type(text).__name__)
    entries = []
    entry = None
    seen = set()
    previous = None
    for field in text.split('\0'):
        if field == '':
            # Record boundary: flush the current entry (if any).
            if entry is not None:
                _finalize(entry)
                entries.append(entry)
            entry = None
            seen = set()
            previous = None
            continue
        attribute, value = _parse_line(field)
        if attribute == _WORKTREE_ATTR:
            # A ``worktree`` field begins a new record; the record
            # currently open (if any) ends there.
            if entry is not None:
                _finalize(entry)
                entries.append(entry)
            if value == '':
                _fail(EmptyPath)
            entry = WorktreeEntry(path=value)
            seen = set()
            seen.add(attribute)
            previous = attribute
            continue
        if entry is None:
            # Any other attribute before the first ``worktree`` line.
            _fail(AttributeBeforeWorktree)
        if attribute == _REASON_ATTR:
            if previous == _LOCK_ATTR and entry.lock_reason is None:
                entry.lock_reason = value
            elif previous == _PRUNABLE_ATTR \
                    and entry.prunable_reason is None:
                entry.prunable_reason = value
            else:
                _fail(MisplacedReason)
            previous = attribute
            continue
        if attribute in seen:
            _fail(DuplicatedAttribute)
        seen.add(attribute)
        if attribute == _HEAD_ATTR:
            if not _SHA_RE.match(value):
                _fail(InvalidHEAD)
            entry.head = value
        elif attribute == _BRANCH_ATTR:
            if value == '':
                _fail(EmptyPath)
            entry.branch = value
        elif attribute == _DETACHED_ATTR:
            entry.detached = True
        elif attribute == _BARE_ATTR:
            entry.bare = True
        elif attribute == _LOCK_ATTR:
            entry.locked = True
            if value:
                entry.lock_reason = value
        elif attribute == _PRUNABLE_ATTR:
            entry.prunable = True
            if value:
                entry.prunable_reason = value
        else:
            _fail(UnknownAttribute)
        previous = attribute
    if entry is not None:
        # The final record lacks its terminating NUL.
        _fail(IncompleteEntry)
    return entries

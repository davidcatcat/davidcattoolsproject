"""R9 - Reconcile: pure registry-versus-worktree report (issue #2787).

``reconcile`` takes two caller-supplied sequences -- registry records and
observed ``git worktree list`` entries -- and returns a report naming every
record that needs attention and every observed worktree that no record
names.  It is strictly read-only and side-effect-free: it never runs Git or
any other process, never reads files or environment variables, never mutates
its inputs, and it proposes no change at all.

Both sequences are mappings (plain dicts).  A record must name at least a
worktree path, a branch and a head (keys ``"path"``, ``"branch"``,
``"head"``, all strings).  An entry must name the same three plus whether
the worktree is locked (keys ``"path"``, ``"branch"``, ``"head"``,
``"locked"``).  A missing field or a field of the wrong type on either side
produces a finding with its own reason -- it never raises and is never
skipped silently.

The reason codes are stable, upper-case strings defined below, documented in
their fixed order (``REASON_ORDER``).  Findings appear in the report in
input order: registry records in the order given, then observed entries in
the order given; a record or entry that needs several reasons is one finding
carrying all of them, never only the first and never split across findings.
A record is compared with the observed entry that names the same path,
field by field: every valid field of the entry participates, so a differing
branch or head is always reported with its own reason even when another
field of the entry is missing or wrong-typed; such a field is left out of
the record comparison and covered by the entry's own finding, and a record
is reported ``GONE`` only when no entry names its path at all.  A record
that matches its listed, locked worktree on path, branch and head produces
no finding, and a report with no findings says the registry is consistent.
An invalid record or a malformed entry that still carries a usable path
keeps every other reason that applies to it in its one finding: an invalid
record is also reported ``GONE``, ``UNLOCKED`` or ``BRANCH_MISMATCH`` /
``HEAD_MISMATCH`` as applicable, and a malformed entry is also reported
``UNRECORDED_WORKTREE`` when no record names its path.
"""
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Sequence, Tuple

__all__ = [
    'REASON_ORDER',
    'Finding',
    'ReconcileReport',
    'reconcile',
]

# Stable, upper-case reason codes in their fixed documented order.
INVALID_RECORD = 'INVALID_RECORD'
GONE = 'GONE'
UNLOCKED = 'UNLOCKED'
BRANCH_MISMATCH = 'BRANCH_MISMATCH'
HEAD_MISMATCH = 'HEAD_MISMATCH'
MALFORMED_ENTRY = 'MALFORMED_ENTRY'
UNRECORDED_WORKTREE = 'UNRECORDED_WORKTREE'

#: The fixed order in which the reason codes are documented and in which a
#: single item's findings are emitted when several reasons apply to it.
REASON_ORDER: Tuple[str, ...] = (
    INVALID_RECORD,
    GONE,
    UNLOCKED,
    BRANCH_MISMATCH,
    HEAD_MISMATCH,
    MALFORMED_ENTRY,
    UNRECORDED_WORKTREE,
)

# Keys each kind of mapping must supply, and the kinds their values must
# carry.  ``locked`` must be a strict bool (int is deliberately rejected).
_RECORD_REQUIRED = (('path', str), ('branch', str), ('head', str))
_ENTRY_REQUIRED = _RECORD_REQUIRED + (('locked', bool),)


@dataclass(frozen=True)
class Finding:
    """One item that needs attention, carrying all its reasons.

    ``item`` is the worktree path for well-formed items; for invalid
    records and malformed entries it is a positional label, since the path
    itself may be unusable.  ``reasons`` holds every reason that applies to
    the item, in ``REASON_ORDER``; an item with several reasons is one
    finding with all of them, never only the first and never split across
    findings.  ``details`` is a tuple of human-readable ``(key, value)``
    pairs, one per reason.  A finding names problems only; it never
    proposes a change.
    """

    item: str
    reasons: Tuple[str, ...]
    details: Tuple[Tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ReconcileReport:
    """The reconcile report: one finding per item that needs attention."""

    findings: Tuple[Finding, ...]
    consistent: bool

    @property
    def count(self) -> int:
        """Number of findings in this report."""
        return len(self.findings)

    @property
    def reason_counts(self) -> Dict[str, int]:
        """How many times each (known) reason code occurs in the report."""
        counts: Dict[str, int] = {reason: 0 for reason in REASON_ORDER}
        for finding in self.findings:
            for reason in finding.reasons:
                if reason in counts:
                    counts[reason] += 1
        return counts

    def to_lines(self) -> Tuple[str, ...]:
        """Human-readable lines for this report.

        The rendered text names problems only; it proposes no change and
        contains no instruction to take anything away.
        """
        if self.consistent:
            return ('registry consistent: no findings',)
        lines = []
        for finding in self.findings:
            header = '- %s: %s' % (finding.item, ' + '.join(finding.reasons))
            if finding.details:
                detail_text = '; '.join('%s=%s' % kv for kv in finding.details)
                lines.append('%s (%s)' % (header, detail_text))
            else:
                lines.append(header)
        return tuple(lines)


def _bad_fields(mapping: Mapping[str, Any], required) -> Tuple[Tuple[str, str], ...]:
    """Report every required key that is absent or has the wrong type."""
    problems = []
    for key, expected in required:
        if key not in mapping:
            problems.append(('missing', key))
        elif expected is bool and not isinstance(mapping[key], bool):
            # bool checked explicitly so int values are rejected.
            problems.append((key, type(mapping[key]).__name__))
        elif expected is str and (
            not isinstance(mapping[key], str) or not mapping[key].strip()
        ):
            problems.append((key, type(mapping[key]).__name__))
    return tuple(problems)


def _item_label(position: int, kind: str) -> str:
    """Positional label for an invalid record or malformed entry.

    Invalid items may not carry a usable path, so the label always points
    at the input position (``<record 0>``, ``<entry 1>``, ...).
    """
    return '<%s %d>' % (kind, position)


def _valid_field(mapping: Mapping[str, Any], key: str,
                 expected) -> Tuple[bool, Any]:
    """Whether ``mapping[key]`` is present and of the expected kind.

    Returns ``(ok, value)``; ``ok`` is false when the key is missing or the
    value is of the wrong kind (blank strings do not count as usable), so a
    caller can compare only the fields that are actually well-formed.
    """
    value = mapping.get(key)
    if expected is bool:
        return isinstance(value, bool), value
    if expected is str:
        return isinstance(value, str) and bool(value.strip()), value
    return False, value


def reconcile(records: Sequence[Mapping[str, Any]], entries: Sequence[Mapping[str, Any]]) -> ReconcileReport:
    """Compare registry records against observed worktree entries.

    ``records`` is a sequence of mappings naming at least ``"path"``,
    ``"branch"`` and ``"head"``; ``entries`` is a sequence of mappings
    naming those plus ``"locked"``.  Both must be sequences (e.g. lists or
    tuples); non-sequences are rejected with ``TypeError``.  The function is
    pure: it inspects only these two sequences,
    changes nothing, never runs Git or any other process, never reads files
    or the environment, and proposes no change of any kind.
    """
    if not isinstance(records, Sequence):
        raise TypeError('records must be a sequence of mappings')
    if not isinstance(entries, Sequence):
        raise TypeError('entries must be a sequence of mappings')

    findings: list = []

    # Pass one: one finding per record that needs attention, carrying every
    # reason that applies to it.  A record is compared against the first
    # entry with a usable path that equals its own, field by field: the
    # entry's valid fields participate, its malformed fields do not (the
    # entry's own MALFORMED_ENTRY finding covers those), and only a record
    # with no such entry at all is GONE.  An invalid record with a usable
    # path keeps comparing on its valid fields and collects GONE, UNLOCKED
    # and any branch or head mismatch in the same one finding as
    # INVALID_RECORD; its usable path is always preserved, so a matching
    # observed worktree is never falsely called unrecorded.
    recorded_paths = set()
    for index, record in enumerate(records):
        if isinstance(record, Mapping):
            record_problems = _bad_fields(record, _RECORD_REQUIRED)
        else:
            record_problems = (('type', type(record).__name__),)
        if record_problems:
            path_ok, raw_path = (
                _valid_field(record, 'path', str)
                if isinstance(record, Mapping)
                else (False, None)
            )
            path = raw_path if path_ok else None
            if path is not None:
                recorded_paths.add(path)
            item = _item_label(index, 'record')
            reasons = [INVALID_RECORD]
            details = list(record_problems)
        else:
            path = record['path']
            recorded_paths.add(path)
            item = path
            reasons = []
            details = []
        # The record's observed worktree is the first entry with a usable
        # path equal to the record's.  Its valid fields are compared one by
        # one: a field that is present and of the right kind takes part in
        # the comparison (a differing branch or head therefore always gets
        # its own reason), while a field that is missing or wrong-typed is
        # left out -- the entry's own MALFORMED_ENTRY finding covers it.
        # The comparison runs for invalid records with a usable path as
        # well, so no applicable reason is ever dropped.
        observed = None
        if path is not None:
            for entry in entries:
                if not isinstance(entry, Mapping):
                    continue
                path_ok, entry_path = _valid_field(entry, 'path', str)
                if path_ok and entry_path == path:
                    observed = entry
                    break
        if observed is None:
            if path is not None:
                reasons.append(GONE)
        else:
            locked_ok, locked = _valid_field(observed, 'locked', bool)
            if locked_ok and locked is not True:
                reasons.append(UNLOCKED)
                details.append(('locked', str(locked)))
            # A field takes part in the comparison only when it is present
            # and of the right kind on both sides; a record field that is
            # missing or wrong-typed is already covered by the record's
            # own INVALID_RECORD finding.
            branch_ok, branch = _valid_field(observed, 'branch', str)
            record_branch_ok, record_branch = _valid_field(record, 'branch', str)
            if branch_ok and record_branch_ok and branch != record_branch:
                reasons.append(BRANCH_MISMATCH)
                details.append(('recorded', record_branch))
                details.append(('observed', branch))
            head_ok, head = _valid_field(observed, 'head', str)
            record_head_ok, record_head = _valid_field(record, 'head', str)
            if head_ok and record_head_ok and head != record_head:
                reasons.append(HEAD_MISMATCH)
                details.append(('recorded', record_head))
                details.append(('observed', head))
        if reasons:
            findings.append(Finding(item, tuple(reasons), tuple(details)))

    # Pass two: one finding per entry that needs attention -- malformed
    # entries carry every malformed field plus UNRECORDED_WORKTREE when
    # their usable path no record names, then well-formed unrecorded
    # worktrees -- in input order.
    for index, entry in enumerate(entries):
        if isinstance(entry, Mapping):
            entry_problems = _bad_fields(entry, _ENTRY_REQUIRED)
        else:
            entry_problems = (('type', type(entry).__name__),)
        if entry_problems:
            item = _item_label(index, 'entry')
            reasons = [MALFORMED_ENTRY]
            details = list(entry_problems)
            path_ok, raw_path = (
                _valid_field(entry, 'path', str)
                if isinstance(entry, Mapping)
                else (False, None)
            )
            path = raw_path if path_ok else None
        else:
            path = entry['path']
            item = path
            reasons = []
            details = []
        # A path is usable only when it is a non-blank string; anything
        # else is already covered by the entry's own MALFORMED_ENTRY
        # finding, and no unrecorded-worktree claim is made for it.
        if path is not None and path not in recorded_paths:
            reasons.append(UNRECORDED_WORKTREE)
            details.append(('observed', 'no registry record names this path'))
        if reasons:
            findings.append(Finding(item, tuple(reasons), tuple(details)))

    return ReconcileReport(findings=tuple(findings), consistent=not findings)

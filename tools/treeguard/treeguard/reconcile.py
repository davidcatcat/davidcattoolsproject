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
carrying all of them, never only the first and never split across findings.  A record that matches its
listed, locked worktree on path, branch and head produces no finding, and a
report with no findings says the registry is consistent.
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
        return tuple(
            '- %s: %s (%s)' % (
                finding.item,
                ' + '.join(finding.reasons),
                '; '.join('%s=%s' % kv for kv in finding.details),
            )
            for finding in self.findings
        )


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
    # reason that applies to it.  A well-formed entry is the only one a
    # record can be compared against; if a malformed entry is the only
    # entry for the record's path, the record cannot be compared at all
    # (the entry's own finding covers it), so it is neither silently gone
    # nor compared.  A usable path is always preserved as recorded, even
    # on an invalid record, so a matching observed worktree is never
    # falsely called unrecorded.
    recorded_paths = set()
    for index, record in enumerate(records):
        if isinstance(record, Mapping):
            problems = _bad_fields(record, _RECORD_REQUIRED)
        else:
            problems = (('type', type(record).__name__),)
        if problems:
            path = record.get('path') if isinstance(record, Mapping) else None
            if isinstance(path, str) and path.strip():
                recorded_paths.add(path)
            findings.append(
                Finding(_item_label(index, 'record'), (INVALID_RECORD,), problems))
            continue
        recorded_paths.add(record['path'])
        observed = None
        for entry in entries:
            if isinstance(entry, Mapping) and not _bad_fields(entry, _ENTRY_REQUIRED):
                if entry['path'] == record['path']:
                    observed = entry
                    break
        if observed is None:
            path_anywhere = any(
                isinstance(entry, Mapping) and entry.get('path') == record['path']
                for entry in entries
            )
            if not path_anywhere:
                findings.append(
                    Finding(record['path'], (GONE,),
                            (('observed', 'path absent from the worktree list'),)))
            continue
        reasons: list = []
        details: list = []
        if observed['locked'] is not True:
            reasons.append(UNLOCKED)
            details.append(('locked', str(observed['locked'])))
        if observed['branch'] != record['branch']:
            reasons.append(BRANCH_MISMATCH)
            details.append(('recorded', record['branch']))
            details.append(('observed', observed['branch']))
        if observed['head'] != record['head']:
            reasons.append(HEAD_MISMATCH)
            details.append(('recorded', record['head']))
            details.append(('observed', observed['head']))
        if reasons:
            findings.append(
                Finding(record['path'], tuple(reasons), tuple(details)))

    # Pass two: one finding per malformed entry, then one per well-formed
    # observed worktree no record names, both in input order.
    for index, entry in enumerate(entries):
        if isinstance(entry, Mapping):
            details = _bad_fields(entry, _ENTRY_REQUIRED)
        else:
            details = (('type', type(entry).__name__),)
        if details:
            findings.append(
                Finding(_item_label(index, 'entry'), (MALFORMED_ENTRY,), details))
        elif entry['path'] not in recorded_paths:
            findings.append(
                Finding(entry['path'], (UNRECORDED_WORKTREE,),
                        (('observed', 'no registry record names this path'),)))

    return ReconcileReport(findings=tuple(findings), consistent=not findings)

"""Read TreeGuard reconcile findings without trusting the answer.

The reconcile answer carries a code and one field named ``findings``: a list
of strings, each one JSON object with ``item`` (a non-empty string naming
what disagrees) and ``reasons`` (a list of strings).  This module is pure: it
takes the code and the fields, returns the findings as new plain data, and
returns ``None`` for every answer that does not have exactly that shape.
"""

import json

CONSISTENT = 'CONSISTENT'
DISAGREEMENTS_FOUND = 'DISAGREEMENTS_FOUND'

_FINDINGS = 'findings'
_ITEM = 'item'
_REASONS = 'reasons'


def _unique_object(pairs):
    """Build one JSON object, refusing a duplicate key."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def parse_findings(code, fields):
    """Return the findings as plain data, or ``None`` when untrusted.

    ``CONSISTENT`` is trusted only with an empty findings list and returns
    ``[]``.  ``DISAGREEMENTS_FOUND`` is trusted only with at least one finding
    and returns ``[{'item': ..., 'reasons': [...]}, ...]`` in the given order.
    Every other code, field, string or object returns ``None``.  The given
    ``fields`` mapping and its list are never changed.
    """
    if type(code) is not str or code not in (CONSISTENT, DISAGREEMENTS_FOUND):
        return None
    if type(fields) is not dict or len(fields) != 1 or _FINDINGS not in fields:
        return None
    encoded_findings = fields[_FINDINGS]
    if type(encoded_findings) is not list:
        return None

    findings = []
    for encoded in encoded_findings:
        if type(encoded) is not str:
            return None
        try:
            decoded = json.loads(encoded, object_pairs_hook=_unique_object)
        except (TypeError, ValueError):
            return None
        if type(decoded) is not dict or set(decoded) != {_ITEM, _REASONS}:
            return None
        item, reasons = decoded[_ITEM], decoded[_REASONS]
        if type(item) is not str or not item:
            return None
        if type(reasons) is not list:
            return None
        if any(type(reason) is not str for reason in reasons):
            return None
        findings.append({_ITEM: item, _REASONS: list(reasons)})

    if code == CONSISTENT:
        return [] if not findings else None
    return findings or None


def code_for_item(own_findings):
    """The answer for one worktree, from its own findings only.

    The reconcile code covers the whole repository; a worktree whose own
    findings are empty reads ``CONSISTENT`` even when other worktrees
    disagree, and one with findings reads ``DISAGREEMENTS_FOUND``.
    """
    return DISAGREEMENTS_FOUND if own_findings else CONSISTENT

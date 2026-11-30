"""Pure builder for an all-paused worker dispatch policy template.

Design section 3 of docs/design/a13-4-packaging-resources-design.md: onboarding
materializes this document per user, then the user edits it. The existing
worker_dispatch._parse_policy() stays the only authority. This module performs
no file, environment, trust or network lookup and does not relax that parser.
"""

from __future__ import annotations

from datetime import date

from . import worker_dispatch

_DECIDED_AT = '2026-01-01'
_REASON = 'All worker dispatch is paused until the user records an explicit decision.'


def build_all_paused_policy(repository, evidence_ref, decided_at=_DECIDED_AT):
    """Return an all-paused worker dispatch policy bound to one user reference.

    Every WORKERS | DEBUG_WORKERS entry, including gw-agent, is PAUSED and cites
    the same user policy evidence reference. ``repository`` is the explicit
    repository-config mapping (slug, dispatch_issue, dispatch_evidence_pr);
    ``evidence_ref`` must match the policy evidence pattern built from it. No
    Owner-specific value, assignment row or fixed issue reference is added.
    """
    if (type(repository) is not dict or
            set(repository) != {'slug', 'dispatch_issue', 'dispatch_evidence_pr'}):
        raise ValueError('repository config is invalid')
    _owner_ref, policy_evidence_ref = worker_dispatch._build_reference_patterns(repository)
    if (type(evidence_ref) is not str or
            policy_evidence_ref.fullmatch(evidence_ref) is None):
        raise ValueError('policy evidence reference is invalid')
    if (type(decided_at) is not str or
            date.fromisoformat(decided_at).isoformat() != decided_at):
        raise ValueError('decision date is invalid')
    entry = {
        'dispatch': 'PAUSED',
        'decided_by': 'Owner',
        'decided_at': decided_at,
        'reason': _REASON,
        'evidence': evidence_ref,
    }
    return {
        'schema_version': worker_dispatch.POLICY_SCHEMA_VERSION,
        'workers': {
            key: dict(entry)
            for key in sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS)
        },
    }

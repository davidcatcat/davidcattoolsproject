"""Pure all-paused worker dispatch policy builder for onboarding (#2793).

The builder has no file, environment, clock or network access. It returns a
policy value that the strict :func:`worker_dispatch._parse_policy` parser
accepts as written, and it adds no Owner assignment data.
"""

from __future__ import annotations

from . import worker_dispatch

# Neutral provenance for a generated template. The user edits these after the
# policy is materialized; they name no Owner, Task or repository.
GENERATED_DECIDED_AT = '1970-01-01'
GENERATED_REASON = (
    'Onboarding template: every worker is paused until the user records an '
    'explicit dispatch decision.')

_REPOSITORY_FIELDS = frozenset(('slug', 'dispatch_issue', 'dispatch_evidence_pr'))


def _reference_patterns(repository):
    """Validate the explicit repository mapping and return its parser patterns."""
    if (type(repository) is not dict or set(repository) != _REPOSITORY_FIELDS or
            type(repository.get('slug')) is not str or
            type(repository.get('dispatch_issue')) is not int or
            type(repository.get('dispatch_evidence_pr')) is not int):
        raise ValueError('invalid repository configuration')
    return worker_dispatch._build_reference_patterns(repository)


def build_all_paused_policy(repository, evidence_ref):
    """Return an all-paused policy bound to explicit user configuration.

    ``repository`` is the mapping :func:`config.repository_config` returns.
    ``evidence_ref`` is the user's own recorded pause evidence and must match
    the parser's repository-bound evidence pattern. The ``gw-agent`` row keeps
    the parser's exact PM-paused reference because that route accepts no other
    paused form.
    """
    patterns = _reference_patterns(repository)
    if type(evidence_ref) is not str or patterns[1].fullmatch(evidence_ref) is None:
        raise ValueError(
            'evidence reference is not bound to the repository configuration')
    workers = {}
    for key in sorted(worker_dispatch.WORKERS | worker_dispatch.DEBUG_WORKERS):
        if key == 'gw-agent':
            workers[key] = {
                'dispatch': 'PAUSED',
                'decided_by': 'PM',
                'decided_at': GENERATED_DECIDED_AT,
                'reason': GENERATED_REASON,
                'evidence': worker_dispatch._GW_AGENT_PAUSED_REF,
            }
        else:
            workers[key] = {
                'dispatch': 'PAUSED',
                'decided_by': 'Owner',
                'decided_at': GENERATED_DECIDED_AT,
                'reason': GENERATED_REASON,
                'evidence': evidence_ref,
            }
    return {'schema_version': worker_dispatch.POLICY_SCHEMA_VERSION,
            'workers': workers}

"""Pure ``NOT_TESTED`` gate status for a project's configured checks.

This is the A13.2 bridge between the ``NOT_TESTED`` record and the merge-gate
decision described in ``docs/design/a13-test-execution-modes.md``.  It reads no
file, repository, GitHub or network state.  ``check_evidence_assembly`` calls it
for every project's configured checks.  It only builds the status; it decides no
merge and opens nothing by itself.

An empty configured-check list is the only no-test path: the existing record
builder produces the bounded record and its scope and reason become the active
gate status.  Any configured check yields an inactive status and builds no
record, so the merge gate keeps requiring evidence instead of downgrading.
A record-builder refusal propagates unchanged, with its own fixed code.
"""

from llmtool.merge_gate_decision import NotTestedStatus
from llmtool.not_tested_record import build_not_tested_record

# The record builder accepts exactly these built-in check containers for an
# explicit zero-check configuration; any other shape is unknown to it.
_EXPLICIT_CHECK_CONTAINERS = (list, tuple, set, frozenset, dict)


def build_not_tested_status(configured_checks, scope, reason):
    """Return the gate status for an explicitly configured check list.

    A non-empty explicit container is the required-checks-present case: it
    returns an inactive status without building a record.  An empty explicit
    container is passed to ``build_not_tested_record`` and the resulting active
    status carries that record's scope and reason.  An unknown configuration
    shape is left to the builder, whose fixed refusal code propagates
    unchanged.
    """

    if (
        type(configured_checks) in _EXPLICIT_CHECK_CONTAINERS
        and configured_checks
    ):
        return NotTestedStatus(active=False)

    record = build_not_tested_record(configured_checks, scope, reason)
    return NotTestedStatus(
        active=True,
        scope=record.scope,
        reason=record.reason,
    )

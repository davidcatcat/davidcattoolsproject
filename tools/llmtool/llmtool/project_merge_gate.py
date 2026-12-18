"""#3560 A13.2: one project's configured checks to its merge decision.

For one project and one exact head this module hands the caller's values to
the existing modules, in this order, and gives back the decision they reach:

1. the GitHub-mode plan (which GitHub check, trusted app id and workflow path
   every GitHub-mode check needs);
2. the GitHub check reader, once per planned check, through the caller's read
   function;
3. the per-check evidence builders and the ``NOT_TESTED`` status, both reached
   through ``check_evidence_assembly.assemble_check_evidence``;
4. ``merge_gate_decision.decide_merge_gate``, or its evidence validators
   alone for an automatic project merge with review explicitly off.

A plan or assembly refusal is given back as a refused decision carrying that
module's own code, and nothing after it runs.  A reader answer is never judged
here: it goes to the GitHub evidence builder unchanged, so a read refusal
becomes that builder's fail-closed evidence and the decision refuses it.
Every configured check, of whatever kind, is handed to the assembly in the
configured order; a check of a kind with no runner on ``main`` (``remote``
included) is answered by the assembly's own fail-closed refusal, never passed
and never left out.

The only own refusal, ``PROJECT_MERGE_GATE_INVALID``, covers join inputs no
module below can see: local results that are not a mapping, or that name a
GitHub-mode check, or an invalid review requirement.

No file, Git, ``gh``, network, environment or process access: GitHub is
reached only through the supplied read function, and local results are
supplied by the caller.  The single public entry never raises and keeps no
caller value in a refusal.
"""

from collections.abc import Mapping

from .check_evidence_assembly import assemble_check_evidence
from .github_check_plan import plan_github_checks
from .github_check_reader import read_check_result
from .merge_gate_decision import (
    MERGE_ALLOWED,
    MERGE_KIND_AUTOMATIC,
    ConfiguredCheck,
    MergeGateDecision,
    _check_single_required_check,
    _is_exact_nonempty_str,
    _validate_configured_checks,
    decide_merge_gate,
    is_full_commit_head,
)

__all__ = [
    'PROJECT_MERGE_GATE_INVALID',
    'decide_project_merge',
]

# Malformed join input.
PROJECT_MERGE_GATE_INVALID = 'PROJECT_MERGE_GATE_INVALID'


def _refuse(code):
    return MergeGateDecision(allowed=False, code=code)


def _configured_checks(checks_result, plan):
    """Every configured check as the decision's ``ConfiguredCheck``, in order.

    GitHub-mode checks take the plan's own ``ConfiguredCheck``; every other
    check is given the same one-test selection of its own name, so the
    assembly and the decision judge it, its kind included.
    """
    planned = {item.configured_check.name: item.configured_check
               for item in plan.items}
    configured = []
    for check in checks_result.checks:
        if check.mode == 'github':
            configured.append(planned[check.name])
        else:
            configured.append(ConfiguredCheck(
                name=check.name, mode=check.mode, tests=(check.name,)))
    return tuple(configured)


def _automatic_without_review(repository, head, configured, assembly):
    """The shared entry always demands a PASS before it checks evidence.

    Use its validators directly for this narrower, tested-only path.
    """
    if not _is_exact_nonempty_str(repository):
        return _refuse('TARGET_PROJECT_INVALID')
    if not is_full_commit_head(head):
        return _refuse('TARGET_HEAD_INVALID')
    if assembly.not_tested.active is not False:
        return _refuse('NOT_TESTED_AUTO_MERGE_FORBIDDEN')
    checks, error = _validate_configured_checks(configured)
    if error or checks is None:
        return _refuse(error or 'CONFIGURED_CHECKS_INVALID')
    seen = set()
    for evidence in assembly.required_checks:
        error = _check_single_required_check(
            evidence, seen, checks, repository, head)
        if error:
            return _refuse(error)
    if not checks or seen != checks.keys():
        return _refuse('REQUIRED_CHECK_MISSING')
    return MergeGateDecision(allowed=True, code=MERGE_ALLOWED)


def _decide(checks_result, ci_trust, repository, head, formal_pass,
            formal_review_required,
            local_results, scope, reason, human_acceptance, merge_kind, read):
    if type(formal_review_required) is not bool:
        return _refuse(PROJECT_MERGE_GATE_INVALID)
    plan = plan_github_checks(checks_result, ci_trust)
    if not plan.ready:
        return _refuse(plan.code)

    if local_results is None:
        local_results = {}
    if not isinstance(local_results, Mapping):
        return _refuse(PROJECT_MERGE_GATE_INVALID)
    results = dict(local_results.items())

    for item in plan.items:
        name = item.configured_check.name
        if name in results:
            return _refuse(PROJECT_MERGE_GATE_INVALID)
        results[name] = read_check_result(
            read, repository, head, item.github_check, item.app_id,
            item.workflow_path)

    configured = _configured_checks(checks_result, plan)
    assembly = assemble_check_evidence(
        project=repository, head=head, configured_checks=configured,
        results=results, scope=scope, reason=reason)
    if not assembly.ready:
        return _refuse(assembly.code)

    if not formal_review_required:
        if (type(merge_kind) is not str or merge_kind != MERGE_KIND_AUTOMATIC
                or formal_pass is not None):
            return _refuse(PROJECT_MERGE_GATE_INVALID)
        return _automatic_without_review(repository, head, configured, assembly)

    return decide_merge_gate(
        merge_kind=merge_kind,
        project=repository,
        head=head,
        formal_pass=formal_pass,
        configured_checks=configured,
        required_checks=assembly.required_checks,
        not_tested=assembly.not_tested,
        human_acceptance=human_acceptance,
    )


def decide_project_merge(*, checks_result, ci_trust, repository, head,
                         formal_pass, merge_kind, read, local_results=None,
                         scope=None, reason=None, human_acceptance=None,
                         formal_review_required=True):
    """Return the merge decision for one project and head; never raise.

    ``checks_result`` is the ``project_checks.ProjectChecksResult`` from
    ``validate_project_checks`` and ``ci_trust`` the CI trust settings that
    validation used.  ``repository`` (``owner/name``) is the project the
    evidence and decision are bound to, and ``head`` the exact commit.
    ``formal_pass`` is the ``merge_gate_decision.FormalPass`` for that head.
    Only an automatic merge with ``formal_review_required=False`` takes
    ``formal_pass=None`` in place of review evidence.
    ``local_results`` maps each local check name to the
    ``local_check_runner.LocalCheckResult`` the caller ran.  ``scope`` and
    ``reason`` are for a project that configures no check, and
    ``human_acceptance`` is the optional ``HumanAcceptance``.  ``merge_kind``
    is ``'automatic'`` or ``'manual'``.  ``read(path[, max_bytes])`` is the
    only way GitHub is reached.

    Returns the ``merge_gate_decision.MergeGateDecision`` the decision module
    reaches, or a refused one carrying the code of the first module below
    that refused (or ``PROJECT_MERGE_GATE_INVALID``).
    """
    try:
        return _decide(checks_result, ci_trust, repository, head, formal_pass,
                       formal_review_required, local_results, scope, reason,
                       human_acceptance,
                       merge_kind, read)
    except Exception:  # Fail closed: no exception leaves the module.
        return _refuse(PROJECT_MERGE_GATE_INVALID)

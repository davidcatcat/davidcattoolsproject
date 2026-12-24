"""#3560 A13.2: a project's configured checks to the merge gate's input.

Four existing modules each turn one kind of check into merge-gate input:
``github_check_flow`` (a check read from GitHub; its per-check builder turns
one read answer into ``RequiredCheckEvidence``), ``local_check_gate`` (a check
run locally), ``remote_check_gate`` (a check run on the user's own host) and
``not_tested_gate`` (a project that configures no check).
This module joins them once.  Given the configured checks, the result each
check's kind needs as supplied by the caller, and the ``NOT_TESTED`` scope and
reason, it returns the ``required_checks`` and ``not_tested`` values that
``merge_gate_decision.decide_merge_gate`` takes, in the existing evidence form.
It decides nothing those modules decide and restates none of their rules.

Supplied results, keyed by configured check name:

* ``github``: the read answer for that check, an object with ``result`` and
  ``binding`` (what the flow's reader returns).
* ``local``: the ``local_check_runner.LocalCheckResult`` for that check.
* ``remote``: the ``LocalCheckResult`` with the mode ``remote`` for that check.
  A result of one mode never stands for another.

A check of a kind that is not decided gives
``CHECK_EVIDENCE_KIND_UNDECIDED``; a configured check without a supplied
result gives ``CHECK_EVIDENCE_RESULT_MISSING``.  Every refusal is the whole
answer: it carries no evidence and no status, so nothing in it reads as
passed.  The entry never raises and keeps no caller value in a refusal.

Pure: no file, Git, ``gh``, network, environment or process access, and no
read function is taken or called.  ``project_merge_gate`` calls this module.
``task_advance`` runs a project's declared remote checks in the merge step
through ``project_remote_checks``.  Joining ``remote`` results here runs no
check, decides no merge and opens nothing by itself.
"""

from dataclasses import dataclass
from typing import Optional

from . import github_check_flow
from . import local_check_gate
from . import remote_check_gate
from .merge_gate_decision import (
    ConfiguredCheck,
    NotTestedStatus,
    RequiredCheckEvidence,
    _is_exact_nonempty_str,
)
from .not_tested_gate import build_not_tested_status

__all__ = [
    'CHECK_EVIDENCE_ASSEMBLY_INVALID',
    'CHECK_EVIDENCE_ASSEMBLY_READY',
    'CHECK_EVIDENCE_KIND_UNDECIDED',
    'CHECK_EVIDENCE_NOT_TESTED_REFUSED',
    'CHECK_EVIDENCE_RESULT_MISSING',
    'CheckEvidenceAssembly',
    'DECIDED_KINDS',
    'REFUSAL_CODES',
    'assemble_check_evidence',
]

CHECK_EVIDENCE_ASSEMBLY_READY = 'CHECK_EVIDENCE_ASSEMBLY_READY'
# Malformed configured checks or results (wrong type, duplicate or invalid
# name, a result for a name that is not configured).
CHECK_EVIDENCE_ASSEMBLY_INVALID = 'CHECK_EVIDENCE_ASSEMBLY_INVALID'
# A configured check whose kind has no decided evidence path.
CHECK_EVIDENCE_KIND_UNDECIDED = 'CHECK_EVIDENCE_KIND_UNDECIDED'
# A configured check of a decided kind with no supplied result.
CHECK_EVIDENCE_RESULT_MISSING = 'CHECK_EVIDENCE_RESULT_MISSING'
# The NOT_TESTED status builder refused the scope, reason or check list.
CHECK_EVIDENCE_NOT_TESTED_REFUSED = 'CHECK_EVIDENCE_NOT_TESTED_REFUSED'

REFUSAL_CODES = frozenset((
    CHECK_EVIDENCE_ASSEMBLY_INVALID,
    CHECK_EVIDENCE_KIND_UNDECIDED,
    CHECK_EVIDENCE_RESULT_MISSING,
    CHECK_EVIDENCE_NOT_TESTED_REFUSED,
))

_KIND_GITHUB = 'github'
_KIND_LOCAL = 'local'
_KIND_REMOTE = 'remote'
DECIDED_KINDS = frozenset((_KIND_GITHUB, _KIND_LOCAL, _KIND_REMOTE))

_STATE_UNKNOWN = 'unknown'


@dataclass(frozen=True)
class CheckEvidenceAssembly:
    """Answer: the decision's ``required_checks`` and ``not_tested``, or a refusal.

    On ``CHECK_EVIDENCE_ASSEMBLY_READY`` the two fields are passed unchanged to
    ``decide_merge_gate``.  On a refusal ``required_checks`` is empty and
    ``not_tested`` is ``None``.
    """

    code: str
    required_checks: tuple = ()
    not_tested: Optional[NotTestedStatus] = None

    @property
    def ready(self):
        return self.code == CHECK_EVIDENCE_ASSEMBLY_READY


def _refuse(code):
    return CheckEvidenceAssembly(code=code, required_checks=(), not_tested=None)


def _fail_closed(name):
    """The builders' own fail-closed evidence, used if a builder raises."""
    return RequiredCheckEvidence(name=name, state=_STATE_UNKNOWN)


def _github_evidence(project, head, check, answer):
    try:
        result = getattr(answer, 'result', None)
        binding = getattr(answer, 'binding', None)
        return github_check_flow.build_required_check_evidence(
            project, head, check, result, binding)
    except Exception:  # The builder normally never raises; stay fail-closed.
        return _fail_closed(check.name)


def _local_evidence(project, head, check, result):
    try:
        return local_check_gate.build_required_check_evidence(
            project, head, check, result)
    except Exception:  # The builder normally never raises; stay fail-closed.
        return _fail_closed(check.name)


def _remote_evidence(project, head, check, result):
    try:
        return remote_check_gate.build_required_check_evidence(
            project, head, check, result)
    except Exception:  # The builder normally never raises; stay fail-closed.
        return _fail_closed(check.name)


_BUILDERS = {
    _KIND_GITHUB: _github_evidence,
    _KIND_LOCAL: _local_evidence,
    _KIND_REMOTE: _remote_evidence,
}


def _assemble(project, head, configured_checks, results, scope, reason):
    if type(configured_checks) not in (list, tuple):
        return _refuse(CHECK_EVIDENCE_ASSEMBLY_INVALID)
    if type(results) is not dict:
        return _refuse(CHECK_EVIDENCE_ASSEMBLY_INVALID)

    names = set()
    for check in configured_checks:
        if type(check) is not ConfiguredCheck:
            return _refuse(CHECK_EVIDENCE_ASSEMBLY_INVALID)
        if not _is_exact_nonempty_str(check.name) or check.name in names:
            return _refuse(CHECK_EVIDENCE_ASSEMBLY_INVALID)
        names.add(check.name)
    if any(type(key) is not str or key not in names for key in results):
        return _refuse(CHECK_EVIDENCE_ASSEMBLY_INVALID)

    for check in configured_checks:
        if type(check.mode) is not str or check.mode not in DECIDED_KINDS:
            return _refuse(CHECK_EVIDENCE_KIND_UNDECIDED)
        if check.name not in results or results[check.name] is None:
            return _refuse(CHECK_EVIDENCE_RESULT_MISSING)

    try:
        not_tested = build_not_tested_status(
            list(configured_checks), scope, reason)
    except Exception:  # The record builder's refusal; no text is kept.
        return _refuse(CHECK_EVIDENCE_NOT_TESTED_REFUSED)
    if type(not_tested) is not NotTestedStatus:
        return _refuse(CHECK_EVIDENCE_NOT_TESTED_REFUSED)

    evidence = tuple(
        _BUILDERS[check.mode](project, head, check, results[check.name])
        for check in configured_checks)
    return CheckEvidenceAssembly(
        code=CHECK_EVIDENCE_ASSEMBLY_READY,
        required_checks=evidence,
        not_tested=not_tested,
    )


def assemble_check_evidence(*, project, head, configured_checks, results,
                            scope=None, reason=None):
    """Return the merge gate's check input for one project and head; never raise.

    ``configured_checks`` is the list or tuple of
    ``merge_gate_decision.ConfiguredCheck`` the decision is also given.
    ``results`` maps each configured check name to the result its kind needs
    (see the module docstring).  ``scope`` and ``reason`` are used only by the
    ``NOT_TESTED`` builder; an empty check list needs both.

    Ready: one ``RequiredCheckEvidence`` per configured check, in configured
    order, each built by its kind's existing module, and the ``NotTestedStatus``
    built by ``not_tested_gate.build_not_tested_status`` (inactive whenever a
    check is configured).  Any refusal gives one fixed code and no evidence.
    """
    try:
        return _assemble(project, head, configured_checks, results,
                         scope, reason)
    except Exception:  # Fail closed: no exception leaves the module.
        return _refuse(CHECK_EVIDENCE_ASSEMBLY_INVALID)

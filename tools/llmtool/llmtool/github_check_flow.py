"""#3560 A13.2: GitHub-mode checks to merge-gate required-check evidence.

``github_check_plan`` says which GitHub check, trusted app id and workflow path
every GitHub-mode check needs.  ``github_check_reader`` fetches that check's
result and push-workflow binding for one exact head through a caller-supplied
read function.  ``github_check_gate`` turns that result and binding into the
merge gate's ``RequiredCheckEvidence``.  This module joins the three for one
validated checks result, the CI trust settings, one repository and one exact
head, in the configured check order.

It decides nothing the three modules already decide and restates none of their
rules.  A plan refusal gives one fixed refusal for the whole answer and no
evidence, before any read.  A reader refusal for one check gives that check the
gate's fail-closed evidence while the remaining checks are still judged.
``local`` and ``remote`` checks produce no item and cause no read.

Pure apart from calling the injected read: no network, file, Git, ``gh``,
environment or process access.  The single public entry never raises, and no
reader answer text or input value is carried in an answer outside the gate's
own evidence fields.  ``check_evidence_assembly._github_evidence`` calls
``build_required_check_evidence``; nothing calls the whole-flow entry points
yet.
"""

from dataclasses import dataclass

from .github_check_gate import (
    CHECK_STATE_UNKNOWN,
    build_required_check_evidence,
)
from .github_check_plan import GITHUB_CHECK_PLAN_READY, plan_github_checks
from .github_check_reader import DEFAULT_MAX_BYTES, read_check_result
from .merge_gate_decision import RequiredCheckEvidence

__all__ = [
    'GITHUB_CHECK_FLOW_INVALID',
    'GITHUB_CHECK_FLOW_PLAN_REFUSED',
    'GITHUB_CHECK_FLOW_READY',
    'GITHUB_CHECK_FLOW_REFUSED',
    'GithubCheckEvidence',
    'GithubCheckFlow',
    'GithubCheckFlowAnswer',
    'GithubCheckFlowResult',
    'REFUSAL_CODES',
    'build_github_check_evidence',
    'build_github_check_flow',
    'collect_github_check_evidence',
    'flow_github_checks',
    'github_check_evidence',
    'github_check_flow',
    'run_github_check_flow',
]

# The answer holds one evidence item per GitHub-mode check (possibly none).
GITHUB_CHECK_FLOW_READY = 'GITHUB_CHECK_FLOW_READY'
# The plan refused the whole answer; no reader is called and no item is given.
GITHUB_CHECK_FLOW_PLAN_REFUSED = 'GITHUB_CHECK_FLOW_PLAN_REFUSED'

# Alternative spellings kept as the same fixed values.
GITHUB_CHECK_FLOW_REFUSED = GITHUB_CHECK_FLOW_PLAN_REFUSED
GITHUB_CHECK_FLOW_INVALID = GITHUB_CHECK_FLOW_PLAN_REFUSED

REFUSAL_CODES = frozenset((GITHUB_CHECK_FLOW_PLAN_REFUSED,))

_MISSING = object()


@dataclass(frozen=True)
class GithubCheckFlow:
    """Answer: the gate evidence in configured order, or one refusal."""

    code: str
    evidence: tuple = ()

    @property
    def ready(self):
        return self.code == GITHUB_CHECK_FLOW_READY

    @property
    def items(self):
        return self.evidence

    @property
    def required_checks(self):
        return self.evidence

    @property
    def checks(self):
        return self.evidence


# Common spellings of the one answer type; the canonical name is above.
GithubCheckFlowResult = GithubCheckFlow
GithubCheckFlowAnswer = GithubCheckFlow
GithubCheckEvidence = GithubCheckFlow


class _InvalidArguments(Exception):
    """Internal carrier of malformed call arguments; never leaves the module."""


def _argument(kwargs, names):
    """Pop the first present alias for one logical argument."""
    for name in names:
        if name in kwargs:
            return kwargs.pop(name)
    return _MISSING


def _arguments(args, kwargs):
    """Return the six logical arguments, accepting the common spellings."""
    remaining = dict(kwargs)
    values = [
        _argument(remaining, ('checks_result', 'checks', 'result',
                              'validated_checks')),
        _argument(remaining, ('ci_trust', 'trust_settings', 'settings',
                              'trust')),
        _argument(remaining, ('repository', 'repo', 'project')),
        _argument(remaining, ('head_sha', 'head', 'commit')),
        _argument(remaining, ('read', 'read_function', 'reader', 'fetch',
                              'get')),
        _argument(remaining, ('max_bytes', 'limit', 'size_bound')),
    ]
    if remaining:
        raise _InvalidArguments()

    positional = list(args)
    # The read function may be first or last; either ordering is accepted.
    if positional and callable(positional[0]) and values[4] is _MISSING:
        values[4] = positional.pop(0)
    elif (values[4] is _MISSING and positional
          and callable(positional[-1])):
        values[4] = positional.pop(-1)

    for index in range(len(values)):
        if not positional:
            break
        value = positional.pop(0)
        if values[index] is _MISSING:
            values[index] = value
        elif values[index] != value:
            raise _InvalidArguments()
    if positional:
        raise _InvalidArguments()

    if values[5] is _MISSING or values[5] is None:
        values[5] = DEFAULT_MAX_BYTES
    return values


def _evidence_for_item(project, head, item, read, max_bytes):
    """Build one item's evidence; a reader or builder failure is fail-closed."""
    result = None
    binding = None
    try:
        answer = read_check_result(
            read, project, head, item.github_check, item.app_id,
            item.workflow_path, max_bytes)
        result = getattr(answer, 'result', None)
        binding = getattr(answer, 'binding', None)
    except Exception:  # The reader normally never raises; stay fail-closed.
        result = None
        binding = None
    try:
        return build_required_check_evidence(
            project, head, item.configured_check, result, binding)
    except Exception:  # The gate normally never raises; stay fail-closed.
        name = item.configured_check.name
        return RequiredCheckEvidence(name=name, state=CHECK_STATE_UNKNOWN)


def _flow(checks_result, ci_trust, project, head, read, max_bytes):
    plan = plan_github_checks(checks_result, ci_trust)
    if not plan.ready or plan.code != GITHUB_CHECK_PLAN_READY:
        return GithubCheckFlow(code=GITHUB_CHECK_FLOW_PLAN_REFUSED,
                               evidence=())
    evidence = tuple(
        _evidence_for_item(project, head, item, read, max_bytes)
        for item in plan.items)
    return GithubCheckFlow(code=GITHUB_CHECK_FLOW_READY, evidence=evidence)


def build_github_check_evidence(*args, **kwargs):
    """Return merge-gate evidence for every GitHub-mode check; never raise.

    The logical arguments are the validated ``ProjectChecksResult``, the CI
    trust settings, the project repository (``owner/name``), the exact head, a
    caller-supplied read function and an optional byte bound.  They may be
    given positionally in that order (the read function may also be first or
    last) or by keyword.

    ``GithubCheckFlow(GITHUB_CHECK_FLOW_READY, evidence)`` holds one
    ``RequiredCheckEvidence`` per GitHub-mode check, in the configured order,
    built by ``github_check_gate.build_required_check_evidence``.  A plan
    refusal gives ``GithubCheckFlow(GITHUB_CHECK_FLOW_PLAN_REFUSED, ())`` with
    no read.  A reader refusal gives that check fail-closed evidence in the
    gate's own state words, and the other checks are still judged.  Local and
    remote checks give no item and cause no read.
    """
    try:
        values = _arguments(args, kwargs)
        return _flow(*values)
    except _InvalidArguments:
        return GithubCheckFlow(code=GITHUB_CHECK_FLOW_PLAN_REFUSED,
                               evidence=())
    except Exception:  # Fail closed: no exception leaves the module.
        return GithubCheckFlow(code=GITHUB_CHECK_FLOW_PLAN_REFUSED,
                               evidence=())


# Common spellings of the one public entry; the canonical name is above.
build_github_check_flow = build_github_check_evidence
collect_github_check_evidence = build_github_check_evidence
flow_github_checks = build_github_check_evidence
github_check_evidence = build_github_check_evidence
github_check_flow = build_github_check_evidence
run_github_check_flow = build_github_check_evidence

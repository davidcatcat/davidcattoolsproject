"""Automatic project Task merge decision from the private check record (#2793)."""

from dataclasses import dataclass
from hashlib import sha256

from . import formal_review_setting
from .local_check_runner import STATUS_EXITED, LocalCheckResult, StreamDigest
from .merge_gate_decision import MERGE_KIND_AUTOMATIC, MergeGateDecision
from .project_check_store import (
    DECISION_PASSED,
    ProjectCheckStoreError,
    load_project_check_record,
)
# Use the existing A13.2 join binding without invoking the worktree runner.
from .project_head_decision import decide_project_merge

PROJECT_MERGE_RECORD_INVALID = 'PROJECT_MERGE_RECORD_INVALID'


@dataclass(frozen=True)
class ProjectMergeDecision(MergeGateDecision):
    """Keep the machine's review requirement with every decision."""

    formal_review_required: bool


def _refuse_read(path, max_bytes=None):
    raise OSError


def _stored_pass():
    """PASS means a local exit of zero. No streams or timing are retained.

    Empty buffers and zero duration are adapter placeholders only. This
    result is consumed by evidence assembly and never written as a run.
    """
    empty = StreamDigest(sha256=sha256(b'').hexdigest(), bytes_seen=0,
                         bytes_read=0, bytes_truncated=0)
    return LocalCheckResult(status=STATUS_EXITED, exit_code=0,
                            duration_seconds=0.0, stdout=empty, stderr=empty)


def decide_project_task_merge(*, project, task, head, trust_digest, repository,
                              checks_result, ci_trust, formal_pass=None,
                              env=None, home=None):
    """Use validated trust inputs and the record for exactly these four keys.

    The machine setting is read afresh. Project paths do not belong to
    llmtool's sensitive-path policy.
    """
    required = formal_review_setting.required()
    refused = ProjectMergeDecision(False, PROJECT_MERGE_RECORD_INVALID, required)
    try:
        record = load_project_check_record(
            project, task, head, trust_digest, env=env, home=home)
    except (ProjectCheckStoreError, OSError):
        return refused

    # The loader verifies all four bindings and a PASS entry for every
    # name, in declaration order, before returning a PASSED decision.
    if record is None or record.decision != DECISION_PASSED:
        return refused
    local_names = tuple(check.name for check in checks_result.checks
                        if check.mode == 'local')
    if record.checks != local_names:
        return refused

    decision = decide_project_merge(
        checks_result=checks_result, ci_trust=ci_trust, repository=repository,
        head=head, merge_kind=MERGE_KIND_AUTOMATIC, read=_refuse_read,
        formal_review_required=required,
        formal_pass=formal_pass if required else None,
        local_results={entry.check: _stored_pass() for entry in record.entries})
    return ProjectMergeDecision(decision.allowed, decision.code, required)

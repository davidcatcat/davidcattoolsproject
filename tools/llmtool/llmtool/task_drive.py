"""Foreground driver for durable llmtool Task advancement."""

import time

from . import github_quota
from . import review_classify
from . import source_freshness
from . import task_advance


# These names and result shapes are emitted by task_advance.advance. Review
# polling uses RECORD_REVIEW_RESULT with result.state NOT_READY. A ready PR
# carries WAITING_INTEGRATION until merged, but that is a stop/merge decision,
# not a reason to poll here.
_WAITING_STEPS = {'WAITING_CI', 'WAITING_EXECUTOR', 'WAITING_REPAIR',
                  # #3273: another poster holds a Codex/AGY verdict post; wait for it
                  # or for its stale takeover instead of handing back to the PM.
                  task_advance.VERDICT_POST_WAIT_STEP}
# #3490, #3494: completion refusals emitted on WAITING_EXECUTOR that no later
# poll can change. Each entry names the completion's own code and why polling
# cannot resolve it.
_PERMANENT_EXECUTOR_CODES = {
    'DEVELOPER_ARTIFACT_CHAIN_INVALID': (
        'the persisted repair artifact chain failed verification; '
        'no later poll can change the Task or D6 chain'),
    # #3494: advance routes an admitted LOCAL-policy test failure to a repair, so
    # this code reaches the drive only for a failure the repair binding does not
    # admit (or whose repair was refused, with the reason as a second code).
    'TEST_FAILED': (
        'completion tests failed at this head and no repair is admitted for the failure; '
        'polling only re-runs the same tests on the Mac, so a by-hand advance is the retry'),
}
_UNKNOWN = {
    'UNKNOWN', 'OUTCOME_UNKNOWN', 'REVIEW_OUTCOME_UNKNOWN',
    'REPAIR_OUTCOME_UNKNOWN', 'MERGE_OUTCOME_UNKNOWN',
}
# #3697: a repair claim left UNKNOWN cannot be changed by polling; only the
# documented recovery can. Drive stops on that step at once.
REPAIR_CLAIM_UNKNOWN = 'REPAIR_CLAIM_UNKNOWN'
# #1502 WP-D D11: CI_FAILED is not terminal. Without codes advance has just
# dispatched a CI repair and the next step waits for it (WAITING_REPAIR); with
# codes the generic codes rule below still returns it to the caller. STOPPED
# (test-failure count used up) is terminal.
_TERMINAL = {'CLOSED', 'MERGED', 'MERGE_REFUSED', 'REFUSED', 'STOPPED'}
# A stop for the PM, never polled: an ENV CI conclusion is not re-run here.
_PM_STOPS = {'WAITING_ENV'}
_MAX_PAUSE_SECONDS = 60


def _quota_stop(task_id, read_quota, last_result, completed):
    low = github_quota.low(read_quota())
    if low is None:
        return None
    return {
        'task_id': task_id,
        'step': 'WAITING_GITHUB_QUOTA',
        'result': {
            'resource': low['resource'],
            'remaining': low['remaining'],
            'reset': low['reset'],
            'last_result': last_result,
        },
        'codes': ['GITHUB_QUOTA_LOW'],
        'steps': completed,
    }


def _unknown_repair_claim(result):
    """Return the UNKNOWN repair claim inside one advance step result, or None.

    #3697: advance carries a repair claim either inside ``result`` or, for an
    older result shape, at the top level. Every other claim state is left to
    the existing waiting rules.
    """
    if type(result) is not dict:
        return None
    body = result.get('result')
    claim = body.get('claim') if type(body) is dict else None
    if type(claim) is not dict:
        claim = result.get('claim')
    if type(claim) is not dict or claim.get('state') != 'UNKNOWN':
        return None
    return claim


def _unknown_repair_claim_stop(task_id, result, claim, completed):
    """Stop on an UNKNOWN repair claim and name its one documented recovery.

    #3697: polling cannot change an UNKNOWN claim. The result names the
    documented ``llmtool task repair TASK --executor-task D6 --pr N
    --recover-claim REPAIR_TASK_ID`` with the claim's own executor, PR and
    repair Task id, in that argument order.
    """
    repair_task_id = claim.get('repair_task_id')
    if type(repair_task_id) is not str or not repair_task_id:
        repair_task_id = claim.get('task_id')
    executor_task = claim.get('executor_task')
    if type(executor_task) is not str or not executor_task:
        executor_task = 'D6'
    pr_number = claim.get('pr')
    pr_token = str(pr_number) if type(pr_number) is int and pr_number > 0 else 'N'
    repair_token = (repair_task_id if type(repair_task_id) is str and repair_task_id
                    else 'REPAIR_TASK_ID')
    command = (f'llmtool task repair {task_id} --executor-task {executor_task} '
               f'--pr {pr_token} --recover-claim {repair_token}')
    body = result.get('result')
    body = dict(body) if type(body) is dict else {}
    body['next_action'] = command
    body['next_command'] = command
    if type(repair_task_id) is str and repair_task_id:
        body['repair_task_id'] = repair_task_id
    codes = result.get('codes')
    codes = list(codes) if type(codes) is list else []
    if REPAIR_CLAIM_UNKNOWN not in codes:
        codes.append(REPAIR_CLAIM_UNKNOWN)
    return dict(result, task_id=task_id, result=body, next=command,
                next_action=command, codes=codes, steps=completed)


# #4006: a drive that records a failed review stops before the next advance
# dispatches its repair. The PM starts the drive again, and that call dispatches
# the repair as before.
REVIEW_FAILED_STOPPED = 'REVIEW_FAILED_STOPPED'
REVIEW_FAILED_NEXT = ('the review on this PR head failed; start task drive again '
                      'to dispatch its repair')
_FAILED_REVIEW_WORDS = frozenset((review_classify.WORD_FAIL,
                                  review_classify.WORD_BLOCKED))


def _failed_review_result(result):
    """Return the failed-review body of one advance result, or None.

    #4006: the step that records a formal review keeps its result under
    ``result``. #3842 records a failed security review and dispatches its repair
    in the same advance call, so that result arrives under
    ``security_review_result`` even though the step is already the repair. Both
    bodies are read. A passed review, a pending NOT_READY review, a test failure
    and a repair result all keep their existing drive behaviour.
    """
    if type(result) is not dict:
        return None
    bodies = []
    if result.get('step') == 'RECORD_REVIEW_RESULT':
        bodies.append(result.get('result'))
    bodies.append(result.get('security_review_result'))
    for body in bodies:
        if type(body) is not dict:
            continue
        if any(review_classify.classify_event_outcome(body.get(key)) in _FAILED_REVIEW_WORDS
               for key in ('state', 'outcome')):
            return body
    return None


def _review_failed_stop(task_id, result, body, completed):
    """Stop after a recorded failed review and say why, before its repair runs."""
    word = next((body.get(key) for key in ('state', 'outcome')
                 if review_classify.classify_event_outcome(body.get(key))
                 in _FAILED_REVIEW_WORDS), REVIEW_FAILED_STOPPED)
    message = (f'{word} was recorded for this PR head; task drive stopped before '
               f'dispatching a repair. {REVIEW_FAILED_NEXT}')
    stopped_body = dict(body)
    stopped_body['reason'] = REVIEW_FAILED_STOPPED
    stopped_body['message'] = message
    stopped_body['next_step'] = REVIEW_FAILED_NEXT
    stopped_body['next_action'] = REVIEW_FAILED_NEXT
    codes = list(result.get('codes')) if type(result.get('codes')) is list else []
    if REVIEW_FAILED_STOPPED not in codes:
        codes.append(REVIEW_FAILED_STOPPED)
    return dict(result, task_id=task_id, result=stopped_body, codes=codes,
                next=REVIEW_FAILED_NEXT, next_action=REVIEW_FAILED_NEXT,
                steps=completed)


def drive(*, task_id, store=None, merge=False, max_steps=100, poll_seconds=5,
          advance_call=None, label_mac_ci_call=None,
          quota_read=github_quota.read, sleep=None, code_tree_read=None,
          **adapters):
    """Drive foreground steps; stop without polling if the initial Developer is unfinished."""
    if type(max_steps) is not int or max_steps < 1:
        raise ValueError('max_steps must be a positive integer')
    if type(poll_seconds) not in (int, float) or poll_seconds < 0:
        raise ValueError('poll_seconds must be non-negative')
    invoke = task_advance.advance if advance_call is None else advance_call
    label_mac_ci = (task_advance.label_mac_ci_for_skipped_check
                    if label_mac_ci_call is None else label_mac_ci_call)
    read_quota = github_quota.read if quota_read is None else quota_read
    pause = time.sleep if sleep is None else sleep
    read_tree = source_freshness.code_tree if code_tree_read is None else code_tree_read
    start_tree = read_tree()
    # #2027 security v91: an unknown code digest fails closed.
    if start_tree is None:
        return {
            'task_id': task_id,
            'step': 'RESTART_REQUIRED',
            'result': None,
            'codes': ['LLMTOOL_SOURCE_UNKNOWN'],
            'steps': 0,
        }
    max_pause = max(poll_seconds, _MAX_PAUSE_SECONDS)
    next_pause = poll_seconds
    # Keep an explicitly supplied PR authoritative for the whole drive. When
    # publication discovers the PR, carry it into every subsequent advance.
    pr_number = adapters.get('pr_number')
    completed = 0
    attempts = 0
    mac_ci_pending = False
    completion_mac_label_attempted = False
    last_result = None

    # Polls consume the bounded call budget so a permanently pending Task
    # cannot spin forever, but they do not count as completed workflow steps.
    while attempts < max_steps:
        current = read_tree()
        if current is None:
            return {
                'task_id': task_id,
                'step': 'RESTART_REQUIRED',
                'result': last_result.get('result') if type(last_result) is dict else None,
                'codes': ['LLMTOOL_SOURCE_UNKNOWN'],
                'steps': completed,
            }
        elif current != start_tree:
            return {
                'task_id': task_id,
                'step': 'RESTART_REQUIRED',
                'result': last_result.get('result') if type(last_result) is dict else None,
                'codes': ['LLMTOOL_SOURCE_CHANGED'],
                'steps': completed,
            }
        if mac_ci_pending:
            advance_adapters = dict(adapters)
            advance_adapters['pr_number'] = pr_number
            merged = invoke(task_id=task_id, store=store, merge=True,
                            **advance_adapters)
            attempts += 1
            completed += 1
            if type(merged) is not dict:
                return {'task_id': task_id, 'step': 'UNKNOWN', 'result': None,
                        'codes': ['ADVANCE_RESULT_INVALID'], 'steps': completed}
            codes = merged.get('codes', [])
            if type(codes) is not list or any(type(code) is not str for code in codes):
                return {'task_id': task_id, 'step': 'UNKNOWN', 'result': None,
                        'codes': ['ADVANCE_RESULT_INVALID'], 'steps': completed}
            if type(merged.get('step')) is not str:
                return {'task_id': task_id, 'step': 'UNKNOWN', 'result': None,
                        'codes': ['ADVANCE_RESULT_INVALID'], 'steps': completed}
            last_result = merged
            # #3697: a merge advance can route a failed Mac check to a repair
            # and return an UNKNOWN claim; polling cannot change it either.
            unknown_claim = _unknown_repair_claim(merged)
            if unknown_claim is not None:
                return _unknown_repair_claim_stop(task_id, merged, unknown_claim,
                                                  completed)
            if merged.get('step') == 'WAITING_CI':
                if attempts >= max_steps:
                    break
                stopped = _quota_stop(task_id, read_quota, last_result, completed)
                if stopped is not None:
                    return stopped
                pause(next_pause)
                next_pause = min(next_pause * 2, max_pause)
                continue
            # MERGE_REFUSED is a terminal decision for this drive invocation,
            # including when an exact-head Mac check is still pending.
            return dict(merged, steps=completed)

        advance_adapters = dict(adapters)
        advance_adapters['pr_number'] = pr_number
        result = invoke(task_id=task_id, store=store,
                        merge=False, **advance_adapters)
        attempts += 1
        if type(result) is not dict:
            return {'task_id': task_id, 'step': 'UNKNOWN', 'result': None,
                    'codes': ['ADVANCE_RESULT_INVALID'], 'steps': completed}
        last_result = result

        step = result.get('step')
        codes = result.get('codes', [])
        if type(codes) is not list or any(type(code) is not str for code in codes):
            return {'task_id': task_id, 'step': 'UNKNOWN', 'result': None,
                    'codes': ['ADVANCE_RESULT_INVALID'], 'steps': completed}

        # Publication's one-step adapter returns {pr, head} without a step.
        if step is None and type(result.get('pr')) is int and type(result.get('head')) is str:
            if pr_number is None:
                pr_number = result['pr']
            completed += 1
            next_pause = poll_seconds
            continue
        if step is None and codes:
            return dict(result, step='REFUSED', steps=completed)
        if type(step) is not str:
            return {'task_id': task_id, 'step': 'UNKNOWN', 'result': None,
                    'codes': ['ADVANCE_RESULT_INVALID'], 'steps': completed}
        # #3697: an UNKNOWN repair claim cannot change by polling. Return on
        # this step and name the documented recovery instead of WAITING_REPAIR
        # spinning to MAX_STEPS with no code.
        unknown_claim = _unknown_repair_claim(result)
        if unknown_claim is not None:
            completed += 1
            return _unknown_repair_claim_stop(task_id, result, unknown_claim,
                                              completed)
        # Completion can stop on invalid Mac job evidence before the workflow
        # reaches READY_FOR_INTEGRATION. The label-only helper verifies the
        # exact-head skipped check and cannot enter the merge path.
        if (merge and step == 'WAITING_CI' and
                'CI_WORKFLOW_JOBS_INVALID' in codes):
            stopped = _quota_stop(task_id, read_quota, last_result, completed)
            if stopped is not None:
                return stopped
            if not completion_mac_label_attempted:
                label_adapters = {key: adapters[key] for key in
                                  ('github_get', 'merge_gh_runner', 'cwd')
                                  if key in adapters}
                label_result = label_mac_ci(task_id=task_id, store=store,
                    pr_number=pr_number, **label_adapters)
                if type(label_result) is dict:
                    if label_result.get('step') == 'MERGE_REFUSED':
                        return dict(label_result, task_id=task_id,
                                    steps=completed + 1)
                    if label_result.get('step') == 'WAITING_CI':
                        completion_mac_label_attempted = True
            if attempts >= max_steps:
                break
            pause(next_pause)
            next_pause = min(next_pause * 2, max_pause)
            continue
        permanent_executor_stop = (
            step == 'WAITING_EXECUTOR' and
            any(code in _PERMANENT_EXECUTOR_CODES for code in codes)
        )
        waiting = (
            (step in _WAITING_STEPS and not permanent_executor_stop) or
            (step == 'RECORD_REVIEW_RESULT' and
             type(result.get('result')) is dict and
             result['result'].get('state') == 'NOT_READY')
        )
        if waiting:
            if attempts >= max_steps:
                break
            stopped = _quota_stop(task_id, read_quota, last_result, completed)
            if stopped is not None:
                return stopped
            pause(next_pause)
            next_pause = min(next_pause * 2, max_pause)
            continue
        completed += 1
        next_pause = poll_seconds
        failed_review = _failed_review_result(result)
        if failed_review is not None:
            return _review_failed_stop(task_id, result, failed_review, completed)
        if permanent_executor_stop:
            return dict(result, steps=completed)
        if (step in _TERMINAL or step in _PM_STOPS or step in _UNKNOWN or
                step.endswith('_UNKNOWN')):
            return dict(result, steps=completed)
        if step == 'READY_FOR_INTEGRATION':
            if not merge:
                return dict(result, steps=completed)
            if attempts >= max_steps:
                break
            # The merge flag selects only this explicit final step. Calling
            # advance(merge=True) earlier would skip the preceding workflow.
            advance_adapters = dict(adapters)
            advance_adapters['pr_number'] = pr_number
            merged = invoke(task_id=task_id, store=store, merge=True,
                            **advance_adapters)
            attempts += 1
            completed += 1
            if type(merged) is not dict:
                return {'task_id': task_id, 'step': 'UNKNOWN', 'result': None,
                        'codes': ['ADVANCE_RESULT_INVALID'], 'steps': completed}
            # #3697: apply the same UNKNOWN-claim stop to merge advance results.
            unknown_claim = _unknown_repair_claim(merged)
            if unknown_claim is not None:
                return _unknown_repair_claim_stop(task_id, merged, unknown_claim,
                                                  completed)
            # A pending exact-head Mac check keeps the existing merge path
            # active; READY_FOR_INTEGRATION alone cannot retry the merge.
            if merged.get('step') == 'WAITING_CI':
                last_result = merged
                mac_ci_pending = True
                if attempts >= max_steps:
                    break
                stopped = _quota_stop(task_id, read_quota, last_result, completed)
                if stopped is not None:
                    return stopped
                pause(next_pause)
                next_pause = min(next_pause * 2, max_pause)
                continue
            return dict(merged, steps=completed)
        if step == 'MERGE_OWNER_ACCEPTANCE_MANUAL' or 'MERGE_OWNER_ACCEPTANCE_MANUAL' in codes:
            return dict(result, steps=completed)
        if codes and step not in _WAITING_STEPS:
            return dict(result, steps=completed)
        if step in ('REVIEWER_ATTENTION', 'DEVELOPER_ATTENTION', 'NEEDS_ATTENTION',
                    'REVIEW_NOT_POSTED', 'NEEDS_CWD', 'RUNTIME_NOT_ON_PATH'):
            return dict(result, steps=completed)

    return {'task_id': task_id, 'step': 'MAX_STEPS',
            'result': last_result.get('result') if type(last_result) is dict else None,
            'codes': list(last_result.get('codes', []))
                     if type(last_result) is dict and type(last_result.get('codes')) is list
                     else [], 'steps': completed}

"""#1816 part 2: quota-layer classification, observation, recovery and gates."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from . import worker_availability as _m
from .errors import LLMToolError
from .start_failure import (
    AUTH_HOLD_CODES, AUTH_HOLD_LAYER, AUTH_HOLD_WORKERS, auth_hold_digest,
    auth_hold_marker, availability_changed as _availability_changed,
    guard_expectations, is_auth_hold as _is_auth_hold, raced_hold_copy, view_auth_held)

_BASES = {'claude': 'CLI_USAGE', 'opencode': 'STEP_USAGE', 'agy': 'AGY_STATUS',
          'gw-agent': 'GATEWAY_USAGE'}
_CONDITIONS = frozenset((_m.QUOTA_EXHAUSTED, _m.RATE_LIMITED))


def _digest(fields):
    return hashlib.sha256(json.dumps(
        fields, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def _auth_hold_window():
    """#3840 v93 F2: hold freshness within the store's maximum age, set here."""
    from .task_store import WORKER_AVAILABILITY_MAX_AGE_DAYS
    return min(_m.MAX_RESET_WINDOW, timedelta(days=WORKER_AVAILABILITY_MAX_AGE_DAYS))


def _entry(view, worker, layer=None):
    try:
        return view[worker][layer or _m.QUOTA_LAYER]
    except Exception:
        return None


def live_auth_hold(store, worker):
    """Whether either layer holds an auth hold; a failing reader is a hold."""
    reader = getattr(store, 'get_worker_observations', None)
    if worker not in AUTH_HOLD_WORKERS or not callable(reader):
        return False
    try:
        return view_auth_held(reader(), worker, _m.QUOTA_LAYER)
    except Exception:
        return True


_GUARD_READS = 3


def _guarded_write(store, entry, observation):
    """One write guarded by the entry read (expected=); whether it wrote."""
    for expected in guard_expectations(entry):
        try:
            store.record_worker_observation(expected=expected, **observation)
            return True
        except LLMToolError as exc:
            if not _availability_changed(exc):
                raise
    return False


def _write_unless_auth_hold(store, worker, observation):
    """#3840 v93 F1: the hold check and the write are one guarded write
    (expected=) over an existing quota entry. The store's expected= cannot
    guard an absent entry. There the hold check reads the marker too: an auth
    refusal commits its marker before its quota copy (v92 F1), so a hold this
    read missed is still held by that marker at every later gate read, and a
    quota copy this write replaced is put back (v91 F1). Whether it wrote."""
    reader = getattr(store, 'get_worker_observations', None)
    if not callable(reader):
        store.record_worker_observation(**observation)
        return True
    for _attempt in range(_GUARD_READS):
        try:
            view = reader()
        except Exception:
            return False
        entry = _entry(view, worker)
        if type(entry) is not dict or view_auth_held(view, worker, _m.QUOTA_LAYER):
            return False
        if entry.get('observed_at') is not None:
            if _guarded_write(store, entry, observation):
                return True
            continue
        store.record_worker_observation(**observation)
        try:
            copy = raced_hold_copy(reader(), worker, _m.QUOTA_LAYER, observation)
            if copy is not None:
                _guarded_write(store, *copy)
        except Exception:
            pass  # the marker alone still holds the gate
        return True
    return False


_ROUTE_CODES = {
    'claude': {'CLAUDE_QUOTA_EXHAUSTED': _m.QUOTA_EXHAUSTED,
               'CLAUDE_AUTH_REFUSED': _m.QUOTA_EXHAUSTED},
    'agy': {'AGY_QUOTA_EXHAUSTED': _m.QUOTA_EXHAUSTED},
    'gw-agent': {'DEVELOPER_GW_AGENT_QUOTA_EXHAUSTED': _m.QUOTA_EXHAUSTED,
                 'DEVELOPER_GW_AGENT_QUOTA_EXHAUSTED_HTTP_429': _m.QUOTA_EXHAUSTED},
    'opencode': {'OPENCODE_FREE_LIMIT': _m.QUOTA_EXHAUSTED,
                 'OPENCODE_RATE_LIMITED': _m.RATE_LIMITED},
}
# Legacy proof (no provider_evidence): CLI_REPORTED usage with tokens > 0.
_LEGACY_USAGE_ROUTES = frozenset(('claude', 'opencode', 'gw-agent'))
_TOKEN_FIELDS = ('total_tokens', 'prompt_tokens', 'completion_tokens',
                 'input_tokens', 'output_tokens')

_REVIEWER_QUOTA_WORKERS = frozenset(('claude-reviewer', 'codex-reviewer'))
_SLUG_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$')
_OWNER_RECOVERY_MARKER = '<!-- activity: type=pm_progress actor=PM target=Owner status=ANSWERED -->'


def _tokens_reported(usage):
    return type(usage) is dict and any(
        type(usage.get(field)) is int and usage[field] > 0 for field in _m._TOKEN_FIELDS)


def classify(record):
    """Return AVAILABLE, QUOTA_EXHAUSTED, RATE_LIMITED or None for one Task record."""
    profile, developer = _m._profile(record)
    if profile not in _m._BASES:
        return None  # codex, company-gw and unknown routes never classify
    execution = developer.get('execution')
    execution = execution if type(execution) is dict else {}
    evidence = execution.get('provider_evidence')
    if (type(evidence) is dict and set(evidence) == {'condition'} and
            type(evidence['condition']) is str and evidence['condition'] in _m._CONDITIONS):
        return evidence['condition']
    code = developer.get('error_code')
    if type(code) is str and code in _m._ROUTE_CODES[profile]:
        return _m._ROUTE_CODES[profile][code]
    if 'provider_evidence' in execution:
        if (type(evidence) is dict and set(evidence) == {'basis', 'accepted'} and
                evidence['accepted'] is True and evidence['basis'] == _m._BASES[profile]):
            return _m.AVAILABLE
        return None
    if (profile in _m._LEGACY_USAGE_ROUTES and
            execution.get('usage_source') == 'CLI_REPORTED' and
            _m._tokens_reported(developer.get('usage'))):
        return _m.AVAILABLE
    return None


def observe(store, record, *, now=None, reset_at=None):
    """Record one outcome as quota and route observations (#2622, #3840)."""
    worker = _m.worker_key(record)
    result = _m.classify(record)
    if worker is None or worker in _m.NO_WRITE_WORKERS:
        return None
    observed = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
        microsecond=0)
    if result is not None:
        status = 'PASS' if result == _m.AVAILABLE else 'FAIL'
        reset = _m._reset_time(reset_at, observed) if status == 'FAIL' else None
        developer = record['developer']
        code = developer.get('error_code')
        auth_hold = (status == 'FAIL' and type(code) is str and code in AUTH_HOLD_CODES
                     and worker in AUTH_HOLD_WORKERS)
        if auth_hold:
            reset = observed + _auth_hold_window()
            digest = auth_hold_digest(worker)
        else:
            digest = _digest({'task_id': record.get('task_id'), 'worker_key': worker,
                              'assignment_id': developer.get('assignment_id'),
                              'result': result})
        fresh_until = reset if reset is not None else observed + _m.FRESH_FOR
        observation = dict(
            worker_key=worker, layer=_m.QUOTA_LAYER, status=status,
            observed_at=_m._stamp(observed), fresh_until=_m._stamp(fresh_until),
            source='LOCAL_OBSERVATION', evidence_sha256=digest)
        if auth_hold:
            # v92 F1: the marker first. That one store write records the hold
            # in a layer no ordinary observation writes, so from its commit on
            # every gate read is held, whatever an ordinary write that raced it
            # does to the quota layer. The quota-layer copy follows.
            store.record_worker_observation(**dict(observation, layer=AUTH_HOLD_LAYER))
            store.record_worker_observation(**observation)
        elif worker in AUTH_HOLD_WORKERS:
            _write_unless_auth_hold(store, worker, observation)
        else:
            store.record_worker_observation(**observation)
    route_result = _m._observe_route(store, record, worker, observed)
    return result if result is not None else route_result


def observe_reviewer(store, worker, *, task_id=None, reviewer_task=None,
                     reason=None, now=None, reset_at=None):
    """Quota FAIL for an eligible Reviewer on QUOTA_OR_USAGE_LIMIT (#3407, #3826)."""
    if (type(worker) is not str or worker not in _m._REVIEWER_QUOTA_WORKERS or
            worker in _m.NO_WRITE_WORKERS or reason != 'QUOTA_OR_USAGE_LIMIT'):
        return None
    observed = _m._utc_now(now)
    reset = _m._reset_time(reset_at, observed)
    fresh_until = reset if reset is not None else observed + _m.FRESH_FOR
    digest = _digest({'task_id': task_id, 'reviewer_task': reviewer_task,
                      'worker_key': worker, 'result': _m.QUOTA_EXHAUSTED})
    store.record_worker_observation(
        worker_key=worker, layer=_m.QUOTA_LAYER, status='FAIL',
        observed_at=_m._stamp(observed), fresh_until=_m._stamp(fresh_until),
        source='LOCAL_OBSERVATION', evidence_sha256=digest)
    return _m.QUOTA_EXHAUSTED


def _relay_url_re(slug):
    return re.compile(r'https://github\.com/' + re.escape(slug) +
                      r'/issues/([1-9][0-9]*)#issuecomment-([1-9][0-9]*)')


def _parse_strict_utc(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
    if parsed.strftime('%Y-%m-%dT%H:%M:%SZ') != value:
        return None
    return parsed


def record_owner_recovery(store, worker, owner_relay_url, *, now=None, github_get=None):
    """Record an Owner-relayed PASS clearing a quota FAIL (marker: #926/S2)."""
    if worker not in _m.worker_dispatch.WORKERS or worker in _m.NO_WRITE_WORKERS:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_WORKER_INVALID')
    if not isinstance(owner_relay_url, str):
        raise LLMToolError('WORKER_QUOTA_RECOVERY_REF_INVALID')
    try:
        from . import task_completion
        slug = task_completion._trusted_slug()
    except Exception:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_REF_INVALID') from None
    if not isinstance(slug, str) or not _m._SLUG_RE.match(slug):
        raise LLMToolError('WORKER_QUOTA_RECOVERY_REF_INVALID')
    match = _m._relay_url_re(slug).fullmatch(owner_relay_url)
    if match is None:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_REF_INVALID')
    issue_number = match.group(1)
    comment_id = match.group(2)

    observations = store.get_worker_observations()
    if worker not in observations:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_WORKER_INVALID')
    before = observations[worker][_m.QUOTA_LAYER]
    # #3840: an aged-out auth hold or its marker still holds (v93 F2, v91 F1).
    marker = auth_hold_marker(observations, worker)
    held = before.get('status') == 'FAIL' or _is_auth_hold(before, worker)
    if not held and marker is None:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_NO_FAIL')

    if github_get is None:
        from . import task_completion
        github_get = task_completion._github_get
    try:
        comment = github_get(f'issues/comments/{comment_id}')
    except Exception:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_UNAVAILABLE') from None
    if not isinstance(comment, dict) or any(
            not isinstance(comment.get(field), str)
            for field in ('body', 'html_url', 'issue_url', 'created_at', 'updated_at')):
        raise LLMToolError('WORKER_QUOTA_RECOVERY_UNAVAILABLE')
    if (comment['html_url'] != owner_relay_url or comment['issue_url'] !=
            'https://api.github.com/repos/' + slug + '/issues/' + issue_number):
        raise LLMToolError('WORKER_QUOTA_RECOVERY_REF_INVALID')
    if _m._OWNER_RECOVERY_MARKER not in comment['body'].splitlines():
        raise LLMToolError('WORKER_QUOTA_RECOVERY_MARKER')
    worker_pattern = r'(?<![A-Za-z0-9_-])' + re.escape(worker) + r'(?![A-Za-z0-9_-])'
    if not re.search(worker_pattern, comment['body']):
        raise LLMToolError('WORKER_QUOTA_RECOVERY_WORKER_MISSING')
    created_at_dt = _m._parse_strict_utc(comment['created_at'])
    if created_at_dt is None or _m._parse_strict_utc(comment['updated_at']) is None:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_UNAVAILABLE')
    if comment['updated_at'] != comment['created_at']:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_EDITED')
    failed = [_m._parse_strict_utc(item.get('observed_at')) for item in
              ([before] if held else []) + ([marker] if marker is not None else [])]
    if None in failed or created_at_dt <= max(failed):
        raise LLMToolError('WORKER_QUOTA_RECOVERY_STALE')

    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
        microsecond=0)
    evidence_sha256 = hashlib.sha256(owner_relay_url.encode('utf-8')).hexdigest()
    fields = dict(status='PASS', observed_at=_m._stamp(current_time),
                  fresh_until=_m._stamp(current_time + _m.FRESH_FOR),
                  source='AUTHORIZED_OPERATION', evidence_sha256=evidence_sha256)
    writes = [(dict(before, status='FAIL') if held else before, _m.QUOTA_LAYER)]
    if marker is not None:  # v91 F1: cleared last, so it holds the gate till then
        writes.append((dict(marker, status='FAIL'), AUTH_HOLD_LAYER))
    for entry, layer in writes:
        if not _guarded_write(store, entry, dict(fields, worker_key=worker, layer=layer)):
            raise LLMToolError('WORKER_QUOTA_RECOVERY_CHANGED')
    after = store.get_worker_observations()[worker][_m.QUOTA_LAYER]
    return {'worker': worker, 'owner_relay_url': owner_relay_url,
            'evidence_sha256': evidence_sha256, 'before': before, 'after': after}


def _fresh_availability(store, worker):
    """(paused, quota_fail) from one read; an unreadable view never refuses."""
    if type(worker) is not str or worker in _m.NO_WRITE_WORKERS:
        return False, False
    reader = getattr(store, 'get_worker_observations', None)
    if not callable(reader):
        return False, False
    try:
        view = reader()
    except Exception:
        return False, False
    paused = False
    route_worker = {'opencode': 'opencode-developer'}.get(worker, worker)
    if route_worker in _m.ROUTE_PAUSE_WORKERS:
        entry = _entry(view, route_worker, _m.ROUTE_FAILURE_LAYER)
        paused = bool(_m._route_pause_count(
            route_worker, entry if type(entry) is dict else None))
    # #3840: an auth hold in either layer stays a FAIL after it ages out.
    quota_fail = view_auth_held(view, worker, _m.QUOTA_LAYER)
    try:
        quota_fail = quota_fail or view[worker][_m.QUOTA_LAYER]['status'] == 'FAIL'
    except Exception:
        pass
    return paused, quota_fail


def fresh_quota_fail(store, worker):
    """Whether the quota layer holds a fresh FAIL; a paused route raises (#2622)."""
    paused, quota_fail = _m._fresh_availability(store, worker)
    if paused:
        error = LLMToolError(_m.route_pause_message(worker))
        error.route_pause_code = _m.ROUTE_PAUSE_REFUSAL_CODE
        error.route_pause_resume_step = _m.route_pause_resume_step(worker)
        raise error from None
    return quota_fail


def quota_hold_until(store, worker):
    """The stored ``fresh_until`` (UTC Z) of a fresh quota FAIL, else None."""
    if type(worker) is not str or worker in _m.NO_WRITE_WORKERS:
        return None
    reader = getattr(store, 'get_worker_observations', None)
    if not callable(reader):
        return None
    try:
        view = reader()
        entry = view[worker][_m.QUOTA_LAYER]
    except Exception:
        return None
    if type(entry) is not dict or entry.get('status') != 'FAIL':
        return None
    fresh_until = entry.get('fresh_until')
    return fresh_until if _m._parse_strict_utc(fresh_until) is not None else None


def quota_refusal(store, worker, *, owner_assignment_ref=None, policy_task_id=None):
    """REFUSAL_CODE on a quota FAIL, a pause message on a pause, else None."""
    paused, quota_fail = _m._fresh_availability(store, worker)
    if not paused and not quota_fail:
        return None
    decision = _m.worker_dispatch.evaluate(worker, owner_assignment_ref, policy_task_id)
    if not decision.allowed:
        return None
    return _m.route_pause_message(worker) if paused else _m.REFUSAL_CODE

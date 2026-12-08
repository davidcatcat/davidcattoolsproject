"""#1816 part 2: quota-layer classification, observation, recovery and gates."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from . import worker_availability as _m
from .errors import LLMToolError

_BASES = {'claude': 'CLI_USAGE', 'opencode': 'STEP_USAGE', 'agy': 'AGY_STATUS',
          'gw-agent': 'GATEWAY_USAGE'}
_CONDITIONS = frozenset((_m.QUOTA_EXHAUSTED, _m.RATE_LIMITED))
# Exact codes each route stores; no prefix or suffix matching.
# #3840: a Claude login refusal is a FAIL held until record_owner_recovery,
# also after its stored freshness (_auth_hold_window) ages out (v93 F2).
AUTH_HOLD_CODES = frozenset(('CLAUDE_AUTH_REFUSED',))
AUTH_HOLD_WORKERS = frozenset(('claude-developer',))


def _digest(fields):
    return hashlib.sha256(json.dumps(
        fields, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def auth_hold_digest(worker):
    """#3840: fixed digest marking an auth-hold FAIL (no Task text)."""
    return _digest({'hold': 'CLAUDE_AUTH_REFUSED', 'worker_key': worker})


def _auth_hold_window():
    """#3840 v93 F2: the hold's stored freshness, computed here within the
    TaskStore maximum observation age (fresh_until - observed_at); the store is
    never relied on to clamp it."""
    from .task_store import WORKER_AVAILABILITY_MAX_AGE_DAYS
    return min(_m.MAX_RESET_WINDOW, timedelta(days=WORKER_AVAILABILITY_MAX_AGE_DAYS))


def _is_auth_hold(entry, worker):
    """Whether one quota-layer view entry is a recorded auth hold.

    #3840 v93 F2: the store view turns an aged-out entry's status into UNKNOWN
    but keeps its observed_at and evidence_sha256. Only an auth refusal FAIL
    ever carries auth_hold_digest(), so an aged-out one still holds; only
    record_owner_recovery (or a newer auth refusal) replaces it.
    """
    return (worker in AUTH_HOLD_WORKERS and type(entry) is dict and
            entry.get('evidence_sha256') == auth_hold_digest(worker) and
            entry.get('status') in ('FAIL', 'UNKNOWN') and
            _m._parse_strict_utc(entry.get('observed_at')) is not None)


def live_auth_hold(store, worker):
    """Whether the quota layer holds an auth hold; a failing reader is a hold."""
    if worker not in AUTH_HOLD_WORKERS:
        return False
    reader = getattr(store, 'get_worker_observations', None)
    if not callable(reader):
        return False
    try:
        view = reader()
    except Exception:
        return True
    try:
        entry = view[worker][_m.QUOTA_LAYER]
    except Exception:
        return False
    return _is_auth_hold(entry, worker)


def _availability_changed(exc):
    return (str(exc) == 'WORKER_AVAILABILITY_CHANGED' or
            getattr(exc, 'task_store_error_code', None) == 'WORKER_AVAILABILITY_CHANGED')


_GUARD_FIELDS = ('status', 'observed_at', 'fresh_until', 'source', 'evidence_sha256')
_GUARD_READS = 3


def _write_unless_auth_hold(store, worker, observation):
    """#3840 v93 F1: write an ordinary quota observation of an auth-hold worker.

    The hold check and the write are one guarded write: the write carries the
    entry just read as the store's ``expected`` condition, so an auth refusal
    recorded after the read makes the store refuse it (WORKER_AVAILABILITY_
    CHANGED) and the next read sees the hold and writes nothing. The view
    reports an aged-out entry's status as UNKNOWN, so for that entry each
    stored status is tried; the other four fields still bind the exact entry.
    A failing reader writes nothing. A store without a reader, or with no
    stored entry, is written as before: the store has no create-if-absent
    condition. Returns whether the observation was written.
    """
    reader = getattr(store, 'get_worker_observations', None)
    if not callable(reader):
        store.record_worker_observation(**observation)
        return True
    for _attempt in range(_GUARD_READS):
        try:
            view = reader()
        except Exception:
            return False
        try:
            entry = view[worker][_m.QUOTA_LAYER]
        except Exception:
            entry = None
        if _is_auth_hold(entry, worker):
            return False
        if type(entry) is not dict or entry.get('observed_at') is None:
            store.record_worker_observation(**observation)
            return True
        status = entry.get('status')
        statuses = (status,) if status != 'UNKNOWN' else ('PASS', 'FAIL', 'UNKNOWN')
        for stored_status in statuses:
            expected = {name: entry.get(name) for name in _GUARD_FIELDS}
            expected['status'] = stored_status
            try:
                store.record_worker_observation(expected=expected, **observation)
                return True
            except LLMToolError as exc:
                if not _availability_changed(exc):
                    raise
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
# Legacy proof (records without provider_evidence): CLI_REPORTED usage with
# tokens > 0, for these routes only. Every legacy AGY record gives None.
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
    """Record one outcome as quota and route observations.

    Returns the quota result (AVAILABLE, QUOTA_EXHAUSTED or RATE_LIMITED), else
    the route outcome ('PAUSE', 'COUNT', 'RESET', 'PAUSED') or None.

    FAIL for QUOTA_EXHAUSTED/RATE_LIMITED, PASS for AVAILABLE, nothing for None.
    fresh_until is reset for a FAIL with a valid provider reset (earlier or
    later than FRESH_FOR, within MAX_RESET_WINDOW), else observed + FRESH_FOR
    (30 min). PASS stays observed + FRESH_FOR. PAUSED codex-developer and
    retired company-gw are never written.

    #3840: a Claude auth refusal FAIL carries auth_hold_digest() and a stored
    freshness of _auth_hold_window(). It holds dispatch until
    record_owner_recovery clears it, also after it ages out (v93 F2). An
    ordinary PASS or FAIL never replaces it: its write is guarded against the
    entry it checked (v93 F1, _write_unless_auth_hold).

    #2622: AGY and OpenCode also record their route-failure streak. A result
    that reached the route resets it; route-level failures increment it and
    pause at route_failure_pause_after. A pause is never cleared here.
    """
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
            digest = _digest({
                'task_id': record.get('task_id'),
                'assignment_id': developer.get('assignment_id'),
                'worker_key': worker, 'result': result,
            })
        fresh_until = reset if reset is not None else observed + _m.FRESH_FOR
        observation = dict(
            worker_key=worker, layer=_m.QUOTA_LAYER, status=status,
            observed_at=_m._stamp(observed), fresh_until=_m._stamp(fresh_until),
            source='LOCAL_OBSERVATION', evidence_sha256=digest)
        if auth_hold or worker not in AUTH_HOLD_WORKERS:
            store.record_worker_observation(**observation)
        else:
            _write_unless_auth_hold(store, worker, observation)
    route_result = _m._observe_route(store, record, worker, observed)
    return result if result is not None else route_result


def observe_reviewer(store, worker, *, task_id=None, reviewer_task=None,
                     reason=None, now=None, reset_at=None):
    """Record a quota-layer FAIL for an eligible Reviewer (#3407, #3826).

    Only for ``reason == 'QUOTA_OR_USAGE_LIMIT'``. Never stores CLI text.
    """
    if (type(worker) is not str or worker not in _m._REVIEWER_QUOTA_WORKERS or
            worker in _m.NO_WRITE_WORKERS or reason != 'QUOTA_OR_USAGE_LIMIT'):
        return None
    observed = _m._utc_now(now)
    reset = _m._reset_time(reset_at, observed)
    fresh_until = reset if reset is not None else observed + _m.FRESH_FOR
    digest = _digest({
        'task_id': task_id,
        'reviewer_task': reviewer_task,
        'worker_key': worker,
        'result': _m.QUOTA_EXHAUSTED,
    })
    store.record_worker_observation(
        worker_key=worker, layer=_m.QUOTA_LAYER, status='FAIL',
        observed_at=_m._stamp(observed), fresh_until=_m._stamp(fresh_until),
        source='LOCAL_OBSERVATION', evidence_sha256=digest)
    return _m.QUOTA_EXHAUSTED


def _relay_url_re(slug):
    return re.compile(
        r'https://github\.com/' + re.escape(slug) + r'/issues/([1-9][0-9]*)#issuecomment-([1-9][0-9]*)'
    )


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
    """Record an Owner recovery observation clearing a worker quota refusal.

    Records an AUTHORIZED_OPERATION PASS in the quota layer, verified against
    an Owner relay comment URL. Never touches worker-dispatch.json or PAUSED.
    The marker check is an accident guard, not proof of authorship (#926/S2).
    """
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
    # #3840 v93 F2: an aged-out auth hold reads UNKNOWN but is stored as FAIL
    # and still holds; it is recovered against its stored status.
    held = _is_auth_hold(before, worker)
    if before.get('status') != 'FAIL' and not held:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_NO_FAIL')
    expected = dict(before, status='FAIL') if held else before

    if github_get is None:
        from . import task_completion
        github_get = task_completion._github_get

    try:
        comment = github_get(f'issues/comments/{comment_id}')
    except Exception:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_UNAVAILABLE') from None

    if not isinstance(comment, dict):
        raise LLMToolError('WORKER_QUOTA_RECOVERY_UNAVAILABLE')

    for field in ('body', 'html_url', 'issue_url', 'created_at', 'updated_at'):
        if not isinstance(comment.get(field), str):
            raise LLMToolError('WORKER_QUOTA_RECOVERY_UNAVAILABLE')

    if comment['html_url'] != owner_relay_url:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_REF_INVALID')

    if comment['issue_url'] != 'https://api.github.com/repos/' + slug + '/issues/' + issue_number:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_REF_INVALID')

    if _m._OWNER_RECOVERY_MARKER not in comment['body'].splitlines():
        raise LLMToolError('WORKER_QUOTA_RECOVERY_MARKER')

    worker_pattern = r'(?<![A-Za-z0-9_-])' + re.escape(worker) + r'(?![A-Za-z0-9_-])'
    if not re.search(worker_pattern, comment['body']):
        raise LLMToolError('WORKER_QUOTA_RECOVERY_WORKER_MISSING')

    created_at_dt = _m._parse_strict_utc(comment['created_at'])
    updated_at_dt = _m._parse_strict_utc(comment['updated_at'])
    if created_at_dt is None or updated_at_dt is None:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_UNAVAILABLE')

    if comment['updated_at'] != comment['created_at']:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_EDITED')

    fail_observed_dt = _m._parse_strict_utc(before.get('observed_at'))
    if fail_observed_dt is None or created_at_dt <= fail_observed_dt:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_STALE')

    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
        microsecond=0)
    evidence_sha256 = hashlib.sha256(owner_relay_url.encode('utf-8')).hexdigest()
    try:
        store.record_worker_observation(
            worker_key=worker, layer=_m.QUOTA_LAYER, status='PASS',
            observed_at=_m._stamp(current_time),
            fresh_until=_m._stamp(current_time + _m.FRESH_FOR),
            source='AUTHORIZED_OPERATION', evidence_sha256=evidence_sha256,
            expected=expected)
    except LLMToolError as exc:
        if _availability_changed(exc):
            raise LLMToolError('WORKER_QUOTA_RECOVERY_CHANGED') from None
        raise
    after = store.get_worker_observations()[worker][_m.QUOTA_LAYER]
    return {
        'worker': worker,
        'owner_relay_url': owner_relay_url,
        'evidence_sha256': evidence_sha256,
        'before': before,
        'after': after,
    }


def _fresh_availability(store, worker):
    """One read of the route and quota layers: (paused, quota_fail).

    A missing or unreadable reader is (False, False); it never refuses.
    """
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
        try:
            entry = view[route_worker][_m.ROUTE_FAILURE_LAYER]
        except Exception:
            entry = None
        paused = bool(_m._route_pause_count(
            route_worker, entry if type(entry) is dict else None))
    try:
        entry = view[worker][_m.QUOTA_LAYER]
        # #3840 v93 F2: an auth hold stays a FAIL after it ages out.
        quota_fail = entry['status'] == 'FAIL' or _is_auth_hold(entry, worker)
    except Exception:
        quota_fail = False
    return paused, quota_fail


def fresh_quota_fail(store, worker):
    """Whether the worker's quota layer holds a fresh FAIL; refuses a paused route.

    Unreadable observations never refuse. #2622: a paused AGY or OpenCode
    route raises, so the message names the PM resume step.
    """
    paused, quota_fail = _m._fresh_availability(store, worker)
    if paused:
        error = LLMToolError(_m.route_pause_message(worker))
        error.route_pause_code = _m.ROUTE_PAUSE_REFUSAL_CODE
        error.route_pause_resume_step = _m.route_pause_resume_step(worker)
        raise error from None
    return quota_fail


def quota_hold_until(store, worker):
    """Return when a fresh quota FAIL hold ends (UTC Z timestamp), else None.

    Reads only the stored quota observation's ``fresh_until`` field and reports
    nothing about whether the end time was stated by the provider.
    """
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
    """REFUSAL_CODE on a fresh quota FAIL, a pause refusal message on a pause.

    None when the Owner policy refuses the worker, so the route's own Owner
    refusal is reported. The pause message starts with
    ROUTE_PAUSE_REFUSAL_CODE and names the resume command.
    """
    paused, quota_fail = _m._fresh_availability(store, worker)
    if not paused and not quota_fail:
        return None
    decision = _m.worker_dispatch.evaluate(worker, owner_assignment_ref, policy_task_id)
    if not decision.allowed:
        return None
    return _m.route_pause_message(worker) if paused else _m.REFUSAL_CODE

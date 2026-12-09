"""#1816 part 2: quota-layer classification, observation, recovery and gates.

Holds the quota classification constants and `classify()`, `observe()`,
`observe_reviewer()`, `record_owner_recovery()`, `_fresh_availability()`,
`fresh_quota_fail()`, and `quota_refusal()` from `worker_availability.py`.

#3840: a Claude Developer run the CLI refused for authentication
(CLAUDE_AUTH_REFUSED, API error status 401 or 403) holds claude-developer out
of dispatch until a recovery is recorded with `worker-quota-recovered`:

- The hold is a quota-layer FAIL whose evidence digest is the fixed
  AUTH_HOLD_EVIDENCE_SHA256. It is read by that digest, never by its status or
  freshness, so it does not lapse when the stored observation ages out. Its
  fresh_until is computed here as observed + MAX_RESET_WINDOW, the store's
  maximum observation age.
- An ordinary claude-developer quota observation never replaces a hold: its
  write is one guarded write (``expected`` = the entry it read, or
  ``create_only`` when none), so a hold recorded between its read and its
  write makes the store refuse it.
- If the hold write itself fails after the Task was marked refused, the
  stored Task is enough: a Claude Developer record with the auth code holds
  the worker until a recovery observation (authentication layer, written only
  by the recovery) was recorded strictly after that Developer started.
- Nothing from the provider reply is stored; the hold carries fixed values.
"""

from datetime import datetime, timezone
import hashlib
import json
import re

from . import worker_availability as _m
from .errors import LLMToolError

AUTH_REFUSAL_CODE = 'CLAUDE_AUTH_REFUSED'
AUTH_HOLD_WORKER = 'claude-developer'
# The fixed evidence digest of an auth hold (no Task, account or reply data).
AUTH_HOLD_EVIDENCE_SHA256 = hashlib.sha256(
    b'llmtool #3840 claude-developer authentication refusal hold').hexdigest()
# Written only by record_owner_recovery when it clears an auth hold; no
# ordinary observation writes this worker and layer.
AUTH_RECOVERY_LAYER = 'authentication'
_OBSERVATION_COMPARE_FIELDS = ('status', 'observed_at', 'fresh_until', 'source',
                               'evidence_sha256')
_STORED_STATUSES = ('PASS', 'FAIL', 'UNKNOWN')

_BASES = {'claude': 'CLI_USAGE', 'opencode': 'STEP_USAGE', 'agy': 'AGY_STATUS',
          'gw-agent': 'GATEWAY_USAGE'}
_CONDITIONS = frozenset((_m.QUOTA_EXHAUSTED, _m.RATE_LIMITED))
# Exact codes each route stores; no prefix or suffix matching.
_ROUTE_CODES = {
    'claude': {'CLAUDE_QUOTA_EXHAUSTED': _m.QUOTA_EXHAUSTED},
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

    #2622: AGY and OpenCode also record their route-failure streak. A result
    that reached the route resets it; route-level failures increment it and
    pause at route_failure_pause_after. A pause is never cleared here.

    #3840: a Claude Developer record with CLAUDE_AUTH_REFUSED writes the auth
    hold and returns that code. Any other claude-developer quota observation
    is one guarded write that never replaces a hold (see the module docstring).
    """
    worker = _m.worker_key(record)
    result = _m.classify(record)
    if worker is None or worker in _m.NO_WRITE_WORKERS:
        return None
    observed = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
        microsecond=0)
    if worker == AUTH_HOLD_WORKER and is_auth_refusal_record(record):
        record_auth_hold(store, now=observed)
        _m._observe_route(store, record, worker, observed)
        return AUTH_REFUSAL_CODE
    if result is not None:
        status = 'PASS' if result == _m.AVAILABLE else 'FAIL'
        reset = _m._reset_time(reset_at, observed) if status == 'FAIL' else None
        fresh_until = reset if reset is not None else observed + _m.FRESH_FOR
        developer = record['developer']
        digest = hashlib.sha256(json.dumps({
            'task_id': record.get('task_id'),
            'assignment_id': developer.get('assignment_id'),
            'worker_key': worker, 'result': result,
        }, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
        fields = dict(
            worker_key=worker, layer=_m.QUOTA_LAYER, status=status,
            observed_at=_m._stamp(observed), fresh_until=_m._stamp(fresh_until),
            source='LOCAL_OBSERVATION', evidence_sha256=digest)
        if worker == AUTH_HOLD_WORKER:
            _guarded_ordinary_write(store, worker, fields)
        else:
            store.record_worker_observation(**fields)
    route_result = _m._observe_route(store, record, worker, observed)
    return result if result is not None else route_result


def _implements(store, name):
    """Whether the store's class defines ``name``; never consults the instance."""
    try:
        return callable(getattr(type(store), name, None))
    except Exception:
        return False


def _availability_changed(exc):
    return (str(exc) == 'WORKER_AVAILABILITY_CHANGED' or
            getattr(exc, 'task_store_error_code', None) == 'WORKER_AVAILABILITY_CHANGED')


def is_auth_refusal_record(record):
    """True for a Task whose Claude Developer the CLI refused for authentication."""
    developer = record.get('developer') if type(record) is dict else None
    return (type(developer) is dict and developer.get('provider_profile') == 'claude' and
            developer.get('error_code') == AUTH_REFUSAL_CODE)


def is_auth_hold(entry):
    """True for a stored auth hold, whatever its status or freshness reads now."""
    return (type(entry) is dict and entry.get('source') == 'LOCAL_OBSERVATION' and
            entry.get('evidence_sha256') == AUTH_HOLD_EVIDENCE_SHA256)


def record_auth_hold(store, *, now=None):
    """Write the claude-developer auth hold (quota-layer FAIL, fixed evidence).

    The hold replaces any quota entry. fresh_until is computed here within
    the store's maximum observation age; the hold is read by its evidence
    digest, so it never lapses when that time passes. A write failure is
    raised; the stored Task record still holds the worker (auth_hold_active).
    """
    observed = _m._utc_now(now)
    return store.record_worker_observation(
        worker_key=AUTH_HOLD_WORKER, layer=_m.QUOTA_LAYER, status='FAIL',
        observed_at=_m._stamp(observed),
        fresh_until=_m._stamp(observed + _m.MAX_RESET_WINDOW),
        source='LOCAL_OBSERVATION', evidence_sha256=AUTH_HOLD_EVIDENCE_SHA256)


def _write_over(store, current, fields):
    """One guarded write that replaces exactly the entry ``current`` read from the view.

    No entry: ``create_only``. Otherwise ``expected`` is ``current``. The view
    shows an expired entry as UNKNOWN, so its stored status is tried in turn
    (an auth hold is always stored FAIL); every other compared field must
    still match, so a different entry, a hold included, is never replaced.
    """
    if type(current) is not dict or current.get('observed_at') is None:
        return store.record_worker_observation(create_only=True, **fields)
    if current.get('status') != 'UNKNOWN':
        statuses = (current.get('status'),)
    elif is_auth_hold(current):
        statuses = ('FAIL',)
    else:
        statuses = _STORED_STATUSES
    for index, status in enumerate(statuses):
        expected = {name: current.get(name) for name in _OBSERVATION_COMPARE_FIELDS}
        expected['status'] = status
        try:
            return store.record_worker_observation(expected=expected, **fields)
        except LLMToolError as exc:
            if not _availability_changed(exc) or index == len(statuses) - 1:
                raise
    return None


def _guarded_ordinary_write(store, worker, fields):
    """#3840 F1: an ordinary claude-developer quota observation that never replaces a hold.

    The hold check and the write are one guarded write (_write_over): a hold
    recorded after the read makes the store refuse the write, and the
    ordinary observation is dropped (observations are evidence only). A store
    without an observation reader has no hold to read and is written as before.
    """
    if not _implements(store, 'get_worker_observations'):
        store.record_worker_observation(**fields)
        return
    current = store.get_worker_observations()[worker][_m.QUOTA_LAYER]
    if is_auth_hold(current):
        return
    try:
        _write_over(store, current, fields)
    except LLMToolError as exc:
        if not _availability_changed(exc):
            raise


def _auth_recovery_time(view):
    """When the last auth recovery was recorded (UTC datetime), else None."""
    try:
        entry = view[AUTH_HOLD_WORKER][AUTH_RECOVERY_LAYER]
    except Exception:
        return None
    if type(entry) is not dict or entry.get('source') != 'AUTHORIZED_OPERATION':
        return None
    return _m._parse_strict_utc(entry.get('observed_at'))


def unresolved_auth_refusals(store, view):
    """Start times of stored Claude auth refusals that no recovery covers.

    #3840 (PR 3911 v92 F1, PR 3918 F1): this is what holds the worker when the
    hold write failed. A recovery covers a refusal only when it was recorded
    strictly after that Developer started (its created_at), so a recovery from
    before the start, or from the same second, never covers it. A start time
    that cannot be read is listed as None and is never covered. Returns None
    when the Tasks cannot be listed (the caller fails closed); a store whose
    class lists no Tasks has none.
    """
    if not _implements(store, 'task_ids'):
        return []
    try:
        task_ids = list(store.task_ids())
    except Exception:
        return None
    recovered = None if view is None else _auth_recovery_time(view)
    unresolved = []
    for task_id in task_ids:
        try:
            record = store.get(task_id)
        except Exception:
            continue
        if not is_auth_refusal_record(record):
            continue
        started = _m._parse_strict_utc(record['developer'].get('created_at'))
        if started is None or recovered is None or recovered <= started:
            unresolved.append(started)
    return unresolved


def auth_hold_active(store, view):
    """True while claude-developer is held for an auth refusal (#3840).

    ``view`` is the observation view the gate read, or None when it could not
    be read. A stored hold refuses whatever its status or age; otherwise an
    uncovered auth refusal in a stored Task refuses, and so does a Task list
    that cannot be read.
    """
    try:
        entry = view[AUTH_HOLD_WORKER][_m.QUOTA_LAYER] if view is not None else None
    except Exception:
        entry = None
    if is_auth_hold(entry):
        return True
    unresolved = unresolved_auth_refusals(store, view)
    return unresolved is None or bool(unresolved)


def observe_reviewer(store, worker, *, task_id=None, reviewer_task=None,
                     reason=None, now=None, reset_at=None):
    """Record one formal Reviewer quota observation (#3407, #3826).

    Writes a FAIL observation in the quota layer only when ``worker`` is an
    eligible reviewer worker and ``reason == 'QUOTA_OR_USAGE_LIMIT'``, so the
    existing 30-minute quota block (``fresh_quota_fail`` / ``quota_refusal``)
    applies to the next reviewer choice. Never stores CLI text.
    """
    if (type(worker) is not str or worker not in _m._REVIEWER_QUOTA_WORKERS or
            worker in _m.NO_WRITE_WORKERS or reason != 'QUOTA_OR_USAGE_LIMIT'):
        return None
    observed = _m._utc_now(now)
    reset = _m._reset_time(reset_at, observed)
    fresh_until = reset if reset is not None else observed + _m.FRESH_FOR
    digest = hashlib.sha256(json.dumps({
        'task_id': task_id,
        'reviewer_task': reviewer_task,
        'worker_key': worker,
        'result': _m.QUOTA_EXHAUSTED,
    }, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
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

    Clears a fresh quota FAIL by recording an AUTHORIZED_OPERATION PASS in the
    TaskStore quota layer, verified against an Owner relay comment URL.
    Observations are evidence only: this never reads or writes
    worker-dispatch.json and never overrides PAUSED. All agents share the same
    GitHub login (#926/S2), so the marker check is an accident guard, not proof
    of Owner authorship.

    #3840: for claude-developer it also clears an auth hold (stored, aged out,
    or only in a refused Task record): the quota PASS is one guarded write
    over the entry read, and an authentication-layer recovery record lets the
    refused Tasks it postdates stop holding the worker.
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
    # #3840: a claude-developer auth hold is recovered here too, also once the
    # stored hold has aged out or when only the refused Task records it.
    auth_held, auth_starts = False, []
    if worker == AUTH_HOLD_WORKER:
        unresolved = unresolved_auth_refusals(store, observations)
        if unresolved is None:
            if before.get('status') != 'FAIL' and not is_auth_hold(before):
                raise LLMToolError('WORKER_QUOTA_RECOVERY_UNAVAILABLE')
            unresolved = []
        auth_starts = unresolved
        auth_held = is_auth_hold(before) or bool(unresolved)
    if before.get('status') != 'FAIL' and not auth_held:
        raise LLMToolError('WORKER_QUOTA_RECOVERY_NO_FAIL')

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

    if not auth_held:
        fail_observed_dt = _m._parse_strict_utc(before.get('observed_at'))
        if fail_observed_dt is None or created_at_dt <= fail_observed_dt:
            raise LLMToolError('WORKER_QUOTA_RECOVERY_STALE')
    else:
        # #3840: the relay must be later than the hold (or quota FAIL) it
        # clears and than every refused start it covers.
        thresholds = [start for start in auth_starts if start is not None]
        if before.get('status') == 'FAIL' or is_auth_hold(before):
            fail_observed_dt = _m._parse_strict_utc(before.get('observed_at'))
            if fail_observed_dt is None:
                raise LLMToolError('WORKER_QUOTA_RECOVERY_STALE')
            thresholds.append(fail_observed_dt)
        if not thresholds or any(created_at_dt <= point for point in thresholds):
            raise LLMToolError('WORKER_QUOTA_RECOVERY_STALE')

    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
        microsecond=0)
    evidence_sha256 = hashlib.sha256(owner_relay_url.encode('utf-8')).hexdigest()
    fields = dict(
        worker_key=worker, layer=_m.QUOTA_LAYER, status='PASS',
        observed_at=_m._stamp(current_time),
        fresh_until=_m._stamp(current_time + _m.FRESH_FOR),
        source='AUTHORIZED_OPERATION', evidence_sha256=evidence_sha256)
    try:
        if auth_held:
            _write_over(store, before, fields)
        else:
            store.record_worker_observation(expected=before, **fields)
    except LLMToolError as exc:
        if _availability_changed(exc):
            raise LLMToolError('WORKER_QUOTA_RECOVERY_CHANGED') from None
        raise
    if auth_held:
        # #3840: the recovery record the Task-record hold reads. Written after
        # the quota PASS; if it fails, a refused Task still holds the worker
        # (fail closed) and the recovery can be recorded again.
        store.record_worker_observation(
            worker_key=worker, layer=AUTH_RECOVERY_LAYER, status='PASS',
            observed_at=_m._stamp(current_time),
            fresh_until=_m._stamp(current_time + _m.MAX_RESET_WINDOW),
            source='AUTHORIZED_OPERATION', evidence_sha256=evidence_sha256)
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
    #3840: for claude-developer an auth hold (auth_hold_active) reads as a
    quota FAIL, also when the hold has aged out or the reader cannot be read.
    """
    if type(worker) is not str or worker in _m.NO_WRITE_WORKERS:
        return False, False
    auth_worker = worker == AUTH_HOLD_WORKER
    reader = getattr(store, 'get_worker_observations', None)
    if not callable(reader):
        return False, auth_worker and auth_hold_active(store, None)
    try:
        view = reader()
    except Exception:
        return False, auth_worker and auth_hold_active(store, None)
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
        quota_fail = view[worker][_m.QUOTA_LAYER]['status'] == 'FAIL'
    except Exception:
        quota_fail = False
    if auth_worker and not quota_fail:
        quota_fail = auth_hold_active(store, view)
    return paused, quota_fail


def fresh_quota_fail(store, worker):
    """Whether the worker's quota layer holds a fresh FAIL; refuses a paused route.

    Expired, absent or unreadable observations read UNKNOWN and never refuse;
    a store without the observation reader has none. #2622: a paused AGY or
    OpenCode route is refused here too, because this is the delegate gate's
    read of the worker availability record. The refusal is raised (not returned)
    so the message can name the explicit PM resume step. One read serves both
    layers.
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

    Owner policy comes first: when the Owner policy refuses the worker this
    returns None, so the route's own Owner refusal is the one reported. The
    pause case returns the message (it starts with ROUTE_PAUSE_REFUSAL_CODE and
    names the resume command), so the delegate and reassign gates that raise
    the returned value carry the code and the resume step.
    """
    paused, quota_fail = _m._fresh_availability(store, worker)
    if not paused and not quota_fail:
        return None
    decision = _m.worker_dispatch.evaluate(worker, owner_assignment_ref, policy_task_id)
    if not decision.allowed:
        return None
    return _m.route_pause_message(worker) if paused else _m.REFUSAL_CODE

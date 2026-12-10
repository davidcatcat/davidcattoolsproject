"""#2622: AGY and OpenCode Developer route-failure layer for worker_availability.

Holds the route-failure constants, classification (`route_failure`), policy
limit lookup (`route_pause_after`), pause/resume message helpers, observation
readers/writers, streak update (`_observe_route`), and explicit PM resume
(`resume_route`).
"""

from datetime import datetime, timezone
import hashlib

from . import worker_availability as _m
from .errors import LLMToolError

# #2622: the two Developer routes that pause after consecutive route failures.
# The keys are dispatch worker keys, the same keys the availability record uses.
ROUTE_PAUSE_WORKERS = frozenset(('agy', 'opencode-developer'))
ROUTE_PAUSE_PROFILES = frozenset(('agy', 'opencode'))
ROUTE_FAILURE_LAYER = 'runtime'
ROUTE_PAUSE_REFUSAL_CODE = 'WORKER_ROUTE_PAUSED'
ROUTE_PAUSE_RESUME_COMMAND = 'llmtool worker-route-resume'
ROUTE_FAILURE_COUNT_MAX = 10000
# A route-level failure is a failure of the route itself: CLI exit or startup,
# runtime, home or config, login or authorization, or provider/service
# unavailable. Each route lists only codes that exist on main, with each
# code's source. There is no suffix composition and no fallback word match, so
# a Task-level outcome can never enter the streak by accident.
#   AGY (developer_routes/agy.py): AGY_PROFILE_INVALID (:54), AGY_ENV_INVALID
#        (:69), AGY_CONFIG_INVALID (:85), and AGY_QUOTA_TEXT_UNCONFIRMED, the
#        transient free-text-only quota/rate-limit outcome (#3881).
#        AGY_EXIT_NONZERO (task_store.py:3402) may also be a work error, so it
#        counts only when the record states its exit diagnostic (blocked_reason
#        'exit_code=...').
#   OpenCode (opencode_direct_developer.py unless noted): OPENCODE_AUTH_REQUIRED
#        (:377), OPENCODE_PROVIDER_FAILED (:407 and :1192),
#        OPENCODE_RUNTIME_UNAVAILABLE (:867, :897, :966, :1031),
#        OPENCODE_HOME_UNAVAILABLE (:677), OPENCODE_CONFIG_UNAVAILABLE (:997),
#        OPENCODE_VERSION_UNSUPPORTED (:901), and OPENCODE_RUNTIME_INVALID
#        (opencode_foreground_host.py:384).
# OPENCODE_HOST_TERMINATED does not exist in the read route code, so it is not
# listed or counted. OPENCODE_FREE_LIMIT is quota and never counts.
_ROUTE_FAILURE_CODES = {
    'agy': frozenset((
        'AGY_PROFILE_INVALID', 'AGY_ENV_INVALID', 'AGY_CONFIG_INVALID',
        'AGY_QUOTA_TEXT_UNCONFIRMED', 'AGY_EXIT_NONZERO')),
    'opencode': frozenset((
        'OPENCODE_AUTH_REQUIRED', 'OPENCODE_PROVIDER_FAILED',
        'OPENCODE_RUNTIME_INVALID', 'OPENCODE_RUNTIME_UNAVAILABLE',
        'OPENCODE_HOME_UNAVAILABLE', 'OPENCODE_CONFIG_UNAVAILABLE',
        'OPENCODE_VERSION_UNSUPPORTED')),
}
# Task-level outcomes never count, and neither do the quota-family codes.
# This list is explicit as well and names only codes that exist on main;
# membership here always wins over the failure list above.
_ROUTE_NEVER_COUNT_CODES = frozenset((
    'TOOL_DENIED',
    'AGY_REQUEST_INVALID', 'AGY_OUTPUT_INVALID', 'AGY_QUOTA_EXHAUSTED',
    'OPENCODE_OUTPUT_INVALID', 'OPENCODE_OUTPUT_TOO_LARGE',
    'OPENCODE_OUTPUT_INCOMPLETE', 'OPENCODE_OUTPUT_TRUNCATED',
    'OPENCODE_STEPS_EXHAUSTED', 'OPENCODE_TIMEOUT', 'OPENCODE_SCOPE_INVALID',
    'OPENCODE_D6_BINDING_CHANGED', 'OPENCODE_SOURCE_INVALID',
    'OPENCODE_SOURCE_CHANGED',
    'OPENCODE_SOURCE_UNAVAILABLE', 'OPENCODE_PROMPT_INVALID',
    'OPENCODE_PROMPT_SENSITIVE', 'OPENCODE_PROMPT_TOO_LARGE',
    'OPENCODE_PROMPT_DELIVERY_INCOMPLETE', 'OPENCODE_MODEL_INVALID',
    'OPENCODE_FREE_LIMIT', 'OPENCODE_RATE_LIMITED', 'OPENCODE_BUDGET_INVALID',
    'OPENCODE_STEPS_INVALID', 'OPENCODE_DELIVERY_CALLBACK_FAILED',
    'OPENCODE_LAUNCH_RECORD_REJECTED', 'OPENCODE_SPAWN_AUTHORIZATION_REFUSED',
))
# A Developer result reached the route: reset the streak before a pause.
_ROUTE_RESULT_STATES = frozenset(('DEVELOPER_RESPONDED', 'DEVELOPER_OUTPUT_REJECTED'))
# Keep a pause inside the store's 30-day freshness bound; the pause itself is a
# plain boolean observation field, so an expired entry still reads as paused.
ROUTE_PAUSE_FRESH_FOR = _m.timedelta(days=29)
# The count and the pause are ordinary TaskStore worker-observation fields
# (route_failure_count and route_paused). evidence_sha256 stays a real digest.


def route_failure(record):
    """True when one Developer record is a route-level failure (#2622).

    Only a literal code in that route's list counts. Task-level outcomes,
    spec/test failures, empty results, output rejected and the quota/free-limit/
    rate-limit codes are never counted. AGY_EXIT_NONZERO is ambiguous, so it
    counts only with the stated exit diagnostic, never for a bare work failure.
    """
    profile, developer = _m._profile(record)
    if profile not in _m.ROUTE_PAUSE_PROFILES or type(developer) is not dict:
        return False
    code = developer.get('error_code')
    if type(code) is not str:
        return False
    if developer.get('state') in _m._ROUTE_RESULT_STATES:
        return False
    if code in _m._ROUTE_NEVER_COUNT_CODES:
        return False
    if code not in _m._ROUTE_FAILURE_CODES[profile]:
        return False
    if code == 'AGY_EXIT_NONZERO':
        reason = developer.get('blocked_reason')
        return type(reason) is str and reason.startswith('exit_code=')
    return True


def route_pause_after():
    """The configured consecutive-failure limit, or None when policy is unreadable.

    None keeps an existing pause and creates no new one: an unreadable policy
    must neither silently unpause a route nor block every route permanently.
    """
    try:
        return _m.repair_policy.route_failure_pause_after()
    except LLMToolError:
        return None


def route_pause_resume_step(worker):
    """The explicit PM command that clears this route's pause."""
    normalized = {'opencode': 'opencode-developer'}.get(worker, worker)
    return _m.ROUTE_PAUSE_RESUME_COMMAND + ' ' + normalized


def route_pause_message(worker):
    """The refusal message; it names the resume step (A2)."""
    return _m.ROUTE_PAUSE_REFUSAL_CODE + ': run ' + _m.route_pause_resume_step(worker)


def _route_count_evidence(worker, count, *, paused=False):
    """A real sha256 for the entry; count and pause are separate fields."""
    return hashlib.sha256(
        f'route-failure:{worker}:{int(count)}:{int(bool(paused))}'.encode('utf-8')
    ).hexdigest()


def _route_entry(store, worker):
    reader = getattr(store, 'get_worker_observations', None)
    if not callable(reader):
        return None
    try:
        view = reader()
        entry = view[worker][_m.ROUTE_FAILURE_LAYER]
    except Exception:
        return None
    return entry if type(entry) is dict else None


def _route_failure_count(worker, entry):
    """The stored consecutive failure count; an expired pause still counts."""
    if type(entry) is not dict or entry.get('status') not in ('FAIL', 'UNKNOWN'):
        return 0
    count = entry.get('route_failure_count')
    return count if (type(count) is int and
                     0 <= count <= _m.ROUTE_FAILURE_COUNT_MAX) else 0


def _route_pause_count(worker, entry):
    """The pause count, or 0 when the route is not paused.

    The pause is the plain route_paused observation field. It is independent of
    the status, so the store reading an old entry as UNKNOWN at the freshness
    bound never clears it; only the explicit resume command clears it.
    """
    if type(entry) is not dict or entry.get('status') not in ('FAIL', 'UNKNOWN'):
        return 0
    if entry.get('route_paused') is not True:
        return 0
    return _m._route_failure_count(worker, entry)


def route_pause_code(store, worker):
    """ROUTE_PAUSE_REFUSAL_CODE while the worker's route is paused, else None."""
    normalized = {'opencode': 'opencode-developer'}.get(worker, worker)
    if normalized not in _m.ROUTE_PAUSE_WORKERS:
        return None
    if _m._route_pause_count(normalized, _m._route_entry(store, normalized)):
        return _m.ROUTE_PAUSE_REFUSAL_CODE
    return None


def route_pause_refusal(store, worker):
    """The pause refusal message while paused, else None.

    The message carries the definite pause code and the explicit PM resume
    command, so a dispatch gate that raises the returned value gives the PM
    both without the task submission CLI module changing.
    """
    if _m.route_pause_code(store, worker) is None:
        return None
    return _m.route_pause_message(worker)


def _write_route_observation(store, worker, status, observed, fresh_until, evidence,
                             count, paused, source='LOCAL_OBSERVATION'):
    store.record_worker_observation(
        worker_key=worker, layer=_m.ROUTE_FAILURE_LAYER, status=status,
        observed_at=_m._stamp(observed), fresh_until=_m._stamp(fresh_until),
        source=source, evidence_sha256=evidence,
        route_failure_count=count, route_paused=paused)


def _observe_route(store, record, worker, observed):
    """Record one route outcome; never clear a pause (only resume does)."""
    if worker not in _m.ROUTE_PAUSE_WORKERS:
        return None
    entry = _m._route_entry(store, worker)
    if _m._route_pause_count(worker, entry):
        return 'PAUSED'
    developer = record.get('developer') if type(record) is dict else None
    if _m.route_failure(record):
        count = _m._route_failure_count(worker, entry) + 1
        limit = _m.route_pause_after()
        paused = limit is not None and count >= limit
        _m._write_route_observation(
            store, worker, 'FAIL' if paused else 'UNKNOWN', observed,
            observed + (_m.ROUTE_PAUSE_FRESH_FOR if paused else _m.FRESH_FOR),
            _m._route_count_evidence(worker, count, paused=paused), count, paused)
        return 'PAUSE' if paused else 'COUNT'
    if (type(developer) is dict and developer.get('state') in _m._ROUTE_RESULT_STATES):
        if _m._route_failure_count(worker, entry):
            _m._write_route_observation(
                store, worker, 'PASS', observed, observed + _m.FRESH_FOR,
                _m._route_count_evidence(worker, 0), 0, False)
        return 'RESET'
    return None


def _resume_gw_agent_model(store, observed):
    """End a gw-agent model pause; a paused model layer had no PM resume (#2622)."""
    view = _m._observation_view(store)
    if view in (None, 'UNAVAILABLE'):
        raise LLMToolError('WORKER_GW_AGENT_AVAILABILITY_UNKNOWN')
    paused = _m._active_fail(view, _m.GW_AGENT_MODEL_LAYER, observed)
    if paused:
        store.record_worker_observation(
            worker_key=_m.GW_AGENT_WORKER, layer=_m.GW_AGENT_MODEL_LAYER,
            status='PASS', observed_at=_m._stamp(observed),
            fresh_until=_m._stamp(observed + _m.FRESH_FOR),
            source='AUTHORIZED_OPERATION',
            evidence_sha256=_m._route_count_evidence(_m.GW_AGENT_WORKER, 0))
    return {'worker': _m.GW_AGENT_WORKER, 'was_paused': paused, 'paused': False,
            'resumed_at': _m._stamp(observed),
            'next_action': 'llmtool task gw-agent-probe'}


def resume_route(store, worker, *, now=None):
    """Clear one AGY, OpenCode or gw-agent pause from the explicit PM command.

    For gw-agent this clears the model pause only: an infrastructure, rate or
    security hold stays, so a passing probe is still needed after an outage.
    The resume is recorded in the existing worker availability record, never in
    worker-dispatch.json. It writes a PASS entry with the plain integer 0, so
    the next route failure starts a new streak at 1.
    """
    normalized = {'opencode': 'opencode-developer'}.get(worker, worker)
    if type(normalized) is not str or (normalized not in _m.ROUTE_PAUSE_WORKERS and
                                       normalized != _m.GW_AGENT_WORKER):
        raise LLMToolError('WORKER_ROUTE_RESUME_WORKER_INVALID')
    observed = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
        microsecond=0)
    if normalized == _m.GW_AGENT_WORKER:
        return _resume_gw_agent_model(store, observed)
    before = _m._route_entry(store, normalized)
    was_paused = bool(_m._route_pause_count(normalized, before))
    _m._write_route_observation(
        store, normalized, 'PASS', observed, observed + _m.FRESH_FOR,
        _m._route_count_evidence(normalized, 0), 0, False,
        source='AUTHORIZED_OPERATION')
    return {'worker': normalized, 'was_paused': was_paused, 'paused': False,
            'resumed_at': _m._stamp(observed),
            'next_action': _m.route_pause_resume_step(normalized)}

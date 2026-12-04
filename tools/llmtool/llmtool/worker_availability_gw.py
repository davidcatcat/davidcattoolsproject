"""#2367: gw-agent failure classification, hold recording and success recording.

Holds the gw-agent constants, failure classification (`classify_gw_agent_failure`),
hold/observation helpers, `record_gw_agent_failure()`, `record_gw_agent_success()`,
and `record_gw_agent_hold()` from `worker_availability.py`.
"""

from datetime import datetime, timedelta, timezone
import hashlib

from . import worker_availability as _m

# #2367: gw-agent availability. The probe reuses the existing worker
# availability sidecar (no new state system); delegation and probing are both
# refused while a hold is active. Failure classes are kept apart:
#   runtime        infrastructure pause, cleared by a passing probe
#   endpoint       rate limit (HTTP 429), cleared by Retry-After or a probe
#   inference      model capability, stepped down then paused at the
#                  lowest tier (never cleared by a probe, per S1)
#   task_acceptance security/authorization hold (never auto-recovered)
GW_AGENT_WORKER = 'gw-agent'
GW_AGENT_INFRA_LAYER = 'runtime'
GW_AGENT_RATE_LAYER = 'endpoint'
GW_AGENT_MODEL_LAYER = 'inference'
GW_AGENT_SECURITY_LAYER = 'task_acceptance'
GW_AGENT_PROBE_LAYERS = ('runtime', 'endpoint', 'authentication', 'inference')
GW_AGENT_FAILURE_CLASSES = frozenset((
    'infrastructure', 'rate_limit', 'model', 'security', 'unknown'))
GW_AGENT_REFUSALS = {
    'infrastructure': 'WORKER_GW_AGENT_UNAVAILABLE',
    'rate_limit': 'WORKER_GW_AGENT_RATE_LIMITED',
    'model': 'WORKER_GW_AGENT_MODEL_PAUSED',
    'security': 'WORKER_GW_AGENT_SECURITY_HOLD',
    'unrecorded': 'WORKER_GW_AGENT_HOLD_UNRECORDED',
}
GW_AGENT_HOLD_FRESH_FOR = timedelta(days=29)  # under WORKER_AVAILABILITY_MAX_AGE_DAYS
_MODEL_STEP_TWO = hashlib.sha256(b'gw-agent-model-failure:2').hexdigest()
_MODEL_STEP_ONE = hashlib.sha256(b'gw-agent-model-failure:1').hexdigest()
_MODEL_PAUSE = hashlib.sha256(b'gw-agent-model-pause').hexdigest()
_GW_HOLD_WRITE_FAILED = {}
# #1019: local wiring/session refusals (gw_agent_wiring.py, gw_agent_callsite.py)
# happen before any gateway call, so they say nothing about the provider. Exact
# prefixed codes only: a bare or composite gateway code keeps its own class.
_GW_AGENT_LOCAL_REFUSAL_CODES = frozenset(
    prefix + name
    for prefix in ('DEVELOPER_GW_AGENT_', 'GW_AGENT_')
    for name in ('SESSION_UNAVAILABLE', 'SESSION_EXISTS',
                 'SESSION_HOME_UNSAFE', 'SESSION_BINDING_FAILED'))


def _model_step_digest(step):
    return hashlib.sha256(f'gw-agent-model-step:{step}'.encode('utf-8')).hexdigest()


def _prior_model_step(prior, pause_after):
    if type(prior) is not dict:
        return 0
    if prior.get('status') == 'FAIL':
        return pause_after
    digest = prior.get('evidence_sha256')
    if digest == _m._MODEL_STEP_ONE:
        return 1
    for step in range(1, max(pause_after, 32)):
        if digest == _m._model_step_digest(step):
            return step
    return 0


def _store_key(store):
    root = getattr(store, 'root', None)
    return str(root) if root is not None else ('id', id(store))


def _observation_view(store):
    reader = getattr(store, 'get_worker_observations', None)
    if not callable(reader):
        return None
    try:
        return reader()
    except Exception:
        return 'UNAVAILABLE'


def _observation(view, layer):
    try:
        return view[_m.GW_AGENT_WORKER][layer]
    except Exception:
        return None


def _active_fail(view, layer, now=None):
    entry = _m._observation(view, layer)
    if type(entry) is not dict or entry.get('status') != 'FAIL':
        return False
    if now is None:
        return True
    # The stored view marks freshness at read time; a caller's bounded time
    # (a probe or a later admission) must also see an expired FAIL as inactive.
    try:
        return (datetime.strptime(entry.get('fresh_until'), '%Y-%m-%dT%H:%M:%SZ')
                .replace(tzinfo=timezone.utc) > now)
    except (TypeError, ValueError):
        return True


def _failure_class(value):
    if type(value) is not str:
        return 'unknown'
    code = value.upper()
    if code in _m._GW_AGENT_LOCAL_REFUSAL_CODES:
        return 'unknown'  # #1019: never a hold; record_gw_agent_failure skips it
    for prefix in ('DEVELOPER_GW_AGENT_', 'GW_AGENT_'):
        if code.startswith(prefix):
            code = code[len(prefix):]
            break
    if ('429' in code or 'RATE' in code or 'QUOTA' in code):
        return 'rate_limit'
    if any(token in code for token in (
            'AUTH', 'CREDENTIAL', 'AUDIT', 'SECURITY', 'FORBIDDEN',
            'UNAUTHORIZED', 'DISPATCH_DENIED', 'HTTP_401', 'HTTP_403')):
        return 'security'
    if any(token in code for token in (
            'HTTP_5', 'TIMEOUT', 'CONNECTION', 'NETWORK', 'TRANSPORT',
            'GATEWAY_STALE', 'UNAVAILABLE')):
        return 'infrastructure'
    if any(token in code for token in (
            'MODEL', 'PROFILE', 'CAPABILITY', 'SERVED', 'UNVERIFIED')):
        return 'model'
    return 'unknown'


def classify_gw_agent_failure(error_code=None, *, gateway_code=None,
                              exception=None, status_code=None):
    """Return infrastructure, rate_limit, model, security or unknown.

    The class comes only from fixed route/gateway codes, an HTTP status or the
    exception type; provider text is never inspected.
    """
    if type(status_code) is int:
        if status_code == 429:
            return 'rate_limit'
        if status_code in (401, 403):
            return 'security'
        if status_code >= 500:
            return 'infrastructure'
        if 400 <= status_code < 500:
            return 'model'
    if exception is not None:
        if isinstance(exception, PermissionError):
            return 'security'
        if isinstance(exception, (TimeoutError, ConnectionError, OSError)):
            return 'infrastructure'
    for value in (gateway_code, error_code):
        code = _m._failure_class(value)
        if code != 'unknown':
            return code
    return 'unknown'


def _hold_fresh_until(now):
    return now + _m.GW_AGENT_HOLD_FRESH_FOR


def _retry_seconds(value, now):
    """A bounded Retry-After value (seconds or HTTP date); None when unusable."""
    if type(value) in (int, float) and not isinstance(value, bool):
        seconds = value
    elif type(value) is str:
        try:
            seconds = float(value.strip())
        except ValueError:
            try:
                from email.utils import parsedate_to_datetime
                parsed = parsedate_to_datetime(value)
                if parsed is None or parsed.tzinfo is None:
                    return None
                seconds = (parsed - now).total_seconds()
            except Exception:
                return None
    else:
        return None
    if seconds < 0:
        return None
    return min(seconds, _m.MAX_RESET_WINDOW.total_seconds())


def _write_observation(store, layer, status, observed, fresh_until, evidence):
    store.record_worker_observation(
        worker_key=_m.GW_AGENT_WORKER, layer=layer, status=status,
        observed_at=_m._stamp(observed), fresh_until=_m._stamp(fresh_until),
        source='LOCAL_OBSERVATION', evidence_sha256=evidence)


def record_gw_agent_failure(store, failure_class=None, *, error_code=None,
                            gateway_code=None, exception=None, status_code=None,
                            now=None, retry_after=None, retry_after_seconds=None,
                            task_id=None, tier='lowest'):
    """Record one gw-agent failure in the existing worker availability record.

    infrastructure pauses dispatch until a probe passes. rate_limit honours
    Retry-After. security stays held. model steps down until the configured
    consecutive-failure threshold at the lowest tier (S1), then pauses.
    unknown writes nothing.
    A hold that cannot be recorded marks the store so a later admission is
    refused until a hold or a passing probe is durably recorded (S2).
    """
    if failure_class not in _m.GW_AGENT_FAILURE_CLASSES:
        failure_class = _m.classify_gw_agent_failure(
            error_code if failure_class is None else failure_class,
            gateway_code=gateway_code, exception=exception, status_code=status_code)
    now = _m._utc_now(now)
    key = _m._store_key(store)
    if failure_class == 'unknown':
        return {'worker': _m.GW_AGENT_WORKER, 'failure_class': 'unknown',
                'action': 'NONE', 'at': _m._stamp(now)}
    retry = retry_after_seconds if retry_after_seconds is not None else retry_after
    evidence = hashlib.sha256(
        ('gw-agent:' + failure_class + ':' + (task_id or '')).encode('utf-8')).hexdigest()
    if failure_class == 'model':
        pause_after = _m.repair_policy.route_failure_pause_after()
        view = _m._observation_view(store)
        prior = None if view in (None, 'UNAVAILABLE') else _m._observation(
            view, _m.GW_AGENT_MODEL_LAYER)
        if type(prior) is dict and prior.get('status') == 'FAIL':
            count = pause_after
        elif tier != 'lowest':
            count = 1
        else:
            count = min(_m._prior_model_step(prior, pause_after) + 1, pause_after)
        paused = count >= pause_after
        status = 'FAIL' if paused else 'UNKNOWN'
        evidence = _m._MODEL_PAUSE if paused else _m._model_step_digest(count)
        layer, fresh = _m.GW_AGENT_MODEL_LAYER, _m._hold_fresh_until(now)
        action = 'PAUSE' if paused else 'STEP_DOWN'
    elif failure_class == 'security':
        count, layer, fresh = 2, _m.GW_AGENT_SECURITY_LAYER, _m._hold_fresh_until(now)
        status, action = 'FAIL', 'SECURITY_HOLD'
    elif failure_class == 'infrastructure':
        count, layer, fresh = 2, _m.GW_AGENT_INFRA_LAYER, _m._hold_fresh_until(now)
        status, action = 'FAIL', 'INFRASTRUCTURE_PAUSE'
    else:
        seconds = _m._retry_seconds(retry, now)
        count, layer, status, action = 2, _m.GW_AGENT_RATE_LAYER, 'FAIL', 'RATE_LIMITED'
        fresh = now + (timedelta(seconds=seconds) if seconds is not None else _m.FRESH_FOR)
    try:
        _m._write_observation(store, layer, status, now, fresh, evidence)
        if failure_class == 'security':
            # The auth layer reports the finding; the task_acceptance layer is
            # the hold a probe can never clear (S1).
            _m._write_observation(store, 'authentication', 'FAIL', now, fresh, evidence)
    except Exception:
        _m._GW_HOLD_WRITE_FAILED[key] = failure_class
        return {'worker': _m.GW_AGENT_WORKER, 'failure_class': failure_class,
                'action': 'HOLD_WRITE_FAILED', 'at': _m._stamp(now)}
    _m._GW_HOLD_WRITE_FAILED.pop(key, None)
    return {'worker': _m.GW_AGENT_WORKER, 'failure_class': failure_class,
            'action': action, 'count': count, 'layer': layer,
            'status': status, 'observed_at': _m._stamp(now),
            'fresh_until': _m._stamp(fresh)}


def record_gw_agent_success(store, *, now=None, evidence=None):
    """Record a passing probe: PASS on every probe layer, holds untouched."""
    now = _m._utc_now(now)
    key = _m._store_key(store)
    digest = evidence or hashlib.sha256(
        ('gw-agent:probe:pass:' + _m._stamp(now)).encode('utf-8')).hexdigest()
    fresh = now + _m.FRESH_FOR
    view = _m._observation_view(store)
    failed = False
    for layer in _m.GW_AGENT_PROBE_LAYERS:
        if layer == _m.GW_AGENT_MODEL_LAYER and _m._active_fail(view, layer, now):
            continue  # S1: a model pause is never cleared by a probe
        if layer == _m.GW_AGENT_RATE_LAYER and _m._active_fail(view, layer, now):
            continue  # an unexpired Retry-After is not cleared by a probe
        try:
            _m._write_observation(store, layer, 'PASS', now, fresh, digest)
        except Exception:
            failed = True
    if failed:
        _m._GW_HOLD_WRITE_FAILED.setdefault(key, 'infrastructure')
    elif _m._GW_HOLD_WRITE_FAILED.get(key) not in ('security', 'model'):
        _m._GW_HOLD_WRITE_FAILED.pop(key, None)
    return not failed


def record_gw_agent_hold(store, hold='security', **kwargs):
    """Record one gw-agent hold: a security hold or any failure class."""
    return _m.record_gw_agent_failure(store, hold, **kwargs)

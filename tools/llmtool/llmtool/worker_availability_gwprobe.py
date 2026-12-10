"""#2367 and #1019: gw-agent admission refusal and probe.

Holds the unresolved task-failure check (`_task_failure_unresolved`),
admission refusal gate (`gw_agent_refusal`), and probe helpers
(`_probe_report`, `_probe_run_reason`, `probe_gw_agent`) from
`worker_availability.py`.
"""

from datetime import datetime, timezone
import re

from . import worker_availability as _m

# #2622: a model pause ends only with the explicit PM command. A probe refused
# on an active model pause names that command so the PM does not have to ask;
# a security hold and a rate limit name nothing.
_MODEL_PAUSE_NEXT_STEP = 'llmtool worker-route-resume gw-agent'


def _task_failure_unresolved(store, now, view, *, classes=None):
    """True when a stored gw-agent failure still needs a hold or passing probe.

    This is the durable half of S2: if recording a hold failed, the failed
    Task's own record is enough to refuse a later admission. A passing probe
    (or a fresh hold) resolves an infrastructure failure. A recorded step-down
    is not a pause; a model pause and every security hold stay unresolved.
    """
    lister = getattr(store, 'task_ids', None)
    if not callable(lister):
        return False
    try:
        task_ids = list(lister())
    except Exception:
        return False
    developers = []
    for task_id in task_ids:
        try:
            record = store.get(task_id)
        except Exception:
            continue
        developer = record.get('developer') if type(record) is dict else None
        if (type(developer) is not dict or
                developer.get('provider_profile') != _m.GW_AGENT_WORKER):
            continue
        try:
            created_at = datetime.strptime(
                developer.get('created_at'), '%Y-%m-%dT%H:%M:%SZ').replace(
                tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        developers.append((developer, created_at))
    # A later successful gw-agent run proves the route worked after an older
    # failure, so that failure no longer needs a hold or probe. Without this,
    # failures recorded before this check existed (already handled at the
    # time) would hold gw-agent for MAX_RESET_WINDOW.
    successes = [created_at for developer, created_at in developers
                 if developer.get('state') == 'DEVELOPER_RESPONDED' and
                 developer.get('error_code') is None]
    latest_success = max(successes) if successes else None
    for developer, created_at in developers:
        failure = _m.classify_gw_agent_failure(developer.get('error_code'))
        if failure == 'unknown' or (classes is not None and failure not in classes):
            continue
        if now - created_at > _m.MAX_RESET_WINDOW:
            continue
        if latest_success is not None and latest_success > created_at:
            continue
        if failure == 'security':
            entry = (None if view in (None, 'UNAVAILABLE')
                     else _m._observation(view, _m.GW_AGENT_SECURITY_LAYER))
            if type(entry) is not dict or entry.get('status') != 'FAIL':
                return True
            try:
                if (datetime.strptime(entry.get('observed_at'), '%Y-%m-%dT%H:%M:%SZ')
                        .replace(tzinfo=timezone.utc) < created_at):
                    return True
            except (TypeError, ValueError):
                return True
            continue
        if failure == 'model':
            entry = (None if view in (None, 'UNAVAILABLE')
                     else _m._observation(view, _m.GW_AGENT_MODEL_LAYER))
            if type(entry) is not dict:
                return True
            try:
                if (datetime.strptime(entry.get('observed_at'), '%Y-%m-%dT%H:%M:%SZ')
                        .replace(tzinfo=timezone.utc) < created_at):
                    return True
            except (TypeError, ValueError):
                return True
            if entry.get('status') == 'FAIL':
                continue  # the active-pause check already refused
            if entry.get('evidence_sha256') in (_m._MODEL_PAUSE, _m._MODEL_STEP_TWO):
                return True
            continue
        layer = (_m.GW_AGENT_INFRA_LAYER if failure == 'infrastructure'
                 else _m.GW_AGENT_RATE_LAYER)
        entry = None if view in (None, 'UNAVAILABLE') else _m._observation(view, layer)
        if failure == 'rate_limit':
            reset = entry.get('fresh_until') if type(entry) is dict else None
            if type(reset) is str:
                try:
                    if datetime.strptime(reset, '%Y-%m-%dT%H:%M:%SZ').replace(
                            tzinfo=timezone.utc) <= now:
                        continue
                except ValueError:
                    pass
            if type(entry) is dict and entry.get('status') == 'PASS':
                continue
            return True
        if type(entry) is not dict or entry.get('status') != 'PASS':
            return True
        observed = entry.get('observed_at')
        try:
            if (datetime.strptime(observed, '%Y-%m-%dT%H:%M:%SZ').replace(
                    tzinfo=timezone.utc) < created_at):
                return True
        except (TypeError, ValueError):
            return True
    return False


def gw_agent_refusal(store, *, now=None):
    """The refusal code while gw-agent is held out of dispatch, else None."""
    key = _m._store_key(store)
    if key in _m._GW_HOLD_WRITE_FAILED:
        return _m.GW_AGENT_REFUSALS['unrecorded']
    view = _m._observation_view(store)
    if view is None:
        return None
    if view == 'UNAVAILABLE':
        return 'WORKER_GW_AGENT_AVAILABILITY_UNKNOWN'
    now = _m._utc_now(now)
    if _m._active_fail(view, _m.GW_AGENT_SECURITY_LAYER, now):
        return _m.GW_AGENT_REFUSALS['security']
    if _m._active_fail(view, _m.GW_AGENT_MODEL_LAYER, now):
        return _m.GW_AGENT_REFUSALS['model']
    if _m._active_fail(view, _m.GW_AGENT_INFRA_LAYER, now):
        return _m.GW_AGENT_REFUSALS['infrastructure']
    if _m._active_fail(view, _m.GW_AGENT_RATE_LAYER, now):
        return _m.GW_AGENT_REFUSALS['rate_limit']
    if _m._task_failure_unresolved(store, now, view):
        return _m.GW_AGENT_REFUSALS['unrecorded']
    return None


def _probe_report(status, now, *, provider_call, tcp='UNKNOWN', auth='UNKNOWN',
                  inference='UNKNOWN', reason=None, next_step=None):
    report = {'worker': _m.GW_AGENT_WORKER, 'status': status, 'at': _m._stamp(now),
              'observed_at': _m._stamp(now), 'tcp': tcp, 'auth': auth,
              'inference': inference, 'provider_call': provider_call}
    if reason is not None:
        report['reason'] = reason
    if next_step is not None:
        report['next_step'] = next_step
    return report


def _probe_run_reason(exc):
    """A refused probe run's own fixed code (#1019), else None.

    Only code-shaped values are reported, never exception or provider text.
    """
    code = getattr(exc, 'gateway_status', None) or getattr(exc, 'code', None)
    if type(code) is not str or not re.fullmatch(r'GW_AGENT_[A-Z0-9_]{1,55}', code):
        return None
    facts = getattr(exc, 'facts', None)
    gateway_code = facts.get('gateway_code') if type(facts) is dict else None
    if (type(gateway_code) is str and
            re.fullmatch(r'[A-Z0-9_]{1,48}', gateway_code) and
            not code.endswith('_' + gateway_code)):
        code += '_' + gateway_code
    return code


def probe_gw_agent(store, *, call=None, now=None):
    """Probe gw-agent through the caller's existing route call.

    One call at most, never a loop. No provider call is made while Owner policy
    refuses gw-agent, while a model/security hold is active (S1), or while an
    unexpired Retry-After holds the rate layer. A passing call records PASS on
    the probe layers and clears an infrastructure pause. A call that ends
    GW_AGENT_BUDGET_EXCEEDED fails with that reason and records nothing (#1019).
    A raised failure classified infrastructure, rate_limit or security reports
    that class as its reason. One classified model or unknown reports the run's
    own code when it carries one; what is recorded still follows the class.
    A probe refused while a model pause is active also names the command that
    ends the pause (#2622); a security hold and a rate limit name nothing.
    """
    now = _m._utc_now(now)
    key = _m._store_key(store)
    if _m._GW_HOLD_WRITE_FAILED.get(key) in ('security', 'model'):
        return _m._probe_report('UNKNOWN', now, provider_call=False,
                                reason=_m.GW_AGENT_REFUSALS['unrecorded'])
    try:
        decision = _m.worker_dispatch.evaluate(_m.GW_AGENT_WORKER)
    except Exception:
        return _m._probe_report('UNKNOWN', now, provider_call=False,
                                reason='OWNER_POLICY_UNAVAILABLE')
    if not decision.allowed:
        return _m._probe_report('UNKNOWN', now, provider_call=False,
                                reason=decision.reason_code)
    view = _m._observation_view(store)
    if view is None:
        return _m._probe_report('UNKNOWN', now, provider_call=False,
                                reason='AVAILABILITY_STORE_UNAVAILABLE')
    if view == 'UNAVAILABLE':
        return _m._probe_report('UNKNOWN', now, provider_call=False,
                                reason='AVAILABILITY_UNAVAILABLE')
    if _m._active_fail(view, _m.GW_AGENT_SECURITY_LAYER, now):
        return _m._probe_report('FAIL', now, provider_call=False, auth='FAIL',
                                reason=_m.GW_AGENT_REFUSALS['security'])
    if _m._active_fail(view, _m.GW_AGENT_MODEL_LAYER, now):
        return _m._probe_report('FAIL', now, provider_call=False, inference='FAIL',
                                reason=_m.GW_AGENT_REFUSALS['model'],
                                next_step=_MODEL_PAUSE_NEXT_STEP)
    if _m._active_fail(view, _m.GW_AGENT_RATE_LAYER, now):
        return _m._probe_report('UNKNOWN', now, provider_call=False,
                                reason=_m.GW_AGENT_REFUSALS['rate_limit'])
    if _m._task_failure_unresolved(store, now, view, classes=('security', 'model')):
        return _m._probe_report('UNKNOWN', now, provider_call=False,
                                reason=_m.GW_AGENT_REFUSALS['unrecorded'])
    if not callable(call):
        return _m._probe_report('UNKNOWN', now, provider_call=False,
                                reason='PROBE_CALL_UNAVAILABLE')
    try:
        result = call()
    except Exception as exc:
        if getattr(exc, 'code', None) == 'GW_AGENT_BUDGET_EXCEEDED':
            # #1019: the probe ran out of its own budget. That proves neither a
            # working route nor an outage, so no observation is written.
            return _m._probe_report('FAIL', now, provider_call=True,
                                    reason='GW_AGENT_BUDGET_EXCEEDED')
        facts = getattr(exc, 'facts', None)
        # A model error's cause is in the run's facts: without it a network
        # timeout counted as a model failure and paused the model.
        cause = (facts.get('gateway_code') if type(facts) is dict and
                 getattr(exc, 'code', None) == 'GW_AGENT_MODEL_ERROR' else None)
        failure = _m.classify_gw_agent_failure(
            getattr(exc, 'code', None), exception=exc, gateway_code=cause,
            status_code=getattr(exc, 'status_code', None))
        retry = (getattr(exc, 'retry_after', None) or
                 (facts.get('retry_after') if type(facts) is dict else None) or
                 (facts.get('retry_after_seconds') if type(facts) is dict else None))
        _m.record_gw_agent_failure(
            store, failure, exception=exc, now=now, retry_after=retry)
        inference = ('FAIL' if failure == 'model' else 'UNKNOWN')
        reason = failure
        if failure in ('model', 'unknown'):
            reason = _m._probe_run_reason(exc) or failure
        return _m._probe_report('FAIL', now, provider_call=True,
                                tcp=('FAIL' if failure == 'infrastructure' else 'UNKNOWN'),
                                auth=('FAIL' if failure == 'security' else 'UNKNOWN'),
                                inference=inference, reason=reason)
    if type(result) is dict:
        statuses = {name: (result.get(name) if result.get(name) in
                           ('PASS', 'FAIL', 'UNKNOWN') else 'UNKNOWN')
                    for name in ('tcp', 'auth', 'inference')}
        if result.get('status') in ('PASS', 'FAIL', 'UNKNOWN'):
            statuses = {name: (value if value != 'UNKNOWN' else result['status'])
                        for name, value in statuses.items()}
        if result.get('model_capability') is True and statuses['inference'] == 'FAIL':
            failure = 'model'
        elif statuses['auth'] == 'FAIL':
            failure = 'security'
        elif statuses['tcp'] == 'FAIL':
            failure = 'infrastructure'
        elif statuses['inference'] == 'FAIL':
            failure = ('infrastructure' if result.get('infrastructure') is True
                       else 'model')
        elif 'FAIL' in statuses.values():
            failure = 'infrastructure'
        else:
            failure = None
        retry = result.get('retry_after', result.get('retry_after_seconds'))
    else:
        if result is False:
            statuses = {'tcp': 'FAIL', 'auth': 'UNKNOWN', 'inference': 'UNKNOWN'}
            failure = 'infrastructure'
        else:
            statuses = {'tcp': 'PASS', 'auth': 'PASS', 'inference': 'PASS'}
            failure = None
        retry = None
    if failure is not None:
        _m.record_gw_agent_failure(store, failure, now=now, retry_after=retry)
        return _m._probe_report('FAIL', now, provider_call=True, reason=failure,
                                **statuses)
    if type(result) is dict and any(value == 'UNKNOWN' for value in statuses.values()):
        return _m._probe_report('UNKNOWN', now, provider_call=True,
                                reason='PROBE_INCONCLUSIVE', **statuses)
    if not _m.record_gw_agent_success(store, now=now):
        return _m._probe_report('UNKNOWN', now, provider_call=True,
                                reason='PROBE_RESULT_NOT_RECORDED', **statuses)
    return _m._probe_report('PASS', now, provider_call=True, **statuses)

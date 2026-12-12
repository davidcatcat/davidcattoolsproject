"""#1816 part 2 and #2622: worker quota and Developer route-failure layers.

classify() reads only developer.execution.provider_evidence, the route's exact
quota/rate codes and the worker key (plus, for a legacy record without the
field, its CLI_REPORTED usage). It never reads a state, an outcome or an
error-code family. observe() turns one outcome into one TaskStore observation:
a quota-layer result (#1816) and, for AGY and OpenCode only, a route-failure
streak (#2622). fresh_quota_fail() reads the quota layer back for the delegate
gate; route_pause_code() reads the route layer there and in the repair path.
route_pause_refusal() and quota_refusal() return the pause message (the code
plus the resume command) so a gate that raises the value carries both.

#2622: AGY and OpenCode pause after route_failure_pause_after consecutive
route-level failures. A route-level failure is a failure of the route itself
(CLI exit/startup, runtime, home/config, login/authorization, provider/service
unavailable), never a Task-level outcome, and never a quota/free-limit/rate
code. A Developer result that reached the route (responded or output rejected)
resets the streak before a pause. Once paused, only the explicit PM command
`llmtool worker-route-resume <worker>` clears it.

Observations are evidence only. They never write worker-dispatch.json, never
re-enable a PAUSED worker and never grant dispatch authority: Owner policy is
always decided first and separately. One success proves only that request: a
PASS is fresh for the same bounded window as any other observation (30 min; a
provider reset only shortens it). A policy that cannot be read never creates a
new pause and never clears one: an existing pause stays until the PM resumes
the route, and no route is blocked merely because policy.json is unreadable.

#1019: the gw-agent probe (task_submission_cli.py, _gw_agent_probe_call) is
one gateway turn that asks the model to call the finish tool. It passes only
when the gateway run ends DONE. A text-only reply, a BLOCKED run, a budget
result or any other status is never a pass, and the report names that run's
own reason (see probe_gw_agent). Extra read-only tool calls made in
the same turn as a successful finish do not change the result. That is
acceptable because the probe task has no write paths, its only readable path is
the single public file README.md, and a pass means availability only: it says
nothing about how well the model follows instructions or does a Task.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from .errors import LLMToolError
from . import repair_policy
from . import worker_dispatch

AVAILABLE = 'AVAILABLE'
QUOTA_EXHAUSTED = 'QUOTA_EXHAUSTED'
RATE_LIMITED = 'RATE_LIMITED'
QUOTA_LAYER = 'quota'
REFUSAL_CODE = 'WORKER_QUOTA_UNAVAILABLE'
FRESH_FOR = timedelta(minutes=30)
MAX_RESET_WINDOW = timedelta(days=30)  # TaskStore WORKER_AVAILABILITY_MAX_AGE_DAYS
# company-gw is retired: never written. Owner 2026-12-12 (#289): codex-developer
# is a Developer route again, so its quota layer is written like the others.
NO_WRITE_WORKERS = frozenset(('company-gw',))


def _profile(record):
    developer = record.get('developer') if type(record) is dict else None
    if type(developer) is not dict:
        return None, None
    profile = developer.get('provider_profile')
    return (profile if type(profile) is str else None), developer


def worker_key(record):
    """The dispatch worker key of a Task record's Developer, or None."""
    profile, _developer = _profile(record)
    return worker_dispatch.worker_key_for(profile)


def _stamp(value):
    return value.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _utc_now(now):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
        microsecond=0)


def _reset_time(reset_at, observed):
    """A provider-reported reset time as a UTC datetime inside the bound, else None."""
    if type(reset_at) is str:
        try:
            reset_at = datetime.strptime(reset_at, '%Y-%m-%dT%H:%M:%SZ').replace(
                tzinfo=timezone.utc)
        except ValueError:
            return None
    if type(reset_at) is not datetime or reset_at.tzinfo is None:
        return None
    reset_at = reset_at.astimezone(timezone.utc).replace(microsecond=0)
    if not observed < reset_at <= observed + MAX_RESET_WINDOW:
        return None
    return reset_at


from .worker_availability_route import (  # noqa: E402
    ROUTE_FAILURE_COUNT_MAX,
    ROUTE_FAILURE_LAYER,
    ROUTE_PAUSE_FRESH_FOR,
    ROUTE_PAUSE_PROFILES,
    ROUTE_PAUSE_REFUSAL_CODE,
    ROUTE_PAUSE_RESUME_COMMAND,
    ROUTE_PAUSE_WORKERS,
    _ROUTE_FAILURE_CODES,
    _ROUTE_NEVER_COUNT_CODES,
    _ROUTE_RESULT_STATES,
    _observe_route,
    _route_count_evidence,
    _route_entry,
    _route_failure_count,
    _route_pause_count,
    _write_route_observation,
    resume_route,
    route_failure,
    route_pause_after,
    route_pause_code,
    route_pause_message,
    route_pause_refusal,
    route_pause_resume_step,
)
from .worker_availability_quota import (  # noqa: E402
    _BASES,
    _CONDITIONS,
    _LEGACY_USAGE_ROUTES,
    _OWNER_RECOVERY_MARKER,
    _REVIEWER_QUOTA_WORKERS,
    _ROUTE_CODES,
    _SLUG_RE,
    _TOKEN_FIELDS,
    _fresh_availability,
    _parse_strict_utc,
    _relay_url_re,
    _tokens_reported,
    classify,
    fresh_quota_fail,
    observe,
    observe_reviewer,
    quota_refusal,
    record_owner_recovery,
)
from .worker_availability_gw import (  # noqa: E402
    GW_AGENT_FAILURE_CLASSES,
    GW_AGENT_HOLD_FRESH_FOR,
    GW_AGENT_INFRA_LAYER,
    GW_AGENT_MODEL_LAYER,
    GW_AGENT_PROBE_LAYERS,
    GW_AGENT_RATE_LAYER,
    GW_AGENT_REFUSALS,
    GW_AGENT_SECURITY_LAYER,
    GW_AGENT_WORKER,
    _GW_AGENT_LOCAL_REFUSAL_CODES,
    _GW_HOLD_WRITE_FAILED,
    _MODEL_PAUSE,
    _MODEL_STEP_ONE,
    _MODEL_STEP_TWO,
    _active_fail,
    _failure_class,
    _hold_fresh_until,
    _model_step_digest,
    _observation,
    _observation_view,
    _prior_model_step,
    _retry_seconds,
    _store_key,
    _write_observation,
    classify_gw_agent_failure,
    record_gw_agent_failure,
    record_gw_agent_hold,
    record_gw_agent_success,
)
from .worker_availability_gwprobe import (  # noqa: E402
    _probe_report,
    _probe_run_reason,
    _task_failure_unresolved,
    gw_agent_refusal,
    probe_gw_agent,
)

# Compatibility names for callers that describe the same two operations.
gw_agent_probe = probe_gw_agent
gw_agent_availability_refusal = gw_agent_refusal
record_availability_failure = record_gw_agent_failure
record_hold = record_gw_agent_hold

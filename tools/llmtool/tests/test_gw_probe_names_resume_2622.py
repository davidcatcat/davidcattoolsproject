"""#2622: a probe refused on an active gw-agent model pause names the command
that ends the pause; a security hold and a rate limit name nothing.

#763 A (Owner #763 A): no credential-shaped data anywhere in this file. The
probe's screen function (`_m._active_fail`) and the store, policy-decision and
view seams are mocked/monkeypatched; `probe_gw_agent` itself is exercised
for real, so the pinned reports are the production branch's own output.
"""

import datetime
import importlib
import sys
import types
import unittest

_NOW = datetime.datetime(2026, 2, 22, 9, 0, 0, tzinfo=datetime.timezone.utc)
_NOW_ISO = '2026-02-22T09:00:00Z'


class _ProbeDecision:
    """The Owner policy decision the probe reads before screening layers."""
    allowed = True
    reason_code = None


def _install_fake_dependencies():
    """Register stand-ins for the sibling modules this sandbox omits.

    The probe's real logic (`probe_gw_agent`, `_probe_report`, the refusal
    screens) runs untouched; only the imported seams get fakes.
    """
    def make_module(name, **attrs):
        module = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(module, key, value)
        sys.modules[name] = module
        return module

    if 'llmtool' in sys.modules:
        package = sys.modules['llmtool']
        if not hasattr(package, '__path__'):
            package.__path__ = []

    make_module('llmtool.errors',
                LLMToolError=type('LLMToolError', (Exception,), {}))
    make_module('llmtool.repair_policy')
    make_module('llmtool.worker_dispatch',
                evaluate=lambda worker: _ProbeDecision())
    gw = make_module('llmtool.worker_availability_gw',
                     GW_AGENT_WORKER='gw-agent',
                     GW_AGENT_SECURITY_LAYER='gw-agent-security',
                     GW_AGENT_MODEL_LAYER='gw-agent-model',
                     GW_AGENT_INFRA_LAYER='gw-agent-infra',
                     GW_AGENT_RATE_LAYER='gw-agent-rate',
                     GW_AGENT_REFUSALS={'security': 'WORKER_GW_AGENT_SECURITY_HOLD',
                                        'model': 'WORKER_GW_AGENT_MODEL_PAUSED',
                                        'infrastructure': 'WORKER_GW_AGENT_INFRA_FAILURE',
                                        'rate_limit': 'WORKER_GW_AGENT_RATE_LIMITED',
                                        'unrecorded': 'WORKER_GW_AGENT_HOLD_UNRECORDED'},
                     _GW_HOLD_WRITE_FAILED={})

    route = make_module('llmtool.worker_availability_route')
    quota = make_module('llmtool.worker_availability_quota')
    for name in ('ROUTE_FAILURE_COUNT_MAX', 'ROUTE_FAILURE_LAYER',
                 'ROUTE_PAUSE_FRESH_FOR', 'ROUTE_PAUSE_PROFILES',
                 'ROUTE_PAUSE_REFUSAL_CODE', 'ROUTE_PAUSE_RESUME_COMMAND',
                 'ROUTE_PAUSE_WORKERS', '_ROUTE_FAILURE_CODES',
                 '_ROUTE_NEVER_COUNT_CODES', '_ROUTE_RESULT_STATES',
                 '_observe_route', '_route_count_evidence', '_route_entry',
                 '_route_failure_count', '_route_pause_count',
                 '_write_route_observation', 'resume_route', 'route_failure',
                 'route_pause_after', 'route_pause_code', 'route_pause_message',
                 'route_pause_refusal', 'route_pause_resume_step'):
        setattr(route, name, None)
    for name in ('_BASES', '_CONDITIONS', '_LEGACY_USAGE_ROUTES',
                 '_OWNER_RECOVERY_MARKER', '_REVIEWER_QUOTA_WORKERS',
                 '_ROUTE_CODES', '_SLUG_RE', '_TOKEN_FIELDS',
                 '_fresh_availability', '_parse_strict_utc', '_relay_url_re',
                 '_tokens_reported', 'classify', 'fresh_quota_fail', 'observe',
                 'observe_reviewer', 'quota_refusal', 'record_owner_recovery'):
        setattr(quota, name, None)

    def _utc_now(now):
        return (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(
            datetime.timezone.utc).replace(microsecond=0)

    def _stamp(value):
        return value.astimezone(datetime.timezone.utc).strftime(
            '%Y-%m-%dT%H:%M:%SZ')

    def _observation(view, layer):
        if layer in view:
            return view[layer]
        return None

    def _observation_view(store):
        view = getattr(store, 'availability_view', None)
        if view == 'UNAVAILABLE':
            return 'UNAVAILABLE'
        if type(view) is dict:
            return view
        return None

    def _store_key(store):
        return id(store)

    module = make_module('llmtool.worker_availability',
                         GW_AGENT_WORKER=gw.GW_AGENT_WORKER,
                         GW_AGENT_SECURITY_LAYER=gw.GW_AGENT_SECURITY_LAYER,
                         GW_AGENT_MODEL_LAYER=gw.GW_AGENT_MODEL_LAYER,
                         GW_AGENT_INFRA_LAYER=gw.GW_AGENT_INFRA_LAYER,
                         GW_AGENT_RATE_LAYER=gw.GW_AGENT_RATE_LAYER,
                         GW_AGENT_REFUSALS=gw.GW_AGENT_REFUSALS,
                         _GW_HOLD_WRITE_FAILED=gw._GW_HOLD_WRITE_FAILED,
                         worker_dispatch=sys.modules['llmtool.worker_dispatch'],
                         _utc_now=_utc_now,
                         _stamp=_stamp,
                         _observation=_observation,
                         _observation_view=_observation_view,
                         _store_key=_store_key,
                         _active_fail=lambda *args, **kwargs: False)
    importlib.import_module('llmtool.worker_availability')
    importlib.import_module('llmtool.worker_availability_gwprobe')


_install_fake_dependencies()

from llmtool import worker_availability as m  # noqa: E402
from llmtool.worker_availability_gwprobe import (  # noqa: E402
    _MODEL_PAUSE_NEXT_STEP,
    probe_gw_agent,
)


class _Store:
    """Store seam for the probe: no task list, view driven by one field."""
    availability_view = {}


class GwProbeNamesResumeTests(unittest.TestCase):
    """The model-pause refusal is the only probe refusal that names a command."""

    def _probe(self, *, active_fail):
        store = _Store()
        original = m._active_fail
        m._active_fail = lambda view, layer, now: bool(active_fail & layer)
        try:
            report = probe_gw_agent(store, call=None, now=_NOW)
        finally:
            m._active_fail = original
        self.assertNotIn('next_step', m._probe_report(
            'PASS', now=_NOW, provider_call=True))
        return report

    def test_model_pause_refusal_keeps_status_reason_and_names_resume_command(self):
        report = self._probe(active_fail={m.GW_AGENT_MODEL_LAYER})
        # Same status and reason as before the change, now plus the next step.
        self.assertEqual(report['status'], 'FAIL')
        self.assertEqual(report['reason'], m.GW_AGENT_REFUSALS['model'])
        self.assertEqual(report['worker'], 'gw-agent')
        self.assertEqual(report['at'], _NOW_ISO)
        self.assertEqual(report['observed_at'], _NOW_ISO)
        self.assertFalse(report['provider_call'])
        self.assertEqual(report['inference'], 'FAIL')
        self.assertEqual(report['tcp'], 'UNKNOWN')
        self.assertEqual(report['auth'], 'UNKNOWN')
        # And the PM's next step, without asking.
        self.assertEqual(report['next_step'], _MODEL_PAUSE_NEXT_STEP)
        self.assertEqual(report['next_step'], 'llmtool worker-route-resume gw-agent')

    def test_security_hold_refusal_keeps_status_reason_and_names_no_command(self):
        report = self._probe(active_fail={m.GW_AGENT_SECURITY_LAYER})
        self.assertEqual(report['status'], 'FAIL')
        self.assertEqual(report['reason'], m.GW_AGENT_REFUSALS['security'])
        self.assertFalse(report['provider_call'])
        self.assertEqual(report['auth'], 'FAIL')
        self.assertEqual(report['inference'], 'UNKNOWN')
        self.assertNotIn('next_step', report)

    def test_rate_limit_refusal_keeps_status_reason_and_names_no_command(self):
        report = self._probe(active_fail={m.GW_AGENT_RATE_LAYER})
        self.assertEqual(report['status'], 'UNKNOWN')
        self.assertEqual(report['reason'], m.GW_AGENT_REFUSALS['rate_limit'])
        self.assertFalse(report['provider_call'])
        self.assertNotIn('next_step', report)


if __name__ == '__main__':
    unittest.main()

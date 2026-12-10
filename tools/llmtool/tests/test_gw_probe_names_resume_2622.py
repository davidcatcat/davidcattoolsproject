"""#2622: a probe refused on an active gw-agent model pause names the command
that ends the pause; a security hold and a rate limit name nothing.

#763 A (Owner #763 A): no credential-shaped data anywhere in this file. The
probe's screen function and store/policy/view seams are monkeypatched and
restored in `finally`; the real `probe_gw_agent` (and the real refusal
constants and `_probe_report`) run untouched, so the pinned reports are the
production branch's own output. The real `llmtool` package is imported (no
module is faked or shadowed).
"""

import datetime
import unittest

_NOW = datetime.datetime(2026, 2, 22, 9, 0, 0, tzinfo=datetime.timezone.utc)
_NOW_ISO = '2026-02-22T09:00:00Z'


class _ProbeDecision:
    """The Owner policy decision shape the probe reads (allowed, reason_code)."""
    allowed = True
    reason_code = None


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
        saved = {
            'active_fail': m._active_fail,
            'observation_view': m._observation_view,
            'store_key': m._store_key,
            'evaluate': m.worker_dispatch.evaluate,
        }
        m._active_fail = lambda view, layer, now: layer in active_fail
        m._observation_view = lambda store: store.availability_view
        m._store_key = lambda store: id(store)
        m.worker_dispatch.evaluate = lambda worker: _ProbeDecision()
        try:
            report = probe_gw_agent(store, call=None, now=_NOW)
        finally:
            m._active_fail = saved['active_fail']
            m._observation_view = saved['observation_view']
            m._store_key = saved['store_key']
            m.worker_dispatch.evaluate = saved['evaluate']
        # The helper adds next_step only when it is supplied.
        self.assertNotIn('next_step', m._probe_report(
            'PASS', now=_NOW, provider_call=True))
        return report

    def test_model_pause_refusal_keeps_status_reason_and_names_resume_command(self):
        report = self._probe(active_fail={m.GW_AGENT_MODEL_LAYER})
        # Same status and reason as before the change, now plus the next step.
        self.assertEqual(report['status'], 'FAIL')
        self.assertEqual(report['reason'], m.GW_AGENT_REFUSALS['model'])
        self.assertEqual(report['worker'], m.GW_AGENT_WORKER)
        self.assertEqual(report['at'], _NOW_ISO)
        self.assertEqual(report['observed_at'], _NOW_ISO)
        self.assertFalse(report['provider_call'])
        self.assertEqual(report['inference'], 'FAIL')
        self.assertEqual(report['tcp'], 'UNKNOWN')
        self.assertEqual(report['auth'], 'UNKNOWN')
        # And the PM's next step, without asking.
        self.assertEqual(report['next_step'], _MODEL_PAUSE_NEXT_STEP)
        self.assertEqual(report['next_step'],
                         'llmtool worker-route-resume gw-agent')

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

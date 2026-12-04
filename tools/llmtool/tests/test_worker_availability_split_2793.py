"""#2793: worker_availability split size, name-availability and patch tests."""

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import worker_availability
from llmtool import worker_availability_gw
from llmtool import worker_availability_gwprobe
from llmtool import worker_availability_quota
from llmtool import worker_availability_route


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
MODULE_DIR = REPOSITORY_ROOT / 'tools' / 'llmtool' / 'llmtool'
MAX_MODULE_BYTES = 16384
SPLIT_MODULES = (
    'worker_availability.py',
    'worker_availability_quota.py',
    'worker_availability_route.py',
    'worker_availability_gw.py',
    'worker_availability_gwprobe.py',
)

OLD_MODULE_NAMES = (
    'AVAILABLE',
    'QUOTA_EXHAUSTED',
    'RATE_LIMITED',
    'QUOTA_LAYER',
    'REFUSAL_CODE',
    'FRESH_FOR',
    'MAX_RESET_WINDOW',
    'NO_WRITE_WORKERS',
    '_BASES',
    '_CONDITIONS',
    '_ROUTE_CODES',
    '_LEGACY_USAGE_ROUTES',
    '_TOKEN_FIELDS',
    'ROUTE_PAUSE_WORKERS',
    'ROUTE_PAUSE_PROFILES',
    'ROUTE_FAILURE_LAYER',
    'ROUTE_PAUSE_REFUSAL_CODE',
    'ROUTE_PAUSE_RESUME_COMMAND',
    'ROUTE_FAILURE_COUNT_MAX',
    '_ROUTE_FAILURE_CODES',
    '_ROUTE_NEVER_COUNT_CODES',
    '_ROUTE_RESULT_STATES',
    'ROUTE_PAUSE_FRESH_FOR',
    '_profile',
    'worker_key',
    '_tokens_reported',
    'classify',
    '_stamp',
    '_reset_time',
    'route_failure',
    'route_pause_after',
    'route_pause_resume_step',
    'route_pause_message',
    '_route_count_evidence',
    '_route_entry',
    '_route_failure_count',
    '_route_pause_count',
    'route_pause_code',
    'route_pause_refusal',
    '_write_route_observation',
    '_observe_route',
    'resume_route',
    'observe',
    '_REVIEWER_QUOTA_WORKERS',
    'observe_reviewer',
    '_SLUG_RE',
    '_OWNER_RECOVERY_MARKER',
    '_relay_url_re',
    '_parse_strict_utc',
    'record_owner_recovery',
    '_fresh_availability',
    'fresh_quota_fail',
    'quota_refusal',
    'GW_AGENT_WORKER',
    'GW_AGENT_INFRA_LAYER',
    'GW_AGENT_RATE_LAYER',
    'GW_AGENT_MODEL_LAYER',
    'GW_AGENT_SECURITY_LAYER',
    'GW_AGENT_PROBE_LAYERS',
    'GW_AGENT_FAILURE_CLASSES',
    'GW_AGENT_REFUSALS',
    'GW_AGENT_HOLD_FRESH_FOR',
    '_MODEL_STEP_TWO',
    '_MODEL_STEP_ONE',
    '_MODEL_PAUSE',
    '_GW_HOLD_WRITE_FAILED',
    '_GW_AGENT_LOCAL_REFUSAL_CODES',
    '_model_step_digest',
    '_prior_model_step',
    '_store_key',
    '_observation_view',
    '_observation',
    '_active_fail',
    '_failure_class',
    'classify_gw_agent_failure',
    '_utc_now',
    '_hold_fresh_until',
    '_retry_seconds',
    '_write_observation',
    'record_gw_agent_failure',
    'record_gw_agent_success',
    '_task_failure_unresolved',
    'gw_agent_refusal',
    '_probe_report',
    '_probe_run_reason',
    'probe_gw_agent',
    'record_gw_agent_hold',
    'gw_agent_probe',
    'gw_agent_availability_refusal',
    'record_availability_failure',
    'record_hold',
)


class _DummyStore:
    def __init__(self):
        self.root = 'dummy-store'

    def get_worker_observations(self):
        return {}


class WorkerAvailabilitySplitTests(unittest.TestCase):
    def test_module_sizes_within_bound(self):
        for name in SPLIT_MODULES:
            with self.subTest(module=name):
                path = MODULE_DIR / name
                self.assertTrue(path.is_file())
                self.assertLessEqual(path.stat().st_size, MAX_MODULE_BYTES)

    def test_all_old_module_names_reachable(self):
        for name in OLD_MODULE_NAMES:
            with self.subTest(name=name):
                self.assertTrue(hasattr(worker_availability, name))

    def test_module_object_replacements_seen_across_split_modules(self):
        for name, submodule in (
            ('quota_refusal', worker_availability_quota),
            ('fresh_quota_fail', worker_availability_quota),
            ('gw_agent_refusal', worker_availability_gwprobe),
            ('record_gw_agent_failure', worker_availability_gwprobe),
        ):
            with self.subTest(name=name):
                calls = []

                def replacement(*args, **kwargs):
                    calls.append((args, kwargs))
                    return f'replaced:{name}'

                with patch.object(worker_availability, name, replacement):
                    self.assertIs(getattr(submodule._m, name), replacement)
                    if name == 'record_gw_agent_failure':
                        store = _DummyStore()
                        decision = SimpleNamespace(allowed=True, reason_code=None)
                        with patch.object(
                            worker_availability.worker_dispatch,
                            'evaluate',
                            return_value=decision,
                        ):
                            report = worker_availability_gwprobe.probe_gw_agent(
                                store, call=lambda: False
                            )
                        self.assertEqual(report['status'], 'FAIL')
                        self.assertEqual(len(calls), 1)
                    else:
                        result = getattr(submodule._m, name)('arg')
                        self.assertEqual(result, f'replaced:{name}')
                        self.assertEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()

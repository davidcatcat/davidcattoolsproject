"""#1019 A11c G2: per-run quota availability basis recorded on Developer dispatch.

Tests each availability basis (PASS, FAIL, NO_OBSERVATION, OBSERVATION_EXPIRED,
AVAILABILITY_UNAVAILABLE), TaskStore validation of developer.quota_basis, and
dispatch-gate capture in task_submission_cli. No credential-shaped values
appear here (Owner #763 A).
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool.errors import LLMToolError  # noqa: E402
from llmtool import task_store  # noqa: E402
from llmtool import task_submission_cli as cli  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402
from llmtool import worker_dispatch  # noqa: E402
from test_task_store import record as make_task_record  # noqa: E402
import worker_policy_fixture  # noqa: E402

TASK = '1' * 32
REPO = {'slug': 'davidcatcat/davidcattoolsproject', 'dispatch_issue': 289,
        'dispatch_evidence_pr': 1}


def _stamp(value):
    return value.astimezone(timezone.utc).replace(microsecond=0).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


def _pending_developer(profile='agy', worker_key='agy', quota_basis=None):
    dev = {
        'assignment_id': '2' * 32,
        'selection_source': 'PM',
        'state': 'DEVELOPER_PENDING',
        'provider_profile': profile,
        'provider_type': None,
        'model': None,
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'session_id': 'dev-' + ('3' * 32),
        'source_sha': 'a' * 40,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': ['README.md'],
        'write_paths': ['README.md'],
        'acceptance': ['Update README.md.'],
        'context_sha256': 'b' * 64,
        'egress_basis': 'Bounded synthetic test basis.',
        'input_bytes': 128,
        'max_tokens': None,
        'artifact_format': 'unified_diff',
        'artifact': None,
        'artifact_sha256': None,
        'usage': None,
        'error_code': None,
        'created_at': '2026-11-30T00:00:00Z',
        'execution': None,
    }
    if profile in ('agy', 'claude'):
        dev['owner_assignment_ref'] = None
    if quota_basis is not None:
        dev['quota_basis'] = quota_basis
    return dev


class CaptureQuotaBasisTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / 'tasks'
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        self.store = task_store.TaskStore(self.root)
        self.now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)

    def _record_quota(self, worker, status, *, observed_delta=timedelta(0),
                      fresh_delta=timedelta(minutes=30), source='LOCAL_OBSERVATION'):
        observed = self.now + observed_delta
        fresh_until = self.now + fresh_delta
        digest = hashlib.sha256(f'{worker}:{status}'.encode('utf-8')).hexdigest()
        self.store.record_worker_observation(
            worker_key=worker, layer=wa.QUOTA_LAYER, status=status,
            observed_at=_stamp(observed), fresh_until=_stamp(fresh_until),
            source=source, evidence_sha256=digest)
        return _stamp(observed), _stamp(fresh_until), digest

    def test_no_observation_basis(self):
        basis = cli._capture_quota_basis(self.store, 'agy')
        self.assertEqual(basis, {
            'worker_key': 'agy',
            'layer': 'quota',
            'status': 'NO_OBSERVATION',
            'observed_at': None,
            'fresh_until': None,
            'source': None,
            'evidence_sha256': None,
            'unknown_reason': None,
        })
        self.assertTrue(task_store.valid_quota_basis_value(basis))

    def test_pass_observation_basis_with_identity(self):
        obs, fresh, digest = self._record_quota('agy', 'PASS')
        basis = cli._capture_quota_basis(self.store, 'agy')
        self.assertEqual(basis, {
            'worker_key': 'agy',
            'layer': 'quota',
            'status': 'PASS',
            'observed_at': obs,
            'fresh_until': fresh,
            'source': 'LOCAL_OBSERVATION',
            'evidence_sha256': digest,
            'unknown_reason': None,
        })
        self.assertTrue(task_store.valid_quota_basis_value(basis))

    def test_fail_observation_basis_with_identity(self):
        obs, fresh, digest = self._record_quota('opencode-developer', 'FAIL')
        basis = cli._capture_quota_basis(self.store, 'opencode-developer')
        self.assertEqual(basis, {
            'worker_key': 'opencode-developer',
            'layer': 'quota',
            'status': 'FAIL',
            'observed_at': obs,
            'fresh_until': fresh,
            'source': 'LOCAL_OBSERVATION',
            'evidence_sha256': digest,
            'unknown_reason': None,
        })
        self.assertTrue(task_store.valid_quota_basis_value(basis))

    def test_expired_observation_basis_keeps_identity_and_reason(self):
        obs, fresh, digest = self._record_quota(
            'claude-developer', 'FAIL',
            observed_delta=timedelta(minutes=-40),
            fresh_delta=timedelta(minutes=-10))
        basis = cli._capture_quota_basis(self.store, 'claude-developer')
        self.assertEqual(basis, {
            'worker_key': 'claude-developer',
            'layer': 'quota',
            'status': 'UNKNOWN',
            'observed_at': obs,
            'fresh_until': fresh,
            'source': 'LOCAL_OBSERVATION',
            'evidence_sha256': digest,
            'unknown_reason': 'OBSERVATION_EXPIRED',
        })
        self.assertTrue(task_store.valid_quota_basis_value(basis))

    def test_unavailable_or_broken_store_gives_fixed_unknown_reason(self):
        expected = {
            'worker_key': 'gw-agent',
            'layer': 'quota',
            'status': 'UNKNOWN',
            'observed_at': None,
            'fresh_until': None,
            'source': None,
            'evidence_sha256': None,
            'unknown_reason': 'AVAILABILITY_UNAVAILABLE',
        }
        self.assertEqual(cli._capture_quota_basis(SimpleNamespace(), 'gw-agent'), expected)
        broken = SimpleNamespace(
            get_worker_observations=mock.Mock(
                side_effect=LLMToolError('WORKER_AVAILABILITY_INVALID')))
        self.assertEqual(cli._capture_quota_basis(broken, 'gw-agent'), expected)
        malformed = SimpleNamespace(
            get_worker_observations=mock.Mock(
                return_value={'gw-agent': {'quota': {'status': 'PASS'}}}))
        self.assertEqual(cli._capture_quota_basis(malformed, 'gw-agent'), expected)


class TaskStoreQuotaBasisValidationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / 'tasks'
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        self.policy_path = worker_policy_fixture.install(self)
        patcher = mock.patch.object(worker_dispatch, 'repository_config', return_value=REPO)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.valid_pass = {
            'worker_key': 'agy',
            'layer': 'quota',
            'status': 'PASS',
            'observed_at': '2026-11-30T00:00:00Z',
            'fresh_until': '2026-11-30T00:30:00Z',
            'source': 'LOCAL_OBSERVATION',
            'evidence_sha256': 'c' * 64,
            'unknown_reason': None,
        }

    def test_valid_shapes_round_trip_and_legacy_without_field_stays_valid(self):
        cases = (
            None,
            self.valid_pass,
            dict(self.valid_pass, status='FAIL'),
            {
                'worker_key': 'agy',
                'layer': 'quota',
                'status': 'NO_OBSERVATION',
                'observed_at': None,
                'fresh_until': None,
                'source': None,
                'evidence_sha256': None,
                'unknown_reason': None,
            },
            dict(self.valid_pass, status='UNKNOWN', unknown_reason='OBSERVATION_EXPIRED'),
            {
                'worker_key': 'agy',
                'layer': 'quota',
                'status': 'UNKNOWN',
                'observed_at': None,
                'fresh_until': None,
                'source': None,
                'evidence_sha256': None,
                'unknown_reason': 'AVAILABILITY_UNAVAILABLE',
            },
        )
        for index, basis in enumerate(cases):
            with self.subTest(index=index, status=None if basis is None else basis['status']):
                sub_root = self.root / f'valid-{index}'
                os.mkdir(sub_root, 0o700)
                os.chmod(sub_root, 0o700)
                store = task_store.TaskStore(sub_root)
                record = make_task_record()
                record['schema_version'] = 2
                record['pm_assignment'] = None
                record['developer'] = _pending_developer('agy', 'agy', basis)
                created = store.create(record)
                loaded = store.get(record['task_id'])
                self.assertEqual(created['developer'].get('quota_basis'), basis)
                self.assertEqual(loaded['developer'].get('quota_basis'), basis)

    def test_invalid_quota_basis_rejected(self):
        invalid_cases = (
            'PASS',
            {},
            dict(self.valid_pass, worker_key='opencode-developer'),
            dict(self.valid_pass, layer='runtime'),
            dict(self.valid_pass, status='OK'),
            dict(self.valid_pass, unknown_reason='OBSERVATION_EXPIRED'),
            dict(self.valid_pass, observed_at=None),
            dict(self.valid_pass, evidence_sha256='not-hex'),
            {
                'worker_key': 'agy',
                'layer': 'quota',
                'status': 'NO_OBSERVATION',
                'observed_at': '2026-11-30T00:00:00Z',
                'fresh_until': None,
                'source': None,
                'evidence_sha256': None,
                'unknown_reason': None,
            },
            {
                'worker_key': 'agy',
                'layer': 'quota',
                'status': 'UNKNOWN',
                'observed_at': None,
                'fresh_until': None,
                'source': None,
                'evidence_sha256': None,
                'unknown_reason': 'OBSERVATION_EXPIRED',
            },
            {
                'worker_key': 'agy',
                'layer': 'quota',
                'status': 'UNKNOWN',
                'observed_at': None,
                'fresh_until': None,
                'source': None,
                'evidence_sha256': None,
                'unknown_reason': 'OTHER_REASON',
            },
        )
        for index, bad in enumerate(invalid_cases):
            with self.subTest(index=index):
                sub_root = self.root / f'invalid-{index}'
                os.mkdir(sub_root, 0o700)
                os.chmod(sub_root, 0o700)
                store = task_store.TaskStore(sub_root)
                record = make_task_record()
                record['schema_version'] = 2
                record['pm_assignment'] = None
                record['developer'] = _pending_developer('agy', 'agy', bad)
                with self.assertRaises(LLMToolError):
                    store.create(record)


class DispatchGateQuotaBasisTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve() / 'tasks'
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        self.store = task_store.TaskStore(self.root)
        self.policy_path = worker_policy_fixture.install(self)
        patcher = mock.patch.object(worker_dispatch, 'repository_config', return_value=REPO)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=1)

    def test_delegate_checked_captures_basis_for_allowed_dispatch(self):
        digest = hashlib.sha256(b'agy:PASS').hexdigest()
        self.store.record_worker_observation(
            worker_key='agy', layer=wa.QUOTA_LAYER, status='PASS',
            observed_at=_stamp(self.now),
            fresh_until=_stamp(self.now + timedelta(minutes=30)),
            source='LOCAL_OBSERVATION', evidence_sha256=digest)
        args = SimpleNamespace(
            task_id=TASK, provider='agy', pm_session=None,
            owner_ref=None, executor_task='d6-task')
        captured = []
        passed_objects = []

        def fake_delegate(passed_args, *, store):
            passed_objects.append(passed_args)
            captured.append(getattr(passed_args, '_quota_basis', None))
            return 0

        with mock.patch('llmtool.pm_caller.check_caller'), \
                mock.patch.object(cli, '_auto_direct_replacement', side_effect=lambda a, _s: a), \
                mock.patch.object(cli, '_delegate_with_scope_advice',
                                  side_effect=lambda _a, _s, call: call()), \
                mock.patch.object(cli, 'run_task_delegate', side_effect=fake_delegate):
            rc = cli.run_task_delegate_checked(args, store=self.store)
        self.assertEqual(rc, 0)
        self.assertEqual(len(captured), 1)
        self.assertIs(passed_objects[0], args)
        self.assertEqual(captured[0]['status'], 'PASS')
        self.assertEqual(captured[0]['worker_key'], 'agy')
        self.assertEqual(captured[0]['evidence_sha256'], digest)
        self.assertFalse(hasattr(args, '_quota_basis'))

    def test_developer_quota_basis_recaptures_on_worker_mismatch(self):
        wrong_basis = cli._capture_quota_basis(self.store, 'agy')
        args = SimpleNamespace(_quota_basis=wrong_basis)
        basis = cli._developer_quota_basis(args, self.store, 'opencode-developer')
        self.assertEqual(basis['worker_key'], 'opencode-developer')
        self.assertEqual(basis['status'], 'NO_OBSERVATION')


if __name__ == '__main__':
    unittest.main()

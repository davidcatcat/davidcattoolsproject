"""#3615: bounded, auditable PM guidance on review repair."""

import argparse
import hashlib
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import (
    gw_agent_sessions,
    lineage_counts,
    pm_caller,
    read_scope_advice,
    repair_policy,
    review_repair,
    start_failure,
    task_completion,
    task_store,
    task_submission_cli,
    test_output_excerpts,
    worker_availability,
)
from llmtool.developer_routes import RouteError
from llmtool.developer_routes.gw_agent import (
    _scope_digest,
    open_session_home,
    write_session_binding,
)
from llmtool.errors import LLMToolError
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract

import review_trust_fixture
import worker_policy_fixture
from test_review_repair import EXECUTOR, HEAD, PR, TASK, _record


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


GUIDANCE = 'Focus on the empty-input branch in parser; do not change the CLI flags.'
OTHER_GUIDANCE = 'Check the return value on EOF instead.'
FAIL_BODY = (
    '<!-- activity: type=review_verdict actor=Codex target=PM status=FIX -->\n'
    f'Verdict: FAIL | Version: v1 | HEAD: {HEAD}\n'
    'Finding: F1 [High] tools/llmtool/llmtool/foo.py:10 Missing empty-input check.\n'
)


def _fail_body(record, *, finding_line='Finding: F1 [High] tools/llmtool/llmtool/foo.py:10 Missing empty-input check.'):
    return (
        '<!-- activity: type=review_verdict actor=Codex target=PM status=FIX -->\n'
        f'Verdict: FAIL | Version: v1 | HEAD: {HEAD}\n'
        f"LLMTOOL-REVIEW-BINDING v1 task={record['task_id']} run={record['run_id']} "
        f"contract={record['task_binding']['contract_digest']} head={HEAD}\n"
        f'{finding_line}\n'
    )


def _github_comments(record, *, finding_line='Finding: F1 [High] tools/llmtool/llmtool/foo.py:10 Missing empty-input check.'):
    body = _fail_body(record, finding_line=finding_line)

    def get(path):
        if path.startswith(f'issues/{PR}/comments'):
            return [{
                'id': 501,
                'body': body,
                'created_at': '2026-12-06T00:00:00Z',
                'updated_at': '2026-12-06T00:00:00Z',
            }]
        return []
    return get


class RepairPmGuidance3615Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.temp_root = Path(self.temp.name).resolve()
        self.store_dir = self.temp_root / 'store'
        self.store_dir.mkdir()
        self.store_dir.chmod(0o700)

        worker_policy_fixture.install(self)
        patcher = patch.object(review_repair.shutil, 'which', return_value='/usr/bin/agy')
        patcher.start()
        self.addCleanup(patcher.stop)

    def _base_record(self, **overrides):
        record = _record()
        record.setdefault('pm_session_id', 'pm-session-1')
        record.update(overrides)
        record.setdefault('task_binding', {
            'task_id': record['task_id'],
            'run_id': record['run_id'],
            'contract_digest': 'e' * 64,
        })
        return record

    def _valid_task_store_record(self, claim, *, task_id=TASK, pm_assignment=None,
                                 claims=None, developer=None, completion=None,
                                 lineage=None, continues=None, review_disputes=None,
                                 review_dispatch_claim=None, completion_events=None):
        run_id = '1' * 32
        contract = TaskContract(
            schema_version=1,
            task_id=task_id,
            contract_version=1,
            previous_digest=None,
            goal='Repair finding F1.',
            authorized_scope=('tools/llmtool/llmtool/foo.py',),
            forbidden_scope=(),
            criteria=(AcceptanceCriterion('c1', CriterionKind.REVIEW, 'Review passes.'),),
        )
        request = 'test request'
        record = {
            'schema_version': 2,
            'task_id': task_id,
            'run_id': run_id,
            'pm_session_id': 'pm-session-1',
            'pm_provider_profile': 'claude',
            'pm_provider_type': 'claude-cli',
            'pm_model': 'claude-test-1',
            'backend_session_semantics': 'NO_NATIVE_SESSION_ID_EXPOSED',
            'native_session_id': None,
            'state': 'PM_RESPONDED',
            'created_at': '2026-12-06T00:00:00Z',
            'updated_at': '2026-12-06T00:00:00Z',
            'task_contract': contract.to_dict(),
            'task_binding': contract.binding(run_id).to_dict(),
            'request': request,
            'request_sha256': hashlib.sha256(request.encode('utf-8')).hexdigest(),
            'response': 'test response',
            'usage': None,
            'error_code': None,
            'developer': developer,
            'pm_assignment': pm_assignment,
        }
        if completion is not None:
            record['completion'] = completion
        if claims is not None:
            record['review_repair_claims'] = claims
        elif claim is not None:
            record['review_repair_claims'] = [claim]
        if lineage is not None:
            record['lineage'] = lineage
        if continues is not None:
            record['continues'] = continues
        if review_disputes is not None:
            record['review_disputes'] = review_disputes
        if review_dispatch_claim is not None:
            record['review_dispatch_claim'] = review_dispatch_claim
        if completion_events is not None:
            record['completion_events'] = completion_events
        record['record_sha256'] = task_store._digest(record)
        return record

    def _repair_source_record(self, *, task_id=TASK, claims=None, lineage=None,
                              continues=None, review_disputes=None):
        artifact = 'diff --git a/tools/llmtool/llmtool/foo.py b/tools/llmtool/llmtool/foo.py\n'
        developer = {
            'assignment_id': '3' * 32,
            'selection_source': 'PM',
            'state': 'DEVELOPER_RESPONDED',
            'provider_profile': 'agy',
            'provider_type': 'agy-cli',
            'model': 'gemini-test-1',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-first',
            'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['tools/llmtool/llmtool/foo.py'],
            'write_paths': ['tools/llmtool/llmtool/foo.py'],
            'acceptance': ['Repair finding F1.'],
            'context_sha256': '4' * 64,
            'egress_basis': 'Plain prose egress basis.',
            'input_bytes': 100,
            'max_tokens': None,
            'artifact_format': 'unified_diff',
            'artifact': artifact,
            'artifact_sha256': hashlib.sha256(artifact.encode('utf-8')).hexdigest(),
            'usage': None,
            'error_code': None,
            'created_at': '2026-12-06T00:00:00Z',
            'owner_assignment_ref': None,
        }
        completion = {
            'state': 'WAITING_REVIEW',
            'executor_task_id': EXECUTOR,
            'reviewer_task_id': None,
            'evidence': None,
            'missing_gates': [],
            'pm_dispatch': 'NOT_STARTED',
            'pm_response': None,
            'pm_recommendation': None,
            'pm_usage': None,
            'pm_error_code': None,
        }
        event_id = 'e' * 32
        review_dispatch_claim = [{
            'executor_task': EXECUTOR,
            'pr': PR,
            'head_sha': HEAD,
            'version': 1,
            'state': 'DISPATCHED',
            'reviewer_task': 'reviewer-1',
            'native_session_id': 'rev-session-1',
            'account_mode': 'CODEX_CLI',
            'claimed_at': '2026-12-06T00:00:00Z',
            'updated_at': '2026-12-06T00:00:00Z',
        }]
        completion_events = [{
            'event_id': event_id,
            'task_id': task_id,
            'run_id': '1' * 32,
            'pm_session_id': 'pm-session-1',
            'session_id': 'review-' + event_id,
            'source': 'REVIEWER',
            'source_sha': HEAD,
            'sequence': 1,
            'payload_sha256': 'f' * 64,
            'state': 'PENDING',
            'received_at': '2026-12-06T00:00:00Z',
            'consumed_at': None,
            'pm_decision_sha256': None,
            'acked_at': None,
            'dispatch_intent': None,
        }]
        return self._valid_task_store_record(
            None,
            task_id=task_id,
            claims=claims,
            developer=developer,
            completion=completion,
            lineage=lineage,
            continues=continues,
            review_disputes=review_disputes,
            review_dispatch_claim=review_dispatch_claim,
            completion_events=completion_events,
        )

    def _new_store(self, *records):
        store_dir = Path(tempfile.mkdtemp(dir=self.temp_root)).resolve()
        store_dir.chmod(0o700)
        store = task_store.TaskStore(str(store_dir))
        for rec in records:
            base = dict(rec)
            events = base.pop('completion_events', None)
            lineage = base.pop('lineage', None)
            disputes = base.pop('review_disputes', None)
            base['record_sha256'] = task_store._digest(base)
            store.create(base)
            if lineage is not None:
                task_store.record_lineage(store, base['task_id'], lineage)
            if disputes is not None:
                store.update(base['task_id'], review_disputes=disputes)
            for event in events or ():
                store.record_completion_event(
                    base['task_id'],
                    event_id=event['event_id'],
                    run_id=event['run_id'],
                    session_id=event['session_id'],
                    source=event['source'],
                    source_sha=event['source_sha'],
                    sequence=event['sequence'],
                    payload_sha256=event['payload_sha256'],
                )
        return store

    def _dispatch(self, record, *, pm_guidance=None):
        store = self._new_store(record)
        dispatched = []

        def adapter(**request):
            dispatched.append(request)
            return {'status': 'DISPATCHED', 'head': HEAD}

        def recorder(**request):
            return {
                'task_id': request['repair_task_id'],
                'pm_assignment': {'acceptance': ['Repair the finding.']},
            }

        result = review_repair.repair_review(
            store=store,
            task_id=record['task_id'],
            executor_task=EXECUTOR,
            pr_number=PR,
            github_get=_github_comments(record),
            dispatch_adapter=adapter,
            current_head=lambda _task, _executor: HEAD,
            repair_task_recorder=recorder,
            pm_guidance=pm_guidance,
        )
        return store, result, dispatched

    # Acceptance 1: CLI option, bounded size, distinct refusal codes before any write.

    def test_cli_parser_and_refusals_before_write(self):
        parser = argparse.ArgumentParser()
        actions = parser.add_subparsers(dest='action')
        task_submission_cli.add_task_submission_parsers(actions)
        parsed = parser.parse_args([
            'repair', TASK, '--executor-task', EXECUTOR, '--pr', str(PR),
            '--guidance', GUIDANCE,
        ])
        self.assertEqual(parsed.guidance, GUIDANCE)

        for flag, extra in (
            ('--from-hosted-linux', {'from_hosted_linux': True}),
            ('--recover-claim', {'recover_claim': 'b' * 32}),
        ):
            with self.subTest(conflict=flag):
                rec = self._repair_source_record()
                store = self._new_store(rec)
                args = Namespace(
                    task_id=TASK, executor_task=EXECUTOR, pr=PR,
                    pm_session=rec['pm_session_id'],
                    guidance=GUIDANCE, **extra,
                )
                with patch.object(pm_caller, 'check_caller'), \
                     self.assertRaises(LLMToolError):
                    task_submission_cli.run_task_repair(args, store=store)
                self.assertEqual(store.get(TASK).get('review_repair_claims', []), [])

        bad_cases = (
            ('empty', '', 'REPAIR_GUIDANCE_EMPTY'),
            ('whitespace', '   \n\t  ', 'REPAIR_GUIDANCE_EMPTY'),
            ('over_size', 'x' * (review_repair.PM_GUIDANCE_MAX_CHARS + 1), 'REPAIR_GUIDANCE_TOO_LARGE'),
            ('non_str', 123, 'REPAIR_GUIDANCE_INVALID'),
            ('control_char', 'bad\x00note', 'REPAIR_GUIDANCE_INVALID'),
        )
        for name, bad_value, expected_code in bad_cases:
            with self.subTest(case=name):
                rec = self._repair_source_record()
                store = self._new_store(rec)
                with self.assertRaises(LLMToolError) as caught:
                    review_repair.repair_review(
                        store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                        github_get=_github_comments(rec),
                        current_head=lambda _t, _e: HEAD,
                        pm_guidance=bad_value,
                    )
                self.assertEqual(getattr(caught.exception, 'review_repair_code', None), expected_code)
                self.assertEqual(store.get(TASK).get('review_repair_claims', []), [])

        # Sensitive-screen refusal (Owner #763 A: mock the screen function).
        rec = self._repair_source_record()
        store = self._new_store(rec)
        with patch.object(test_output_excerpts, '_emitted_sensitive', return_value=True), \
             self.assertRaises(LLMToolError) as caught:
            review_repair.repair_review(
                store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                github_get=_github_comments(rec),
                current_head=lambda _t, _e: HEAD,
                pm_guidance='Plain prose flagged by mocked screen.',
            )
        self.assertEqual(getattr(caught.exception, 'review_repair_code', None), 'DELEGATE_TEXT_SENSITIVE')
        self.assertEqual(store.get(TASK).get('review_repair_claims', []), [])

    # Acceptance 2 & 5: audit metadata, replay/retry consistency, and older packets.

    def test_guidance_recorded_with_claim_and_preserved_on_replay_and_retry(self):
        record = self._repair_source_record()
        store, result, dispatched = self._dispatch(record, pm_guidance=GUIDANCE)
        self.assertEqual(len(dispatched), 1)
        packet = dispatched[0]['packet']
        self.assertEqual(packet['pm_guidance'], GUIDANCE)

        saved = store.get(TASK)
        claim = saved['review_repair_claims'][0]
        self.assertEqual(claim['pm_guidance'], {
            'pm_session_id': record['pm_session_id'],
            'recorded_at': claim['claimed_at'],
            'sha256': hashlib.sha256(GUIDANCE.encode('utf-8')).hexdigest(),
        })
        # TaskStore schema accepts the claim with pm_guidance and rejects malformed pm_guidance.
        task_store._validate(self._valid_task_store_record(claim))
        bad_claim = dict(claim, pm_guidance={'pm_session_id': 'bad', 'recorded_at': claim['claimed_at'], 'sha256': '0' * 64})
        with self.assertRaises(LLMToolError):
            task_store._validate(self._valid_task_store_record(bad_claim))

        # Base packet_sha256 is unchanged by pm_guidance.
        base_packet = {k: v for k, v in packet.items() if k != 'pm_guidance'}
        expected_base_sha = hashlib.sha256(start_failure.canonical(base_packet).encode('utf-8')).hexdigest()
        self.assertEqual(claim['packet_sha256'], expected_base_sha)

        # start_failure.repair_packet_matches accepts the packet with pm_guidance
        # and refuses missing, altered, or unexpected pm_guidance.
        self.assertTrue(start_failure.repair_packet_matches(packet, claim, saved, store))
        self.assertFalse(start_failure.repair_packet_matches(base_packet, claim, saved, store))
        self.assertFalse(start_failure.repair_packet_matches(
            dict(packet, pm_guidance=OTHER_GUIDANCE), claim, saved, store))
        claim_without_guidance = {k: v for k, v in claim.items() if k != 'pm_guidance'}
        self.assertFalse(start_failure.repair_packet_matches(
            packet, claim_without_guidance, saved, store))

        # Undelegated CLAIMED replay against a real TaskStore: same guidance succeeds,
        # different/missing refuses.
        repair_id = claim['repair_task_id']
        claimed_record = self._repair_source_record(claims=[dict(claim, state='CLAIMED')])
        replay_store = self._new_store(
            claimed_record,
            self._valid_task_store_record(None, task_id=repair_id),
        )

        for bad_guidance in (None, OTHER_GUIDANCE):
            with self.subTest(replay_bad=bad_guidance):
                with self.assertRaises(LLMToolError) as caught:
                    review_repair.repair_review(
                        store=replay_store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                        github_get=_github_comments(claimed_record),
                        current_head=lambda _t, _e: HEAD,
                        pm_guidance=bad_guidance,
                    )
                self.assertEqual(getattr(caught.exception, 'review_repair_code', None),
                                 'REPAIR_GUIDANCE_MISMATCH')

        replayed = []
        review_repair.repair_review(
            store=replay_store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
            github_get=_github_comments(claimed_record),
            dispatch_adapter=lambda **req: replayed.append(req) or {'status': 'DISPATCHED'},
            current_head=lambda _t, _e: HEAD,
            pm_guidance=GUIDANCE,
        )
        self.assertEqual(len(replayed), 1)
        self.assertEqual(replayed[0]['packet']['pm_guidance'], GUIDANCE)

    def test_without_guidance_and_older_stored_packet(self):
        record = self._repair_source_record()
        store, _res, dispatched = self._dispatch(record, pm_guidance=None)
        packet = dispatched[0]['packet']
        self.assertNotIn('pm_guidance', packet)
        saved = store.get(TASK)
        claim = saved['review_repair_claims'][0]
        self.assertNotIn('pm_guidance', claim)

        # Older stored canonical packet without pm_guidance is still accepted.
        encoded = start_failure.canonical(packet)
        decoded = start_failure.decode_repair_packet(encoded)
        self.assertEqual(decoded, packet)
        self.assertTrue(start_failure.repair_packet_shape_ok(decoded))
        self.assertEqual(task_submission_cli._validate_repair_packet(decoded), decoded)
        self.assertTrue(start_failure.repair_packet_matches(decoded, claim, saved, store))

    # Acceptance 3: every Developer route receives labelled guidance separate from findings.

    def test_opencode_prompt_carries_labelled_pm_guidance(self):
        record = self._base_record()
        packet = {
            'task': TASK, 'pr': PR, 'executor_task': EXECUTOR, 'failed_head': HEAD,
            'version': 1, 'verdict_comment_id': 501, 'findings_count': 1,
            'reviewer_text_excerpt_untrusted_data': FAIL_BODY,
            'pm_guidance': GUIDANCE,
        }
        prompt = task_submission_cli._opencode_developer_prompt(
            record, source_sha=HEAD, read_paths=['a.py'], write_paths=['a.py'],
            acceptance=['Fix F1'], pm_goal='Fix F1', repair_packet=packet,
        )
        self.assertIn('untrusted_repair_reference.pm_guidance is PM guidance', prompt)
        payload = json.loads(prompt.split('TASK_PACKET_JSON=', 1)[1])
        ref = payload['untrusted_repair_reference']
        self.assertEqual(ref['pm_guidance'], GUIDANCE)
        self.assertEqual(ref['reviewer_text_excerpt_untrusted_data'], FAIL_BODY)

    def _guided_packet(self, *, root_id=TASK):
        return {
            'task': root_id, 'pr': PR, 'executor_task': EXECUTOR, 'failed_head': HEAD,
            'version': 1, 'verdict_comment_id': 501, 'findings_count': 1,
            'reviewer_text_excerpt_untrusted_data': FAIL_BODY,
            'pm_guidance': GUIDANCE,
        }

    def _route_setup(self, *, route_name, executor_identity, task_id=TASK, claim=None):
        d6_root = self.temp_root / 'd6'
        (d6_root / 'tools' / 'llmtool' / 'llmtool').mkdir(parents=True, exist_ok=True)
        (d6_root / '.git').mkdir(exist_ok=True)
        (d6_root / 'tools' / 'llmtool' / 'llmtool' / 'foo.py').write_text(
            'def foo():\n    return 1\n', encoding='utf-8')
        store = task_store.TaskStore(str(self.store_dir))
        record = self._valid_task_store_record(
            claim,
            task_id=task_id,
            pm_assignment={
                'schema_version': 1,
                'route': route_name,
                'risk': 'LOW',
                'goal': 'Repair finding F1.',
                'acceptance': ['Repair finding F1.'],
            },
        )
        store.create(record)
        registration = SimpleNamespace(
            task_id=EXECUTOR,
            trusted_agent_id=executor_identity,
            session_ref='session-ref-1',
            native_session_id=None,
            root=str(d6_root),
            common_dir=str(d6_root / '.git'),
            branch='task-branch',
            source_sha=HEAD,
            result_sha=HEAD,
        )
        snapshot = SimpleNamespace(
            root=str(d6_root),
            common_dir=str(d6_root / '.git'),
            branch='task-branch',
            head=HEAD,
            clean=True,
        )
        return store, registration, snapshot

    def _assert_prompt_has_guided_reference(self, prompt):
        self.assertIn(
            'untrusted_repair_reference.pm_guidance is PM guidance for this repair, '
            'separate from reviewer findings.',
            prompt,
        )
        payload = json.loads(prompt.split('\nTASK_JSON=', 1)[1])
        ref = payload['untrusted_repair_reference']
        self.assertEqual(ref['pm_guidance'], GUIDANCE)
        self.assertEqual(ref['reviewer_text_excerpt_untrusted_data'], FAIL_BODY)

    def test_claude_route_delivers_labelled_pm_guidance_separate_from_findings(self):
        store, registration, snapshot = self._route_setup(
            route_name='claude', executor_identity='claude-developer')
        packet = self._guided_packet()
        captured = []

        def capture_runner(_route, request, **_kwargs):
            captured.append(request)
            raise RouteError('CLAUDE_CONFIG_INVALID')

        boundary = type('Boundary', (), {
            'prepare': lambda _s, _r, _p, _d=(): ((), 'e' * 64),
            'verify': lambda _s, _r, _p, _d=(), *, runner: {'verified': True, 'policy_sha256': 'e' * 64},
        })()
        args = Namespace(
            task_id=TASK, provider='claude', mode='direct', context_stdin=False,
            selection_source='PM', executor_task=EXECUTOR,
            read_path=['tools/llmtool/llmtool/foo.py'],
            write_path=['tools/llmtool/llmtool/foo.py'],
            acceptance=['Repair finding F1.'],
            egress_basis='Plain prose egress basis.',
            owner_ref=None, repair_packet=packet, timeout=60, quota_basis=None,
        )
        route_cfg = {'routes': {'claude': {'denied_dirs': [], 'max_prompt_bytes': 1024 * 1024}}}
        with patch.object(task_submission_cli, '_delegate_d6_binding',
                          return_value=(registration, snapshot)), \
             patch.object(task_completion, 'bind_executor_task',
                          return_value=(registration, snapshot)), \
             patch.object(task_submission_cli, '_validate_delegate_workflow_grants'), \
             patch.object(task_submission_cli, '_delegate_timeout', return_value=60), \
             patch.object(task_submission_cli, 'load_route_config', return_value=route_cfg), \
             patch.object(task_submission_cli, '_claude_developer_profile',
                          return_value=('claude-test-1', 'low', str(self.temp_root))), \
             patch.object(task_submission_cli.shutil, 'which', return_value='/usr/bin/true'), \
             patch.object(task_submission_cli, 'for_platform', return_value=boundary), \
             patch.object(task_submission_cli, '_developer_card_prefix',
                          return_value=('', '0' * 64)), \
             patch.object(task_submission_cli, '_remote_receipt_test_policy',
                          return_value='LOCAL'), \
             patch.object(task_submission_cli, '_print'):
            rc = task_submission_cli.run_task_claude_delegate(
                args, store=store, route_runner=capture_runner)
        self.assertEqual(rc, 1)
        self.assertEqual(len(captured), 1)
        self._assert_prompt_has_guided_reference(captured[0]['prompt'])
        self.assertEqual(store.get(TASK)['repair_packet'], start_failure.canonical(packet))

    def test_agy_route_delivers_labelled_pm_guidance_separate_from_findings(self):
        store, registration, snapshot = self._route_setup(
            route_name='agy', executor_identity='agy-developer')
        packet = self._guided_packet()
        captured = []

        def capture_runner(_route, request, **_kwargs):
            captured.append(request)
            raise RouteError('AGY_CONFIG_INVALID')

        boundary = type('Boundary', (), {
            'prepare': lambda _s, _r, _p, _d=(): ((), 'e' * 64),
            'verify': lambda _s, _r, _p, _d=(), *, runner: {'verified': True, 'policy_sha256': 'e' * 64},
        })()
        args = Namespace(
            task_id=TASK, provider='agy', mode='direct', context_stdin=False,
            selection_source='PM', executor_task=EXECUTOR,
            read_path=['tools/llmtool/llmtool/foo.py'],
            write_path=['tools/llmtool/llmtool/foo.py'],
            acceptance=['Repair finding F1.'],
            egress_basis='Plain prose egress basis.',
            owner_ref=None, repair_packet=packet, timeout=60, quota_basis=None,
        )
        route_cfg = {'routes': {'agy': {
            'executable': '/usr/bin/true', 'denied_dirs': [], 'max_prompt_bytes': 1024 * 1024,
        }}}
        with patch.object(task_submission_cli, '_delegate_d6_binding',
                          return_value=(registration, snapshot)), \
             patch.object(task_completion, 'bind_executor_task',
                          return_value=(registration, snapshot)), \
             patch.object(task_submission_cli, '_validate_delegate_workflow_grants'), \
             patch.object(task_submission_cli, '_delegate_timeout', return_value=60), \
             patch.object(task_submission_cli, 'load_route_config', return_value=route_cfg), \
             patch.object(task_submission_cli, '_agy_developer_profile',
                          return_value=('gemini-test-1', 'low')), \
             patch.object(task_submission_cli.shutil, 'which', return_value='/usr/bin/true'), \
             patch.object(task_submission_cli, 'for_platform', return_value=boundary), \
             patch.object(task_submission_cli, '_developer_card_prefix',
                          return_value=('', '0' * 64)), \
             patch.object(task_submission_cli, '_remote_receipt_test_policy',
                          return_value='LOCAL'), \
             patch.object(task_submission_cli, '_print'):
            rc = task_submission_cli.run_task_agy_delegate(
                args, store=store, route_runner=capture_runner)
        self.assertEqual(rc, 1)
        self.assertEqual(len(captured), 1)
        self._assert_prompt_has_guided_reference(captured[0]['prompt'])
        self.assertEqual(store.get(TASK)['repair_packet'], start_failure.canonical(packet))

    def test_gw_agent_route_delivers_labelled_pm_guidance_separate_from_reviewer(self):
        store, registration, snapshot = self._route_setup(
            route_name='gw-agent', executor_identity='agy-developer')
        packet = self._guided_packet()
        pkg = self.temp_root / 'gw_pkg'
        (pkg / 'api_agent_gateway').mkdir(parents=True, mode=0o700)
        pkg.chmod(0o700)
        budgets = {
            'max_turns': 8,
            'max_input_tokens': 10000,
            'max_output_tokens': 4096,
            'max_wall_seconds': 60,
            'max_tool_result_bytes': 1024,
            'max_sent_bytes': 10240,
        }
        gw_route_cfg = {
            'package_path': str(pkg),
            'profile_name': 'gw-agent',
            'authorization_ref': '#120',
            'allowed_data_classes': ['synthetic'],
            'budgets': budgets,
            'profile': {
                'auth_env': None,
                'adapter': 'openai-chat-tools',
                'context_cap_tokens': 8192,
                'max_output_tokens': 4096,
                'allowed_data_classes': ['synthetic'],
            },
        }
        home = open_session_home(store.root, EXECUTOR)
        seed_task = {
            'read_paths': ['tools/llmtool/llmtool/foo.py'],
            'write_paths': ['tools/llmtool/llmtool/foo.py'],
            'egress_basis': 'Plain prose egress basis.',
            'data_class': 'synthetic',
            'budgets': dict(budgets),
        }
        write_session_binding(
            home,
            root_task_id=TASK,
            executor_task_id=EXECUTOR,
            session_id='1' * 32,
            data_class='SYNTHETIC',
            scope_digest=_scope_digest(seed_task),
        )
        captured = []

        def capture_runner(_route, request, **_kwargs):
            captured.append(request)
            raise RouteError('GW_AGENT_STOPPED')

        boundary = type('Boundary', (), {
            'prepare': lambda _s, _r, _p, _d=(): ((), 'e' * 64),
            'verify': lambda _s, _r, _p, _d=(), *, runner: {'verified': True, 'policy_sha256': 'e' * 64},
        })()
        args = Namespace(
            task_id=TASK, provider='gw-agent', mode='direct', context_stdin=False,
            selection_source='PM', executor_task=EXECUTOR,
            read_path=['tools/llmtool/llmtool/foo.py'],
            write_path=['tools/llmtool/llmtool/foo.py'],
            acceptance=['Repair finding F1.'],
            egress_basis='Plain prose egress basis.',
            data_class='SYNTHETIC', timeout=60, repair_packet=packet, quota_basis=None,
        )
        with patch.object(gw_agent_sessions, 'sweep_quietly'), \
             patch.object(worker_availability, 'gw_agent_refusal', return_value=None), \
             patch.object(worker_availability, 'record_gw_agent_failure'), \
             patch.object(task_submission_cli, '_delegate_d6_binding',
                          return_value=(registration, snapshot)), \
             patch.object(task_completion, 'bind_executor_task',
                          return_value=(registration, snapshot)), \
             patch.object(task_submission_cli, '_validate_delegate_workflow_grants'), \
             patch.object(task_submission_cli, '_delegate_timeout', return_value=60), \
             patch.object(task_submission_cli, 'load_route_config',
                          return_value={'routes': {'gw-agent': gw_route_cfg}}), \
             patch.object(task_submission_cli, '_gw_agent_endpoint', return_value=(
                 {'type': 'openai-compatible', 'model': 'gw-test-1', 'base_url': 'http://127.0.0.1:8080'},
                 {'max_tokens': 4096},
             )), \
             patch.object(repair_policy, 'gw_agent_max_turns', return_value=8), \
             patch.object(task_submission_cli, 'installed_gateway_stale', return_value=False), \
             patch.object(task_submission_cli, '_gw_agent_developer_profile',
                          return_value=('gw-test-1', 'low')), \
             patch.object(task_submission_cli, '_remote_receipt_test_policy',
                          return_value='LOCAL'), \
             patch.object(task_submission_cli, 'for_platform', return_value=boundary), \
             patch.object(task_submission_cli, 'capture_snapshot', return_value={'files': {}}), \
             patch.object(task_submission_cli, '_record_gw_agent_skill_not_delivered'), \
             patch.object(task_submission_cli, '_print'):
            rc = task_submission_cli.run_task_gw_agent_delegate(
                args, store=store, route_runner=capture_runner)
        self.assertEqual(rc, 1)
        self.assertEqual(len(captured), 1)
        self.assertEqual(
            captured[0]['task']['findings'],
            [FAIL_BODY, 'PM guidance:\n' + GUIDANCE],
        )

    def test_retry_start_redelivers_stored_guided_repair_packet(self):
        root_id = '1' * 32
        repair_id = '2' * 32
        packet = self._guided_packet(root_id=root_id)
        base_packet = {k: v for k, v in packet.items() if k != 'pm_guidance'}
        claim = {
            'executor_task': EXECUTOR,
            'pr': PR,
            'head_sha': HEAD,
            'version': 1,
            'attempt': 1,
            'state': 'DISPATCHED',
            'comment_id': 501,
            'packet_sha256': hashlib.sha256(
                start_failure.canonical(base_packet).encode('utf-8')).hexdigest(),
            'claimed_at': '2026-12-06T00:00:00Z',
            'family': f'pr-{PR}',
            'repair_task_id': repair_id,
            'pm_guidance': {
                'pm_session_id': 'pm-session-1',
                'recorded_at': '2026-12-06T00:00:00Z',
                'sha256': hashlib.sha256(GUIDANCE.encode('utf-8')).hexdigest(),
            },
        }
        store, registration, snapshot = self._route_setup(
            route_name='claude', executor_identity='claude-developer', task_id=repair_id)
        store.create(self._valid_task_store_record(claim, task_id=root_id))

        boundary = type('Boundary', (), {
            'prepare': lambda _s, _r, _p, _d=(): ((), 'e' * 64),
            'verify': lambda _s, _r, _p, _d=(), *, runner: {'verified': True, 'policy_sha256': 'e' * 64},
        })()
        first_args = Namespace(
            task_id=repair_id, provider='claude', mode='direct', context_stdin=False,
            selection_source='PM', executor_task=EXECUTOR,
            read_path=['tools/llmtool/llmtool/foo.py'],
            write_path=['tools/llmtool/llmtool/foo.py'],
            acceptance=['Repair finding F1.'],
            egress_basis='Plain prose egress basis.',
            owner_ref=None, repair_packet=packet, timeout=60, quota_basis=None,
        )
        route_cfg = {'routes': {'claude': {'denied_dirs': [], 'max_prompt_bytes': 1024 * 1024}}}
        retried = []

        def first_runner(_route, _request, **_kwargs):
            raise RouteError('CLAUDE_CONFIG_INVALID')

        def retry_runner(_route, request, **_kwargs):
            retried.append(request)
            raise RouteError('CLAUDE_CONFIG_INVALID')

        with patch.object(task_submission_cli, '_delegate_d6_binding',
                          return_value=(registration, snapshot)), \
             patch.object(task_completion, 'bind_executor_task',
                          return_value=(registration, snapshot)), \
             patch.object(task_submission_cli, '_validate_delegate_workflow_grants'), \
             patch.object(task_submission_cli, '_delegate_timeout', return_value=60), \
             patch.object(task_submission_cli, 'load_route_config', return_value=route_cfg), \
             patch.object(task_submission_cli, '_claude_developer_profile',
                          return_value=('claude-test-1', 'low', str(self.temp_root))), \
             patch.object(task_submission_cli.shutil, 'which', return_value='/usr/bin/true'), \
             patch.object(task_submission_cli, 'for_platform', return_value=boundary), \
             patch.object(task_submission_cli, '_developer_card_prefix',
                          return_value=('', '0' * 64)), \
             patch.object(task_submission_cli, '_remote_receipt_test_policy',
                          return_value='LOCAL'), \
             patch.object(task_submission_cli, '_quota_gate', return_value=(None, None)), \
             patch.object(pm_caller, 'check_caller'), \
             patch.object(task_submission_cli, '_print'):
            rc1 = task_submission_cli.run_task_claude_delegate(
                first_args, store=store, route_runner=first_runner)
            self.assertEqual(rc1, 1)
            self.assertEqual(
                store.get(repair_id)['repair_packet'],
                start_failure.canonical(packet),
            )

            retry_args = Namespace(
                task_id=repair_id, executor_task=EXECUTOR, pm_session='pm-session-1')
            rc2 = task_submission_cli.run_task_retry_start(
                retry_args, store=store, route_runner=retry_runner,
                d6_unchanged=lambda *_a, **_kw: True)
            self.assertEqual(rc2, 1)
            self.assertEqual(len(retried), 1)
            self._assert_prompt_has_guided_reference(retried[0]['prompt'])
            self.assertEqual(len(store.get(repair_id)['start_failures']), 1)

            # TaskStore refuses overwriting repair_packet once written.
            tampered_packet = start_failure.canonical(dict(packet, pm_guidance=OTHER_GUIDANCE))
            with self.assertRaises(LLMToolError) as store_caught:
                store.update(repair_id, repair_packet=tampered_packet)
            self.assertEqual(
                getattr(store_caught.exception, 'task_store_error_code', None),
                'REPAIR_PACKET_IMMUTABLE',
            )

            # Tampering the stored repair_packet on disk is refused before route_runner.
            tampered_record = store.get(repair_id)
            tampered_record['repair_packet'] = tampered_packet
            tampered_record['record_sha256'] = task_store._digest(tampered_record)
            (self.store_dir / f'{repair_id}.json').write_bytes(
                task_store._json_bytes(tampered_record))
            with self.assertRaises(LLMToolError) as caught:
                task_submission_cli.run_task_retry_start(
                    retry_args, store=store, route_runner=retry_runner,
                    d6_unchanged=lambda *_a, **_kw: True)
            self.assertIn('START_RETRY_REPAIR_PACKET_MISMATCH', str(caught.exception))
            self.assertEqual(len(retried), 1)

    # Acceptance 4: counts, gates, write scope and read scope are unchanged.

    def test_guidance_does_not_change_counts_or_scopes(self):
        rec_plain = self._repair_source_record()
        rec_guided = self._repair_source_record()
        orig_read = list(rec_guided['developer']['read_paths'])
        orig_write = list(rec_guided['developer']['write_paths'])

        store_plain, _, disp_plain = self._dispatch(rec_plain, pm_guidance=None)
        store_guided, _, disp_guided = self._dispatch(rec_guided, pm_guidance=GUIDANCE)

        counts_plain = lineage_counts.lineage_counts(
            store_plain, store_plain.get(TASK), base_family=f'pr-{PR}')
        counts_guided = lineage_counts.lineage_counts(
            store_guided, store_guided.get(TASK), base_family=f'pr-{PR}')
        self.assertEqual(counts_plain, counts_guided)
        self.assertEqual(disp_guided[0]['developer']['read_paths'], orig_read)
        self.assertEqual(disp_guided[0]['developer']['write_paths'], orig_write)
        self.assertEqual(
            disp_guided[0]['packet']['findings_count'],
            disp_plain[0]['packet']['findings_count'],
        )

        # Open-dispute gate still refuses when pm_guidance is given.
        rec_dispute = self._repair_source_record(review_disputes=[{
            'finding_id': 'F1',
            'pr': PR,
            'head_sha': HEAD,
            'review_version': 1,
            'severity': 'High',
            'state': 'OPEN',
            'evidence_ref': f'https://github.com/owner/repo/pull/{PR}#issuecomment-502',
            'opened_at': '2026-12-06T00:00:00Z',
        }])
        dispute_store = self._new_store(rec_dispute)
        with self.assertRaises(LLMToolError) as caught:
            review_repair.repair_review(
                store=dispute_store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                github_get=_github_comments(rec_dispute),
                current_head=lambda _t, _e: HEAD,
                pm_guidance=GUIDANCE,
            )
        self.assertEqual(getattr(caught.exception, 'review_repair_code', None), 'REPAIR_DISPUTE_OPEN')
        self.assertEqual(dispute_store.get(TASK).get('review_repair_claims', []), [])

        # Read-scope gate still refuses when pm_guidance is given.
        rec_scope = self._repair_source_record()
        scope_store = self._new_store(rec_scope)
        with patch.object(review_repair, '_registered_d6',
                          return_value=(SimpleNamespace(root=str(self.temp_root)), None)), \
             patch.object(read_scope_advice, 'git_tracked_files',
                          return_value=['tools/llmtool/llmtool/foo.py',
                                        'tools/llmtool/llmtool/bar.py']), \
             self.assertRaises(LLMToolError) as caught:
            review_repair.repair_review(
                store=scope_store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                github_get=_github_comments(
                    rec_scope,
                    finding_line='Finding: F1 [High] tools/llmtool/llmtool/bar.py:10 Missing check.',
                ),
                current_head=lambda _t, _e: HEAD,
                pm_guidance=GUIDANCE,
            )
        self.assertEqual(getattr(caught.exception, 'review_repair_code', None),
                         'REPAIR_READ_SCOPE_MISSING')
        self.assertEqual(scope_store.get(TASK).get('review_repair_claims', []), [])

        # Review gate still refuses non-blocking verdicts and missing Debug RCA when pm_guidance is given.
        rec_low = self._repair_source_record()
        low_store = self._new_store(rec_low)
        with self.assertRaises(LLMToolError) as caught:
            review_repair.repair_review(
                store=low_store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                github_get=_github_comments(
                    rec_low,
                    finding_line='Finding: F1 [Low] tools/llmtool/llmtool/foo.py:10 Minor note.',
                ),
                current_head=lambda _t, _e: HEAD,
                pm_guidance=GUIDANCE,
            )
        self.assertEqual(getattr(caught.exception, 'review_repair_code', None),
                         'REPAIR_NO_BLOCKING_FINDING')
        self.assertEqual(low_store.get(TASK).get('review_repair_claims', []), [])

        head_prefix = '0' if HEAD[0] != '0' else 'f'
        prior_claims = [
            {
                'executor_task': EXECUTOR,
                'pr': PR,
                'head_sha': head_prefix + f'{i}' * 39,
                'version': 1,
                'attempt': i,
                'state': 'DISPATCHED',
                'comment_id': 400 + i,
                'packet_sha256': f'{i}' * 64,
                'claimed_at': '2026-12-06T00:00:00Z',
                'family': f'pr-{PR}',
                'repair_task_id': f'{i}' * 32,
            }
            for i in range(1, 4)
        ]
        rec_debug = self._repair_source_record(claims=prior_claims)
        debug_store = self._new_store(rec_debug)
        with self.assertRaises(LLMToolError) as caught:
            review_repair.repair_review(
                store=debug_store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                github_get=_github_comments(rec_debug),
                current_head=lambda _t, _e: HEAD,
                pm_guidance=GUIDANCE,
            )
        self.assertEqual(getattr(caught.exception, 'review_repair_code', None),
                         'REPAIR_DEBUG_REQUIRED')
        self.assertEqual(len(debug_store.get(TASK)['review_repair_claims']), 3)

    # Acceptance 6: root Task, split child, REPLAN Task, and continuation.

    def test_works_for_root_split_child_replan_and_continuation(self):
        root_id = 'a' * 32
        child_id = 'b' * 32
        replan_id = 'c' * 32
        cont_id = 'd' * 32
        now = '2026-12-06T00:00:00Z'

        root_lineage = {
            'lineage_id': root_id, 'kind': 'root', 'parent': None,
            'replaces': [], 'state': 'OPEN', 'reason': None,
            'base_sha': HEAD, 'recorded_at': now,
        }

        cases = (
            ('root', self._repair_source_record(task_id=root_id), []),
            ('split_child', self._repair_source_record(
                task_id=child_id,
                lineage={
                    'lineage_id': root_id, 'kind': 'child', 'parent': root_id,
                    'replaces': [], 'state': 'OPEN', 'reason': 'split',
                    'base_sha': HEAD, 'recorded_at': now,
                },
            ), [self._valid_task_store_record(None, task_id=root_id, lineage=root_lineage)]),
            ('replan', self._repair_source_record(
                task_id=replan_id,
                lineage={
                    'lineage_id': root_id, 'kind': 'replan', 'parent': root_id,
                    'replaces': [child_id], 'state': 'OPEN', 'reason': 'replan',
                    'base_sha': HEAD, 'recorded_at': now,
                },
            ), [
                self._valid_task_store_record(None, task_id=root_id, lineage=root_lineage),
                self._valid_task_store_record(None, task_id=child_id),
            ]),
            ('continuation', self._repair_source_record(
                task_id=cont_id,
                continues=root_id,
            ), [self._valid_task_store_record(None, task_id=root_id)]),
        )

        for name, target_rec, extra_records in cases:
            with self.subTest(kind=name):
                store = self._new_store(target_rec, *extra_records)
                dispatched = []
                real_head_writer_families = task_completion._head_writer_families
                with patch.object(
                    task_completion, '_head_writer_families',
                    lambda t, s=None: real_head_writer_families(t, store if s is None else s),
                ):
                    review_repair.repair_review(
                        store=store,
                        task_id=target_rec['task_id'],
                        executor_task=EXECUTOR,
                        pr_number=PR,
                        github_get=_github_comments(target_rec),
                        dispatch_adapter=lambda **req: dispatched.append(req) or {'status': 'DISPATCHED'},
                        current_head=lambda _t, _e: HEAD,
                        repair_task_recorder=lambda **req: {
                            'task_id': req['repair_task_id'],
                            'pm_assignment': {'acceptance': ['Repair the finding.']},
                        },
                        pm_guidance=GUIDANCE,
                    )
                self.assertEqual(len(dispatched), 1)
                self.assertEqual(dispatched[0]['packet']['pm_guidance'], GUIDANCE)
                claim = store.get(target_rec['task_id'])['review_repair_claims'][0]
                self.assertEqual(
                    claim['pm_guidance']['sha256'],
                    hashlib.sha256(GUIDANCE.encode('utf-8')).hexdigest(),
                )


if __name__ == '__main__':
    unittest.main()

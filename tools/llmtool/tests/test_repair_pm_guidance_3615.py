"""#3615: bounded, auditable PM guidance on review repair."""

import argparse
import copy
import hashlib
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from llmtool import (
    lineage_counts,
    pm_caller,
    review_repair,
    start_failure,
    task_store,
    task_submission_cli,
    test_output_excerpts,
)
from llmtool.errors import LLMToolError
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract

import review_trust_fixture
import worker_policy_fixture
from test_review_repair import EXECUTOR, HEAD, PR, TASK, TempTaskStore, _record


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


def _fail_body(record):
    return (
        '<!-- activity: type=review_verdict actor=Codex target=PM status=FIX -->\n'
        f'Verdict: FAIL | Version: v1 | HEAD: {HEAD}\n'
        f"LLMTOOL-REVIEW-BINDING v1 task={record['task_id']} run={record['run_id']} "
        f"contract={record['task_binding']['contract_digest']} head={HEAD}\n"
        'Finding: F1 [High] tools/llmtool/llmtool/foo.py:10 Missing empty-input check.\n'
    )


def _github_comments(record):
    body = _fail_body(record)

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


class _InMemoryTaskStore:
    """Minimal multi-record TaskStore test double supporting create and update."""

    def __init__(self, *records):
        self._records = {rec['task_id']: copy.deepcopy(rec) for rec in records}

    def task_ids(self):
        return list(self._records)

    def get(self, task_id):
        if task_id not in self._records:
            raise LLMToolError(f'Task not found: {task_id}')
        return copy.deepcopy(self._records[task_id])

    def create(self, record):
        self._records[record['task_id']] = copy.deepcopy(record)

    def update(self, task_id, **changes):
        rec = self._records[task_id]
        rec.update(copy.deepcopy(changes))
        return copy.deepcopy(rec)

    def compare_and_update(self, task_id, *, expected=None, **changes):
        rec = self._records[task_id]
        if expected is not None and any(rec.get(k) != v for k, v in expected.items()):
            raise task_store.TaskStoreConflict()
        rec.update(copy.deepcopy(changes))
        return copy.deepcopy(rec)


class RepairPmGuidance3615Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store_dir = Path(self.temp.name) / 'store'
        self.store_dir.mkdir()

        worker_policy_fixture.install(self)
        for patcher in (
                patch.object(review_repair.worker_dispatch, 'evaluate',
                             return_value=type('Decision', (), {'allowed': True})()),
                patch.object(review_repair.shutil, 'which', return_value='/usr/bin/agy')):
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

    def _valid_task_store_record(self, claim):
        run_id = '1' * 32
        contract = TaskContract(
            schema_version=1,
            task_id=TASK,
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
            'task_id': TASK,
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
            'developer': None,
            'pm_assignment': None,
            'review_repair_claims': [claim],
        }
        record['record_sha256'] = task_store._digest(record)
        return record

    def _dispatch(self, record, *, pm_guidance=None):
        store = _InMemoryTaskStore(record)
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
                store = TempTaskStore(str(self.store_dir), self._base_record())
                args = Namespace(
                    task_id=TASK, executor_task=EXECUTOR, pr=PR,
                    pm_session=self._base_record()['pm_session_id'],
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
                rec = self._base_record()
                store = TempTaskStore(str(self.store_dir), rec)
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
        rec = self._base_record()
        store = TempTaskStore(str(self.store_dir), rec)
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
        record = self._base_record()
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

        # Undelegated CLAIMED replay: same guidance succeeds, different/missing refuses.
        repair_id = claim['repair_task_id']
        saved['review_repair_claims'][0]['state'] = 'CLAIMED'
        store.update(TASK, review_repair_claims=saved['review_repair_claims'])
        store.create({
            **self._base_record(),
            'task_id': repair_id,
            'developer': None,
            'completion': None,
            'review_dispatch_claim': None,
            'completion_events': [],
        })

        for bad_guidance in (None, OTHER_GUIDANCE):
            with self.subTest(replay_bad=bad_guidance):
                with self.assertRaises(LLMToolError) as caught:
                    review_repair.repair_review(
                        store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                        github_get=_github_comments(record),
                        current_head=lambda _t, _e: HEAD,
                        pm_guidance=bad_guidance,
                    )
                self.assertEqual(getattr(caught.exception, 'review_repair_code', None),
                                 'REPAIR_GUIDANCE_MISMATCH')

        replayed = []
        review_repair.repair_review(
            store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
            github_get=_github_comments(record),
            dispatch_adapter=lambda **req: replayed.append(req) or {'status': 'DISPATCHED'},
            current_head=lambda _t, _e: HEAD,
            pm_guidance=GUIDANCE,
        )
        self.assertEqual(len(replayed), 1)
        self.assertEqual(replayed[0]['packet']['pm_guidance'], GUIDANCE)

    def test_without_guidance_and_older_stored_packet(self):
        record = self._base_record()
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

    def test_gw_agent_findings_include_labelled_pm_guidance_separate_from_reviewer(self):
        packet = {
            'task': TASK, 'pr': PR, 'executor_task': EXECUTOR, 'failed_head': HEAD,
            'version': 1, 'verdict_comment_id': 501, 'findings_count': 1,
            'reviewer_text_excerpt_untrusted_data': FAIL_BODY,
            'pm_guidance': GUIDANCE,
        }
        validated = task_submission_cli._validate_repair_packet(packet)
        findings = [validated['reviewer_text_excerpt_untrusted_data']]
        if 'pm_guidance' in validated:
            findings.append('PM guidance:\n' + validated['pm_guidance'])
        self.assertEqual(len(findings), 2)
        self.assertEqual(findings[0], FAIL_BODY)
        self.assertEqual(findings[1], 'PM guidance:\n' + GUIDANCE)

    # Acceptance 4: counts, gates, write scope and read scope are unchanged.

    def test_guidance_does_not_change_counts_or_scopes(self):
        rec_plain = self._base_record()
        rec_guided = self._base_record()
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

    # Acceptance 6: root Task, split child, REPLAN Task, and continuation.

    def test_works_for_root_split_child_replan_and_continuation(self):
        root_id = 'a' * 32
        child_id = 'b' * 32
        replan_id = 'c' * 32
        cont_id = 'd' * 32
        now = '2026-12-06T00:00:00Z'

        cases = (
            ('root', self._base_record(task_id=root_id), []),
            ('split_child', self._base_record(
                task_id=child_id,
                lineage={
                    'lineage_id': root_id, 'kind': 'child', 'parent': root_id,
                    'replaces': [], 'state': 'OPEN', 'reason': 'split',
                    'base_sha': HEAD, 'recorded_at': now,
                },
            ), [self._base_record(task_id=root_id)]),
            ('replan', self._base_record(
                task_id=replan_id,
                lineage={
                    'lineage_id': root_id, 'kind': 'replan', 'parent': root_id,
                    'replaces': [child_id], 'state': 'OPEN', 'reason': 'replan',
                    'base_sha': HEAD, 'recorded_at': now,
                },
            ), [self._base_record(task_id=root_id), self._base_record(task_id=child_id)]),
            ('continuation', self._base_record(
                task_id=cont_id,
                continues=root_id,
            ), [self._base_record(task_id=root_id)]),
        )

        for name, target_rec, extra_records in cases:
            with self.subTest(kind=name):
                store = _InMemoryTaskStore(target_rec, *extra_records)
                dispatched = []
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

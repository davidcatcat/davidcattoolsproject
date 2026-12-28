import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from contextlib import redirect_stdout
from unittest.mock import call, patch
from pathlib import Path

from llmtool import review_dispatch
from llmtool import review_result
from llmtool import task_advance
from llmtool import task_drive
from llmtool import task_submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import _json_bytes
from llmtool.cli import main, parser_for_cli


# #2073: drive-calling tests must not depend on a live git checkout (EC2 workdir is not one); production fail-closed is unchanged.
_code_tree_patch = None
# #1019: a merge advance fast-forwards the installed checkout. These merge-path
# tests must never touch a real checkout, so the fast-forward is stubbed here;
# test_task_advance_autoff_1019 tests it against real git repositories.
_fast_forward_patch = None


def setUpModule():
    global _code_tree_patch, _fast_forward_patch
    _code_tree_patch = patch('llmtool.source_freshness.code_tree', return_value='d' * 64)
    _code_tree_patch.start()
    _fast_forward_patch = patch('llmtool.task_advance._fast_forward_installed_checkout',
                                return_value=None)
    _fast_forward_patch.start()


def tearDownModule():
    global _code_tree_patch, _fast_forward_patch
    if _code_tree_patch is not None:
        _code_tree_patch.stop()
    if _fast_forward_patch is not None:
        _fast_forward_patch.stop()


HEAD = 'a' * 40
MAIN_SHA = 'e' * 40
PR = {'number': 17, 'head': {'sha': HEAD}, 'merged': False}


def base_record(**changes):
    record = {
        'task_id': '1' * 32, 'run_id': '2' * 32,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                      'evidence': {'result': {'result_head': HEAD}}},
        'review_dispatch_claim': [], 'review_repair_claims': [],
        'completion_events': [],
        'remote_test_outcomes': [{'result': 'ADMISSION_DENIED',
            'code': 'MODULE_NOT_ADMITTED', 'executor_task': 'executor-1',
            'sha': HEAD, 'modules': []}],
    }
    record.update(changes)
    return record


def start_failed_repair_record(**changes):
    """A repair Task whose Claude delegate stopped before its process (#2188 checks 1-5)."""
    record = {
        'task_id': '3' * 32, 'state': 'PM_RESPONDED',
        'developer': {
            'state': 'BLOCKED', 'provider_profile': 'claude',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'error_code': 'CLAUDE_CONFIG_INVALID', 'artifact': None,
            'artifact_sha256': None, 'usage': None, 'execution': None,
        },
        'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_EXECUTOR',
                       'evidence': {'result_head': None}},
        'completion_events': [], 'review_repair_claims': [],
    }
    record.update(changes)
    return record


def d6(clean=True, recorded=HEAD):
    return {'root': '/repo/task', 'task_id': 'executor-1', 'result_head': HEAD,
            'recorded_result_head': recorded, 'registered_result_head': recorded,
            'dirty': not clean}


def remote_receipt(record, *, source_sha=HEAD, result='PASS', excerpt=None,
                   executor_task='executor-1', **changes):
    receipt = {
        'task_id': record['task_id'], 'run_id': record['run_id'],
        'executor_task': executor_task, 'source_sha': source_sha,
        'result': result, 'modules': ['test_task_advance'],
        'ran_total': 1, 'elapsed_s': 0.01,
    }
    if result == 'PASS':
        receipt.update(final=['OK'], failures=[])
    if excerpt is not None:
        receipt['failure_excerpt'] = excerpt
    receipt.update(changes)
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    return receipt


def green_linux_ci(path, pr=PR):
    if path.startswith('commits/') and path.endswith('/check-runs?per_page=100'):
        head = path[len('commits/'):].split('/', 1)[0]
        return {'total_count': 1, 'check_runs': [{'id': 1, 'name': 'check (Linux 3.14)',
            'head_sha': head, 'status': 'completed', 'conclusion': 'success'}]}
    if path.startswith('pulls/') and path.endswith('/files?per_page=100'):
        return [{'filename': 'src/module.py'}]
    if path.startswith('issues/') and path.endswith('/comments?per_page=100'):
        # #2602 item n: the review dispatch security gate reads PR issue comments.
        return []
    if path.startswith('pulls/'):
        return pr
    return []


def with_current_main(github_get, status='ahead'):
    """Answer the merge step's current-main reads, then defer to github_get."""
    def read(path):
        if path == 'branches/main':
            return {'commit': {'sha': MAIN_SHA}}
        if path == f'compare/{MAIN_SHA}...{HEAD}':
            return {'status': status}
        return github_get(path)
    return read


class _FormalReviewRequiredCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        patcher = patch.object(task_advance.formal_review_setting, 'required',
                               return_value=True)
        patcher.start()
        cls.addClassCleanup(patcher.stop)


class TaskAdvanceMergeDocsRuleTests(_FormalReviewRequiredCase):
    """_merge_checks must use the shared docs-only rule of CI and task complete."""

    def _checks(self, filenames, names):
        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'mergeable': True}

        def github_get(path):
            if path.startswith('commits/') and path.endswith('/check-runs?per_page=100'):
                runs = [{'id': index + 1, 'name': name, 'head_sha': HEAD,
                         'status': 'completed', 'conclusion': 'success'}
                        for index, name in enumerate(names)]
                return {'total_count': len(runs), 'check_runs': runs}
            if path.startswith('pulls/') and path.endswith('/files?per_page=100'):
                return [{'filename': name} for name in filenames]
            return pr

        return task_advance._merge_checks({}, 17, HEAD, pr, github_get)

    def test_skills_json_and_docs_markdown_need_only_docs_check(self):
        self.assertIsNone(self._checks(['.claude/skills/x.json', 'docs/y.md'], ['check (docs)']))

    def test_deep_llmtool_markdown_needs_code_checks(self):
        self.assertEqual(
            self._checks(['tools/llmtool/llmtool/deep/z.md'], ['check (docs)']),
            'MERGE_REQUIRED_CHECK_MISSING')
        self.assertEqual(
            self._checks(['tools/llmtool/llmtool/deep/z.md'],
                         ['check (docs)', 'check (Linux 3.14)']),
            'MERGE_REQUIRED_CHECK_MISSING')
        # Markdown also sets the workflow's docs flag, so check (docs) is required too.
        self.assertEqual(
            self._checks(['tools/llmtool/llmtool/deep/z.md'],
                         ['check (Linux 3.14)', 'check (macOS 3.13)']),
            'MERGE_REQUIRED_CHECK_MISSING')
        self.assertIsNone(
            self._checks(['tools/llmtool/llmtool/deep/z.md'],
                         ['check (Linux 3.14)', 'check (docs)', 'check (macOS 3.13)']))

    def test_top_level_readme_stays_docs_only(self):
        self.assertIsNone(self._checks(['README.md'], ['check (docs)']))


class TaskAdvanceTests(_FormalReviewRequiredCase):
    def _completed_codex_review(self, verdict, *, recorded=True, finding=True):
        task_id, run_id, contract_digest = '1' * 32, '2' * 32, 'd' * 64
        body = (f'<!-- activity: type=review_verdict actor=Codex target=PM status={verdict} -->\n'
                f'Verdict: {verdict} | Version: v1 | HEAD: {HEAD}\n')
        if verdict == 'PASS':
            body += 'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
        body += (f'LLMTOOL-REVIEW-BINDING v1 task={task_id} run={run_id} '
                 f'contract={contract_digest} head={HEAD}\n')
        if verdict != 'PASS' and finding:
            body += 'Finding: the changed branch loses the retry count.\n'
        claim = {
            'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD,
            'version': 1, 'state': 'COMPLETED', 'updated_at': '2026-10-28T00:00:00Z',
            'review_result': {
                'task_id': task_id, 'run_id': run_id,
                'contract_digest': contract_digest, 'head': HEAD,
                'verdict': verdict, 'review_text': body,
            },
        }
        record = base_record(
            schema_version=2, pm_session_id='pm-session',
            task_binding={'contract_digest': contract_digest},
            developer={'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude'},
            review_dispatch_claim=[claim])
        if recorded:
            outcome = 'REVIEW_PASS' if verdict == 'PASS' else 'REVIEW_FAIL'
            identity = {'task': task_id, 'run': run_id, 'head': HEAD,
                        'version': 1, 'outcome': outcome, 'comment_id': 0}
            event_id = hashlib.sha256(json.dumps(
                identity, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:32]
            record['completion_events'] = [{
                'event_id': event_id, 'source': 'REVIEWER', 'source_sha': HEAD,
                'version': 1, 'outcome': outcome,
            }]
        return record, claim

    def test_cli_route(self):
        parsed = parser_for_cli().parse_args(['task', 'advance', '1' * 32, '--pr', '17'])
        self.assertEqual(parsed.action, 'advance')
        self.assertFalse(parsed.merge)
        with patch('llmtool.task_submission_cli.run_task_advance', return_value=0) as handler:
            self.assertEqual(main(['task', 'advance', '1' * 32, '--pr', '17']), 0)
        handler.assert_called_once()
        with patch('llmtool.task_submission_cli.run_task_advance', return_value=0) as handler:
            self.assertEqual(main(['task', 'advance', '1' * 32, '--pr', '17', '--merge']), 0)
        self.assertTrue(handler.call_args.args[0].merge)
        # #1124: the adapter runs only for the Task's own PM session.
        native = '3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e'
        owner_store = type('Store', (), {
            'get': lambda self, _task_id: {'pm_session_id': 'pm-' + native}})()
        for argv, expected in ((['task', 'advance', '1' * 32], False),
                               (['task', 'advance', '1' * 32, '--merge'], True)):
            args = parser_for_cli().parse_args(argv + ['--pm-session', native])
            with patch('llmtool.task_advance.advance', return_value={'codes': []}) as advance, \
                    patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': '',
                                            'CODEX_THREAD_ID': ''}), \
                    redirect_stdout(io.StringIO()):
                task_submission_cli.run_task_advance(args, store=owner_store)
            self.assertEqual(advance.call_args.kwargs['merge'], expected)

    def test_claude_result_route_and_advance(self):
        parsed = parser_for_cli().parse_args([
            'task', 'claude-result', '1' * 32, '--executor-task', 'executor-1',
            '--head', HEAD, '--pm-session', 'pm-session'])
        self.assertEqual(parsed.action, 'claude-result')
        with patch('llmtool.task_submission_cli.run_task_claude_result', return_value=0) as handler:
            self.assertEqual(main([
                'task', 'claude-result', '1' * 32, '--executor-task', 'executor-1',
                '--head', HEAD, '--pm-session', 'pm-session']), 0)
        handler.assert_called_once()
        with self.assertRaises(SystemExit):
            parser_for_cli().parse_args([
                'task', 'claude-result', '1' * 32, '--executor-task', 'executor-1',
                '--head', HEAD])
        record = base_record(developer={
            'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude',
            'claude_result': {'executor_task_id': 'executor-1', 'head_sha': HEAD,
                              'recorded_at': '2026-10-29T00:00:00Z'},
        })
        self.assertEqual(task_advance.decide(record, d6(), PR, {}), 'DISPATCH_REVIEW')

    def test_developer_attention_and_publish_gates(self):
        blocked = base_record(developer={'state': 'DEVELOPER_OUTCOME_UNKNOWN'})
        self.assertEqual(task_advance.decide(blocked, d6(), PR, {}), 'DEVELOPER_ATTENTION')
        self.assertEqual(task_advance.decide(base_record(), d6(False), PR, {}), 'PUBLISH')
        self.assertEqual(task_advance.decide(base_record(), d6(recorded=None), PR, {}), 'PUBLISH')
        self.assertEqual(task_advance.decide(base_record(), d6(), None, {}), 'PUBLISH')
        self.assertEqual(task_advance.decide(base_record(), d6(),
            {'number': 17, 'head': {'sha': 'b' * 40}}, {}), 'PUBLISH')

    def test_advance_executes_publish_and_returns_only_bounded_fields(self):
        record = base_record(developer={'state': 'DEVELOPER_RESPONDED',
                                        'write_paths': ['allowed.txt']})
        store = type('S', (), {'get': lambda self, _id: record,
                               'record_published_pr': lambda *_: None})()
        binding = {'root': '/d6', 'common_dir': '/canonical/.git',
                   'branch': 'feat/task', 'task_id': '3' * 32, 'result_head': HEAD,
                   'recorded_result_head': None, 'dirty': True, 'state': 'DIRTY'}
        published = {'pr': 17, 'head': HEAD}
        with patch.object(task_advance, '_d6_snapshot', return_value=binding), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_publish_task', return_value=published) as publish:
            result = task_advance.advance(task_id=record['task_id'], store=store,
                publish_git_runner=lambda *_args: None,
                publish_gh_runner=lambda *_args: None,
                record_result_call=lambda **_kwargs: None)
        publish.assert_called_once()
        self.assertEqual(result, {'task_id': record['task_id'], 'codes': [],
                                  'pr': 17, 'head': HEAD})

    def _advance_no_claim(self, pr):
        record = base_record()
        store = type('S', (), {'get': lambda self, _id: record})()
        dispatched = []
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, github_get=lambda path: green_linux_ci(path, pr),
                dispatch_review_call=lambda **kwargs: dispatched.append(kwargs) or {})
        return result, dispatched

    def test_advance_merged_pr_without_claim_never_dispatches_review(self):
        merged = dict(PR, merged=True, merge_commit_sha='c' * 40)
        self.assertEqual(task_advance.decide(base_record(), d6(), merged, {}),
                         'PR_MERGED_NO_REVIEW')
        result, dispatched = self._advance_no_claim(merged)
        self.assertEqual(dispatched, [])
        self.assertEqual(result['step'], 'PR_MERGED_NO_REVIEW')
        self.assertNotEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertIn('PR_MERGED_NO_REVIEW', result['codes'])
        self.assertIsNone(result['result'])

    def test_advance_open_pr_without_claim_still_dispatches_review(self):
        result, dispatched = self._advance_no_claim(dict(PR))
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(dispatched[0]['pr_number'], 17)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')

    def test_dispatch_unknown_result_and_review_outcomes(self):
        self.assertEqual(task_advance.decide(base_record(), d6(), PR, {}), 'DISPATCH_REVIEW')
        claim = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'CLAIMED'}
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, {}),
                         'REVIEW_OUTCOME_UNKNOWN')
        claim['state'] = 'DISPATCHED'
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, {}),
                         'RECORD_REVIEW_RESULT')
        claim['state'] = 'COMPLETED'
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, {}),
                         'RECORD_REVIEW_RESULT')
        related = {'events': [{'source': 'REVIEWER', 'source_sha': HEAD,
                               'version': 1, 'outcome': 'REVIEW_BLOCKED'}]}
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, related),
                         'REVIEWER_ATTENTION')
        related['events'][0]['outcome'] = 'REVIEW_FAIL'
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, related),
                         'REPAIR_REVIEW')
        related['repair_claims'] = [{'head_sha': HEAD, 'state': 'DISPATCHED',
                                     'repair_state': 'RUNNING'}]
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, related),
                         'WAITING_REPAIR')
        related['repair_claims'][0]['repair_state'] = 'UNAVAILABLE'
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, related),
                         'REPAIR_RETRY')
        related['repair_claims'][0]['repair_state'] = 'BLOCKED'
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, related),
                         'REPAIR_RETRY')
        related['repair_claims'][0]['repair_state'] = 'OUTPUT_REJECTED'
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, related),
                         'REPAIR_RETRY')
        related['repair_claims'][0]['repair_state'] = 'UNKNOWN'
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, related),
                         'REPAIR_OUTCOME_UNKNOWN')
        related['repair_claims'][0]['repair_state'] = 'RECORD_UNAVAILABLE'
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, related),
                         'DEVELOPER_ATTENTION')
        related['repair_claims'][0]['repair_state'] = 'RESPONDED'
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(), PR, related),
                         'PUBLISH')
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]), d6(False), PR, related),
                         'PUBLISH')
        new_head = 'b' * 40
        self.assertEqual(task_advance.decide(base_record(review_dispatch_claim=[claim]),
            {'root': '/repo/task', 'result_head': new_head, 'recorded_result_head': new_head,
             'dirty': False}, {'number': 17, 'head': {'sha': new_head}},
            {'events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                         'outcome': 'REVIEW_FAIL'}], 'repair_claims': []}), 'RUN_REMOTE_TEST')
        repaired_record = base_record(
            review_dispatch_claim=[claim],
            remote_test_receipts=[remote_receipt(
                base_record(), source_sha=new_head)])
        self.assertEqual(task_advance.decide(repaired_record,
            {'root': '/repo/task', 'result_head': new_head, 'recorded_result_head': new_head,
             'dirty': False}, {'number': 17, 'head': {'sha': new_head}},
            {'events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                         'outcome': 'REVIEW_FAIL'}], 'repair_claims': []}), 'DISPATCH_REVIEW')

    def test_advance_requires_exact_head_remote_test_then_dispatches_idempotently(self):
        class Store:
            def __init__(self):
                self.record = base_record()
            def get(self, _task_id):
                return self.record

        store = Store()
        store.record['remote_test_outcomes'] = []
        calls = []
        def remote_test(args, *, store):
            calls.append((args.sha, args.executor_task, args.ref))
            store.record.setdefault('remote_test_receipts', []).append(
                remote_receipt(store.record))
            return 0
        dispatched = []
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance.test_place_selection, 'display',
                          side_effect=lambda name: name), \
             patch.object(task_submission_cli, 'run_task_remote_test', side_effect=remote_test):
            first = task_advance.advance(task_id=store.record['task_id'], store=store,
                pr_number=17, dispatch_review_call=lambda **kwargs: dispatched.append(kwargs),
                publish_gh_runner=lambda *_args: type('R', (), {'returncode': 0})())
            second = task_advance.advance(task_id=store.record['task_id'], store=store,
                pr_number=17, github_get=green_linux_ci,
                dispatch_review_call=lambda **kwargs: dispatched.append(kwargs))
        self.assertEqual(first['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(first['result'], {'task_id': store.record['task_id'],
            'executor_task': 'executor-1', 'head': HEAD,
            'remote_test': {'result': 'PASS', 'modules': ['test_task_advance'],
                            'ran_total': 1, 'elapsed_s': 0.01,
                            'receipt_digest': store.record['remote_test_receipts'][0]
                                ['receipt_digest'][:8],
                            'hosted_run_id': None, 'host': 'ec2-1'}})
        self.assertEqual(second['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls, [(HEAD, 'executor-1', 'refs/pull/17/head')])
        self.assertEqual(len(dispatched), 1)

    def test_review_repair_advances_from_registered_d6_without_changing_cwd(self):
        new_head = 'b' * 40
        record = base_record(
            review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                    'state': 'DISPATCHED'}],
            completion_events=[{'source': 'REVIEWER', 'source_sha': HEAD,
                                'version': 1, 'outcome': 'REVIEW_FAIL'}])
        class Store:
            def __init__(self):
                self.record = record
            def get(self, _task_id):
                return self.record

            def record_published_pr(self, _task_id, pr, head):
                self.record['published_pr'] = {'pr': pr, 'head_sha': head}

        store = Store()
        snapshot = {'root': '/registered/d6', 'result_head': HEAD,
                    'recorded_result_head': HEAD, 'registered_result_head': HEAD,
                    'dirty': False}
        published, dispatched = [], []
        def repair(**_kwargs):
            snapshot['dirty'] = True
            return {'repair_task_id': 'repair-task'}
        def publish(*_args, **_kwargs):
            published.append(snapshot['root'])
            snapshot.update(result_head=new_head, recorded_result_head=new_head,
                            registered_result_head=new_head, dirty=False)
            return {'pr': 17, 'head': new_head}
        def remote_test(_args, *, store):
            store.record.setdefault('remote_test_receipts', []).append(
                remote_receipt(store.record, source_sha=new_head))
            return 0
        def dispatch(**kwargs):
            dispatched.append((kwargs, snapshot['result_head']))
            return {'state': 'DISPATCHED'}

        initial_cwd = os.getcwd()
        with patch.object(task_advance, '_d6_snapshot', side_effect=lambda *_args: dict(snapshot)), \
             patch.object(task_advance, '_pr_snapshot', side_effect=lambda *_args: {
                 'number': 17, 'head': {'sha': snapshot['result_head']}, 'merged': False}), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_publish_task', side_effect=publish), \
             patch.object(task_submission_cli, 'run_task_remote_test', side_effect=remote_test):
            repaired = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, repair_review_call=repair, github_get=lambda _path: [])
            published_result = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, github_get=lambda _path: [])
            tested = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, github_get=lambda _path: [],
                publish_gh_runner=lambda *_args: type('R', (), {'returncode': 0})())
            reviewed = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, github_get=green_linux_ci, dispatch_review_call=dispatch)

        self.assertEqual(repaired['step'], 'REPAIR_REVIEW')
        self.assertEqual(published_result, {'task_id': record['task_id'], 'codes': [],
                                             'pr': 17, 'head': new_head})
        self.assertEqual([tested['step'], reviewed['step']],
                         ['RUN_REMOTE_TEST', 'DISPATCH_REVIEW'])
        self.assertEqual(published, ['/registered/d6'])
        self.assertEqual(dispatched[0][0]['version'], 2)
        self.assertEqual(dispatched[0][1], new_head)
        self.assertEqual(os.getcwd(), initial_cwd)

    def test_partial_pass_does_not_satisfy_large_remote_test_gate(self):
        modules = [f'test_large_{index:02d}' for index in range(11)]
        # A historical count denial must not skip the now-admitted test run.
        record = base_record(developer={
            'read_paths': [f'tools/llmtool/tests/{name}.py' for name in modules]})

        def receipt(names):
            return remote_receipt(
                record, modules=names, final=['OK'] * len(names), ran_total=len(names),
                module_results=[dict(module=name, ran=1, skipped=0, final='OK') for name in names])

        self.assertIsNone(task_advance._remote_test_status(record, d6())[0])
        record['remote_test_receipts'] = [receipt(modules[:8])]
        self.assertIsNone(task_advance._remote_test_status(record, d6())[0])
        self.assertIsNone(task_advance._remote_test_receipt_summary(record, HEAD))
        record['remote_test_receipts'].append(receipt(modules))
        self.assertEqual(task_advance._remote_test_status(record, d6())[0], 'PASS')
        self.assertEqual(task_advance._remote_test_receipt_summary(record, HEAD)['modules'], modules)

    def test_old_head_remote_test_receipt_does_not_satisfy_gate(self):
        record = base_record(remote_test_receipts=[remote_receipt(
            base_record(), source_sha='b' * 40)])
        record['remote_test_outcomes'] = []
        self.assertEqual(task_advance.decide(record, d6(), PR, {}), 'RUN_REMOTE_TEST')

    def test_remote_test_gate_does_not_override_existing_review_states(self):
        record = base_record(remote_test_outcomes=[])
        claim = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'CLAIMED'}
        record['review_dispatch_claim'] = [claim]
        self.assertEqual(task_advance.decide(record, d6(), PR, {}),
                         'REVIEW_OUTCOME_UNKNOWN')

        claim['state'] = 'DISPATCHED'
        self.assertEqual(task_advance.decide(record, d6(), PR, {}),
                         'RECORD_REVIEW_RESULT')

        related = {'events': [{'source': 'REVIEWER', 'source_sha': HEAD,
                               'version': 1, 'outcome': 'REVIEW_FAIL'}]}
        self.assertEqual(task_advance.decide(record, d6(), PR, related), 'REPAIR_REVIEW')

        related['events'][0]['outcome'] = 'REVIEW_PASS'
        record['completion'] = {'executor_task_id': 'executor-1',
            'state': 'PM_EVIDENCE_READY', 'evidence': {
                'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}}
        self.assertEqual(task_advance.decide(record, d6(), PR, related),
                         'READY_FOR_INTEGRATION')

    def test_remote_test_fail_uses_repair_path_with_excerpt(self):
        record = base_record(remote_test_receipts=[remote_receipt(
            base_record(), result='FAIL', excerpt='FAIL: test_example\nAssertionError: café')])
        store = type('S', (), {'get': lambda self, _id: record,
                               'task_ids': lambda self: [record['task_id']]})()
        seen = {}
        def repair(**kwargs):
            seen.update(kwargs)
            return {'state': 'DISPATCHED'}
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR):
            result = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, cwd='/repo/task', repair_review_call=repair)
        self.assertEqual(result['step'], 'REPAIR_REVIEW')
        self.assertEqual(seen['remote_test_receipt']['failure_excerpt'],
                         'FAIL: test_example\nAssertionError: café')

    def test_tampered_remote_test_receipt_is_skipped(self):
        receipt = remote_receipt(base_record(), result='FAIL', excerpt='failure')
        receipt['failure_excerpt'] = 'tampered'
        record = base_record(remote_test_receipts=[receipt])
        self.assertEqual(task_advance._remote_test_status(record, d6()),
                         ('ADMISSION_DENIED', None, None))

    def test_timeout_and_sha_mismatch_receipts_keep_their_current_results(self):
        single_timeout = base_record(remote_test_outcomes=[{
            'result': 'TIMEOUT', 'executor_task': 'executor-1',
            'sha': HEAD, 'modules': ['test_task_advance'],
        }])
        self.assertEqual(task_advance.decide(single_timeout, d6(), PR, {}),
                         'RUN_REMOTE_TEST')
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_run_remote_test', return_value={}):
            single_result = task_advance.advance(
                task_id=single_timeout['task_id'],
                store=type('S', (), {'get': lambda self, _id: single_timeout})(),
                pr_number=17)
        self.assertEqual(single_result['step'], 'RUN_REMOTE_TEST')

        # #2602 item k: the second timeout on this commit waits for the Owner.
        record = base_record(remote_test_outcomes=[
            {'result': 'TIMEOUT', 'executor_task': 'executor-1',
             'sha': HEAD, 'modules': ['test_task_advance']},
            {'result': 'TIMEOUT', 'executor_task': 'executor-1',
             'sha': HEAD, 'modules': ['test_task_advance']},
        ])
        self.assertEqual(task_advance.decide(record, d6(), PR, {}), 'WAITING_OWNER')
        store = type('S', (), {'get': lambda self, _id: record})()
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR):
            result = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17)
        self.assertEqual(result['step'], 'WAITING_OWNER')
        self.assertEqual(result['codes'], ['REMOTE_TEST_TIMEOUT', 'OWNER_NOTICE'])

        # A SHA_MISMATCH receipt keeps its current needs-attention result.
        record = base_record(remote_test_receipts=[remote_receipt(
            base_record(), result='SHA_MISMATCH')])
        self.assertEqual(task_advance.decide(record, d6(), PR, {}), 'NEEDS_ATTENTION')
        store = type('S', (), {'get': lambda self, _id: record})()
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR):
            result = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17)
        self.assertEqual(result['step'], 'NEEDS_ATTENTION')
        self.assertEqual(result['codes'], ['REMOTE_TEST_SHA_MISMATCH'])

    def test_no_admitted_modules_admission_denied_allows_review(self):
        record = base_record(remote_test_outcomes=[{
            'result': 'ADMISSION_DENIED', 'code': 'MODULE_NOT_ADMITTED',
            'executor_task': 'executor-1', 'sha': HEAD, 'modules': [],
        }])
        self.assertEqual(task_advance.decide(record, d6(), PR, {}), 'DISPATCH_REVIEW')

    def test_completed_codex_pass_with_recorded_event_reaches_integration(self):
        record, claim = self._completed_codex_review('PASS')
        outcomes = task_advance._review_outcomes(
            record, [claim], lambda _path: self.fail('completed review must not fetch GitHub'))
        self.assertEqual(outcomes, [{'source': 'REVIEWER', 'source_sha': HEAD,
                                     'version': 1, 'outcome': 'REVIEW_PASS',
                                     'findings_count': 0}])
        record['completion'] = {'state': 'PM_EVIDENCE_READY', 'evidence': {
            'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}}
        self.assertEqual(task_advance.decide(record, d6(), PR, {'events': outcomes}),
                         'READY_FOR_INTEGRATION')

    def test_completed_codex_fail_with_recorded_event_requests_repair(self):
        record, claim = self._completed_codex_review('FAIL')
        outcomes = task_advance._review_outcomes(
            record, [claim], lambda _path: self.fail('completed review must not fetch GitHub'))
        self.assertEqual(outcomes, [{'source': 'REVIEWER', 'source_sha': HEAD,
                                     'version': 1, 'outcome': 'REVIEW_FAIL',
                                     'findings_count': 1}])
        self.assertEqual(task_advance.decide(record, d6(), PR, {'events': outcomes}),
                         'REPAIR_REVIEW')

    def test_completed_fail_without_finding_stops_with_no_repair_claim(self):
        record, claim = self._completed_codex_review('FAIL', finding=False)
        outcomes = task_advance._review_outcomes(
            record, [claim], lambda _path: self.fail('completed review must not fetch GitHub'))
        self.assertEqual(outcomes[0]['findings_count'], 0)
        self.assertEqual(task_advance.decide(record, d6(), PR, {'events': outcomes}),
                         'REVIEW_NO_CODE_FINDING')

        class Store:
            writes = 0

            def get(self, _task_id):
                return record

            def compare_and_update(self, *_args, **_kwargs):
                Store.writes += 1

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch('llmtool.task_advance.shutil.which', return_value='/bin/claude'):
            result = task_advance.advance(
                task_id=record['task_id'], store=Store(), pr_number=17, cwd='/repo/task',
                repair_review_call=lambda **_kwargs: self.fail('no repair may start'),
                github_get=lambda _path: [])
        self.assertEqual(result['step'], 'REVIEW_NO_CODE_FINDING')
        self.assertEqual(result['codes'], ['REVIEW_NO_CODE_FINDING'])
        self.assertEqual(Store.writes, 0)
        self.assertEqual(record['review_repair_claims'], [])

        calls = []

        def one_advance(**_kwargs):
            calls.append(_kwargs)
            return result

        driven = task_drive.drive(task_id=record['task_id'], advance_call=one_advance,
                                  sleep=lambda _seconds: self.fail('drive must not poll'))
        self.assertEqual(driven['step'], 'REVIEW_NO_CODE_FINDING')
        self.assertEqual(len(calls), 1)

    def test_no_finding_stop_runs_after_active_repair_branches(self):
        record, claim = self._completed_codex_review('FAIL', finding=False)
        outcomes = task_advance._review_outcomes(record, [claim], lambda _path: [])
        for repair_state, action in (('BLOCKED', 'REPAIR_RETRY'), ('RUNNING', 'WAITING_REPAIR'),
                                     ('UNKNOWN', 'REPAIR_OUTCOME_UNKNOWN'),
                                     ('RECORD_UNAVAILABLE', 'DEVELOPER_ATTENTION'),
                                     ('RESPONDED', 'PUBLISH')):
            with self.subTest(repair_state=repair_state):
                related = {'events': outcomes, 'repair_claims': [
                    {'head_sha': HEAD, 'state': 'DISPATCHED', 'repair_state': repair_state}]}
                self.assertEqual(task_advance.decide(record, d6(), PR, related), action)

    def test_completed_fail_with_finding_goes_to_repair(self):
        record, _claim = self._completed_codex_review('FAIL')
        repairs = []

        class Store:
            def get(self, _task_id):
                return record

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch('llmtool.task_advance.shutil.which', return_value='/bin/claude'):
            result = task_advance.advance(
                task_id=record['task_id'], store=Store(), pr_number=17, cwd='/repo/task',
                repair_review_call=lambda **kwargs: repairs.append(kwargs) or {'state': 'OK'},
                github_get=lambda _path: [])
        self.assertEqual(result['step'], 'REPAIR_REVIEW')
        self.assertEqual(len(repairs), 1)

    def test_dispatched_claim_comment_fail_goes_to_repair(self):
        record = base_record(review_dispatch_claim=[
            {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}])
        for event in ({}, {'findings_count': 0}):
            with self.subTest(event=event):
                related = {'events': [dict(event, source='REVIEWER', source_sha=HEAD,
                                           version=1, outcome='REVIEW_FAIL')]}
                self.assertEqual(task_advance.decide(record, d6(), PR, related),
                                 'REPAIR_REVIEW')

    def test_codex_fix_verdict_with_finding_parses_and_classifies_as_fail(self):
        review = '\n'.join((MARKER, STATUS, BINDING, 'Finding: the retry count is lost.'))
        raw = codex_jsonl(thread_started(), agent_message(bound_verdict(
            verdict='FIX', review=review)))
        parsed = review_dispatch._parse_codex_review_inner(
            raw, task_id=TASK, run_id=RUN, contract_digest=DIGEST, head=HEAD)
        self.assertEqual(parsed['verdict'], 'FIX')
        record, claim = self._completed_codex_review('FAIL')
        claim['review_result'].update(verdict='FIX', review_text=parsed['review_text'])
        latest, _event_id = review_result._completed_claim_result(record, claim, version=1)
        self.assertEqual(latest[2:], ('REVIEW_FAIL', 1))

    def test_claude_no_changes_repair_is_blocked_and_other_blocked_stays_unknown(self):
        blocked = {'developer': {'state': 'BLOCKED', 'error_code': 'CLAUDE_NO_CHANGES'}}
        for repair_record in (blocked, dict(blocked, state='PM_PENDING')):
            with self.subTest(repair_record=repair_record):
                self.assertEqual(task_advance.derive_repair_state(repair_record), 'BLOCKED')
        for code in ('CLAUDE_RESULT_UNKNOWN', 'CLAUDE_WRITE_SCOPE_VIOLATION', None):
            with self.subTest(code=code):
                self.assertEqual(task_advance.derive_repair_state(
                    {'developer': {'state': 'BLOCKED', 'error_code': code}}), 'UNKNOWN')
        record, _claim = self._completed_codex_review('FAIL')
        related = {'events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                               'outcome': 'REVIEW_FAIL', 'findings_count': 1}],
                   'repair_claims': [{'head_sha': HEAD, 'state': 'DISPATCHED',
                                      'repair_state': task_advance.derive_repair_state(blocked)}]}
        self.assertEqual(task_advance.decide(record, d6(), PR, related), 'REPAIR_RETRY')

    def test_completed_codex_review_without_event_requests_recording(self):
        record, claim = self._completed_codex_review('FAIL', recorded=False)
        outcomes = task_advance._review_outcomes(
            record, [claim], lambda _path: self.fail('completed review must not fetch GitHub'))
        self.assertEqual(outcomes, [])
        self.assertEqual(task_advance.decide(record, d6(), PR, {'events': outcomes}),
                         'RECORD_REVIEW_RESULT')

    def test_tampered_completed_codex_review_text_produces_no_outcome(self):
        record, claim = self._completed_codex_review('FAIL')
        claim['review_result']['review_text'] = claim['review_result']['review_text'].replace(
            f'head={HEAD}', f"head={'b' * 40}")
        outcomes = task_advance._review_outcomes(
            record, [claim], lambda _path: self.fail('completed review must not fetch GitHub'))
        self.assertEqual(outcomes, [])

    def test_repair_record_states_are_derived_for_waiting_and_retry(self):
        expected = (
            ({'state': 'PM_PENDING'}, 'PENDING', 'WAITING_REPAIR'),
            ({'developer': {'state': 'DEVELOPER_PENDING'}}, 'PENDING', 'WAITING_REPAIR'),
            ({'developer': {'state': 'DEVELOPER_DISPATCHING'}}, 'RUNNING', 'WAITING_REPAIR'),
            ({'developer': {'state': 'DEVELOPER_UNAVAILABLE'}}, 'UNAVAILABLE', 'REPAIR_RETRY'),
            ({'developer': {'state': 'DEVELOPER_OUTCOME_UNKNOWN',
                            'error_code': 'CODEX_BLOCKED'}}, 'BLOCKED', 'REPAIR_RETRY'),
            ({'developer': {'state': 'DEVELOPER_OUTCOME_UNKNOWN',
                            'execution': {'status': 'BLOCKED'}},
              'error_code': 'CODEX_BLOCKED'}, 'BLOCKED', 'REPAIR_RETRY'),
            ({'developer': {'state': 'DEVELOPER_OUTCOME_UNKNOWN'}}, 'UNKNOWN',
             'REPAIR_OUTCOME_UNKNOWN'),
            ({'developer': {'state': 'DEVELOPER_RESPONDED'}}, 'RESPONDED',
             'PUBLISH'),
            ({'developer': {'state': 'DEVELOPER_OUTPUT_REJECTED'}},
             'OUTPUT_REJECTED', 'REPAIR_RETRY'),
        )
        review_claim = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}
        for repair_record, derived, action in expected:
            with self.subTest(repair_record=repair_record):
                self.assertEqual(task_advance.derive_repair_state(repair_record), derived)
                related = {
                    'events': [{'source': 'REVIEWER', 'source_sha': HEAD,
                                'version': 1, 'outcome': 'REVIEW_FAIL'}],
                    'repair_claims': [{'head_sha': HEAD, 'state': 'DISPATCHED',
                                      'repair_state': derived}],
                }
                self.assertEqual(task_advance.decide(
                    base_record(review_dispatch_claim=[review_claim]), d6(), PR, related), action)

    def test_start_failed_repair_record_is_derived_only_when_checks_one_to_five_pass(self):
        # #2188 section 7 item 3: record checks 1-5 only; the live D6 is not read.
        self.assertEqual(task_advance.derive_repair_state(start_failed_repair_record()),
                         'START_FAILED')
        # The top-level state may still read PM_PENDING; the developer field decides.
        self.assertEqual(task_advance.derive_repair_state(
            start_failed_repair_record(state='PM_PENDING')), 'START_FAILED')
        confirmed = {'native_session_id': None, 'process_exit_code': None,
                     'stdout_sha256': None, 'cleanup_status': 'CONFIRMED'}
        record = start_failed_repair_record()
        record['developer']['execution'] = confirmed
        self.assertEqual(task_advance.derive_repair_state(record), 'START_FAILED')
        for code in ('CLAUDE_PROFILE_INVALID', 'CLAUDE_ENV_INVALID', 'CLAUDE_REQUEST_INVALID'):
            with self.subTest(code=code):
                record = start_failed_repair_record()
                record['developer']['error_code'] = code
                self.assertEqual(task_advance.derive_repair_state(record), 'START_FAILED')

        def developer(**fields):
            record = start_failed_repair_record()
            record['developer'].update(fields)
            return record

        misses = {
            'check 1 non-Claude route': developer(provider_profile='codex'),
            'check 1 other session semantics': developer(
                backend_session_semantics='NO_NATIVE_SESSION_ID_EXPOSED'),
            'check 2 code after a run': developer(error_code='CLAUDE_RESULT_UNKNOWN'),
            'check 2 owner denial': developer(error_code='OWNER_DISPATCH_DENIED'),
            'check 2 no code': developer(error_code=None),
            'check 3 artifact': developer(artifact='diff text'),
            'check 3 progress': developer(progress=[]),
            'check 3 changed files': developer(changed_files=['module.py']),
            'check 4 native session': developer(execution=dict(
                confirmed, native_session_id='native-session-1')),
            'check 4 cleanup not confirmed': developer(execution=dict(
                confirmed, cleanup_status='UNCONFIRMED')),
            'check 5 completion moved on': start_failed_repair_record(completion={
                'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                'evidence': {'result_head': None}}),
            'check 5 result head': start_failed_repair_record(completion={
                'executor_task_id': 'executor-1', 'state': 'WAITING_EXECUTOR',
                'evidence': {'result_head': HEAD}}),
            'check 5 completion event': start_failed_repair_record(
                completion_events=[{'source': 'REVIEWER'}]),
            'check 5 repair claim': start_failed_repair_record(
                review_repair_claims=[{'head_sha': HEAD}]),
        }
        for name, record in misses.items():
            with self.subTest(case=name):
                self.assertEqual(task_advance.derive_repair_state(record), 'UNKNOWN')
        # CLAUDE_NO_CHANGES keeps its BLOCKED state and its REPAIR_RETRY action.
        self.assertEqual(task_advance.derive_repair_state(
            developer(error_code='CLAUDE_NO_CHANGES')), 'BLOCKED')
        # A non-BLOCKED developer is never a start failure.
        self.assertEqual(task_advance.derive_repair_state(
            developer(state='DEVELOPER_PENDING')), 'PENDING')

    def test_start_failed_repair_gives_developer_start_failed_and_never_a_repair(self):
        review_claim = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}
        start_failed = {'head_sha': HEAD, 'state': 'DISPATCHED',
                        'repair_task_id': '3' * 32, 'repair_state': 'START_FAILED'}
        related = {'events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                               'outcome': 'REVIEW_FAIL', 'findings_count': 1}],
                   'repair_claims': [start_failed]}
        self.assertEqual(task_advance.decide(
            base_record(review_dispatch_claim=[review_claim]), d6(), PR, related),
            'DEVELOPER_START_FAILED')
        # The EC2 and CI failure path reads the same claim.
        self.assertEqual(task_advance._remote_fail_action(related, HEAD),
                         'DEVELOPER_START_FAILED')
        self.assertEqual(task_advance._start_failed_repair(related, HEAD),
                         {'repair_task_id': '3' * 32})
        # A claim that is not DISPATCHED, or is at another head, is not this step.
        for claim in (dict(start_failed, state='FAILED'), dict(start_failed, head_sha='b' * 40)):
            with self.subTest(claim=claim):
                other = dict(related, repair_claims=[claim])
                self.assertNotEqual(task_advance._remote_fail_action(other, HEAD),
                                    'DEVELOPER_START_FAILED')
                self.assertIsNone(task_advance._start_failed_repair(other, HEAD))

    def test_ci_failure_with_start_failed_repair_stops_without_a_repair(self):
        related = {'events': [], 'repair_claims': [{
            'head_sha': HEAD, 'state': 'DISPATCHED', 'repair_task_id': '3' * 32,
            'repair_state': 'START_FAILED'}]}
        routed = task_advance._route_ci_failure(
            store=None, record=base_record(), task_id='1' * 32, executor_task='executor-1',
            number=17, d6=d6(), related=related,
            run={'name': 'check (Linux 3.14)', 'id': 5, 'conclusion': 'failure'},
            fail_code='LINUX_CI_FAILED',
            github_get=lambda _path: self.fail('no GitHub read is needed'),
            repair_review_call=lambda **_kwargs: self.fail('no repair may start'))
        self.assertEqual(routed, ('DEVELOPER_START_FAILED', ['DEVELOPER_START_FAILED'],
                                  {'repair_task_id': '3' * 32}))

    def test_advance_stops_for_the_pm_on_a_start_failed_repair(self):
        class Store:
            record = base_record(
                review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                        'state': 'DISPATCHED'}],
                review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                                       'repair_task_id': '3' * 32}])
            repair = start_failed_repair_record()

            def __init__(self):
                self.writes = 0

            def get(self, task_id):
                return self.repair if task_id == '3' * 32 else self.record

            def compare_and_update(self, *_args, **_kwargs):
                self.writes += 1

        store = Store()
        repair_before = json.loads(json.dumps(store.repair))
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL', 'findings_count': 1}]):
            result = task_advance.advance(
                task_id=store.record['task_id'], store=store, pr_number=17,
                github_get=lambda _path: [],
                repair_review_call=lambda **_kwargs: self.fail('no automatic retry'),
                dispatch_review_call=lambda **_kwargs: self.fail('no review may start'))
        self.assertEqual(result['step'], 'DEVELOPER_START_FAILED')
        self.assertEqual(result['next'], f"llmtool task retry-start {'3' * 32}")
        self.assertEqual(result['codes'], ['DEVELOPER_START_FAILED'])
        self.assertEqual(result['result'], {'repair_task_id': '3' * 32})
        self.assertEqual(store.writes, 0)
        self.assertEqual(store.repair, repair_before)

        calls = []

        def one_advance(**kwargs):
            calls.append(kwargs)
            return result

        driven = task_drive.drive(task_id=store.record['task_id'], max_steps=5,
                                  advance_call=one_advance,
                                  sleep=lambda _seconds: self.fail('drive must not poll'))
        self.assertEqual(driven['step'], 'DEVELOPER_START_FAILED')
        self.assertEqual(len(calls), 1)

    def test_missing_repair_task_record_is_developer_attention_with_specific_code(self):
        class Store:
            record = base_record(
                review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                        'state': 'DISPATCHED'}],
                review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                                       'repair_task_id': '3' * 32}])
            def __init__(self, unreadable=False):
                self.unreadable = unreadable
                self.writes = 0
            def get(self, task_id):
                if task_id == '3' * 32:
                    if self.unreadable:
                        raise OSError('unreadable')
                    return None
                return self.record
            def compare_and_update(self, *_args, **_kwargs):
                self.writes += 1

        for unreadable in (False, True):
            with self.subTest(unreadable=unreadable):
                store = Store(unreadable=unreadable)
                with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                     patch.object(task_advance, '_pr_snapshot', return_value=PR), \
                     patch.object(task_advance, '_review_outcomes', return_value=[{
                         'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                         'outcome': 'REVIEW_FAIL'}]):
                    result = task_advance.advance(task_id=store.record['task_id'], store=store,
                        pr_number=17, github_get=lambda _path: [])
                self.assertEqual(result['step'], 'DEVELOPER_ATTENTION')
                self.assertEqual(result['codes'], ['REPAIR_TASK_RECORD_UNAVAILABLE'])
                self.assertEqual(store.writes, 0)

    def test_nonblocked_unknown_repair_has_specific_actionable_code(self):
        class Store:
            record = base_record(
                review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                        'state': 'DISPATCHED'}],
                review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                                       'repair_task_id': '3' * 32}])
            def get(self, task_id):
                if task_id == '3' * 32:
                    return {'developer': {'state': 'DEVELOPER_OUTCOME_UNKNOWN'}}
                return self.record

        store = Store()
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL'}]):
            result = task_advance.advance(task_id=store.record['task_id'], store=store,
                pr_number=17, github_get=lambda _path: [])
        self.assertEqual(result['step'], 'REPAIR_OUTCOME_UNKNOWN')
        # #2325: the stop names why the launched repair is not retried.
        self.assertEqual(result['codes'],
                         ['REPAIR_OUTCOME_UNKNOWN', 'REPAIR_CLEANUP_NOT_CONFIRMED'])

    def test_pass_retries_completion_and_reaches_integration(self):
        claim = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}
        related = {'events': [{'source': 'REVIEWER', 'source_sha': HEAD,
                               'version': 1, 'outcome': 'REVIEW_PASS'}]}
        record = base_record(review_dispatch_claim=[claim])
        self.assertEqual(task_advance.decide(record, d6(), PR, related), 'RUN_TASK_COMPLETE')
        record['completion'] = {'state': 'PM_EVIDENCE_READY', 'evidence': {
            'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}}
        self.assertEqual(task_advance.decide(record, d6(), PR, related), 'READY_FOR_INTEGRATION')

    def test_restart_does_not_dispatch_twice(self):
        class Store:
            def __init__(self):
                self.record = base_record()
            def get(self, _task_id):
                return self.record

        store = Store()
        dispatched = []
        def dispatch(**kwargs):
            dispatched.append(kwargs['version'])
            store.record['review_dispatch_claim'] = [{
                'pr': 17, 'head_sha': HEAD, 'version': kwargs['version'],
                'state': 'DISPATCHED', 'reviewer_task': 'reviewer-1'}]
            return store.record['review_dispatch_claim'][0]
        def review_result(**kwargs):
            return {'state': 'NOT_READY'}
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR):
            first = task_advance.advance(task_id=store.record['task_id'], store=store,
                pr_number=17, dispatch_review_call=dispatch, github_get=green_linux_ci)
            second = task_advance.advance(task_id=store.record['task_id'], store=store,
                pr_number=17, record_review_result_call=review_result, github_get=lambda _url: [])
        self.assertEqual(first['step'], 'DISPATCH_REVIEW')
        self.assertEqual(second['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(dispatched, [1])

    def _advance_dispatched_review(self, *, claim_changes=None, reviewer_session_done=False,
                                   outcomes=None, completion=None):
        claim = {'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD,
                 'version': 1, 'state': 'DISPATCHED',
                 'account_mode': 'DEFAULT_SECOND_ACCOUNT',
                 'claimed_at': '2026-10-27T00:00:00Z', 'updated_at': '2026-10-27T00:00:01Z',
                 'reviewer_task': 'reviewer-1', 'native_session_id': 'session-1'}
        claim.update(claim_changes or {})
        record = base_record(review_dispatch_claim=[claim])
        if completion is not None:
            record['completion'] = completion
        class Store:
            def get(self, _task_id):
                return record
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=outcomes or []):
            result = task_advance.advance(task_id=record['task_id'], store=Store(),
                pr_number=17, reviewer_session_done=reviewer_session_done,
                record_review_result_call=lambda **_kwargs: {'state': 'NOT_READY'},
                github_get=lambda _url: [])
        return result

    def test_done_reviewer_without_verdict_is_actionable(self):
        result = self._advance_dispatched_review(reviewer_session_done=True)
        self.assertEqual(result['step'], 'REVIEW_NOT_POSTED')
        self.assertEqual(result['next'], 'resume the reviewer to post its verdict')
        self.assertEqual(result['result'], {'reviewer_task': 'reviewer-1',
                                            'reviewer_session_id': 'session-1',
                                            'pr': 17, 'head_sha': HEAD, 'version': 1})
        self.assertEqual(result['codes'], ['REVIEW_VERDICT_NOT_POSTED'])

    def test_done_reviewer_with_persisted_missing_verdict_remains_actionable(self):
        result = self._advance_dispatched_review(reviewer_session_done=True, outcomes=[{
            'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
            'outcome': 'REVIEW_BLOCKED'}])
        self.assertEqual(result['step'], 'REVIEW_NOT_POSTED')
        self.assertEqual(result['next'], 'resume the reviewer to post its verdict')
        self.assertEqual(result['result'], {'reviewer_task': 'reviewer-1',
                                            'reviewer_session_id': 'session-1',
                                            'pr': 17, 'head_sha': HEAD, 'version': 1})
        self.assertEqual(result['codes'], ['REVIEW_VERDICT_NOT_POSTED'])

    def test_done_reviewer_with_current_head_pass_keeps_pass_path(self):
        result = self._advance_dispatched_review(reviewer_session_done=True, outcomes=[{
            'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
            'outcome': 'REVIEW_PASS'}], completion={
                'executor_task_id': 'executor-1', 'state': 'PM_EVIDENCE_READY', 'evidence': {
                    'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}})
        self.assertEqual(result['step'], 'READY_FOR_INTEGRATION')

    def test_older_head_verdict_does_not_count_and_running_reviewer_waits(self):
        old_head = 'b' * 40
        done = self._advance_dispatched_review(reviewer_session_done=True, outcomes=[{
            'source': 'REVIEWER', 'source_sha': old_head, 'version': 1,
            'outcome': 'REVIEW_PASS'}])
        running = self._advance_dispatched_review()
        self.assertEqual(done['step'], 'REVIEW_NOT_POSTED')
        self.assertEqual(running['step'], 'RECORD_REVIEW_RESULT')

    def test_restart_does_not_dispatch_repair_twice(self):
        class Store:
            def __init__(self):
                self.record = base_record(review_dispatch_claim=[{
                    'pr': 17, 'head_sha': HEAD, 'version': 1,
                    'state': 'DISPATCHED', 'reviewer_task': 'reviewer-1'}])
                self.repair = {'state': 'PM_PENDING'}
            def get(self, task_id):
                return self.repair if task_id == 'repair-one' else self.record

        store = Store()
        repaired = []
        def repair(**kwargs):
            repaired.append(kwargs['task_id'])
            store.record['review_repair_claims'] = [{
                'head_sha': HEAD, 'state': 'DISPATCHED',
                'repair_task_id': 'repair-one'}]
            return {'repair_task_id': 'repair-one'}
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL'}]):
            first = task_advance.advance(task_id=store.record['task_id'], store=store,
                pr_number=17, cwd='/repo/task', repair_review_call=repair,
                github_get=lambda _url: [])
            second = task_advance.advance(task_id=store.record['task_id'], store=store,
                pr_number=17, cwd='/repo/task', repair_review_call=repair,
                github_get=lambda _url: [])
        self.assertEqual(first['step'], 'REPAIR_REVIEW')
        self.assertEqual(second['step'], 'WAITING_REPAIR')
        self.assertEqual(repaired, ['1' * 32])

    def test_unavailable_repair_is_failed_and_retried_once(self):
        class Store:
            def __init__(self):
                self.record = base_record(
                    developer={'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'codex'},
                    review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD,
                        'version': 1, 'state': 'DISPATCHED'}],
                    review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                        'repair_task_id': '3' * 32, 'attempt': 1}],
                    record_sha256='d' * 64)
                self.repair = {'developer': {'state': 'DEVELOPER_UNAVAILABLE'}}
            def get(self, task_id):
                return self.repair if task_id == '3' * 32 else self.record
            def compare_and_update(self, _task_id, *, expected, **changes):
                if expected != {'record_sha256': self.record['record_sha256']}:
                    raise RuntimeError('conflict')
                self.record.update(changes)
                self.record['record_sha256'] = 'e' * 64
                return self.record

        store = Store()
        called = []
        def retry(**kwargs):
            called.append((store.record['review_repair_claims'][0]['state'],
                           kwargs.get('retry_claim_id')))
            print('{"repair_task_id":"4' + '4' * 31 + '"}')
            return {'ignored': True}
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL'}]), \
             patch.object(task_advance.shutil, 'which', return_value='/usr/bin/codex'):
            result = task_advance.advance(task_id=store.record['task_id'], store=store,
                pr_number=17, cwd='/repo/task', repair_review_call=retry,
                github_get=lambda _path: [])
        self.assertEqual(result['step'], 'REPAIR_RETRY')
        self.assertEqual(result['result'], {'repair_task_id': '4' * 32})
        self.assertEqual(called, [('DISPATCHED', '3' * 32)])
        self.assertEqual(store.record['review_repair_claims'][0]['state'], 'DISPATCHED')

    def test_repair_retry_limit_error_is_reported_after_failed_claim(self):
        class Store:
            def __init__(self):
                self.record = base_record(
                    review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD,
                        'version': 1, 'state': 'DISPATCHED'}],
                    review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                        'repair_task_id': '3' * 32, 'attempt': 3}],
                    record_sha256='d' * 64)
                self.repair = {'developer': {'state': 'DEVELOPER_OUTCOME_UNKNOWN',
                    'error_code': 'CODEX_BLOCKED', 'execution': {'status': 'BLOCKED'}}}
            def get(self, task_id):
                return self.repair if task_id == '3' * 32 else self.record
            def compare_and_update(self, _task_id, *, expected, **changes):
                self.record.update(changes)
                self.record['record_sha256'] = 'e' * 64

        store = Store()
        def exhausted(**_kwargs):
            error = RuntimeError('bounded attempt limit')
            error.review_repair_code = 'REPAIR_LIMIT_REACHED'
            raise error
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL'}]):
            result = task_advance.advance(task_id=store.record['task_id'], store=store,
                pr_number=17, cwd='/repo/task', repair_review_call=exhausted,
                github_get=lambda _path: [])
        self.assertEqual(result['step'], 'REPAIR_RETRY')
        self.assertIn('REPAIR_LIMIT_REACHED', result['codes'])
        self.assertEqual(store.record['review_repair_claims'][0]['state'], 'DISPATCHED')

    def test_missing_runtime_stops_before_repair_claim_transition(self):
        class Store:
            def __init__(self):
                self.record = base_record(
                    developer={'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'codex'},
                    review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD,
                        'version': 1, 'state': 'DISPATCHED'}],
                    review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                        'repair_task_id': '3' * 32, 'attempt': 1}])
                self.repair = {'developer': {'state': 'DEVELOPER_UNAVAILABLE'}}
                self.updated = False
            def get(self, task_id):
                return self.repair if task_id == '3' * 32 else self.record
            def compare_and_update(self, *_args, **_kwargs):
                self.updated = True
                raise AssertionError('claim transition must not occur')

        store = Store()
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL'}]), \
             patch.object(task_advance.shutil, 'which', return_value=None):
            result = task_advance.advance(task_id=store.record['task_id'], store=store,
                pr_number=17, cwd='/repo/task', repair_review_call=lambda **_kwargs:
                    self.fail('repair provider must not run'), github_get=lambda _path: [])
        self.assertEqual(result['step'], 'RUNTIME_NOT_ON_PATH')
        self.assertEqual(result['codes'], ['RUNTIME_NOT_ON_PATH'])
        self.assertFalse(store.updated)

    def test_separate_tasks_and_merge_train_closure_decision(self):
        blocked = base_record(task_id='3' * 32,
                              developer={'state': 'DEVELOPER_OUTCOME_UNKNOWN'})
        ready = base_record(review_dispatch_claim=[{
            'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}],
            completion={'executor_task_id': 'executor-1', 'state': 'PM_EVIDENCE_READY', 'evidence': {
                'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}})
        related = {'events': [{'source': 'REVIEWER', 'source_sha': HEAD,
                               'version': 1, 'outcome': 'REVIEW_PASS'}]}
        self.assertEqual(task_advance.decide(blocked, d6(), PR, {}), 'DEVELOPER_ATTENTION')
        self.assertEqual(task_advance.decide(ready, d6(), PR, related), 'READY_FOR_INTEGRATION')

    def test_merge_train_closure_records_one_merge_event(self):
        class Store:
            def __init__(self, record):
                self.record = record
            def get(self, _task_id):
                return self.record

        ready = base_record(review_dispatch_claim=[{
            'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}],
            completion={'state': 'PM_EVIDENCE_READY', 'evidence': {
                'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}})
        store = Store(ready)
        saved = []
        integration = {'number': 27, 'merged': True,
                       'head': {'sha': 'c' * 40}, 'merge_commit_sha': 'd' * 40}
        def pr_snapshot(number, _get):
            return PR if number == 17 else integration
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', side_effect=pr_snapshot), \
             patch.object(task_advance, '_integration_delta_verified',
                          return_value=True) as delta, \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}]):
            result = task_advance.advance(task_id=ready['task_id'], store=store,
                pr_number=17, integration_pr=27,
                github_get=lambda url: {'status': 'ahead'} if url.startswith('compare/') else [],
                record_github_event_call=lambda *args: saved.append(args))
        self.assertEqual(result['step'], 'CLOSED')
        self.assertEqual(delta.call_args.args[1:5], (HEAD, 'c' * 40, 'd' * 40, 27))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0][-2:], ('MERGED', 'd' * 40))

    def test_verified_merge_closes_when_d6_binding_is_unavailable(self):
        class Store:
            def __init__(self, record):
                self.record = record
            def get(self, _task_id):
                return self.record

        ready = base_record(review_dispatch_claim=[{
            'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}],
            completion={'state': 'PM_EVIDENCE_READY', 'evidence': {
                'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}})
        merged_review = {'number': 17, 'merged': True,
                         'head': {'sha': HEAD}, 'merge_commit_sha': 'd' * 40}
        integration = {'number': 27, 'merged': True,
                       'head': {'sha': 'c' * 40}, 'merge_commit_sha': 'e' * 40}
        for integration_pr, pr_value, expected_number, expected_sha in (
                (None, merged_review, 17, 'd' * 40),
                (27, PR, 27, 'e' * 40)):
            with self.subTest(integration_pr=integration_pr):
                saved = []
                def pr_snapshot(number, _get):
                    return pr_value if number == 17 else integration
                with patch.object(task_advance, '_d6_snapshot', return_value={
                        'state': 'D6_BINDING_UNAVAILABLE',
                        'code': 'D6_BINDING_UNAVAILABLE'}), \
                     patch.object(task_advance, '_pr_snapshot', side_effect=pr_snapshot), \
                     patch.object(task_advance, '_integration_delta_verified',
                                  return_value=True) as delta, \
                     patch.object(task_advance, '_review_outcomes', return_value=[{
                         'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                         'outcome': 'REVIEW_PASS'}]):
                    result = task_advance.advance(task_id=ready['task_id'], store=Store(ready),
                        pr_number=17, integration_pr=integration_pr,
                        github_get=lambda _url: {'status': 'ahead'},
                        record_github_event_call=lambda *args: saved.append(args))
                self.assertEqual(result['step'], 'CLOSED')
                if integration_pr is None:
                    delta.assert_not_called()
                else:
                    self.assertEqual(delta.call_args.args[1:5], (HEAD, 'c' * 40, 'e' * 40, 27))
                self.assertEqual(saved[0][4], expected_number)
                self.assertEqual(saved[0][-2:], ('MERGED', expected_sha))

    def test_integration_compare_uses_real_github_path_validator(self):
        from llmtool.task_completion import _GITHUB_API_PATH
        ready = base_record(review_dispatch_claim=[{
            'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}],
            completion={'state': 'PM_EVIDENCE_READY', 'evidence': {
                'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}})
        integration = {'number': 27, 'merged': True,
                       'head': {'sha': 'c' * 40}, 'merge_commit_sha': 'd' * 40}
        def get(path):
            self.assertTrue(_GITHUB_API_PATH.fullmatch(path), path)
            return {'status': 'ahead'}
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', side_effect=lambda n, _: PR if n == 17 else integration), \
             patch.object(task_advance, '_integration_delta_verified', return_value=True), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}]):
            result = task_advance.advance(task_id=ready['task_id'], store=type('S', (), {
                'get': lambda self, _id: ready})(), pr_number=17, integration_pr=27, github_get=get,
                record_github_event_call=lambda *args, **kwargs: None)
        self.assertEqual(result['step'], 'CLOSED')

    def test_d6_snapshot_failure_is_typed(self):
        record = base_record()
        record['completion']['evidence']['common_dir'] = '/invalid'
        with patch.object(task_advance.task_completion, 'read_d6_registration',
                          side_effect=RuntimeError('unavailable')):
            snapshot = task_advance._d6_snapshot(record, 'executor-1')
        self.assertEqual(snapshot['state'], 'D6_BINDING_UNAVAILABLE')
        self.assertEqual(snapshot['code'], 'RUNTIMEERROR')

    def test_completion_action_captures_nested_json_output(self):
        class Store:
            def get(self, _task_id):
                return base_record(completion={'executor_task_id': 'executor-1',
                    'state': 'WAITING_REVIEW', 'evidence': {'result': {'result_head': HEAD}}},
                    review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD,
                        'version': 1, 'state': 'DISPATCHED', 'reviewer_task': 'reviewer'}])
        store = Store()
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}]):
            # Exercise advance's capture around the production completion adapter.
            def completion(*_args, **_kwargs):
                print('{"task_id":"done"}')
                return 0
            result = task_advance.advance(task_id='1' * 32, store=store, pr_number=17,
                run_task_complete_call=completion, github_get=lambda _path: [])
        self.assertEqual(result['result'], {'task_id': 'done'})

    def test_review_result_checks_posted_pass_before_missing_verdict_mapping(self):
        claim = {'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD,
                 'version': 1, 'state': 'DISPATCHED', 'reviewer_task': 'reviewer-1',
                 'native_session_id': 'session-1'}
        record = base_record(review_dispatch_claim=[claim], schema_version=2,
            run_id='2' * 32, pm_session_id='pm-session', task_binding={
                'contract_digest': 'd' * 64}, developer={
                    'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'codex'})
        record['completion_events'] = []

        class Store:
            def __init__(self):
                self.record = record
            def get(self, _task_id):
                return self.record
            def record_completion_event(self, _task_id, **event):
                self.record['completion_events'].append(event)
                return {'created': True}

        comment = {'id': 9, 'created_at': '2026-10-27T01:00:00Z',
            'updated_at': '2026-10-27T01:00:00Z', 'body':
            '<!-- activity: type=review_verdict actor=Claude target=PM status=PASS -->\n'
            f'Verdict: PASS | Version: v1 | HEAD: {HEAD}\n'}
        store = Store()
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance.task_completion, 'is_formal_claude_pass',
                          return_value=True):
            result = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, reviewer_session_done=True, github_get=lambda _url: [comment])
        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(result['result']['state'], 'REVIEW_PASS')
        self.assertEqual(len(store.record['completion_events']), 1)

    def test_repair_action_captures_nested_json_output(self):
        claim = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}
        failed = base_record(review_dispatch_claim=[claim])
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_FAIL'}]):
            def repair(**_kwargs):
                print('{"repair_task_id":"repair-1"}')
                return {'ignored': True}
            result = task_advance.advance(task_id=failed['task_id'],
                store=type('S', (), {'get': lambda self, _id: failed})(),
                pr_number=17, cwd='/repo/task', repair_review_call=repair,
                github_get=lambda _path: [])
        self.assertEqual(result['result'], {'repair_task_id': 'repair-1'})

    def test_advance_acks_only_superseded_events_and_is_idempotent(self):
        # #1019: a REVIEWER event is not superseded by a new head (see
        # test_event_ack_reviewer_1019), so this rule is shown on another source.
        old_event = {'event_id': 'a' * 32, 'source': 'HOST_WORKER',
                     'source_sha': 'b' * 40, 'state': 'PM_CONSUMED'}
        record = base_record(pm_session_id='pm-session', completion_events=[old_event])
        class Store:
            def get(self, _task_id):
                return record
        store = Store()
        calls = []
        def ack(_store, event_id, _session_id):
            calls.append(event_id)
            old_event['state'] = 'ACKED'
            return {'acknowledged_now': True}
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance.active_pm_inbox, 'ack', side_effect=ack):
            first = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, dispatch_review_call=lambda **_kwargs: {'state': 'DISPATCHED'},
                github_get=green_linux_ci)
            second = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, dispatch_review_call=lambda **_kwargs: {'state': 'DISPATCHED'},
                github_get=green_linux_ci)
        self.assertEqual(first['step'], 'DISPATCH_REVIEW')
        self.assertEqual(first['acked'], ['a' * 32])
        self.assertEqual(second['step'], first['step'])
        self.assertEqual(second['acked'], [])
        self.assertEqual(calls, ['a' * 32])

    def test_advance_keeps_current_head_reviewer_event_for_decide(self):
        claim = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}
        current_event = {'event_id': 'a' * 32, 'source': 'REVIEWER',
                         'source_sha': HEAD, 'version': 1, 'outcome': 'REVIEW_BLOCKED',
                         'state': 'PM_CONSUMED'}
        record = base_record(pm_session_id='pm-session', review_dispatch_claim=[claim],
                             completion_events=[current_event])
        class Store:
            def get(self, _task_id):
                return record
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance.active_pm_inbox, 'ack') as ack:
            result = task_advance.advance(task_id=record['task_id'], store=Store(),
                pr_number=17, github_get=lambda _url: [])
        expected = task_advance.decide(record, d6(), PR, {'events': [current_event],
                                                          'repair_claims': []})
        self.assertEqual(result['step'], expected)
        self.assertEqual(result['step'], 'REVIEWER_ATTENTION')
        self.assertEqual(result['acked'], [])
        ack.assert_not_called()

    def test_advance_closed_acks_every_unacked_non_reviewer_event(self):
        claim = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}
        events = [
            {'event_id': 'a' * 32, 'source': 'REVIEWER', 'source_sha': HEAD,
             'version': 1, 'outcome': 'REVIEW_PASS', 'state': 'PM_CONSUMED'},
            {'event_id': 'b' * 32, 'source': 'HOST_WORKER', 'state': 'PENDING'},
            {'event_id': 'c' * 32, 'source': 'HOST_WORKER', 'state': 'ACKED'},
        ]
        record = base_record(pm_session_id='pm-session', review_dispatch_claim=[claim],
            completion={'executor_task_id': 'executor-1', 'state': 'PM_EVIDENCE_READY',
                'evidence': {'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}},
            completion_events=events)
        class Store:
            def get(self, _task_id):
                return record
        calls = []
        def ack(_store, event_id, _session_id):
            calls.append(event_id)
            return {'acknowledged_now': True}
        merged_pr = dict(PR, merged=True, merge_commit_sha='d' * 40)
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=merged_pr), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}]), \
             patch.object(task_advance.active_pm_inbox, 'ack', side_effect=ack):
            result = task_advance.advance(task_id=record['task_id'], store=Store(),
                pr_number=17, github_get=lambda _url: [],
                record_github_event_call=lambda *_args, **_kwargs: None)
        self.assertEqual(result['step'], 'CLOSED')
        # #1019: CLOSED alone never ACKs a REVIEWER event ('a'); this one maps
        # to no formal claim identity, so it stays pending.
        self.assertEqual(result['acked'], ['b' * 32])
        self.assertEqual(calls, ['b' * 32])

    def test_advance_closed_acks_newly_recorded_merge_event(self):
        claim = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}
        record = base_record(pm_session_id='pm-session', review_dispatch_claim=[claim],
            completion={'state': 'PM_EVIDENCE_READY', 'evidence': {
                'result': {'result_head': HEAD}, 'review_pr_ci': {'stage': 'READY'}}})
        class Store:
            def __init__(self):
                self.record = record
            def get(self, _task_id):
                return self.record
        store = Store()
        def record_merge_event(_store, _record, session_id, event_id,
                               issue_number, item_id, marker_type, status, sha):
            store.record['completion_events'].append({
                'event_id': event_id, 'source': 'GITHUB', 'source_sha': sha,
                'session_id': session_id, 'issue_number': issue_number,
                'item_id': item_id, 'marker_type': marker_type, 'status': status,
                'state': 'PENDING'})
        def ack(_store, event_id, _session_id):
            event = next(item for item in store.record['completion_events']
                         if item['event_id'] == event_id)
            event['state'] = 'ACKED'
            return {'acknowledged_now': True}
        merged_pr = dict(PR, merged=True, merge_commit_sha='d' * 40)
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=merged_pr), \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}]), \
             patch.object(task_advance.active_pm_inbox, 'ack', side_effect=ack):
            result = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, github_get=lambda _url: [],
                record_github_event_call=record_merge_event)
        merge_event = next(event for event in store.record['completion_events']
                           if event.get('source') == 'GITHUB')
        self.assertEqual(result['step'], 'CLOSED')
        self.assertEqual(result['acked'], [merge_event['event_id']])
        self.assertEqual(merge_event['state'], 'ACKED')

    def test_advance_ack_failure_adds_code_without_changing_step(self):
        event = {'event_id': 'a' * 32, 'source': 'HOST_WORKER',
                 'source_sha': 'b' * 40, 'state': 'PM_CONSUMED'}
        record = base_record(pm_session_id='pm-session', completion_events=[event])
        class Store:
            def get(self, _task_id):
                return record
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance.active_pm_inbox, 'ack', side_effect=RuntimeError('store')):
            result = task_advance.advance(task_id=record['task_id'], store=Store(),
                pr_number=17, dispatch_review_call=lambda **_kwargs: {'state': 'DISPATCHED'},
                github_get=green_linux_ci)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['result'], {'state': 'DISPATCHED'})
        self.assertEqual(result['next'], 'DISPATCH_REVIEW')
        self.assertEqual(result['codes'], ['ACK_SKIPPED'])
        self.assertEqual(result['acked'], [])

    def test_cli_advance_prints_one_json_object_for_action_steps(self):
        cases = []

        repair_record = base_record(
            review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                    'state': 'DISPATCHED'}],
            completion_events=[{'source': 'REVIEWER', 'source_sha': HEAD,
                                'version': 1, 'outcome': 'REVIEW_FAIL'}])
        def repair_review(**_kwargs):
            print('{"repair_task_id":"repair-new"}')
            return {'ignored': True}
        cases.append((repair_record, {'repair_review_call': repair_review,
                                      'cwd': '/repo/task'}, 'REPAIR_REVIEW', None))

        retry_record = base_record(
            review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                    'state': 'DISPATCHED'}],
            review_repair_claims=[{'head_sha': HEAD, 'state': 'DISPATCHED',
                                   'repair_task_id': 'repair-old', 'attempt': 1}],
            completion_events=[{'source': 'REVIEWER', 'source_sha': HEAD,
                                'version': 1, 'outcome': 'REVIEW_FAIL'}])
        class RetryStore:
            def get(self, task_id):
                if task_id == 'repair-old':
                    return {'developer': {'state': 'DEVELOPER_UNAVAILABLE'}}
                return retry_record
        def repair_retry(**_kwargs):
            print('{"repair_task_id":"repair-retry"}')
            return {'ignored': True}
        cases.append((retry_record, {'repair_review_call': repair_retry,
                                     'cwd': '/repo/task'}, 'REPAIR_RETRY', RetryStore()))

        completion_record = base_record(
            review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                    'state': 'DISPATCHED'}],
            completion_events=[{'source': 'REVIEWER', 'source_sha': HEAD,
                                'version': 1, 'outcome': 'REVIEW_PASS'}])
        def run_completion(_args, **_kwargs):
            print('{"completion":"recorded"}')
            return 0
        cases.append((completion_record, {'run_task_complete_call': run_completion},
                      'RUN_TASK_COMPLETE', None))

        dispatch_record = base_record()
        def dispatch_review(**_kwargs):
            print('{"reviewer_task":"reviewer-new"}')
            return {'ignored': True}
        cases.append((dispatch_record, {'dispatch_review_call': dispatch_review,
                                        'github_get': green_linux_ci},
                      'DISPATCH_REVIEW', None))

        # #1124: each case runs as the Task's own PM session.
        native = '3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e'
        for record, adapters, expected_step, custom_store in cases:
            with self.subTest(step=expected_step):
                record['pm_session_id'] = 'pm-' + native
                store = custom_store or type('Store', (), {
                    'get': lambda self, _task_id: record})()
                with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                     patch.object(task_advance, '_pr_snapshot', return_value=PR), \
                     patch.object(task_advance, '_review_outcomes', return_value=[]), \
                     patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': '',
                                             'CODEX_THREAD_ID': ''}):
                    adapters.setdefault('github_get', lambda _path: [])
                    args = parser_for_cli().parse_args([
                        'task', 'advance', record['task_id'], '--pr', '17',
                        '--pm-session', native])
                    output = io.StringIO()
                    with redirect_stdout(output):
                        task_submission_cli.run_task_advance(args, store=store,
                            **adapters)
                lines = output.getvalue().splitlines()
                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0])
                result = json.loads(lines[0])
                self.assertEqual(result['task_id'], record['task_id'])
                self.assertEqual(result['step'], expected_step)
                self.assertIn('next', result)
                self.assertIn('codes', result)


def check_run(run_id=1, *, head=HEAD, name='check (Linux 3.14)',
              status='completed', conclusion='success'):
    return {'id': run_id, 'head_sha': head, 'name': name, 'status': status,
            'conclusion': conclusion}


class CiGateStore:
    def __init__(self, record):
        self.record = record

    def get(self, _task_id):
        return self.record

    def task_ids(self):
        # #1502 WP-D: the chain test-fail count scans the store for successors.
        return [self.record['task_id']]


CI_OUTPUT = {'title': 'Tests failed', 'summary': 'FAIL: test_example'}
CI_EXCERPT = 'Tests failed\nFAIL: test_example'


def ci_github_get(reply, calls, pr=PR):
    """Fake GitHub: the commit check-runs list, check-runs/{id}, PR files and PR."""
    def github_get(path):
        calls.append(path)
        if path.startswith('commits/'):
            if isinstance(reply, Exception):
                raise reply
            return reply[0]
        if path.startswith('check-runs/'):
            if isinstance(reply, Exception):
                raise reply
            run_id = int(path[len('check-runs/'):])
            runs = reply[0].get('check_runs', []) if type(reply[0]) is dict else []
            run = next((item for item in runs if item.get('id') == run_id), None)
            if run is None:
                raise RuntimeError('not found')
            return dict(run, output=CI_OUTPUT)
        if path.endswith('/files?per_page=100'):
            return reply[1]
        if path.startswith('issues/') and path.endswith('/comments?per_page=100'):
            # #2199 A2: a readable empty page means no security verdict.
            return []
        return pr
    return github_get


def advance_with_ci_repair(reply, *, record=None, pr=PR):
    """Run one advance on a CI reply; return result, dispatches, reads, repairs, gh calls."""
    record = base_record() if record is None else record
    store = CiGateStore(record)
    calls, dispatched, repaired, gh_calls = [], [], [], []

    def gh_runner(*args):
        gh_calls.append(args)
        return type('Response', (), {'returncode': 0, 'stdout': '', 'stderr': ''})()

    with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
         patch.object(task_advance, '_review_outcomes', return_value=[]):
        result = task_advance.advance(task_id=record['task_id'], store=store,
            pr_number=17, github_get=ci_github_get(reply, calls, pr),
            dispatch_review_call=lambda **kw: dispatched.append(kw) or {'sent': True},
            repair_review_call=lambda **kw: repaired.append(kw) or {'repair': 'sent'},
            publish_gh_runner=gh_runner, merge_gh_runner=gh_runner)
    return result, dispatched, calls, repaired, gh_calls


class TaskAdvanceCiGateTests(_FormalReviewRequiredCase):
    def advance_with_ci(self, reply, *, pr=PR):
        result, dispatched, calls, self.repaired, _ = advance_with_ci_repair(reply, pr=pr)
        return result, dispatched, calls

    def test_success_dispatches_reviewer(self):
        result, dispatched, calls = self.advance_with_ci(
            ({'total_count': 1, 'check_runs': [check_run()]},
             [{'filename': 'src/app.py'}]))
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatched), 1)
        checks_read = f'commits/{HEAD}/check-runs?per_page=100'
        files_read = 'pulls/17/files?per_page=100'
        self.assertIn(checks_read, calls)
        self.assertIn(files_read, calls)
        self.assertLess(calls.index(checks_read), calls.index(files_read))

    def test_mac_relevant_code_pr_dispatches_reviewer_without_mac_run(self):
        result, dispatched, _ = self.advance_with_ci(
            ({'total_count': 1, 'check_runs': [check_run()]},
             [{'filename': 'tools/llmtool/llmtool/module.py'}]))
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatched), 1)

    def test_missing_run_waits_without_dispatch(self):
        result, dispatched, _ = self.advance_with_ci(
            ({'total_count': 0, 'check_runs': []}, [{'filename': 'scripts/app.py'}]))
        self.assertEqual((result['step'], result['codes']),
                         ('WAITING_CI', ['LINUX_CI_PENDING']))
        self.assertEqual(dispatched, [])

    def test_incomplete_run_waits_without_dispatch(self):
        result, dispatched, _ = self.advance_with_ci(
            ({'total_count': 1, 'check_runs': [check_run(status='in_progress',
                                                         conclusion=None)]},
             [{'filename': 'src/app.py'}]))
        self.assertEqual((result['step'], result['codes']),
                         ('WAITING_CI', ['LINUX_CI_PENDING']))
        self.assertEqual(dispatched, [])

    def test_non_success_conclusion_fails_without_dispatch(self):
        # #1502 WP-D D11: a Linux 'failure' goes to the CI repair, not the Reviewer.
        result, dispatched, calls = self.advance_with_ci(
            ({'total_count': 1, 'check_runs': [check_run(conclusion='failure')]},
             [{'filename': 'src/app.py'}]))
        self.assertEqual((result['step'], result['codes'], result['result']),
                         ('CI_FAILED', [], {'repair': 'sent'}))
        self.assertEqual(dispatched, [])
        self.assertIn('check-runs/1', calls)
        self.assertEqual(len(self.repaired), 1)
        self.assertEqual(self.repaired[0]['ci_failure'], {
            'head': HEAD, 'check_name': 'check (Linux 3.14)', 'check_run_id': 1,
            'conclusion': 'failure', 'excerpt': CI_EXCERPT,
            'failing_tests': ['test_example'], 'failing_modules': [],
            'details_unavailable': False})

    def test_read_failure_and_malformed_reply_wait_without_dispatch(self):
        for reply in (RuntimeError('unavailable'), ({'check_runs': []}, [])):
            with self.subTest(reply=reply):
                result, dispatched, _ = self.advance_with_ci(reply)
                self.assertEqual((result['step'], result['codes']),
                                 ('WAITING_CI', ['LINUX_CI_UNAVAILABLE']))
                self.assertEqual(dispatched, [])

    def test_docs_only_selects_docs_check(self):
        result, dispatched, _ = self.advance_with_ci(
            ({'total_count': 1, 'check_runs': [check_run(name='check (docs)')]},
             [{'filename': 'docs/guide.md'}]))
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatched), 1)

    def test_stale_head_run_is_ignored(self):
        result, dispatched, _ = self.advance_with_ci(
            ({'total_count': 1, 'check_runs': [check_run(head='b' * 40)]},
             [{'filename': 'scripts/app.py'}]))
        self.assertEqual((result['step'], result['codes']),
                         ('WAITING_CI', ['LINUX_CI_PENDING']))
        self.assertEqual(dispatched, [])

    def test_highest_id_run_decides(self):
        # #1502 WP-D D11: a newest failed run goes to the CI repair for that run.
        scenarios = (([check_run(2, conclusion='failure'), check_run(3)],
                      'DISPATCH_REVIEW', [], []),
                     ([check_run(2), check_run(3, conclusion='failure')],
                      'CI_FAILED', [], [3]))
        for runs, expected_step, expected_codes, repaired_runs in scenarios:
            with self.subTest(runs=runs):
                result, dispatched, _ = self.advance_with_ci(
                    ({'total_count': 2, 'check_runs': runs},
                     [{'filename': 'src/app.py'}]))
                self.assertEqual(result['step'], expected_step)
                self.assertEqual(result['codes'], expected_codes)
                self.assertEqual(len(dispatched), int(expected_step == 'DISPATCH_REVIEW'))
                self.assertEqual([item['ci_failure']['check_run_id']
                                  for item in self.repaired], repaired_runs)

    def test_remote_test_summary_and_pr_comment_exclude_excerpt(self):
        record = base_record(remote_test_outcomes=[])
        store = CiGateStore(record)
        receipt = remote_receipt(record, result='FAIL', excerpt='private failure text')
        receipt.update(ran_total=12, elapsed_s=3.5)
        receipt.pop('receipt_digest')
        receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
        calls = []

        def remote_test(_args, *, store):
            store.record.setdefault('remote_test_receipts', []).append(receipt)
            return 0

        def gh_runner(_root, argv):
            calls.append(argv)
            return type('Response', (), {'returncode': 0})()

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance.test_place_selection, 'display',
                          side_effect=lambda name: name), \
             patch.object(task_submission_cli, 'run_task_remote_test', side_effect=remote_test):
            result = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17, publish_gh_runner=gh_runner)
        summary = result['result']['remote_test']
        # #3920: an EC2 summary names its host; a receipt without one is ec2-1.
        self.assertEqual(summary, {'result': 'FAIL', 'modules': ['test_task_advance'],
            'ran_total': 12, 'elapsed_s': 3.5,
            'receipt_digest': receipt['receipt_digest'][:8],
            'hosted_run_id': None, 'host': 'ec2-1'})
        self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(calls[0][:3], ['pr', 'comment', '17'])
        body = calls[0][calls[0].index('--body') + 1]
        self.assertTrue(body.startswith(
            '<!-- activity: type=task actor=PM target=PR status=TRACKING -->\n'))
        self.assertIn('EC2 remote-test (host ec2-1)', body)
        self.assertIn('D6=executor-1', body)
        self.assertNotIn(d6()['root'], body)
        self.assertNotIn('private failure text', body)

    def test_remote_test_comment_text_and_malformed_actions(self):
        with patch.object(task_advance.test_place_selection, 'display',
                          side_effect=lambda name: name):
            self._check_remote_test_comment_text_and_malformed_actions()

    def _check_remote_test_comment_text_and_malformed_actions(self):
        record = base_record(remote_test_outcomes=[])
        d6_obj = {'task_id': 'executor-1', 'root': '/repo'}
        calls = []

        def gh_runner(_root, argv):
            calls.append(argv)
            return type('Response', (), {'returncode': 0})()

        # EC2 receipt: body text after marker line starts with 'EC2 remote-test, result='
        ec2_receipt = remote_receipt(record, result='PASS')
        summary_ec2 = task_advance._remote_test_receipt_summary(
            {'remote_test_receipts': [ec2_receipt]}, HEAD)
        self.assertIsNotNone(summary_ec2)
        self.assertIsNone(summary_ec2['hosted_run_id'])
        task_advance._post_remote_test_comment(gh_runner, '/repo', 17, record['task_id'], d6_obj, HEAD, summary_ec2)
        body_ec2 = calls[-1][calls[-1].index('--body') + 1]
        marker, rest_ec2 = body_ec2.split('\n', 1)
        self.assertEqual(marker, '<!-- activity: type=task actor=PM target=PR status=TRACKING -->')
        self.assertEqual(
            rest_ec2,
            f"EC2 remote-test (host ec2-1), result=PASS, modules=test_task_advance, tests run=1, seconds=0.01, receipt={ec2_receipt['receipt_digest'][:8]}, Task={record['task_id']}, D6=executor-1, head={HEAD}")

        # Hosted receipt: body text after marker line starts with 'remote-test (GitHub-hosted run <id>), result='
        hosted_receipt = remote_receipt(record, result='PASS', actions={'run_id': 7890})
        summary_hosted = task_advance._remote_test_receipt_summary(
            {'remote_test_receipts': [hosted_receipt]}, HEAD)
        self.assertIsNotNone(summary_hosted)
        self.assertEqual(summary_hosted['hosted_run_id'], 7890)
        task_advance._post_remote_test_comment(gh_runner, '/repo', 17, record['task_id'], d6_obj, HEAD, summary_hosted)
        body_hosted = calls[-1][calls[-1].index('--body') + 1]
        marker, rest_hosted = body_hosted.split('\n', 1)
        self.assertEqual(marker, '<!-- activity: type=task actor=PM target=PR status=TRACKING -->')
        self.assertEqual(
            rest_hosted,
            f"remote-test (GitHub-hosted run 7890), result=PASS, modules=test_task_advance, tests run=1, seconds=0.01, receipt={hosted_receipt['receipt_digest'][:8]}, Task={record['task_id']}, D6=executor-1, head={HEAD}")

        # Malformed actions blocks give no run id and the EC2 text
        malformed = (
            'not-a-dict',
            {},
            {'run_id': 'bad'},
            {'run_id': 0},
            {'run_id': -1},
            {'run_id': None},
            {'run_id': True},
            {'run_id': 3.14},
        )
        for bad_actions in malformed:
            with self.subTest(bad_actions=bad_actions):
                bad_receipt = remote_receipt(record, result='PASS', actions=bad_actions)
                summary_bad = task_advance._remote_test_receipt_summary(
                    {'remote_test_receipts': [bad_receipt]}, HEAD)
                self.assertIsNotNone(summary_bad)
                self.assertIsNone(summary_bad['hosted_run_id'])
                task_advance._post_remote_test_comment(gh_runner, '/repo', 17, record['task_id'], d6_obj, HEAD, summary_bad)
                body_bad = calls[-1][calls[-1].index('--body') + 1]
                marker, rest_bad = body_bad.split('\n', 1)
                self.assertEqual(marker, '<!-- activity: type=task actor=PM target=PR status=TRACKING -->')
                self.assertEqual(
                    rest_bad,
                    f"EC2 remote-test (host ec2-1), result=PASS, modules=test_task_advance, tests run=1, seconds=0.01, receipt={bad_receipt['receipt_digest'][:8]}, Task={record['task_id']}, D6=executor-1, head={HEAD}")

    def test_remote_test_comment_failure_adds_only_warning_code(self):
        record = base_record(remote_test_outcomes=[])
        store = CiGateStore(record)
        receipt = remote_receipt(record)
        receipt.update(ran_total=1, elapsed_s=1.0)
        receipt.pop('receipt_digest')
        receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()

        def remote_test(_args, *, store):
            store.record.setdefault('remote_test_receipts', []).append(receipt)
            return 0

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance.test_place_selection, 'display',
                          side_effect=lambda name: name), \
             patch.object(task_submission_cli, 'run_task_remote_test', side_effect=remote_test):
            result = task_advance.advance(task_id=record['task_id'], store=store,
                pr_number=17,
                publish_gh_runner=lambda *_args: type('Response', (), {'returncode': 1})())
        self.assertEqual(result['codes'], ['REMOTE_TEST_COMMENT_FAILED'])
        self.assertEqual(result['result']['remote_test']['result'], 'PASS')


class TaskAdvanceCiFailRepairTests(_FormalReviewRequiredCase):
    """#1502 WP-D D11: required exact-head CI failures go to the original Developer."""

    FILES = [{'filename': 'src/app.py'}]

    def linux(self, conclusion, *, record=None):
        return advance_with_ci_repair(
            ({'total_count': 1, 'check_runs': [check_run(conclusion=conclusion)]},
             self.FILES), record=record)

    def mac_after_pass(self, conclusion):
        record = base_record()
        mac = check_run(5, name='check (macOS 3.13)', conclusion=conclusion)
        reply = ({'total_count': 2, 'check_runs': [check_run(4), mac]}, self.FILES)
        calls, repaired = [], []
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_merged_review_target', return_value=None), \
             patch.object(task_advance, '_merge_once', return_value={
                 'step': 'MERGE_REFUSED', 'codes': ['MERGE_CHECKS_NOT_GREEN'],
                 'result': None}):
            result = task_advance.advance(task_id=record['task_id'],
                store=CiGateStore(record), pr_number=17, merge=True,
                github_get=ci_github_get(reply, calls),
                repair_review_call=lambda **kw: repaired.append(kw) or {'repair': 'sent'})
        return result, calls, repaired

    def test_linux_failure_before_review_calls_repair_with_ci_failure(self):
        result, dispatched, calls, repaired, gh_calls = self.linux('failure')
        self.assertEqual((result['step'], result['codes']), ('CI_FAILED', []))
        self.assertEqual(dispatched, [])
        self.assertEqual(gh_calls, [])
        self.assertEqual(len(repaired), 1)
        call_args = repaired[0]
        self.assertEqual((call_args['task_id'], call_args['executor_task'],
                          call_args['pr_number'], call_args['retry_claim_id']),
                         ('1' * 32, 'executor-1', 17, None))
        self.assertNotIn('remote_test_receipt', call_args)
        self.assertEqual(call_args['ci_failure'], {
            'head': HEAD, 'check_name': 'check (Linux 3.14)', 'check_run_id': 1,
            'conclusion': 'failure', 'excerpt': CI_EXCERPT,
            'failing_tests': ['test_example'], 'failing_modules': [],
            'details_unavailable': False})
        self.assertIn('check-runs/1', calls)

    def test_docs_only_failure_before_review_calls_repair_with_ci_failure(self):
        docs_run = check_run(2, name='check (docs)', conclusion='failure')
        reply = ({'total_count': 1, 'check_runs': [docs_run]},
                 [{'filename': 'docs/guide.md'}])
        result, dispatched, calls, repaired, gh_calls = advance_with_ci_repair(reply)
        self.assertEqual((result['step'], result['codes']), ('CI_FAILED', []))
        self.assertEqual(dispatched, [])
        self.assertEqual(gh_calls, [])
        self.assertEqual(len(repaired), 1)
        call_args = repaired[0]
        self.assertEqual((call_args['task_id'], call_args['executor_task'],
                          call_args['pr_number'], call_args['retry_claim_id']),
                         ('1' * 32, 'executor-1', 17, None))
        self.assertNotIn('remote_test_receipt', call_args)
        self.assertEqual(call_args['ci_failure'], {
            'head': HEAD, 'check_name': 'check (docs)', 'check_run_id': 2,
            'conclusion': 'failure', 'excerpt': CI_EXCERPT,
            'failing_tests': ['test_example'], 'failing_modules': [],
            'details_unavailable': False})
        self.assertIn('check-runs/2', calls)

    def test_gateway_and_ai_loop_failures_before_review_call_repair(self):
        cases = (
            ('gateway tests (Linux 3.14)', [{'filename': 'tools/api-agent-gateway/app.py'}]),
            ('ai-loop helper tests (Python 3.14)', [{'filename': 'tools/ai-loop/loop.py'}]),
        )
        for check_name, files in cases:
            with self.subTest(check=check_name):
                failed_run = check_run(3, name=check_name, conclusion='failure')
                other_runs = [check_run(1, name='check (Linux 3.14)')] if 'gateway' in check_name else []
                reply = ({'total_count': 1 + len(other_runs),
                          'check_runs': [failed_run] + other_runs}, files)
                result, dispatched, calls, repaired, gh_calls = advance_with_ci_repair(reply)
                self.assertEqual((result['step'], result['codes']), ('CI_FAILED', []))
                self.assertEqual(dispatched, [])
                self.assertEqual(gh_calls, [])
                self.assertEqual(len(repaired), 1)
                self.assertEqual(repaired[0]['ci_failure']['check_name'], check_name)
                self.assertEqual(repaired[0]['ci_failure']['check_run_id'], 3)

    def test_mac_failure_after_pass_calls_repair_with_ci_failure(self):
        result, calls, repaired = self.mac_after_pass('failure')
        self.assertEqual((result['step'], result['codes'], result['result']),
                         ('CI_FAILED', [], {'repair': 'sent'}))
        self.assertEqual(len(repaired), 1)
        self.assertEqual(repaired[0]['ci_failure'], {
            'head': HEAD, 'check_name': 'check (macOS 3.13)', 'check_run_id': 5,
            'conclusion': 'failure', 'excerpt': CI_EXCERPT,
            'failing_tests': ['test_example'], 'failing_modules': [],
            'details_unavailable': False})
        self.assertIn('check-runs/5', calls)

    @staticmethod
    def used_test_claims(count):
        return [{'executor_task': 'executor-1', 'pr': 17, 'head_sha': 'b' * 40,
                 'version': n, 'attempt': n, 'family': 'pr-17-ec2', 'state': 'FAILED',
                 'repair_task_id': f'{n:032x}', 'comment_id': None,
                 'packet_sha256': 'f' * 64, 'claimed_at': f'2026-11-13T0{n}:00:00Z'}
                for n in range(1, count + 1)]

    def test_used_up_test_count_stops_without_repair(self):
        # #2367: test_fail_max is 5 effective EC2/CI repairs.
        result, dispatched, _, repaired, _ = self.linux(
            'failure', record=base_record(review_repair_claims=self.used_test_claims(5)))
        self.assertEqual((result['step'], result['codes']),
                         ('STOPPED', ['TEST_FAIL_LIMIT_REACHED']))
        self.assertEqual(repaired, [])
        self.assertEqual(dispatched, [])

    def test_test_count_below_the_limit_still_repairs(self):
        # #2367: the 2nd to 4th used test repair no longer stops the Task.
        for count in (2, 4):
            with self.subTest(used=count):
                result, dispatched, _, repaired, _ = self.linux(
                    'failure',
                    record=base_record(review_repair_claims=self.used_test_claims(count)))
                self.assertEqual((result['step'], result['codes']), ('CI_FAILED', []))
                self.assertEqual(len(repaired), 1)
                self.assertEqual(dispatched, [])

    def test_env_conclusions_wait_without_repair_or_ci_rerun(self):
        for conclusion in ('cancelled', 'startup_failure'):
            with self.subTest(conclusion=conclusion):
                result, dispatched, calls, repaired, gh_calls = self.linux(conclusion)
                self.assertEqual((result['step'], result['codes']),
                                 ('WAITING_ENV', ['CI_ENV_' + conclusion.upper()]))
                self.assertEqual(result['result'], {
                    'check': 'check (Linux 3.14)', 'check_run_id': 1, 'head': HEAD})
                self.assertEqual((repaired, dispatched, gh_calls), ([], [], []))
                self.assertFalse(any('rerun' in path or 'rerequest' in path
                                     for path in calls))
            with self.subTest(conclusion=conclusion, check='mac'):
                result, calls, repaired = self.mac_after_pass(conclusion)
                self.assertEqual((result['step'], result['codes']),
                                 ('WAITING_ENV', ['CI_ENV_' + conclusion.upper()]))
                self.assertEqual(repaired, [])
                self.assertFalse(any('rerun' in path or 'rerequest' in path
                                     for path in calls))
            with self.subTest(conclusion=conclusion, check='docs'):
                docs_run = check_run(2, name='check (docs)', conclusion=conclusion)
                reply = ({'total_count': 1, 'check_runs': [docs_run]},
                         [{'filename': 'docs/guide.md'}])
                result, dispatched, calls, repaired, gh_calls = advance_with_ci_repair(reply)
                self.assertEqual((result['step'], result['codes']),
                                 ('WAITING_ENV', ['CI_ENV_' + conclusion.upper()]))
                self.assertEqual(result['result'], {
                    'check': 'check (docs)', 'check_run_id': 2, 'head': HEAD})
                self.assertEqual((repaired, dispatched, gh_calls), ([], [], []))
                self.assertFalse(any('rerun' in path or 'rerequest' in path
                                     for path in calls))

    def test_neutral_keeps_ci_failed(self):
        result, dispatched, calls, repaired, _ = self.linux('neutral')
        self.assertEqual((result['step'], result['codes']),
                         ('CI_FAILED', ['LINUX_CI_FAILED']))
        self.assertEqual((repaired, dispatched), ([], []))
        self.assertNotIn('check-runs/1', calls)
        result, _, repaired = self.mac_after_pass('neutral')
        self.assertEqual((result['step'], result['codes']),
                         ('MERGE_REFUSED', ['MERGE_CHECKS_NOT_GREEN']))
        self.assertEqual(repaired, [])
        docs_run = check_run(2, name='check (docs)', conclusion='neutral')
        reply = ({'total_count': 1, 'check_runs': [docs_run]},
                 [{'filename': 'docs/guide.md'}])
        result, dispatched, calls, repaired, _ = advance_with_ci_repair(reply)
        self.assertEqual((result['step'], result['codes']),
                         ('CI_FAILED', ['LINUX_CI_FAILED']))
        self.assertEqual((repaired, dispatched), ([], []))
        self.assertNotIn('check-runs/2', calls)

    def test_skipped_and_advisory_checks_do_not_trigger_repair(self):
        docs_skipped = check_run(2, name='check (docs)', conclusion='skipped')
        reply = ({'total_count': 1, 'check_runs': [docs_skipped]},
                 [{'filename': 'docs/guide.md'}])
        result, dispatched, calls, repaired, _ = advance_with_ci_repair(reply)
        self.assertEqual((result['step'], result['codes']),
                         ('CI_FAILED', ['LINUX_CI_FAILED']))
        self.assertEqual((repaired, dispatched), ([], []))
        self.assertNotIn('check-runs/2', calls)

        advisory_fail = check_run(3, name='advisory check', conclusion='failure')
        reply = ({'total_count': 2, 'check_runs': [check_run(1), advisory_fail]},
                 [{'filename': 'tools/llmtool/llmtool/module.py'}])
        result, dispatched, _, repaired, _ = advance_with_ci_repair(reply)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(repaired, [])

    def test_ci_failure_without_output_routes_with_empty_excerpt(self):
        run = check_run(4, name='check (docs)', conclusion='failure')
        self.assertEqual(task_advance._ci_excerpt(run), '')
        self.assertEqual(task_advance._ci_excerpt({'output': {'title': '   \n  '}}), '')
        record = base_record()
        repaired = []

        def get(path):
            if path.startswith('commits/'):
                return {'total_count': 1, 'check_runs': [run]}
            if path.startswith('check-runs/4'):
                return dict(run)
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'docs/guide.md'}]
            return PR

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=record['task_id'], store=CiGateStore(record), pr_number=17,
                github_get=get,
                repair_review_call=lambda **kw: repaired.append(kw) or {'repair': 'sent'})
        self.assertEqual((result['step'], result['codes']), ('CI_FAILED', []))
        self.assertEqual(len(repaired), 1)
        self.assertEqual(repaired[0]['ci_failure']['excerpt'], '')
        self.assertEqual(repaired[0]['ci_failure']['failing_tests'], [])
        self.assertEqual(repaired[0]['ci_failure']['failing_modules'], [])
        self.assertTrue(repaired[0]['ci_failure']['details_unavailable'])


class TaskAdvancePublishTests(_FormalReviewRequiredCase):
    TASK_ID = '1' * 32
    EXECUTOR_TASK = '3' * 32
    BRANCH = 'feat/task-publish'
    WRITE_PATHS = ['allowed.txt']

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(os.path.join(self.tmp.name, 'task'))
        self.bare = os.path.join(self.tmp.name, 'remote.git')
        os.mkdir(self.root)
        self.git(['init', '--bare', self.bare], cwd=self.tmp.name)
        self.git(['init', '-b', self.BRANCH], cwd=self.root)
        self.git(['config', 'user.name', 'Task Test'], cwd=self.root)
        self.git(['config', 'user.email', 'task-test@example.invalid'], cwd=self.root)
        with open(os.path.join(self.root, 'allowed.txt'), 'w', encoding='utf-8') as stream:
            stream.write('base\n')
        self.git(['add', '--', 'allowed.txt'], cwd=self.root)
        self.git(['commit', '-m', 'base'], cwd=self.root)
        self.git(['remote', 'add', 'origin', self.bare], cwd=self.root)
        self.git(['push', 'origin', 'HEAD:refs/heads/main'], cwd=self.root)
        self.git(['push', '-u', 'origin', self.BRANCH], cwd=self.root)
        self.initial_head = self.git(['rev-parse', 'HEAD'], cwd=self.root).strip()
        self.recorded = []
        self.gh_calls = []
        self.pr_exists = False
        self.record_extra = None

    @staticmethod
    def git(args, *, cwd):
        return subprocess.run(['git', *args], cwd=cwd, check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout

    @staticmethod
    def git_runner(root, args):
        return subprocess.run(['git', *args], cwd=root, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)

    def record_result(self, **kwargs):
        self.recorded.append(kwargs)
        return self.git(['rev-parse', 'HEAD'], cwd=self.root).strip()

    def gh(self, _root, args):
        self.gh_calls.append(list(args))
        if args[:2] == ['pr', 'list']:
            pulls = []
            if self.pr_exists:
                pulls = [{'number': 23,
                          'headRefOid': self.git(['rev-parse', 'HEAD'], cwd=self.root).strip()}]
            return subprocess.CompletedProcess(['gh', *args], 0,
                json.dumps(pulls).encode(), b'')
        if args[:2] == ['pr', 'create']:
            self.pr_exists = True
            return subprocess.CompletedProcess(['gh', *args], 0, b'', b'')
        if args[:2] == ['pr', 'comment']:
            return subprocess.CompletedProcess(['gh', *args], 0, b'', b'')
        raise AssertionError('unexpected fake gh command')

    def publish(self, *, write_paths=None, git_runner=None):
        record = {'task_id': self.TASK_ID,
                  'developer': {'write_paths': self.WRITE_PATHS if write_paths is None else write_paths}}
        if self.record_extra is not None:
            extra = dict(self.record_extra)
            record['developer'].update(extra.pop('developer', {}))
            record.update(extra)
        d6_binding = {'root': self.root, 'common_dir': os.path.join(self.tmp.name, 'canonical', '.git'),
                      'branch': self.BRANCH, 'task_id': self.EXECUTOR_TASK,
                      'recorded_result_head': self.initial_head}
        return task_advance._publish_task(record, d6_binding, self.EXECUTOR_TASK,
            git_runner=self.git_runner if git_runner is None else git_runner, gh_runner=self.gh,
            record_result_call=self.record_result)

    def recording_git_runner(self):
        calls = []

        def runner(root, args):
            calls.append(list(args))
            return self.git_runner(root, args)
        return runner, calls

    def assert_no_main_sync(self, git_calls):
        """#2367 (M1): PUBLISH never fetches or merges main into the head."""
        self.assertFalse(any(args[:1] in (['fetch'], ['merge']) or 'origin/main' in args
                             for args in git_calls), git_calls)

    def parents(self):
        return self.git(['rev-list', '--parents', '-n', '1', 'HEAD'], cwd=self.root).split()

    def head(self):
        return self.git(['rev-parse', 'HEAD'], cwd=self.root).strip()

    def pushed_head(self):
        return self.git(['ls-remote', 'origin', f'refs/heads/{self.BRANCH}'],
                        cwd=self.root).split()[0]

    def change_file(self, text='published\n'):
        with open(os.path.join(self.root, 'allowed.txt'), 'w', encoding='utf-8') as stream:
            stream.write(text)

    def gated_store(self, write_paths=('allowed.txt', 'tools/llmtool/tests/test_task_advance.py'),
                    **changes):
        class Store:
            def __init__(self, record):
                self.record = record
                self.published = []
            def get(self, _task_id):
                return self.record
            def task_ids(self):
                return [self.record['task_id']]
            def record_published_pr(self, task_id, pr, head):
                self.published.append((task_id, pr, head))
                self.record['published_pr'] = {'pr': pr, 'head_sha': head}

        return Store(base_record(
            developer={'state': 'DEVELOPER_RESPONDED', 'write_paths': list(write_paths)},
            completion={'executor_task_id': self.EXECUTOR_TASK, 'state': 'WAITING_REVIEW',
                        'evidence': {}},
            remote_test_outcomes=[], **changes))

    def advance_gated(self, store, remote_test, *, dirty=False, repair=None, github_get=None,
                      task_id=TASK_ID):
        head = self.head()
        binding = {'root': self.root, 'task_id': self.EXECUTOR_TASK, 'branch': self.BRANCH,
                   'common_dir': os.path.join(self.tmp.name, 'canonical', '.git'),
                   'result_head': head, 'recorded_result_head': None if dirty else head,
                   'dirty': dirty, 'state': 'DIRTY' if dirty else 'CLEAN'}
        with patch.object(task_advance, '_d6_snapshot', return_value=binding), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_submission_cli, 'run_task_remote_test', side_effect=remote_test):
            return task_advance.advance(task_id=task_id, store=store,
                publish_git_runner=self.git_runner, publish_gh_runner=self.gh,
                record_result_call=self.record_result, repair_review_call=repair,
                github_get=github_get or (lambda path: {
                    'number': 23, 'head': {'sha': self.pushed_head()}, 'state': 'open',
                    'merged': False} if path == 'pulls/23' and self.pr_exists else []))

    def test_push_opens_and_records_pr_before_testing_its_exact_ref(self):
        self.change_file()
        store = self.gated_store()
        seen = []

        def remote_test(args, *, store):
            seen.append((args.sha, args.ref, args.pr, self.pushed_head(), self.pr_exists))
            store.record.setdefault('remote_test_receipts', []).append(remote_receipt(
                store.record, source_sha=args.sha, executor_task=self.EXECUTOR_TASK))
            return 0

        result = self.advance_gated(store, remote_test, dirty=True)
        head = self.head()
        self.assertNotEqual(head, self.initial_head)
        self.assertEqual(result, {'task_id': self.TASK_ID, 'codes': [], 'pr': 23, 'head': head})
        self.assertEqual(store.published, [(self.TASK_ID, 23, head)])
        self.assertEqual(seen, [])
        self.assertEqual(self.advance_gated(store, remote_test)['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(seen, [(head, 'refs/pull/23/head', 23, head, True)])
        comment = next(args for args in self.gh_calls if args[:2] == ['pr', 'comment'])
        self.assertEqual(comment[2], '23')
        self.assertIn(f'head={head}', comment[comment.index('--body') + 1])

    def test_publish_record_failure_recovers_same_open_pr_before_test(self):
        self.change_file()
        store = self.gated_store()
        never_test = lambda *_a, **_k: self.fail('PR binding must be persisted first')
        with patch.object(store, 'record_published_pr', side_effect=RuntimeError):
            failed = self.advance_gated(store, never_test, dirty=True)
            self.assertEqual(failed['codes'], ['PUBLISH_PR_RECORD_FAILED'])
            self.assertEqual(failed['step'], 'REFUSED')
            self.assertEqual(self.advance_gated(store, never_test)['step'], 'REFUSED')
        tested = self.advance_gated(store, lambda *_a, **_k: 0)
        self.assertEqual(tested['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(store.published, [(self.TASK_ID, 23, self.head())])
        self.assertEqual(sum(args[:2] == ['pr', 'create'] for args in self.gh_calls), 1)

    def test_pr_first_flow_persists_and_counts_repairs_across_heads(self):
        from llmtool import repair_policy, review_repair
        from llmtool.task_store import TaskStore
        from test_task_store import TaskStoreTests, new_id, record, remote_test_receipt
        import review_trust_fixture
        import worker_policy_fixture

        worker_policy_fixture.install(self)
        review_trust_fixture.install_for_case(self)
        fixture = TaskStoreTests()
        task = fixture._codex_dispatch_task()
        task['pm_assignment']['route'] = 'agy'
        task_id = task['task_id']
        store_path = Path(self.tmp.name).resolve() / 'store'
        store = TaskStore(store_path)
        developer = fixture._developer_assignment(provider='agy')
        artifact = ('diff --git a/allowed.txt b/allowed.txt\n--- a/allowed.txt\n'
                    '+++ b/allowed.txt\n@@ -1 +1 @@\n-base\n+published\n')
        developer.update(
            state='DEVELOPER_RESPONDED', provider_type='agy-cli', model='gemini-test',
            backend_session_semantics='CLI_REPORTED_SESSION_ID', owner_assignment_ref=None,
            read_paths=['allowed.txt'], write_paths=['allowed.txt'],
            artifact=artifact, artifact_sha256=hashlib.sha256(artifact.encode()).hexdigest(),
            execution={'status': 'DONE',
                       'native_session_id': '12345678-1234-4234-8234-123456789abc',
                       'process_exit_code': 0, 'stdout_sha256': 'c' * 64, 'elapsed_ms': 12,
                       'cleanup_status': 'CONFIRMED', 'usage_source': 'UNKNOWN',
                       'source_bytes': None, 'source_file_count': None,
                       'source_manifest_sha256': None})
        completion = {
            'state': 'WAITING_EXECUTOR', 'executor_task_id': self.EXECUTOR_TASK,
            'reviewer_task_id': None, 'evidence': None, 'missing_gates': [],
            'pm_dispatch': 'NOT_STARTED', 'pm_response': None, 'pm_recommendation': None,
            'pm_usage': None, 'pm_error_code': None,
        }
        store.create(dict(task, developer=developer, completion=completion))
        tested, packets = [], []

        def remote_test(args, *, store):
            binding = store.get(task_id)['published_pr']
            self.assertEqual((binding['pr'], binding['head_sha']), (23, args.sha))
            self.assertEqual((args.pr, args.ref, self.pushed_head()),
                             (23, 'refs/pull/23/head', args.sha))
            tested.append(args.sha)
            receipt = remote_test_receipt(
                task, source_sha=args.sha, fetch_head=args.sha, result='FAIL', exit_code=1,
                executor_task=self.EXECUTOR_TASK, failure_excerpt='FAIL: test_example',
                final=['FAILED (failures=1)'], failures=['test_task_store'])
            store.append_remote_test_receipt(task_id, receipt)
            return 0

        def adapter(**kwargs):
            packets.append(task_submission_cli._validate_repair_packet(kwargs['packet']))
            return {'status': 'DISPATCHED', 'head': self.head()}

        def record_repair(**kwargs):
            ids = [kwargs['repair_task_id'], new_id(), new_id()]
            with patch('test_task_store.new_id', side_effect=ids):
                return store.create(record('Repair the reported test failure.'))

        def repair(**kwargs):
            return review_repair.repair_review(
                **kwargs, current_head=lambda *_: self.head(),
                dispatch_adapter=adapter, repair_task_recorder=record_repair)

        def advance(*, dirty=False):
            return self.advance_gated(store, remote_test, dirty=dirty, repair=repair,
                                      task_id=task_id)

        # #1019: each repair Developer records its result before its edit is
        # published; the store reads that result on the repair Task.
        repair_results = {}
        real_get = TaskStore.get

        def get_with_repair_result(task_store, requested):
            saved = real_get(task_store, requested)
            if requested in repair_results:
                saved = dict(saved, developer=repair_results[requested])
            return saved

        def respond(claim, attempt):
            diff = ('diff --git a/allowed.txt b/allowed.txt\n--- a/allowed.txt\n'
                    '+++ b/allowed.txt\n@@ -1 +1 @@\n'
                    f'-candidate {attempt}\n+candidate {attempt + 1}\n')
            repair_results[claim['repair_task_id']] = {
                'provider_profile': 'agy', 'state': 'DEVELOPER_RESPONDED',
                'source_sha': claim['head_sha'], 'write_paths': ['allowed.txt'],
                'artifact_format': 'unified_diff', 'artifact': diff,
                'artifact_sha256': hashlib.sha256(diff.encode()).hexdigest()}

        limit = 2
        policy = dict(repair_policy.load_policy(), test_fail_max=limit)
        with patch.object(repair_policy, 'load_policy', return_value=policy), \
             patch.object(TaskStore, 'get', autospec=True,
                          side_effect=get_with_repair_result):
            for attempt in range(1, limit + 2):
                self.change_file(f'candidate {attempt}\n')
                opened = advance(dirty=True)
                head = self.head()
                self.assertEqual((opened['pr'], opened['head'], opened['codes']), (23, head, []))
                self.assertEqual(len(tested), attempt - 1)
                store = TaskStore(store_path)
                self.assertEqual(store.get(task_id)['published_pr']['head_sha'], head)
                self.assertEqual(advance()['step'], 'RUN_REMOTE_TEST')
                self.assertEqual(tested[-1], head)
                dispatched = advance()
                if attempt <= limit:
                    self.assertEqual(dispatched['step'], 'REPAIR_REVIEW')
                    self.assertEqual(dispatched['codes'], [])
                    claim = store.get(task_id)['review_repair_claims'][-1]
                    self.assertEqual((claim['pr'], claim['family'], claim['attempt'],
                                      claim['head_sha'], claim['state']),
                                     (23, 'pr-23-ec2', attempt, head, 'DISPATCHED'))
                    self.assertEqual((packets[-1]['pr'], packets[-1]['failed_head']), (23, head))
                    self.assertEqual(advance()['step'], 'WAITING_REPAIR')
                    self.assertEqual(len(packets), attempt)
                    respond(claim, attempt)
                else:
                    self.assertEqual(dispatched['step'], 'STOPPED')
                    self.assertEqual(dispatched['codes'], ['TEST_FAIL_LIMIT_REACHED'])
        self.assertEqual(len(store.get(task_id)['review_repair_claims']), limit)
        self.assertEqual(sum(args[:2] == ['pr', 'create'] for args in self.gh_calls), 1)

    def test_existing_pr_at_a_different_head_refuses_before_testing(self):
        self.change_file()
        store = self.gated_store()
        opened = self.advance_gated(store, lambda *_a, **_k: self.fail('no test'), dirty=True)
        self.assertEqual(opened['pr'], 23)
        stale = {'number': 23, 'head': {'sha': self.initial_head}, 'state': 'open'}
        real_gh = self.gh

        def stale_list(root, args):
            if args[:2] == ['pr', 'list']:
                return subprocess.CompletedProcess(args, 0, json.dumps([
                    {'number': 23, 'headRefOid': self.initial_head}]).encode(), b'')
            return real_gh(root, args)

        with patch.object(self, 'gh', side_effect=stale_list), \
             patch.object(task_advance, '_publish_pause'):
            result = self.advance_gated(store, lambda *_a, **_k: self.fail('stale PR head'),
                                        github_get=lambda _path: stale)
        self.assertEqual(result['codes'], ['PUBLISH_GITHUB_FAILED'])
        self.assertEqual(store.published, [(self.TASK_ID, 23, self.head())])
        self.assertEqual(sum(args[:2] == ['pr', 'create'] for args in self.gh_calls), 1)

    def test_docs_only_or_no_module_head_opens_pr_then_uses_pr_ref_step(self):
        self.change_file()
        store = self.gated_store(write_paths=['allowed.txt'])

        opened = self.advance_gated(
            store, lambda *_a, **_k: self.fail('no branch test without a module'), dirty=True)

        head = self.head()
        self.assertEqual(opened, {'task_id': self.TASK_ID, 'codes': [], 'pr': 23, 'head': head})
        refs = []
        def remote_test(args, *, store):
            refs.append((args.ref, args.pr))
            store.record['remote_test_outcomes'].append({
                'result': 'ADMISSION_DENIED', 'code': 'MODULE_NOT_ADMITTED',
                'executor_task': self.EXECUTOR_TASK, 'sha': args.sha, 'modules': []})
            return 0

        step = self.advance_gated(store, remote_test, github_get=lambda _path: {
            'number': 23, 'head': {'sha': head}, 'state': 'open', 'merged': False})

        self.assertEqual(step['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(refs, [('refs/pull/23/head', 23)])

    def moved_pr_gh(self, *, close_code=0):
        """A created PR #41 whose listed and viewed head never reaches the branch tip."""
        stale, sent = 'f' * 40, {}
        def reply(args, text='', code=0):
            return subprocess.CompletedProcess(['gh', *args], code, text.encode(), b'')
        def gh(_root, args):
            args = list(args)
            self.gh_calls.append(args)
            if args[:2] == ['pr', 'list']:
                return reply(args, json.dumps(
                    [{'number': 41, 'headRefOid': stale}] if self.pr_exists else []))
            if args[:2] == ['pr', 'create']:
                self.pr_exists = True
                sent.update(title=args[args.index('--title') + 1],
                            body=args[args.index('--body') + 1])
                return reply(args, 'https://github.com/owner/repo/pull/41\n')
            if args[:2] == ['pr', 'view']:
                return reply(args, json.dumps({
                    'number': 41, 'url': 'https://github.com/owner/repo/pull/41',
                    'headRefName': self.BRANCH, 'headRefOid': stale,
                    'isCrossRepository': False, 'state': 'OPEN',
                    'author': {'login': 'ai-bot'}, 'title': sent['title'],
                    'body': sent['body']}))
            if args[:2] == ['repo', 'view']:
                return reply(args, json.dumps({'nameWithOwner': 'owner/repo'}))
            if args[:2] == ['api', 'user']:
                return reply(args, json.dumps({'login': 'ai-bot'}))
            if args[:2] == ['pr', 'close']:
                return reply(args, '', close_code)
            if args[:2] == ['pr', 'comment']:
                return reply(args)
            raise AssertionError(f'unexpected fake gh command: {args}')
        return gh

    def test_advance_returns_and_saves_publish_operation_after_create(self):
        fields = {'task_id', 'repository', 'branch', 'pr', 'creation_url', 'expected_head',
                  'observed_head', 'recheck', 'close_attempted', 'record_comment',
                  'outcome', 'next_action'}
        for close_code, code, outcome, saves in (
                (0, 'PUBLISH_HEAD_MOVED', 'CLOSED', True),
                (1, 'PUBLISH_MOVED_PR_OPEN', 'CLOSE_FAILED_LEFT_OPEN', True),
                (0, 'PUBLISH_HEAD_MOVED', 'CLOSED', False)):
            with self.subTest(close_code=close_code, saves=saves):
                self.setUp()
                self.change_file()
                store = self.gated_store(write_paths=['allowed.txt'])
                saved = []
                if saves:
                    store.record_publish_operation = (
                        lambda task_id, operation: saved.append((task_id, operation)))
                self.gh = self.moved_pr_gh(close_code=close_code)
                with patch.object(task_advance, '_publish_pause'):
                    result = self.advance_gated(
                        store, lambda *_a, **_k: self.fail('no remote test'), dirty=True)
                operation = result['publish_operation']
                self.assertEqual(set(operation), fields)
                self.assertEqual((operation['pr'], operation['recheck'], operation['outcome'],
                                  operation['close_attempted'], operation['record_comment']),
                                 (41, 'PASS', outcome, True, 'POSTED'))
                self.assertNotIn('pr', result)
                self.assertNotIn('dispatch_audit', result)
                self.assertEqual(store.published, [])
                if saves:
                    self.assertEqual(result['codes'], [code])
                    self.assertEqual(saved, [(self.TASK_ID, operation)])
                else:
                    self.assertEqual(result['codes'], [code, 'PUBLISH_OPERATION_RECORD_FAILED'])
                if code == 'PUBLISH_MOVED_PR_OPEN':
                    self.assertEqual(result['open_pr']['number'], 41)
                    self.assertIn('PUBLISH_MOVED_PR_OPEN', result['open_pr']['error'])
                    self.assertIn('PR #41', result['open_pr']['error'])
                    self.assertIn('still open', result['open_pr']['error'])
                else:
                    self.assertNotIn('open_pr', result)
                self.assertEqual([args for args in self.gh_calls if args[:2] == ['pr', 'close']],
                                 [['pr', 'close', '41', '--repo', 'owner/repo']])
                self.assertTrue(all('--delete-branch' not in args for args in self.gh_calls))
                self.assertEqual(self.pushed_head(), self.head())

    def test_pushed_branch_moved_alone_is_refused(self):
        tested = self.head()
        self.git(['commit', '--allow-empty', '-m', 'moved'], cwd=self.root)
        self.git(['push', 'origin', f'HEAD:refs/heads/{self.BRANCH}'], cwd=self.root)
        self.git(['reset', '--hard', tested], cwd=self.root)
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            task_advance._require_published_head(self.git_runner, self.root, self.BRANCH, tested)
        self.assertEqual(caught.exception.code, 'PUBLISH_HEAD_MOVED')

    def test_open_pr_skips_branch_gate_and_keeps_pr_ref_step(self):
        self.pr_exists = True
        self.change_file()
        store = self.gated_store()

        result = self.advance_gated(
            store, lambda *_a, **_k: self.fail('an open PR uses the PR-ref step'), dirty=True)

        self.assertEqual(result, {'task_id': self.TASK_ID, 'codes': [], 'pr': 23,
                                  'head': self.head()})
        self.assertEqual(store.published, [(self.TASK_ID, 23, self.head())])

    def test_decide_without_pr_always_publishes(self):
        def record(result, **receipt):
            return base_record(remote_test_outcomes=[], remote_test_receipts=[
                remote_receipt(base_record(), result=result, **receipt)])

        self.assertEqual(task_advance.decide(
            base_record(remote_test_outcomes=[]), d6(), None, {}), 'PUBLISH')
        self.assertEqual(task_advance.decide(record('PASS'), d6(), None, {}), 'PUBLISH')
        self.assertEqual(task_advance.decide(
            record('FAIL', excerpt='failure'), d6(), None, {}), 'PUBLISH')
        self.assertEqual(task_advance.decide(record('SHA_MISMATCH'), d6(), None, {}), 'PUBLISH')
        self.assertEqual(task_advance.decide(record('FAIL', excerpt='failure'), d6(), None, {
            'repair_claims': [{'head_sha': HEAD, 'state': 'DISPATCHED',
                               'repair_state': 'RUNNING'}]}), 'PUBLISH')
        self.assertEqual(task_advance.decide(
            record('FAIL', excerpt='failure', source_sha='b' * 40), d6(), None, {}), 'PUBLISH')

    def test_publish_commits_records_pushes_and_returns_matching_pr_head(self):
        with open(os.path.join(self.root, 'allowed.txt'), 'w', encoding='utf-8') as stream:
            stream.write('published\n')
        result = self.publish()
        self.assertEqual(result['pr'], 23)
        self.assertEqual(result['head'], self.git(['rev-parse', 'HEAD'], cwd=self.root).strip())
        self.assertEqual(self.recorded[0]['task_id'], self.EXECUTOR_TASK)
        self.assertEqual(self.git(['show', '-s', '--format=%s', 'HEAD'], cwd=self.root).strip(),
                         f'llmtool Task {self.TASK_ID}')
        self.assertEqual(self.git(['ls-remote', 'origin', f'refs/heads/{self.BRANCH}'],
                                  cwd=self.root).split()[0], result['head'])

    def test_second_publish_is_noop_and_reports_existing_pr_head(self):
        with open(os.path.join(self.root, 'allowed.txt'), 'w', encoding='utf-8') as stream:
            stream.write('published\n')
        first = self.publish()
        d6_binding = {'root': self.root, 'common_dir': os.path.join(self.tmp.name, 'canonical', '.git'),
                      'branch': self.BRANCH, 'task_id': self.EXECUTOR_TASK,
                      'recorded_result_head': first['head']}
        second = task_advance._publish_task(
            {'task_id': self.TASK_ID, 'developer': {'write_paths': self.WRITE_PATHS}},
            d6_binding, self.EXECUTOR_TASK, git_runner=self.git_runner, gh_runner=self.gh,
            record_result_call=self.record_result)
        self.assertEqual(second, first)
        self.assertEqual(self.git(['rev-parse', 'HEAD'], cwd=self.root).strip(), first['head'])
        self.assertEqual(len(self.recorded), 1)

    def test_out_of_scope_change_is_refused_without_commit(self):
        with open(os.path.join(self.root, 'outside.txt'), 'w', encoding='utf-8') as stream:
            stream.write('outside\n')
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self.publish()
        self.assertEqual(caught.exception.code, 'PUBLISH_OUT_OF_SCOPE')
        self.assertEqual(self.git(['rev-parse', 'HEAD'], cwd=self.root).strip(), self.initial_head)

    def test_staged_rename_from_outside_scope_is_refused_without_commit(self):
        os.mkdir(os.path.join(self.root, 'outside'))
        with open(os.path.join(self.root, 'outside', 'source.py'), 'w', encoding='utf-8') as stream:
            stream.write('value = 1\n')
        self.git(['add', '--', 'outside/source.py'], cwd=self.root)
        self.git(['commit', '-m', 'add outside source'], cwd=self.root)
        # Published, so only the staged rename (not this commit) is under test.
        self.git(['push', 'origin', f'HEAD:refs/heads/{self.BRANCH}'], cwd=self.root)
        self.initial_head = self.git(['rev-parse', 'HEAD'], cwd=self.root).strip()
        os.mkdir(os.path.join(self.root, 'inside'))
        self.git(['mv', 'outside/source.py', 'inside/source.py'], cwd=self.root)

        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self.publish(write_paths=['inside/source.py'])

        self.assertEqual(caught.exception.code, 'PUBLISH_OUT_OF_SCOPE')
        self.assertEqual(self.git(['rev-parse', 'HEAD'], cwd=self.root).strip(), self.initial_head)

    def test_main_master_and_default_branches_are_refused(self):
        for branch in ('main', 'master', 'default'):
            with self.subTest(branch=branch):
                current = self.git(['branch', '--show-current'], cwd=self.root).strip()
                self.git(['branch', '-m', branch], cwd=self.root)
                d6_binding = {'root': self.root,
                    'common_dir': os.path.join(self.tmp.name, 'canonical', '.git'),
                    'branch': branch, 'task_id': self.EXECUTOR_TASK,
                    'recorded_result_head': self.initial_head}
                with self.assertRaises(task_advance._PublishRefusal) as caught:
                    task_advance._publish_task(
                        {'task_id': self.TASK_ID,
                         'developer': {'write_paths': self.WRITE_PATHS}},
                        d6_binding, self.EXECUTOR_TASK,
                        git_runner=self.git_runner,
                        gh_runner=self.gh, record_result_call=self.record_result)
                self.assertEqual(caught.exception.code, 'PUBLISH_PROTECTED_BRANCH')
                self.assertEqual(self.git(['rev-parse', 'HEAD'], cwd=self.root).strip(),
                                 self.initial_head)
                self.git(['branch', '-m', current], cwd=self.root)

    def test_ignored_python_cache_is_refused_without_commit(self):
        os.mkdir(os.path.join(self.root, '__pycache__'))
        with open(os.path.join(self.root, '__pycache__', 'stray.pyc'), 'wb') as stream:
            stream.write(b'ignored')
        self.git(['config', 'core.excludesfile', os.path.join(self.tmp.name, 'ignore')], cwd=self.root)
        with open(os.path.join(self.tmp.name, 'ignore'), 'w', encoding='utf-8') as stream:
            stream.write('__pycache__/\n')
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self.publish()
        self.assertEqual(caught.exception.code, 'PUBLISH_IGNORED_STRAY')
        self.assertEqual(self.git(['rev-parse', 'HEAD'], cwd=self.root).strip(), self.initial_head)

    def test_ignored_cache_under_bootstrap_venv_does_not_block_publish(self):
        cache = os.path.join(self.root, 'tools', 'llmtool', '.venv',
                             'lib', 'python3', 'site-packages', 'pkg', '__pycache__')
        os.makedirs(cache)
        with open(os.path.join(cache, 'module.pyc'), 'wb') as stream:
            stream.write(b'ignored')
        self.git(['config', 'core.excludesfile', os.path.join(self.tmp.name, 'ignore')], cwd=self.root)
        with open(os.path.join(self.tmp.name, 'ignore'), 'w', encoding='utf-8') as stream:
            stream.write('tools/llmtool/.venv/\n')
        with open(os.path.join(self.root, 'allowed.txt'), 'w', encoding='utf-8') as stream:
            stream.write('published with ignored venv cache\n')

        result = self.publish()

        self.assertEqual(result['head'], self.git(['rev-parse', 'HEAD'], cwd=self.root).strip())
        self.assertNotEqual(result['head'], self.initial_head)

    def test_non_fast_forward_remote_is_refused_without_commit(self):
        peer = os.path.join(self.tmp.name, 'peer')
        self.git(['clone', '--branch', self.BRANCH, self.bare, peer], cwd=self.tmp.name)
        self.git(['config', 'user.name', 'Peer'], cwd=peer)
        self.git(['config', 'user.email', 'peer@example.invalid'], cwd=peer)
        with open(os.path.join(peer, 'allowed.txt'), 'w', encoding='utf-8') as stream:
            stream.write('remote moved\n')
        self.git(['add', '--', 'allowed.txt'], cwd=peer)
        self.git(['commit', '-m', 'remote move'], cwd=peer)
        self.git(['push', 'origin', self.BRANCH], cwd=peer)
        with open(os.path.join(self.root, 'allowed.txt'), 'w', encoding='utf-8') as stream:
            stream.write('local change\n')
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self.publish()
        self.assertEqual(caught.exception.code, 'PUBLISH_NON_FAST_FORWARD')
        self.assertEqual(self.git(['rev-parse', 'HEAD'], cwd=self.root).strip(), self.initial_head)

    def move_main(self, path, text):
        """Advance origin/main from a separate clone and return the new main SHA."""
        peer = os.path.join(self.tmp.name, 'main-peer')
        self.git(['clone', '--branch', 'main', self.bare, peer], cwd=self.tmp.name)
        self.git(['config', 'user.name', 'Main Peer'], cwd=peer)
        self.git(['config', 'user.email', 'main-peer@example.invalid'], cwd=peer)
        with open(os.path.join(peer, path), 'w', encoding='utf-8') as stream:
            stream.write(text)
        self.git(['add', '--', path], cwd=peer)
        self.git(['commit', '-m', 'main moved'], cwd=peer)
        self.git(['push', 'origin', 'HEAD:refs/heads/main'], cwd=peer)
        return self.git(['rev-parse', 'HEAD'], cwd=peer).strip()

    def test_real_moved_main_is_not_merged_and_the_head_is_pushed_as_is(self):
        self.move_main('main-file.txt', 'main\n')
        self.change_file()
        runner, calls = self.recording_git_runner()

        result = self.publish(git_runner=runner)

        head = self.head()
        self.assert_no_main_sync(calls)
        self.assertEqual(result, {'pr': 23, 'head': head})
        self.assertEqual(self.parents(), [head, self.initial_head])
        self.assertEqual(self.pushed_head(), head)
        self.assertNotEqual(self.git_runner(
            self.root, ['cat-file', '-e', 'HEAD:main-file.txt']).returncode, 0)
        self.assertEqual(len(self.recorded), 1)

    def test_behind_main_with_conflicting_file_records_pushes_and_opens_pr(self):
        """#2367/#2376 shape: main changed the same file; publish no longer merges or aborts."""
        self.move_main('allowed.txt', 'main\n')
        self.change_file()
        runner, calls = self.recording_git_runner()

        result = self.publish(git_runner=runner)

        head = self.head()
        self.assert_no_main_sync(calls)
        self.assertEqual(result, {'pr': 23, 'head': head})
        self.assertEqual(self.parents(), [head, self.initial_head])
        self.assertEqual(self.git(['show', 'HEAD:allowed.txt'], cwd=self.root), 'published\n')
        self.assertNotEqual(self.git_runner(
            self.root, ['rev-parse', '-q', '--verify', 'MERGE_HEAD']).returncode, 0)
        self.assertEqual(self.git(['status', '--porcelain'], cwd=self.root), '')
        self.assertEqual(self.pushed_head(), head)
        self.assertEqual([item['task_id'] for item in self.recorded], [self.EXECUTOR_TASK])
        self.assertTrue(any(args[:2] == ['pr', 'create'] for args in self.gh_calls))

    def test_behind_main_with_conflicting_file_updates_open_pr(self):
        self.pr_exists = True
        self.move_main('allowed.txt', 'main\n')
        self.change_file()
        runner, calls = self.recording_git_runner()

        result = self.publish(git_runner=runner)

        head = self.head()
        self.assert_no_main_sync(calls)
        self.assertEqual(result, {'pr': 23, 'head': head})
        self.assertEqual(self.pushed_head(), head)
        self.assertEqual(len(self.recorded), 1)
        self.assertFalse(any(args[:2] == ['pr', 'create'] for args in self.gh_calls))

    def test_rerun_records_committed_but_unrecorded_head_behind_main(self):
        """#2376: an earlier publish committed the result, then stopped before recording it."""
        self.change_file()
        self.git(['commit', '-am', 'earlier publish'], cwd=self.root)
        committed = self.head()
        self.move_main('allowed.txt', 'main\n')
        runner, calls = self.recording_git_runner()

        result = self.publish(git_runner=runner)

        self.assert_no_main_sync(calls)
        self.assertFalse(any(args[:1] == ['commit'] for args in calls))
        self.assertEqual(result, {'pr': 23, 'head': committed})
        self.assertEqual(self.head(), committed)
        self.assertEqual(self.pushed_head(), committed)
        self.assertEqual([item['task_id'] for item in self.recorded], [self.EXECUTOR_TASK])

    def test_head_up_to_date_with_main_publishes_unchanged(self):
        self.change_file()
        runner, calls = self.recording_git_runner()

        result = self.publish(git_runner=runner)

        head = self.head()
        self.assert_no_main_sync(calls)
        self.assertEqual(result, {'pr': 23, 'head': head})
        self.assertEqual(self.parents(), [head, self.initial_head])
        self.assertEqual(self.pushed_head(), head)
        self.assertEqual(len(self.recorded), 1)

    # #2367 A-sec (Codex security v91 on PR #2389): commits already on HEAD get
    # the same write-scope check as uncommitted changes before any record or push.

    def commit_file(self, path, text, message):
        with open(os.path.join(self.root, path), 'w', encoding='utf-8') as stream:
            stream.write(text)
        self.git(['add', '--', path], cwd=self.root)
        self.git(['commit', '-m', message], cwd=self.root)
        return self.head()

    def remote_branch_head(self):
        listed = self.git(['ls-remote', 'origin', f'refs/heads/{self.BRANCH}'],
                          cwd=self.root).split()
        return listed[0] if listed else None

    def merge_published_main(self, *, commit=True):
        """Merge a moved origin/main into a head that has its own commit."""
        self.move_main('main-file.txt', 'main\n')
        self.git(['fetch', '-q', 'origin', 'main'], cwd=self.root)
        self.git(['merge', '--no-ff', '--no-edit' if commit else '--no-commit', 'FETCH_HEAD'],
                 cwd=self.root)

    def assert_refused_unpublished(self, code, head, remote_head):
        runner, calls = self.recording_git_runner()
        with self.assertRaises(task_advance._PublishRefusal) as caught:
            self.publish(git_runner=runner)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.head(), head)
        self.assertEqual(self.remote_branch_head(), remote_head)
        self.assertEqual(self.recorded, [])
        self.assertFalse(any(args[:1] in (['add'], ['commit'], ['push']) for args in calls))
        self.assertFalse(any(args[:2] == ['pr', 'create'] for args in self.gh_calls))

    def test_committed_out_of_scope_head_is_refused_before_record_or_push(self):
        self.commit_file('allowed.txt', 'published\n', 'in scope')
        head = self.commit_file('outside.txt', 'outside\n', 'out of scope')

        self.assert_refused_unpublished('PUBLISH_OUT_OF_SCOPE', head, self.initial_head)

    def test_committed_out_of_scope_path_later_removed_is_still_refused(self):
        """Push sends every commit, so each one is checked, not only the net diff."""
        self.commit_file('outside.txt', 'outside\n', 'add outside')
        self.git(['rm', '-q', '--', 'outside.txt'], cwd=self.root)
        self.git(['commit', '-m', 'remove outside'], cwd=self.root)
        head = self.commit_file('allowed.txt', 'published\n', 'in scope')

        self.assert_refused_unpublished('PUBLISH_OUT_OF_SCOPE', head, self.initial_head)

    def test_committed_out_of_scope_head_refuses_before_publish_commits_new_changes(self):
        head = self.commit_file('outside.txt', 'outside\n', 'out of scope')
        self.change_file()

        self.assert_refused_unpublished('PUBLISH_OUT_OF_SCOPE', head, self.initial_head)
        self.assertEqual(self.git(['status', '--porcelain'], cwd=self.root), ' M allowed.txt\n')

    def test_committed_head_merging_published_main_publishes(self):
        """Paths a merge takes unchanged from published main are not the Task's changes."""
        self.commit_file('allowed.txt', 'published\n', 'in scope')
        self.merge_published_main()
        head = self.head()
        runner, calls = self.recording_git_runner()

        result = self.publish(git_runner=runner)

        self.assert_no_main_sync(calls)
        self.assertEqual(result, {'pr': 23, 'head': head})
        self.assertEqual(self.pushed_head(), head)
        self.assertEqual(len(self.recorded), 1)

    def test_committed_merge_adding_out_of_scope_path_is_refused(self):
        """A path that differs from every merge parent is the merge's own change."""
        self.commit_file('allowed.txt', 'published\n', 'in scope')
        self.merge_published_main(commit=False)
        with open(os.path.join(self.root, 'outside.txt'), 'w', encoding='utf-8') as stream:
            stream.write('outside\n')
        self.git(['add', '--', 'outside.txt'], cwd=self.root)
        self.git(['commit', '--no-edit'], cwd=self.root)

        self.assert_refused_unpublished('PUBLISH_OUT_OF_SCOPE', self.head(), self.initial_head)

    def test_unpushed_branch_is_checked_over_published_main(self):
        self.git(['push', '-q', 'origin', '--delete', self.BRANCH], cwd=self.root)
        head = self.commit_file('outside.txt', 'outside\n', 'out of scope')

        self.assert_refused_unpublished('PUBLISH_OUT_OF_SCOPE', head, None)

    def test_unpushed_in_scope_head_publishes_over_published_main(self):
        self.git(['push', '-q', 'origin', '--delete', self.BRANCH], cwd=self.root)
        head = self.commit_file('allowed.txt', 'published\n', 'in scope')

        result = self.publish()

        self.assertEqual(result, {'pr': 23, 'head': head})
        self.assertEqual(self.pushed_head(), head)
        self.assertEqual(len(self.recorded), 1)

    def test_no_published_base_in_the_d6_fails_closed(self):
        """Unpushed branch, a main tip this D6 does not hold and no recorded main pin:
        the added commits are unknown."""
        self.git(['push', '-q', 'origin', '--delete', self.BRANCH], cwd=self.root)
        self.move_main('main-file.txt', 'main\n')
        head = self.commit_file('allowed.txt', 'published\n', 'in scope')

        self.assert_refused_unpublished('PUBLISH_BINDING_UNAVAILABLE', head, None)

    # #2367 F1 (codex-reviewer v1 on PR #2389): a new branch whose main moved to
    # a tip this D6 does not hold is bounded by the Task's recorded
    # authenticated main pin, kept in the Task record outside the D6.
    TRUSTED_SLUG = 'example-owner/example-repo'
    RUN_ID = '2' * 32
    CONTRACT_DIGEST = '4' * 64

    def pin_record(self, sha, **pin_changes):
        pin = {'repository': self.TRUSTED_SLUG, 'ref': 'refs/heads/main', 'sha': sha,
               'provenance': 'AUTHENTICATED_TRUSTED_SLUG_GITHUB_REF',
               'task_id': self.TASK_ID, 'run_id': self.RUN_ID,
               'contract_digest': self.CONTRACT_DIGEST, 'source_sha': self.initial_head,
               'verified_result_heads': []}
        pin.update(pin_changes)
        self.record_extra = {
            'run_id': self.RUN_ID, 'task_binding': {'contract_digest': self.CONTRACT_DIGEST},
            'developer': {'source_sha': self.initial_head},
            'completion': {'executor_task_id': self.EXECUTOR_TASK,
                           'evidence': {'trusted_main_pin': pin}}}

    def trusted_slug(self):
        return patch.object(task_submission_cli.task_completion, '_trusted_slug',
                            return_value=self.TRUSTED_SLUG)

    def first_publish_after_main_moved(self):
        """A new D6 branch (never pushed) whose main moved to a tip absent here."""
        self.git(['push', '-q', 'origin', '--delete', self.BRANCH], cwd=self.root)
        moved = self.move_main('main-file.txt', 'main\n')
        self.assertNotEqual(self.git_runner(
            self.root, ['cat-file', '-e', f'{moved}^{{commit}}']).returncode, 0)
        return moved

    def test_first_publish_after_main_moves_records_and_publishes_over_recorded_pin(self):
        self.first_publish_after_main_moved()
        self.pin_record(self.initial_head)
        committed = self.commit_file('allowed.txt', 'published\n', 'in scope')
        self.change_file('second\n')
        runner, calls = self.recording_git_runner()
        real_record = self.record_result

        def record_result(**kwargs):
            calls.append(['RECORD_RESULT'])
            return real_record(**kwargs)
        self.record_result = record_result

        with self.trusted_slug(), self.injected_screen() as seen:
            result = self.publish(git_runner=runner)

        head = self.head()
        self.assert_no_main_sync(calls)
        self.assertEqual(self.parents(), [head, committed])
        self.assertEqual(result, {'pr': 23, 'head': head})
        self.assertEqual(self.pushed_head(), head)
        self.assertEqual([item['task_id'] for item in self.recorded], [self.EXECUTOR_TASK])
        # The Developer result is recorded before the push.
        push_at = next(index for index, args in enumerate(calls) if args[:1] == ['push'])
        self.assertLess(calls.index(['RECORD_RESULT']), push_at)
        # The committed-content screen still runs on every added commit,
        # then on the commit this publish made.
        self.assertEqual(seen, ['published', 'second'])
        self.assertTrue(any(args[:2] == ['pr', 'create'] for args in self.gh_calls))

    def test_first_publish_after_main_moves_still_checks_committed_content(self):
        self.first_publish_after_main_moved()
        self.pin_record(self.initial_head)
        self.commit_file('allowed.txt', 'published\n', 'in scope')
        head = self.commit_file('outside.txt', 'outside\n', 'out of scope')

        with self.trusted_slug():
            self.assert_refused_unpublished('PUBLISH_OUT_OF_SCOPE', head, None)

        self.git(['reset', '-q', '--hard', 'HEAD~1'], cwd=self.root)
        head = self.commit_file('allowed.txt', f'{self.SCREEN_MARKER}\n', 'flagged')
        with self.trusted_slug(), self.injected_screen() as seen:
            self.assert_refused_unpublished('DEVELOPER_OUTPUT_SENSITIVE', head, None)
        self.assertIn(self.SCREEN_MARKER, seen)

    def test_first_publish_after_main_moves_without_a_valid_pin_fails_closed(self):
        """A recorded pin that does not validate or is not held here is no base."""
        moved = self.first_publish_after_main_moved()
        head = self.commit_file('allowed.txt', 'published\n', 'in scope')
        cases = {
            'pin commit not held in the D6': (moved, {}, {}),
            'other provenance': (self.initial_head, {'provenance': 'LOCAL_REF'}, {}),
            'other Task': (self.initial_head, {'task_id': '9' * 32}, {}),
            'other run': (self.initial_head, {'run_id': '9' * 32}, {}),
            'other contract': (self.initial_head, {'contract_digest': '9' * 64}, {}),
            'other Developer source': (self.initial_head, {'source_sha': moved}, {}),
            'other repository': (self.initial_head, {'repository': 'other/repo'}, {}),
            'other ref': (self.initial_head, {'ref': 'refs/heads/' + self.BRANCH}, {}),
            'record without a Task binding': (self.initial_head, {}, {'task_binding': None}),
        }
        for name, (sha, pin_changes, record_changes) in cases.items():
            with self.subTest(case=name):
                self.pin_record(sha, **pin_changes)
                self.record_extra.update(record_changes)
                with self.trusted_slug():
                    self.assert_refused_unpublished('PUBLISH_BINDING_UNAVAILABLE', head, None)

    # #2367 A-rca: committed content also goes through the Developer-output
    # sensitive screen before any record or push. Owner #763 A: the screen is
    # injected and flags a plain marker word, so no credential-shaped text is
    # used here; other content still goes through the real screen.
    SCREEN_MARKER = 'screen-flagged-marker'

    @contextlib.contextmanager
    def injected_screen(self, *, error=None):
        seen = []
        real = task_submission_cli.developer_diff_sensitive

        def screen(value, added, patch_paths, sources):
            seen.append(added)
            if error is not None:
                raise error
            if self.SCREEN_MARKER in added:
                return True
            return real(value, added, patch_paths, sources)

        with patch.object(task_submission_cli, 'developer_diff_sensitive', side_effect=screen):
            yield seen

    def test_committed_sensitive_head_is_refused_before_record_or_push(self):
        head = self.commit_file('allowed.txt', f'{self.SCREEN_MARKER}\n', 'flagged')

        with self.injected_screen() as seen:
            self.assert_refused_unpublished('DEVELOPER_OUTPUT_SENSITIVE', head, self.initial_head)

        self.assertEqual(seen, [self.SCREEN_MARKER])

    def test_committed_sensitive_line_later_replaced_is_still_refused(self):
        """Push sends every commit, so each commit's added content is screened."""
        self.commit_file('allowed.txt', f'{self.SCREEN_MARKER}\n', 'flagged')
        head = self.commit_file('allowed.txt', 'published\n', 'replaced')

        with self.injected_screen() as seen:
            self.assert_refused_unpublished('DEVELOPER_OUTPUT_SENSITIVE', head, self.initial_head)

        self.assertIn(self.SCREEN_MARKER, seen)

    def test_committed_head_content_is_screened_then_published(self):
        head = self.commit_file('allowed.txt', 'published\n', 'in scope')

        with self.injected_screen() as seen:
            result = self.publish()

        self.assertEqual(seen, ['published'])
        self.assertEqual(result, {'pr': 23, 'head': head})
        self.assertEqual(self.pushed_head(), head)
        self.assertEqual(len(self.recorded), 1)

    def test_publish_own_commit_is_screened_before_record_or_push(self):
        self.change_file(f'{self.SCREEN_MARKER}\n')
        runner, calls = self.recording_git_runner()

        with self.injected_screen() as seen, \
                self.assertRaises(task_advance._PublishRefusal) as caught:
            self.publish(git_runner=runner)

        self.assertEqual(caught.exception.code, 'DEVELOPER_OUTPUT_SENSITIVE')
        self.assertEqual(seen, [self.SCREEN_MARKER])
        self.assertTrue(any(args[:1] == ['commit'] for args in calls))
        self.assertFalse(any(args[:1] == ['push'] for args in calls))
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.remote_branch_head(), self.initial_head)
        self.assertFalse(any(args[:2] == ['pr', 'create'] for args in self.gh_calls))

    def test_screen_that_cannot_run_refuses_before_record_or_push(self):
        head = self.commit_file('allowed.txt', 'published\n', 'in scope')

        with self.injected_screen(error=RuntimeError('screen unavailable')) as seen:
            self.assert_refused_unpublished('PUBLISH_COMMAND_FAILED', head, self.initial_head)

        self.assertEqual(seen, ['published'])

    def test_merge_does_not_screen_content_taken_unchanged_from_published_main(self):
        """Published main content is not the Task's own: only what the merge adds is screened."""
        self.commit_file('allowed.txt', 'published\n', 'in scope')
        self.move_main('main-file.txt', f'{self.SCREEN_MARKER}\n')
        self.git(['fetch', '-q', 'origin', 'main'], cwd=self.root)
        self.git(['merge', '--no-ff', '--no-edit', 'FETCH_HEAD'], cwd=self.root)
        head = self.head()

        with self.injected_screen() as seen:
            result = self.publish()

        self.assertEqual(seen, ['published'])
        self.assertEqual(result, {'pr': 23, 'head': head})
        self.assertEqual(self.pushed_head(), head)

    def test_merge_adding_sensitive_content_is_refused(self):
        """A line that differs from every merge parent is the merge's own change."""
        self.commit_file('allowed.txt', 'published\n', 'in scope')
        self.merge_published_main(commit=False)
        self.change_file(f'published\n{self.SCREEN_MARKER}\n')
        self.git(['add', '--', 'allowed.txt'], cwd=self.root)
        self.git(['commit', '--no-edit'], cwd=self.root)

        with self.injected_screen() as seen:
            self.assert_refused_unpublished('DEVELOPER_OUTPUT_SENSITIVE', self.head(),
                                            self.initial_head)

        self.assertIn(self.SCREEN_MARKER, seen)
        self.assertFalse(any('main' in added.split('\n') for added in seen))


class TaskAdvancePublishLookupTests(_FormalReviewRequiredCase):
    def setUp(self):
        self.record = base_record()
        self.record['remote_test_outcomes'] = []
        self.snapshot = dict(d6(), branch='feature/task', dirty=False)
        self.gh_calls = []

    def _gh(self, _root, args):
        self.gh_calls.append(list(args))
        if args[:2] == ['pr', 'list']:
            return subprocess.CompletedProcess(['gh', *args], 0,
                json.dumps([{'number': 41, 'headRefOid': HEAD}]).encode(), b'')
        raise AssertionError('unexpected gh call')

    def _advance(self, *, pr_number=None, gh=None):
        def record_published_pr(_store, _task_id, pr, head):
            self.record['published_pr'] = {'pr': pr, 'head_sha': head}

        store = type('Store', (), {'get': lambda _self, _task_id: self.record,
                                  'record_published_pr': record_published_pr})()
        return task_advance.advance(task_id=self.record['task_id'], store=store,
            pr_number=pr_number, publish_gh_runner=gh or self._gh,
            github_get=lambda path: {'number': 41 if path == 'pulls/41' else 17,
                'head': {'sha': HEAD}, 'state': 'open', 'merged': False})

    def test_clean_recorded_d6_looks_up_existing_pr_and_advances_remote_test(self):
        with patch.object(task_advance, '_d6_snapshot', return_value=self.snapshot), \
             patch.object(task_advance.task_submission_cli, 'run_task_remote_test', return_value=0):
            result = self._advance()
        self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(self.gh_calls, [[
            'pr', 'list', '--head', 'feature/task', '--state', 'all',
            '--json', 'number,headRefOid']])

    def test_explicit_pr_skips_lookup(self):
        with patch.object(task_advance, '_d6_snapshot', return_value=self.snapshot), \
             patch.object(task_advance, '_publish_run_gh', side_effect=AssertionError('lookup')):
            result = self._advance(pr_number=17)
        self.assertEqual(result['step'], 'RUN_REMOTE_TEST')
        self.assertEqual(self.gh_calls, [])

    def test_lookup_failure_leaves_publish_selected(self):
        def failed(_root, args):
            self.gh_calls.append(list(args))
            return subprocess.CompletedProcess(['gh', *args], 1, b'', b'failed')
        with patch.object(task_advance, '_d6_snapshot', return_value=self.snapshot), \
             patch.object(task_advance, '_publish_task', return_value={'pr': 42, 'head': HEAD}) as publish:
            result = self._advance(gh=failed)
        self.assertEqual(result['pr'], 42)
        publish.assert_called_once()

    def test_publication_title_and_body_from_pm_record(self):
        self.record.update(response=json.dumps({'summary': 'Repair task advance\nextra'}),
            pm_assignment={'goal': 'Find the published PR and prepare review.',
                           'acceptance': ['Find exactly one PR at this head.', 'Keep explicit PR.']})
        title, body = task_advance._publication_text(
            self.record, 'executor-1', 'feature/task')
        self.assertEqual(title, 'Repair task advance extra')
        self.assertEqual(body, '\n'.join([
            'Repair task advance\nextra', '',
            'Find the published PR and prepare review.', '', 'Acceptance:',
            '- Find exactly one PR at this head.', '- Keep explicit PR.', '',
            f'Task ID: {self.record["task_id"]}', 'D6 executor: executor-1',
            'Branch: feature/task']))
        long_record = dict(self.record, response=json.dumps({'summary': 's' * 130}))
        long_title, _ = task_advance._publication_text(
            long_record, 'executor-1', 'feature/task')
        self.assertEqual(long_title, 's' * 120)

    def test_unreadable_response_uses_legacy_publication_text(self):
        self.record.update(response='not json', pm_assignment={'goal': 'goal'})
        self.assertEqual(task_advance._publication_text(
            self.record, 'executor-1', 'feature/task'),
            (f'llmtool Task {self.record["task_id"]}',
             f'Automated publication for llmtool Task {self.record["task_id"]}.'))

    def test_publication_title_uses_summary_when_assignment_is_unreadable(self):
        for assignment in (None, {'goal': '', 'acceptance': ['acceptance']}):
            with self.subTest(assignment=assignment):
                record = dict(self.record,
                    response=json.dumps({'summary': 'Keep this readable title'}),
                    pm_assignment=assignment)
                self.assertEqual(task_advance._publication_text(
                    record, 'executor-1', 'feature/task'),
                    ('Keep this readable title',
                     f'Automated publication for llmtool Task {record["task_id"]}.'))

    def test_create_pr_uses_main_base_and_task_text(self):
        calls = []
        def gh(_root, args):
            calls.append(list(args))
            if args[:2] == ['pr', 'list']:
                pulls = [] if len(calls) == 1 else [{'number': 41, 'headRefOid': HEAD}]
                return subprocess.CompletedProcess(['gh', *args], 0,
                    json.dumps(pulls).encode(), b'')
            if args[:2] == ['pr', 'create']:
                return subprocess.CompletedProcess(['gh', *args], 0, b'', b'')
            raise AssertionError('unexpected gh call')
        number = task_advance._publish_pr(gh, '/d6', 'feature/task',
            self.record['task_id'], HEAD, 'Task summary', 'Task body')
        self.assertEqual(number, 41)
        create = next(args for args in calls if args[:2] == ['pr', 'create'])
        self.assertEqual(create, ['pr', 'create', '--head', 'feature/task',
            '--base', 'main', '--title', 'Task summary', '--body', 'Task body'])

    def test_stale_open_pr_head_catches_up_on_second_read(self):
        old_head = 'b' * 40
        pulls = [
            [{'number': 41, 'headRefOid': old_head}],
            [{'number': 41, 'headRefOid': HEAD}],
        ]

        def gh(_root, args):
            self.gh_calls.append(list(args))
            self.assertEqual(args[:2], ['pr', 'list'])
            return subprocess.CompletedProcess(['gh', *args], 0,
                json.dumps(pulls.pop(0)).encode(), b'')

        with patch.object(task_advance, '_publish_pause') as pause:
            number = task_advance._publish_pr(gh, '/d6', 'feature/task',
                self.record['task_id'], HEAD, 'Task summary', 'Task body')
        self.assertEqual(number, 41)
        self.assertEqual(len(self.gh_calls), 2)
        pause.assert_called_once_with(2)

    def test_stale_open_pr_head_fails_after_four_reads_without_sleep(self):
        old_head = 'b' * 40

        def gh(_root, args):
            self.gh_calls.append(list(args))
            self.assertEqual(args[:2], ['pr', 'list'])
            return subprocess.CompletedProcess(['gh', *args], 0,
                json.dumps([{'number': 41, 'headRefOid': old_head}]).encode(), b'')

        with patch.object(task_advance, '_publish_pause') as pause:
            with self.assertRaises(task_advance._PublishRefusal) as caught:
                task_advance._publish_pr(gh, '/d6', 'feature/task',
                    self.record['task_id'], HEAD, 'Task summary', 'Task body')
        self.assertEqual(caught.exception.code, 'PUBLISH_GITHUB_FAILED')
        self.assertEqual(len(self.gh_calls), 4)
        self.assertEqual(pause.call_args_list, [call(2)] * 3)

    def _fake_publish(self, *, main_state='contained', committed_before=False):
        """Fake-git publish. main_state is what a main sync would see; the fake still
        answers fetch and merge so a reintroduced sync shows up in git_calls."""
        initial_head, committed_head, merged_head = 'a' * 40, 'b' * 40, 'c' * 40
        main_head = 'd' * 40
        state = {'head': committed_head if committed_before else initial_head,
                 'remote': initial_head}
        events = []
        git_calls = []

        def result(args, code=0, output=b''):
            return subprocess.CompletedProcess(['git', *args], code, output, b'')

        def git(_root, args):
            args = list(args)
            git_calls.append(args)
            events.append(('git', tuple(args)))
            if args == ['rev-parse', '--show-toplevel']:
                return result(args, output=b'/fake/d6\n')
            if args == ['branch', '--show-current']:
                return result(args, output=b'feature/task\n')
            if args in (['ls-files', '--others', '--ignored', '--exclude-standard', '-z'],
                        ['ls-files', '--others', '--exclude-standard', '-z']):
                return result(args)
            if args == ['diff', '--no-renames', '--name-only', '-z', 'HEAD']:
                return result(args, output=b'' if committed_before else b'allowed.txt\0')
            if args == ['ls-remote', '--heads', 'origin', 'refs/heads/feature/task']:
                return result(args, output=f"{state['remote']}\trefs/heads/feature/task\n".encode())
            if args == ['ls-remote', '--heads', 'origin', 'refs/heads/main']:
                return result(args, output=f'{main_head}\trefs/heads/main\n'.encode())
            if args in (['cat-file', '-e', f'{initial_head}^{{commit}}'],
                        ['cat-file', '-e', f'{main_head}^{{commit}}']):
                return result(args)
            if args == ['--no-replace-objects', 'rev-list', '--parents', 'HEAD', '--not',
                        initial_head, main_head]:
                return result(args, output=(f'{committed_head} {initial_head}\n'.encode()
                                            if committed_before else b''))
            if args == ['--no-replace-objects', 'rev-list', '--parents', 'HEAD', '--not',
                        initial_head]:
                # The walk over this publish's own commit (#2367 A-rca).
                return result(args, output=(f'{committed_head} {initial_head}\n'.encode()
                                            if state['head'] == committed_head else b''))
            if args == ['--no-replace-objects', 'diff', '--no-renames', '--name-only', '-z',
                        initial_head, committed_head]:
                return result(args, output=b'allowed.txt\0')
            if args == ['--no-replace-objects', 'diff', *task_advance._PUBLISH_SCREEN_DIFF,
                        initial_head, committed_head]:
                return result(args, output=(
                    b'diff --git a/allowed.txt b/allowed.txt\n'
                    b'index 1111111..2222222 100644\n'
                    b'--- a/allowed.txt\n+++ b/allowed.txt\n'
                    b'@@ -1 +1 @@\n-base\n+published\n'))
            if args == ['--no-replace-objects', 'cat-file', 'blob', f'{initial_head}:allowed.txt']:
                return result(args, output=b'base\n')
            if args == ['rev-parse', '--verify', 'HEAD']:
                return result(args, output=(state['head'] + '\n').encode())
            if args == ['merge-base', '--is-ancestor', initial_head, 'HEAD']:
                return result(args)
            if args == ['merge-base', '--is-ancestor', 'origin/main', 'HEAD']:
                return result(args, 0 if main_state == 'contained' else 1)
            if args == ['add', '--', 'allowed.txt']:
                return result(args)
            if args == ['diff', '--cached', '--no-renames', '--name-only', '-z', 'HEAD']:
                return result(args, output=b'allowed.txt\0')
            if args[:1] == ['commit']:
                state['head'] = committed_head
                return result(args)
            if args == ['fetch', 'origin', 'main']:
                return result(args)
            if args == ['merge', '--no-edit', 'origin/main']:
                if main_state == 'conflict':
                    return result(args, 1)
                state['head'] = merged_head
                return result(args)
            if args == ['ls-files', '--unmerged', '-z']:
                return result(args, output=b'100644 conflict\0' if main_state == 'conflict' else b'')
            if args == ['merge', '--abort']:
                events.append(('abort', tuple(args)))
                return result(args)
            if args == ['push', 'origin', 'HEAD:refs/heads/feature/task']:
                state['remote'] = state['head']
                events.append(('push', state['head']))
                return result(args)
            raise AssertionError(f'unexpected git call: {args}')

        def record_result(**_kwargs):
            events.append(('record', state['head']))
            return state['head']

        def gh(_root, args):
            if args[:2] == ['pr', 'list']:
                return subprocess.CompletedProcess(['gh', *args], 0,
                    json.dumps([{'number': 23, 'headRefOid': state['head']}]).encode(), b'')
            raise AssertionError(f'unexpected gh call: {args}')

        record = {'task_id': '1' * 32, 'developer': {'write_paths': ['allowed.txt']}}
        binding = {'root': '/fake/d6', 'common_dir': '/fake/canonical/.git',
                   'branch': 'feature/task', 'task_id': '3' * 32,
                   'recorded_result_head': initial_head}
        try:
            # The fake D6 root is not a directory; the graft check reads a real one.
            with patch.object(task_advance.task_completion, '_reject_legacy_grafts'):
                value = task_advance._publish_task(record, binding, '3' * 32,
                    git_runner=git, gh_runner=gh, record_result_call=record_result)
        except task_advance._PublishRefusal as exc:
            value = exc.code
        return value, events, git_calls, committed_head, merged_head

    def assert_no_main_sync(self, git_calls):
        self.assertFalse(any(args[:1] in (['fetch'], ['merge']) or 'origin/main' in args
                             for args in git_calls), git_calls)

    def assert_recorded_then_pushed(self, events, head):
        self.assertEqual([event for event in events if event[0] == 'record'], [('record', head)])
        self.assertEqual([event for event in events if event[0] == 'push'], [('push', head)])
        self.assertLess(events.index(('record', head)), events.index(('push', head)))

    def test_publish_never_syncs_main_whatever_main_holds(self):
        for main_state in ('contained', 'moved', 'conflict'):
            with self.subTest(main_state=main_state):
                result, events, git_calls, committed, _merged = self._fake_publish(
                    main_state=main_state)
                self.assertEqual(result, {'pr': 23, 'head': committed})
                self.assert_no_main_sync(git_calls)
                self.assert_recorded_then_pushed(events, committed)

    def test_conflicting_main_records_the_developer_result_before_push(self):
        """#2376 shape: the committed result is recorded; no merge, no abort, no refusal."""
        result, events, git_calls, committed, merged = self._fake_publish(main_state='conflict')
        self.assertEqual(result, {'pr': 23, 'head': committed})
        self.assert_no_main_sync(git_calls)
        self.assertNotIn(('abort', ('merge', '--abort')), events)
        self.assertNotIn(('record', merged), events)
        commit = next(index for index, event in enumerate(events)
                      if event[0] == 'git' and event[1][:1] == ('commit',))
        self.assertLess(commit, events.index(('record', committed)))
        self.assert_recorded_then_pushed(events, committed)
        # #2367 A-rca: this publish's own commit is screened before it is recorded.
        screened = events.index(('git', self.screen_diff_args(committed)))
        self.assertLess(commit, screened)
        self.assertLess(screened, events.index(('record', committed)))

    @staticmethod
    def screen_diff_args(committed):
        return ('--no-replace-objects', 'diff', *task_advance._PUBLISH_SCREEN_DIFF,
                'a' * 40, committed)

    def test_rerun_on_committed_unrecorded_head_continues_from_it(self):
        """#2376: a re-run records and pushes the head an earlier publish committed."""
        result, events, git_calls, committed, _merged = self._fake_publish(
            main_state='conflict', committed_before=True)
        self.assertEqual(result, {'pr': 23, 'head': committed})
        self.assertFalse(any(args[:1] in (['add'], ['commit']) for args in git_calls))
        self.assert_no_main_sync(git_calls)
        self.assert_recorded_then_pushed(events, committed)
        # #2367 A-sec: the committed head's own diff is scope-checked before it is recorded.
        screened = events.index(('git', ('--no-replace-objects', 'diff', '--no-renames',
                                         '--name-only', '-z', 'a' * 40, committed)))
        self.assertLess(screened, events.index(('record', committed)))
        # #2367 A-rca: and its added content goes through the sensitive screen first.
        content = events.index(('git', self.screen_diff_args(committed)))
        self.assertLess(content, events.index(('record', committed)))

    def test_committed_head_sensitive_screen_hit_refuses_before_record_or_push(self):
        """#2367 A-rca: the screen is injected (Owner #763 A) and flags the committed diff."""
        seen = []

        def screen(value, added, _patch_paths, _sources):
            seen.append(added)
            return True

        with patch.object(task_submission_cli, 'developer_diff_sensitive', side_effect=screen):
            result, events, git_calls, _committed, _merged = self._fake_publish(
                committed_before=True)
        self.assertEqual(result, 'DEVELOPER_OUTPUT_SENSITIVE')
        self.assertEqual(seen, ['published'])
        self.assertFalse(any(event[0] in ('record', 'push') for event in events))
        self.assertFalse(any(args[:1] in (['add'], ['commit'], ['push']) for args in git_calls))


class RetiredD6MergeClosureTests(_FormalReviewRequiredCase):
    """#547: a merged Task closes after its D6 is retired, via the real _d6_snapshot."""

    MERGED_PR = {'number': 17, 'merged': True, 'head': {'sha': HEAD}, 'merge_commit_sha': 'd' * 40}
    TRAIN = {'number': 541, 'merged': True, 'head': {'sha': 'c' * 40}, 'merge_commit_sha': 'e' * 40}

    def setUp(self):
        import os
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # A git common dir with no llmtool-worktrees registry: the D6 is retired.
        self.common = os.path.realpath(self.tmp.name) + '/.git'
        os.makedirs(self.common)

    def ready(self, outcome='REVIEW_PASS'):
        record = base_record(
            review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED'}],
            completion={'executor_task_id': 'executor-1', 'state': 'PM_EVIDENCE_READY',
                        'evidence': {'common_dir': self.common, 'result': {'result_head': HEAD},
                                     'review_pr_ci': {'stage': 'READY'}}})
        record['completion_events'] = [
            {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1, 'outcome': outcome}]
        return record

    def advance(self, record, prs, *, compare='ahead', integration_pr=None, registry_code=None):
        from llmtool import task_completion
        saved = []

        def get(path):
            if path.startswith('pulls/'):
                return prs.get(int(path.split('/')[1]))
            if path.startswith('compare/'):
                return {'status': compare}
            return []

        store = type('S', (), {'get': lambda self, _id: record})()
        if registry_code is None:
            snapshot = task_advance._d6_snapshot(record, 'executor-1')
            result = task_advance.advance(
                task_id=record['task_id'], store=store, pr_number=17, integration_pr=integration_pr,
                github_get=get, record_github_event_call=lambda *a: saved.append(a))
        else:
            with patch.object(task_completion, 'read_d6_registration',
                              side_effect=lambda *a, **k: task_completion._stop(registry_code)):
                snapshot = task_advance._d6_snapshot(record, 'executor-1')
                result = task_advance.advance(
                    task_id=record['task_id'], store=store, pr_number=17,
                    integration_pr=integration_pr, github_get=get,
                    record_github_event_call=lambda *a: saved.append(a))
        return snapshot, result, saved

    def test_merged_pr_closes_with_missing_registry(self):
        snapshot, result, saved = self.advance(self.ready(), {17: self.MERGED_PR})
        self.assertEqual(snapshot['state'], 'D6_BINDING_UNAVAILABLE')
        self.assertEqual(result['step'], 'CLOSED')
        self.assertEqual(saved[0][4], 17)
        self.assertEqual(saved[0][-2:], ('MERGED', 'd' * 40))

    def test_merged_closure_replay_closes_a_merged_lineage_task_once(self):
        # #1502 WP-D D10f2: advance on an llmtool-merged lineage Task retries its close.
        line = {'lineage_id': '9' * 32, 'kind': 'child', 'state': 'OPEN'}
        attempt = {'pr': 17, 'head_sha': HEAD, 'state': 'MERGED',
                   'claimed_at': '2026-11-13T00:00:00.000000Z'}
        closed = {'task_id': '1' * 32, 'state': 'CLOSED', 'owner_notice': None, 'root': None}
        cases = (('merged member', {'lineage': line, 'merge_attempt': attempt}, 1),
                 ('no lineage', {'merge_attempt': attempt}, 0),
                 ('merge not recorded MERGED', {'lineage': line,
                                                'merge_attempt': dict(attempt, state='UNKNOWN')}, 0),
                 ('no merge attempt', {'lineage': line}, 0))
        for name, changes, count in cases:
            with self.subTest(name), patch.object(task_submission_cli, 'lineage_close_merged',
                                                  return_value=closed) as close:
                _, result, saved = self.advance(dict(self.ready(), **changes),
                                                {17: self.MERGED_PR})
            self.assertEqual(result['step'], 'CLOSED')
            self.assertEqual(len(saved), 1)
            self.assertEqual(close.call_count, count)
            if count:
                self.assertEqual(result['lineage'], closed)
                self.assertEqual(close.call_args.args[1], '1' * 32)
            else:
                self.assertNotIn('lineage', result)

    def test_train_merge_closes_with_invalid_registry(self):
        with patch.object(task_advance, '_integration_delta_verified',
                          return_value=True) as delta:
            snapshot, result, saved = self.advance(
                self.ready(), {17: PR, 541: self.TRAIN}, integration_pr=541,
                registry_code='D6_REGISTRY_INVALID')
        self.assertEqual(snapshot['code'], 'D6_REGISTRY_INVALID')
        self.assertEqual(result['step'], 'CLOSED')
        self.assertEqual(delta.call_args.args[1:5], (HEAD, 'c' * 40, 'e' * 40, 541))

    def test_train_merge_with_unverified_delta_does_not_close(self):
        with patch.object(task_advance, '_integration_delta_verified', return_value=False):
            _, result, saved = self.advance(
                self.ready(), {17: PR, 541: self.TRAIN}, integration_pr=541,
                registry_code='D6_REGISTRY_INVALID')
        self.assertNotEqual(result['step'], 'CLOSED')
        self.assertEqual(saved, [])

    def test_without_merge_proof_the_retired_d6_still_refuses(self):
        other_head = dict(self.MERGED_PR, head={'sha': 'f' * 40})
        cases = (
            ('not merged', self.ready(), {17: PR}, 'ahead', None),
            ('train diverged', self.ready(), {17: PR, 541: self.TRAIN}, 'diverged', 541),
            ('merged at another head', self.ready(), {17: other_head}, 'ahead', None),
            ('review failed', self.ready('REVIEW_FAIL'), {17: self.MERGED_PR}, 'ahead', None),
        )
        for name, record, prs, compare, train in cases:
            with self.subTest(name):
                _, result, saved = self.advance(record, prs, compare=compare, integration_pr=train,
                                                registry_code='D6_REGISTRY_INVALID')
                self.assertEqual(result['step'], 'D6_BINDING_UNAVAILABLE')
                self.assertEqual(saved, [])

    def test_opt_in_merge_claims_once_and_posts_provenance(self):
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                  'review_dispatch_claim': [review]}
        class Store:
            def __init__(self):
                self.attempt = None
            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                if self.attempt != expected.get('merge_attempt'):
                    raise RuntimeError('claim race')
                self.attempt = dict(merge_attempt)
        store = Store()
        calls = []
        pr = {'number': 17, 'head': {'sha': HEAD}, 'mergeable': True,
              'labels': [{'name': 'mac-ci'}]}
        @with_current_main
        def github_get(path):
            if path.startswith('commits/'):
                return {'total_count': 2, 'check_runs': [
                    {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
                     'conclusion': 'success'},
                    {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
                     'conclusion': 'success'}]}
            if path.startswith('pulls/') and path.endswith('/files?per_page=100'):
                return [{'filename': 'src/module.py'}]
            if path.startswith('pulls/'):
                return pr
            if path.endswith('/comments?per_page=100'):
                return []
            return [{'filename': 'src/module.py'}]
        def gh_runner(_root, args):
            calls.append(args)
            if args[1] == 'merge':
                return type('R', (), {'returncode': 0})()
            return type('R', (), {'returncode': 0})()
        result = task_advance._merge_once(store=store, record=record, number=17,
            head=HEAD, pr=pr, events=[event], github_get=github_get,
            gh_runner=gh_runner, root='/repo')
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(store.attempt['state'], 'MERGED')
        self.assertEqual(calls[0], ['pr', 'merge', '17', '--squash',
                                    '--match-head-commit', HEAD])
        self.assertEqual(calls[1][:3], ['pr', 'comment', '17'])
        replay = task_advance._merge_once(store=store,
            record=dict(record, merge_attempt=store.attempt), number=17,
            head=HEAD, pr=pr, events=[event], github_get=github_get,
            gh_runner=gh_runner, root='/repo')
        self.assertEqual(replay['codes'], ['MERGE_ALREADY_CLAIMED'])
        self.assertEqual(len(calls), 2)

    def test_merge_adds_mac_ci_label_once_before_waiting_for_ci(self):
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        linux_only_checks = {'total_count': 1, 'check_runs': [
            {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
             'conclusion': 'success'}]}
        green_checks = {'total_count': 2, 'check_runs': [
            {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
             'conclusion': 'success'},
            {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
             'conclusion': 'success'}]}
        skipped_macos_checks = {'total_count': 2, 'check_runs': [
            {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
             'conclusion': 'success'},
            {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
             'conclusion': 'skipped'}]}
        successful_and_skipped_macos_checks = {'total_count': 3, 'check_runs': [
            {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
             'conclusion': 'success'},
            {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
             'conclusion': 'success'},
            {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
             'conclusion': 'skipped'}]}

        def run_case(*, verdict='PASS', head=HEAD, current=None, gh_code=0,
                     checks=linux_only_checks):
            record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                      'review_dispatch_claim': [dict(review, head_sha=head,
                          review_result={'verdict': verdict})]}
            original = {'number': 17, 'head': {'sha': HEAD}, 'mergeable': True,
                        'labels': []}
            current = original if current is None else current
            calls = []

            class Store:
                def compare_and_update(self, *_args, **_kwargs):
                    return None

            @with_current_main
            def github_get(path):
                if path.startswith('commits/'):
                    return checks
                if path.endswith('/files?per_page=100'):
                    return [{'filename': 'tools/llmtool/llmtool/module.py'}]
                if path.startswith('pulls/'):
                    return current
                return []

            def gh_runner(_root, args):
                calls.append(args)
                return type('R', (), {'returncode': gh_code})()

            result = task_advance._merge_once(store=Store(), record=record,
                number=17, head=HEAD, pr=original, events=[event],
                github_get=github_get, gh_runner=gh_runner, root='/repo')
            return result, calls

        result, calls = run_case()
        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertEqual(calls, [['pr', 'edit', '17', '--add-label', 'mac-ci']])

        result, calls = run_case(checks=skipped_macos_checks)
        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertEqual(calls, [['pr', 'edit', '17', '--add-label', 'mac-ci']])

        labeled = {'number': 17, 'head': {'sha': HEAD}, 'mergeable': True,
                   'labels': [{'name': 'mac-ci'}]}
        result, calls = run_case(current=labeled, checks=green_checks)
        self.assertEqual(result['step'], 'MERGED')
        self.assertFalse(any('--add-label' in call for call in calls))

        result, calls = run_case(current=labeled,
            checks=successful_and_skipped_macos_checks)
        self.assertEqual(result['step'], 'MERGED')
        self.assertFalse(any('--add-label' in call for call in calls))

        pending_macos = {'total_count': 2, 'check_runs': [
            {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
             'conclusion': 'success'},
            {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'in_progress',
             'conclusion': None}]}
        result, calls = run_case(checks=pending_macos)
        self.assertEqual(result['step'], 'MERGE_REFUSED')
        self.assertEqual(result['codes'], ['MERGE_CHECKS_NOT_GREEN'])
        self.assertEqual(result['result'], {'macos_check_pending': True})
        self.assertEqual(calls, [])

        result, calls = run_case(current=labeled, checks=skipped_macos_checks)
        self.assertEqual(result['codes'], ['MERGE_MACOS_CHECK_REQUIRED'])
        self.assertEqual(calls, [])

        result, calls = run_case(current=labeled, checks=linux_only_checks)
        self.assertEqual(result['codes'], ['MERGE_REQUIRED_CHECK_MISSING'])
        self.assertEqual(calls, [])

        result, calls = run_case(verdict='FIX')
        self.assertEqual(result['codes'], ['MERGE_REVIEW_NOT_PASS'])
        self.assertEqual(calls, [])

        result, calls = run_case(head='b' * 40)
        self.assertEqual(result['codes'], ['MERGE_REVIEW_NOT_PASS'])
        self.assertEqual(calls, [])

        closed = {'number': 17, 'head': {'sha': HEAD}, 'state': 'closed',
                  'mergeable': True, 'labels': []}
        result, calls = run_case(current=closed)
        self.assertEqual(result['codes'], ['MERGE_PR_NOT_OPEN'])
        self.assertEqual(calls, [])

        result, calls = run_case(gh_code=1)
        self.assertEqual(result['codes'], ['MERGE_MAC_CI_LABEL_FAILED'])
        self.assertEqual(calls, [['pr', 'edit', '17', '--add-label', 'mac-ci']])

    def test_skipped_mac_label_helper_requires_exact_head_green_linux_and_open_mergeable_pr(self):
        class Store:
            def get(self, _task_id):
                return base_record()

        def run_case(*, head=HEAD, mergeable=True, labels=None, files=None,
                     checks=None):
            pr = {'number': 17, 'head': {'sha': head}, 'state': 'open',
                  'merged': False, 'mergeable': mergeable,
                  'labels': [] if labels is None else labels}
            check_runs = checks or [
                {'head_sha': HEAD, 'name': 'check (Linux 3.14)',
                 'status': 'completed', 'conclusion': 'success'},
                {'head_sha': HEAD, 'name': 'check (macOS 3.13)',
                 'status': 'completed', 'conclusion': 'skipped'},
            ]
            calls = []

            def github_get(path):
                if path.startswith('commits/'):
                    return {'total_count': len(check_runs), 'check_runs': check_runs}
                if path.endswith('/files?per_page=100'):
                    return [{'filename': f} for f in (files or ['tools/llmtool/llmtool/module.py'])]
                if path.startswith('pulls/'):
                    return pr
                return []

            def runner(_root, args):
                calls.append(args)
                return type('R', (), {'returncode': 0})()

            with patch.object(task_advance, '_d6_snapshot', return_value=d6()):
                result = task_advance.label_mac_ci_for_skipped_check(
                    task_id=base_record()['task_id'], store=Store(), pr_number=17,
                    github_get=github_get, merge_gh_runner=runner, cwd='/repo')
            self.assertFalse(any(len(call) > 1 and call[1] == 'merge'
                                 for call in calls))
            return result, calls

        result, calls = run_case()
        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertEqual(calls, [['pr', 'edit', '17', '--add-label', 'mac-ci']])

        result, calls = run_case(labels=[{'name': 'mac-ci'}])
        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertEqual(calls, [])

        # #1576: a TUI PR (Owner acceptance path) still gets mac-ci after PASS ...
        result, calls = run_case(files=['tools/llmtool/llmtool/chat_tui.py'])
        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertEqual(calls, [['pr', 'edit', '17', '--add-label', 'mac-ci']])
        green = [{'head_sha': HEAD, 'name': name, 'status': 'completed', 'conclusion': 'success'}
                 for name in ('check (Linux 3.14)', 'check (macOS 3.13)')]

        def tui_get(path):
            if path.startswith('commits/'):
                return {'total_count': 2, 'check_runs': green}
            return [{'filename': 'tools/llmtool/llmtool/chat_tui.py'}]
        # ... while its merge still needs the Owner acceptance.
        self.assertEqual(task_advance._merge_checks(base_record(), 17, HEAD, {'mergeable': True},
                                                    tui_get), 'MERGE_OWNER_ACCEPTANCE_MANUAL')

        variants = [
            ('pending Linux', [
                {'head_sha': HEAD, 'name': 'check (Linux 3.14)',
                 'status': 'in_progress', 'conclusion': None},
                {'head_sha': HEAD, 'name': 'check (macOS 3.13)',
                 'status': 'completed', 'conclusion': 'skipped'}]),
            ('failed Linux', [
                {'head_sha': HEAD, 'name': 'check (Linux 3.14)',
                 'status': 'completed', 'conclusion': 'failure'},
                {'head_sha': HEAD, 'name': 'check (macOS 3.13)',
                 'status': 'completed', 'conclusion': 'skipped'}]),
            ('pending Mac', [
                {'head_sha': HEAD, 'name': 'check (Linux 3.14)',
                 'status': 'completed', 'conclusion': 'success'},
                {'head_sha': HEAD, 'name': 'check (macOS 3.13)',
                 'status': 'in_progress', 'conclusion': None}]),
            ('failed Mac', [
                {'head_sha': HEAD, 'name': 'check (Linux 3.14)',
                 'status': 'completed', 'conclusion': 'success'},
                {'head_sha': HEAD, 'name': 'check (macOS 3.13)',
                 'status': 'completed', 'conclusion': 'failure'}]),
            ('successful Mac', [
                {'head_sha': HEAD, 'name': 'check (Linux 3.14)',
                 'status': 'completed', 'conclusion': 'success'},
                {'head_sha': HEAD, 'name': 'check (macOS 3.13)',
                 'status': 'completed', 'conclusion': 'success'}]),
        ]
        for label, check_runs in variants:
            with self.subTest(label=label):
                result, calls = run_case(checks=check_runs)
                self.assertIsNone(result)
                self.assertEqual(calls, [])

        for kwargs in (
                {'head': 'b' * 40},
                {'mergeable': None}):
            with self.subTest(kwargs=kwargs):
                result, calls = run_case(**kwargs)
                self.assertIsNone(result)
                self.assertEqual(calls, [])

    def test_advance_preserves_terminal_ci_failure_separately_from_pending(self):
        claim = {'pr': 17, 'head_sha': HEAD, 'version': 1,
                 'state': 'COMPLETED', 'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}

        for missing, expected_step, expected_codes in (
                (['REQUIRED_CI_MISSING', 'REQUIRED_CI_FAILED'], 'CI_FAILED',
                 ['REQUIRED_CI_MISSING', 'REQUIRED_CI_FAILED']),
                (['REQUIRED_CI_MISSING', 'REQUIRED_CI_PENDING'], 'WAITING_CI',
                 ['REQUIRED_CI_MISSING', 'REQUIRED_CI_PENDING'])):
            class Store:
                def __init__(self):
                    self.record = base_record(review_dispatch_claim=[claim],
                        completion_events=[event])
                def get(self, _task_id):
                    return self.record

            store = Store()

            def completion(_args, *, store):
                store.record['completion']['missing_gates'] = missing
                return 1

            with self.subTest(missing=missing), \
                 patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                 patch.object(task_advance, '_pr_snapshot', return_value=PR), \
                 patch.object(task_advance, '_review_outcomes', return_value=[]):
                result = task_advance.advance(task_id=store.record['task_id'],
                    store=store, pr_number=17, run_task_complete_call=completion)
            self.assertEqual(result['step'], expected_step)
            self.assertEqual(result['codes'], expected_codes)

    def test_merge_refuses_unqualified_reviews_checks_heads_and_owner_acceptance(self):
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}

        class Store:
            def __init__(self):
                self.attempt = None
            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                if self.attempt != expected.get('merge_attempt'):
                    raise RuntimeError('claim race')
                self.attempt = dict(merge_attempt)

        def run_case(*, record=None, pr=None, checks=None, second_pr=None, events=None,
                     files=None, comments=None):
            record = dict(record or {
                'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                'review_dispatch_claim': [review],
            })
            pr = pr or {'number': 17, 'head': {'sha': HEAD}, 'mergeable': True,
                        'labels': [{'name': 'mac-ci'}], 'body': ''}
            checks = checks if checks is not None else [
                {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
                 'conclusion': 'success'},
                {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
                 'conclusion': 'success'},
            ]
            calls = []
            pulls = 0
            @with_current_main
            def github_get(path):
                nonlocal pulls
                if path.startswith('commits/'):
                    return {'total_count': len(checks), 'check_runs': checks}
                if path.endswith('/files?per_page=100'):
                    return files if files is not None else [{'filename': 'tools/llmtool/llmtool/module.py'}]
                if path.endswith('/comments?per_page=100'):
                    return comments if comments is not None else []
                if path.startswith('pulls/'):
                    pulls += 1
                    return second_pr if pulls == 1 and second_pr is not None else pr
                return []
            def gh_runner(_root, args):
                calls.append(args)
                return type('R', (), {'returncode': 0})()
            result = task_advance._merge_once(store=Store(), record=record, number=17,
                head=HEAD, pr=pr, events=[event] if events is None else events,
                github_get=github_get,
                gh_runner=gh_runner, root='/repo')
            return result, calls

        fix_record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
            'review_dispatch_claim': [dict(review, review_result={'verdict': 'FIX'})]}
        newer_fix = dict(review, version=2, review_result={'verdict': 'FIX'})
        newer_fix_event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 2,
                           'outcome': 'REVIEW_FAIL'}
        claude_pass = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}
        claude_fix = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                      'outcome': 'REVIEW_FAIL'}
        moved = {'number': 17, 'head': {'sha': 'b' * 40}, 'mergeable': True,
                 'labels': [], 'body': ''}
        tui = {'number': 17, 'head': {'sha': HEAD}, 'mergeable': True,
               'labels': [], 'body': '<!-- llmtool-owner-accepted -->'}
        cases = [
            ('Claude PASS', {'record': {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                'review_dispatch_claim': [claude_pass]}}, 'MERGED'),
            ('Claude FIX', {'record': {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                'review_dispatch_claim': [claude_pass]}, 'events': [claude_fix]},
             'MERGE_REVIEW_NOT_PASS'),
            ('Claude wrong head', {'record': {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                'review_dispatch_claim': [dict(claude_pass, head_sha='b' * 40)]}},
             'MERGE_REVIEW_NOT_PASS'),
            ('Claude newer FIX', {'record': {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                'review_dispatch_claim': [claude_pass]},
                'events': [event, newer_fix_event]}, 'MERGE_NEWER_REVIEW_EXISTS'),
            ('FIX', {'record': fix_record}, 'MERGE_REVIEW_NOT_PASS'),
            ('newer FIX', {'record': {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                'review_dispatch_claim': [review, newer_fix]},
                'events': [event, newer_fix_event]}, 'MERGE_NEWER_REVIEW_EXISTS'),
            ('stale initial head', {'pr': moved}, 'MERGE_STALE_HEAD'),
            ('moved before merge', {'second_pr': moved}, 'MERGE_STALE_HEAD'),
            ('conflicting PR', {'record': {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                'review_dispatch_claim': [review, dict(review, pr=18)]}},
             'MERGE_CONFLICTING_PR'),
            ('unlabeled chat TUI path', {'pr': tui, 'files': [
                {'filename': 'tools/llmtool/llmtool/chat_tui.py'}]},
             'MERGE_OWNER_ACCEPTANCE_MANUAL'),
            ('unlabeled TUI module path', {'files': [
                {'filename': 'tools/llmtool/llmtool/tui_markdown_editor.py'}]},
             'MERGE_OWNER_ACCEPTANCE_MANUAL'),
            ('TUI PTY driver path', {'files': [
                {'filename': 'tools/llmtool/tests/tui_pty_driver.py'}]},
             'MERGE_OWNER_ACCEPTANCE_MANUAL'),
            ('negative tui_markdown path', {'files': [
                {'filename': 'tools/llmtool/llmtool/tui_markdown.py'}]},
             'MERGE_OWNER_ACCEPTANCE_MANUAL'),
            ('pending check', {'checks': [{'head_sha': HEAD, 'name': 'check (Linux 3.14)',
                'status': 'in_progress', 'conclusion': None}]}, 'MERGE_CHECKS_NOT_GREEN'),
            ('cancelled check', {'checks': [{'head_sha': HEAD, 'name': 'check (Linux 3.14)',
                'status': 'completed', 'conclusion': 'cancelled'}]}, 'MERGE_CHECKS_NOT_GREEN'),
            ('failed check', {'checks': [{'head_sha': HEAD, 'name': 'check (Linux 3.14)',
                'status': 'completed', 'conclusion': 'failure'}]}, 'MERGE_CHECKS_NOT_GREEN'),
            ('missing checks', {'checks': []}, 'MERGE_CHECKS_MISSING'),
            ('missing required macOS check', {'files': [{'filename': 'tools/llmtool/llmtool/module.py'}],
                'checks': [{'head_sha': HEAD,
                'name': 'check (Linux 3.14)', 'status': 'completed', 'conclusion': 'success'}]},
             'MERGE_REQUIRED_CHECK_MISSING'),
            ('skipped required macOS check', {'checks': [
                {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
                 'conclusion': 'success'},
                {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
                 'conclusion': 'skipped'}]}, 'MERGE_MACOS_CHECK_REQUIRED'),
            ('tests still require macOS', {'files': [
                {'filename': 'tools/llmtool/tests/test_task_advance.py'}],
                'checks': [{'head_sha': HEAD, 'name': 'check (Linux 3.14)',
                    'status': 'completed', 'conclusion': 'success'}]},
             'MERGE_REQUIRED_CHECK_MISSING'),
        ]
        for label, kwargs, code in cases:
            with self.subTest(label=label):
                result, calls = run_case(**kwargs)
                if code == 'MERGED':
                    self.assertEqual(result['step'], 'MERGED')
                    self.assertEqual(sum(call[1] == 'merge' for call in calls), 1)
                else:
                    self.assertEqual(result['codes'], [code])
                    self.assertEqual(calls, [])

    def test_merge_unknown_retries_only_after_fresh_open_same_head_read(self):
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                  'review_dispatch_claim': [review]}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        class Store:
            def __init__(self):
                self.attempt = None
            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                if self.attempt != expected.get('merge_attempt'):
                    raise RuntimeError('claim race')
                self.attempt = dict(merge_attempt)
        store, calls = Store(), []
        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
              'mergeable': True,
              'labels': [{'name': 'mac-ci'}]}
        def github_get(path):
            if path.startswith('commits/'):
                return {'total_count': 1, 'check_runs': [
                    {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
                     'conclusion': 'failure'}]}
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'src/module.py'}]
            if path.startswith('pulls/'):
                return pr
            return []
        def ambiguous(_root, args):
            calls.append(args)
            raise OSError('connection lost')
        result = task_advance._merge_once(store=store, record=record, number=17,
            head=HEAD, pr=pr, events=[event], github_get=github_get,
            gh_runner=ambiguous, root='/repo')
        self.assertEqual(result['codes'], ['MERGE_CHECKS_NOT_GREEN'])
        self.assertEqual(calls, [])
        github_get_green = with_current_main(lambda path: (
            {'total_count': 2, 'check_runs': [
                {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
                 'conclusion': 'success'},
                {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
                 'conclusion': 'success'}]} if path.startswith('commits/') else
            [{'filename': 'src/module.py'}] if path.endswith('/files?per_page=100') else
            [] if path.endswith('/comments?per_page=100') else
            pr))
        result = task_advance._merge_once(store=store, record=record, number=17,
            head=HEAD, pr=pr, events=[event], github_get=github_get_green,
            gh_runner=ambiguous, root='/repo')
        self.assertEqual(result['codes'], ['MERGE_OUTCOME_UNKNOWN'])
        self.assertEqual(store.attempt['state'], 'UNKNOWN')
        retry_record = dict(record, merge_attempt=store.attempt)
        result = task_advance._merge_once(store=store, record=retry_record, number=17,
            head=HEAD, pr=pr, events=[event], github_get=github_get_green,
            gh_runner=ambiguous, root='/repo')
        self.assertEqual(result['codes'], ['MERGE_OUTCOME_UNKNOWN'])
        self.assertEqual(len(calls), 2)

    def test_merge_unknown_retry_refuses_moved_head(self):
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        prior = {'pr': 17, 'head_sha': HEAD, 'state': 'UNKNOWN',
                 'claimed_at': '2026-11-06T00:00:00Z'}
        record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                  'review_dispatch_claim': [review], 'merge_attempt': prior}

        class Store:
            def __init__(self):
                self.attempt = prior
                self.updates = []
            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                self.updates.append((expected, merge_attempt))
                self.attempt = dict(merge_attempt)

        store, calls, reads = Store(), [], []
        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open',
              'merged': False, 'mergeable': True, 'labels': [{'name': 'mac-ci'}]}
        current = dict(pr, head={'sha': 'b' * 40})
        def github_get(path):
            reads.append(path)
            if path.startswith('commits/'):
                return {'total_count': 2, 'check_runs': [
                    {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
                     'conclusion': 'success'},
                    {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
                     'conclusion': 'success'}]}
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'src/module.py'}]
            if path.endswith('/comments?per_page=100'):
                return []
            return current
        result = task_advance._merge_once(store=store, record=record, number=17,
            head=HEAD, pr=pr, events=[event],
            github_get=github_get,
            gh_runner=lambda _root, args: calls.append(args), root='/repo')
        self.assertEqual(result['codes'], ['MERGE_STALE_HEAD'])
        self.assertIn('pulls/17', reads)
        self.assertEqual(calls, [])
        self.assertEqual(store.updates, [])
        self.assertEqual(store.attempt, prior)

    def test_failed_merge_that_freshly_reads_merged_posts_provenance(self):
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                  'review_dispatch_claim': [review]}

        class Store:
            def __init__(self):
                self.attempt = None
            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                if self.attempt != expected.get('merge_attempt'):
                    raise RuntimeError('claim race')
                self.attempt = dict(merge_attempt)

        store, calls = Store(), []
        opened = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open',
                  'merged': False, 'mergeable': True, 'labels': [{'name': 'mac-ci'}]}
        merged = dict(opened, state='closed', merged=True)
        @with_current_main
        def github_get(path):
            if path.startswith('commits/'):
                return {'total_count': 2, 'check_runs': [
                    {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
                     'conclusion': 'success'},
                    {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
                     'conclusion': 'success'}]}
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'src/module.py'}]
            if path.endswith('/comments?per_page=100'):
                return []
            return opened if sum(call[1] == 'merge' for call in calls) == 0 else merged
        def failed_merge(_root, args):
            calls.append(args)
            if args[1] == 'merge':
                return type('R', (), {'returncode': 1})()
            return type('R', (), {'returncode': 0})()
        result = task_advance._merge_once(store=store, record=record, number=17,
            head=HEAD, pr=opened, events=[event], github_get=github_get,
            gh_runner=failed_merge, root='/repo')
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(store.attempt['state'], 'MERGED')
        self.assertEqual(calls[1][:3], ['pr', 'comment', '17'])
        self.assertIn('merge provenance', calls[1][-1])

    def test_prior_claimed_attempt_is_refused(self):
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        prior = {'pr': 17, 'head_sha': HEAD, 'state': 'CLAIMED',
                 'claimed_at': '2026-11-06T00:00:00Z'}
        result = self._run_prior_merge_attempt(prior, review, event)
        self.assertEqual(result['codes'], ['MERGE_ALREADY_CLAIMED'])

    def test_unknown_retry_requires_explicit_open_and_unmerged_fields(self):
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        prior = {'pr': 17, 'head_sha': HEAD, 'state': 'UNKNOWN',
                 'claimed_at': '2026-11-06T00:00:00Z'}
        pr_without_status = {'number': 17, 'head': {'sha': HEAD}, 'mergeable': True,
                             'labels': [{'name': 'mac-ci'}]}
        result = self._run_prior_merge_attempt(prior, review, event,
                                               pr=pr_without_status)
        self.assertEqual(result['codes'], ['MERGE_ALREADY_CLAIMED'])

    def test_prior_attempt_for_other_pr_or_head_is_conflicting(self):
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        for prior in (
                {'pr': 18, 'head_sha': HEAD, 'state': 'UNKNOWN',
                 'claimed_at': '2026-11-06T00:00:00Z'},
                {'pr': 17, 'head_sha': 'b' * 40, 'state': 'UNKNOWN',
                 'claimed_at': '2026-11-06T00:00:00Z'}):
            with self.subTest(prior=prior):
                result = self._run_prior_merge_attempt(prior, review, event)
                self.assertEqual(result['codes'], ['MERGE_CONFLICTING_PR'])

    def _run_prior_merge_attempt(self, prior, review, event, pr=None):
        record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                  'review_dispatch_claim': [review], 'merge_attempt': prior}
        class Store:
            def compare_and_update(self, *_args, **_kwargs):
                raise AssertionError('must not update a refused attempt')
        pr = pr or {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
                    'mergeable': True, 'labels': [{'name': 'mac-ci'}]}
        @with_current_main
        def github_get(path):
            if path.startswith('commits/'):
                return {'total_count': 2, 'check_runs': [
                    {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
                     'conclusion': 'success'},
                    {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
                     'conclusion': 'success'}]}
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'src/module.py'}]
            if path.endswith('/comments?per_page=100'):
                return []
            return pr
        return task_advance._merge_once(store=Store(), record=record, number=17,
            head=HEAD, pr=pr, events=[event], github_get=github_get,
            gh_runner=lambda *_args: (_ for _ in ()).throw(AssertionError('merge called')),
            root='/repo')

    def test_failed_then_successful_merge_uses_real_task_store(self):
        from llmtool.task_store import TaskStore
        from llmtool.task_store import new_id
        request = 'Bounded non-sensitive merge retry task.'
        request_sha = hashlib.sha256(request.encode()).hexdigest()
        task_id, run_id = new_id(), new_id()
        task = task_submission_cli._record(
            task_id, run_id, 'pm-' + new_id(), 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED', request_sha=request_sha)
        task.update(pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                                      'base_url': None},
                    response='PM returned a bounded task.', error_code=None,
                    pm_assignment={'schema_version': 1, 'route': 'codex', 'risk': 'LOW',
                                   'goal': 'Retry a safely verified merge.',
                                   'acceptance': ['the PR is merged']})
        with tempfile.TemporaryDirectory() as temp:
            store = TaskStore(Path(temp).resolve() / 'tasks')
            store.create(task)
            actual = store.get(task_id)
            review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                      'review_result': {'verdict': 'PASS'}}
            event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                     'outcome': 'REVIEW_PASS'}
            pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
                  'mergeable': True, 'labels': [{'name': 'mac-ci'}]}
            checks = {'total_count': 2, 'check_runs': [
                {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
                 'conclusion': 'success'},
                {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
                 'conclusion': 'success'}]}
            calls = []
            @with_current_main
            def github_get(path):
                if path.startswith('commits/'):
                    return checks
                if path.endswith('/files?per_page=100'):
                    return [{'filename': 'src/module.py'}]
                if path.endswith('/comments?per_page=100'):
                    return []
                return pr
            def gh_runner(_root, args):
                calls.append(args)
                if args[1] == 'merge' and sum(call[1] == 'merge' for call in calls) == 1:
                    return type('R', (), {'returncode': 1})()
                return type('R', (), {'returncode': 0})()
            record = dict(actual, review_dispatch_claim=[review])
            first = task_advance._merge_once(store=store, record=record, number=17,
                head=HEAD, pr=pr, events=[event], github_get=github_get,
                gh_runner=gh_runner, root='/repo')
            self.assertEqual(first['codes'], ['MERGE_OUTCOME_UNKNOWN'])
            persisted = store.get(task_id)
            self.assertEqual(persisted['merge_attempt']['state'], 'UNKNOWN')
            second_record = dict(persisted, review_dispatch_claim=[review])
            second = task_advance._merge_once(store=store, record=second_record, number=17,
                head=HEAD, pr=pr, events=[event], github_get=github_get,
                gh_runner=gh_runner, root='/repo')
            self.assertEqual(second['step'], 'MERGED')
            attempts = [call for call in calls if call[1] == 'merge']
            self.assertEqual(len(attempts), 2)
            self.assertEqual(store.get(task_id)['merge_attempt']['state'], 'MERGED')
            self.assertNotEqual(second_record['merge_attempt']['claimed_at'],
                                store.get(task_id)['merge_attempt']['claimed_at'])
            datetime.fromisoformat(
                store.get(task_id)['merge_attempt']['claimed_at'].replace('Z', '+00:00'))

    def test_successful_merge_keeps_merged_state_when_record_or_comment_warns(self):
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                  'review_dispatch_claim': [review]}

        class Store:
            def __init__(self):
                self.attempt = None
                self.fail_record_once = True
            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                if 'record_sha256' in expected:
                    self.attempt = dict(merge_attempt)
                    return
                if self.attempt != expected.get('merge_attempt'):
                    raise RuntimeError('claim changed')
                if merge_attempt['state'] == 'MERGED' and self.fail_record_once:
                    self.fail_record_once = False
                    raise RuntimeError('temporary record error')
                self.attempt = dict(merge_attempt)

        store, gh_calls = Store(), []
        pr = {'number': 17, 'head': {'sha': HEAD}, 'mergeable': True,
              'labels': [{'name': 'mac-ci'}]}
        checks = {'total_count': 2, 'check_runs': [
            {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
             'conclusion': 'success'},
            {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
             'conclusion': 'success'}]}
        @with_current_main
        def github_get(path):
            if path.startswith('commits/'):
                return checks
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'src/module.py'}]
            if path.endswith('/comments?per_page=100'):
                return []
            return pr
        def gh_runner(_root, args):
            gh_calls.append(args)
            return type('R', (), {'returncode': 0 if args[1] == 'merge' else 1})()
        with patch('llmtool.mac_full_suite.request_full_suite',
                   return_value='MAC_FULL_SUITE_DISPATCHED'):
            result = task_advance._merge_once(store=store, record=record, number=17,
                head=HEAD, pr=pr, events=[event], github_get=github_get,
                gh_runner=gh_runner, root='/repo')
            self.assertEqual(result['step'], 'MERGED')
            self.assertEqual(result['codes'], [
                'MERGE_RESULT_RECORD_FAILED', 'MERGE_PROVENANCE_COMMENT_FAILED'])
            self.assertEqual(store.attempt['state'], 'MERGED')
            self.assertEqual(sum(call[1] == 'merge' for call in gh_calls), 1)

    def test_successful_merge_requests_no_mac_full_suite(self):
        """Owner #1485: a single merge requests no FULL; the sweep command decides."""
        review = {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
                  'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}
        record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                  'review_dispatch_claim': [review]}

        class Store:
            def __init__(self):
                self.attempt = None
                self.fail_record_once = True
            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                if 'record_sha256' in expected:
                    self.attempt = dict(merge_attempt)
                    return
                if self.attempt != expected.get('merge_attempt'):
                    raise RuntimeError('claim changed')
                if merge_attempt['state'] == 'MERGED' and self.fail_record_once:
                    self.fail_record_once = False
                    raise RuntimeError('temporary record error')
                self.attempt = dict(merge_attempt)

        store, gh_calls = Store(), []
        pr = {'number': 17, 'head': {'sha': HEAD}, 'mergeable': True,
              'labels': [{'name': 'mac-ci'}]}
        checks = {'total_count': 2, 'check_runs': [
            {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
             'conclusion': 'success'},
            {'head_sha': HEAD, 'name': 'check (macOS 3.13)', 'status': 'completed',
             'conclusion': 'success'}]}
        @with_current_main
        def github_get(path):
            if path.startswith('commits/'):
                return checks
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'src/module.py'}]
            if path.endswith('/comments?per_page=100'):
                return []
            return pr
        def gh_runner(_root, args):
            gh_calls.append(args)
            return type('R', (), {'returncode': 0 if args[1] == 'merge' else 1})()
        with patch('llmtool.mac_full_suite.request_full_suite',
                   return_value='MAC_FULL_SUITE_DISPATCH_FAILED') as mock_suite:
            result = task_advance._merge_once(store=store, record=record, number=17,
                head=HEAD, pr=pr, events=[event], github_get=github_get,
                gh_runner=gh_runner, root='/repo')
            self.assertEqual(result['step'], 'MERGED')
            self.assertEqual(mock_suite.call_count, 0)
            self.assertNotIn('MAC_FULL_SUITE_DISPATCH_FAILED', result['codes'])


class TaskAdvanceMergeCurrentMainTests(_FormalReviewRequiredCase):
    """Owner decision #1317: task advance --merge allows mergeable heads behind main."""

    LINUX = {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
             'conclusion': 'success'}
    MACOS = dict(LINUX, name='check (macOS 3.13)')
    COMPARE_PATH = f'compare/{MAIN_SHA}...{HEAD}'
    _MISSING = object()

    def merge(self, *, main_reply=None, compare_reply=None, check_runs=None,
              labels=('mac-ci',), mergeable_state='clean', mergeable=True,
              pr_head=HEAD, current_pr_head=None, claim_error=None):
        from llmtool.task_completion import _GITHUB_API_PATH
        main_reply = {'commit': {'sha': MAIN_SHA}} if main_reply is None else main_reply
        compare_reply = {'status': 'ahead'} if compare_reply is None else compare_reply
        check_runs = [self.LINUX, self.MACOS] if check_runs is None else check_runs
        record = base_record(
            record_sha256='r' * 64,
            review_dispatch_claim=[{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                    'state': 'COMPLETED',
                                    'review_result': {'verdict': 'PASS'}}],
            completion_events=[{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                                'outcome': 'REVIEW_PASS'}])
        pr = {'number': 17, 'head': {'sha': pr_head}, 'state': 'open', 'merged': False,
              'mergeable': mergeable, 'labels': [{'name': name} for name in labels]}
        if mergeable_state is not self._MISSING:
            pr['mergeable_state'] = mergeable_state
        reads, calls, claims = [], [], []

        class Store:
            def get(self, _task_id):
                return record

            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                if claim_error is not None:
                    raise claim_error
                claims.append(dict(merge_attempt))

        def reply(value):
            if isinstance(value, Exception):
                raise value
            return value

        pulls_calls = 0

        def github_get(path):
            nonlocal pulls_calls
            # The same validator guards the production GitHub read.
            self.assertTrue(_GITHUB_API_PATH.fullmatch(path), path)
            reads.append(path)
            if path == 'branches/main':
                return reply(main_reply)
            if path.startswith('compare/'):
                return reply(compare_reply)
            if path.startswith('commits/'):
                return {'total_count': len(check_runs), 'check_runs': check_runs}
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'tools/llmtool/llmtool/module.py'}]
            if path == 'pulls/17':
                pulls_calls += 1
                if pulls_calls > 1 and current_pr_head is not None:
                    return dict(pr, head={'sha': current_pr_head})
                return pr
            return []

        def gh_runner(_root, args):
            calls.append(args)
            return type('R', (), {'returncode': 0})()

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=record['task_id'], store=Store(), pr_number=17, merge=True,
                github_get=github_get, merge_gh_runner=gh_runner)
        return result, reads, calls, claims

    def assert_refused(self, outcome, code):
        result, _reads, calls, claims = outcome
        self.assertEqual(result['step'], 'MERGE_REFUSED')
        self.assertEqual(result['codes'], [code])
        self.assertEqual(calls, [])
        self.assertEqual(claims, [])

    def test_head_behind_or_diverged_from_main_merges_when_mergeable(self):
        for status in ('behind', 'diverged'):
            for state in ('clean', 'behind', 'unstable', 'has_hooks'):
                with self.subTest(status=status, state=state), \
                     patch.object(task_advance.merge_import_gate, 'check',
                                  return_value=None) as import_gate:
                    result, _reads, calls, claims = self.merge(
                        compare_reply={'status': status, 'behind_by': 2},
                        mergeable_state=state)
                    import_gate.assert_called_once()
                    self.assertEqual(import_gate.call_args.args[1:], (MAIN_SHA, HEAD))
                    self.assertEqual(result['step'], 'MERGED')
                    self.assertEqual(calls[0], ['pr', 'merge', '17', '--squash',
                                                '--match-head-commit', HEAD])
                    self.assertEqual(sum(call[1] == 'merge' for call in calls), 1)
                    self.assertEqual([claim['state'] for claim in claims],
                                     ['CLAIMED', 'MERGED'])
                    self.assertEqual(result['result']['main_behind_by'], 2)

    def test_head_with_current_main_merges(self):
        with patch('llmtool.mac_full_suite.request_full_suite',
                   return_value='MAC_FULL_SUITE_DISPATCHED'):
            for status in ('ahead', 'identical'):
                with self.subTest(status=status):
                    result, reads, calls, claims = self.merge(compare_reply={'status': status})
                    self.assertEqual(result['step'], 'MERGED')
                    self.assertEqual(calls[0], ['pr', 'merge', '17', '--squash',
                                                '--match-head-commit', HEAD])
                    self.assertEqual(sum(call[1] == 'merge' for call in calls), 1)
                    self.assertEqual([claim['state'] for claim in claims],
                                     ['CLAIMED', 'MERGED'])
                    self.assertEqual(result['result']['main_behind_by'], 0)
                    self.assertEqual(reads[-3:], ['pulls/17', 'branches/main',
                                                  self.COMPARE_PATH])

    def test_behind_head_refusals(self):
        cases = (
            ('dirty mergeable_state', {'mergeable_state': 'dirty'}, 'MERGE_PR_CONFLICT'),
            ('unknown mergeable_state', {'mergeable_state': 'unknown'}, 'MERGE_MERGEABLE_UNKNOWN'),
            ('missing mergeable_state', {'mergeable_state': self._MISSING}, 'MERGE_MERGEABLE_UNKNOWN'),
            ('None mergeable_state', {'mergeable_state': None}, 'MERGE_MERGEABLE_UNKNOWN'),
            ('blocked mergeable_state', {'mergeable_state': 'blocked'}, 'MERGE_PR_NOT_MERGEABLE'),
            ('mergeable False', {'mergeable': False}, 'MERGE_PR_NOT_MERGEABLE'),
            ('behind_by missing', {'compare_reply': {'status': 'behind'}}, 'MERGE_CHECKS_UNAVAILABLE'),
            ('behind_by 0', {'compare_reply': {'status': 'behind', 'behind_by': 0}}, 'MERGE_CHECKS_UNAVAILABLE'),
            ('behind_by text', {'compare_reply': {'status': 'behind', 'behind_by': '2'}}, 'MERGE_CHECKS_UNAVAILABLE'),
        )
        for name, kwargs, expected_code in cases:
            with self.subTest(name):
                opts = {'compare_reply': {'status': 'behind', 'behind_by': 2}}
                opts.update(kwargs)
                self.assert_refused(self.merge(**opts), expected_code)

    def test_behind_pr_with_stale_head_refuses_with_same_code(self):
        other_head = 'b' * 40
        self.assert_refused(
            self.merge(compare_reply={'status': 'behind', 'behind_by': 2},
                       current_pr_head=other_head),
            'MERGE_STALE_HEAD')
        self.assert_refused(
            self.merge(compare_reply={'status': 'behind', 'behind_by': 2},
                       pr_head=other_head),
            'MERGE_STALE_HEAD')

    def test_behind_pr_with_clean_mergeable_state_reaches_mac_label_step(self):
        with patch.object(task_advance.merge_import_gate, 'check',
                          return_value=None) as import_gate:
            result, _reads, calls, claims = self.merge(
                compare_reply={'status': 'behind', 'behind_by': 2},
                check_runs=[self.LINUX], labels=(), mergeable_state='clean')
        import_gate.assert_called_once()
        self.assertEqual(import_gate.call_args.args[1:], (MAIN_SHA, HEAD))
        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertEqual(calls, [['pr', 'edit', '17', '--add-label', 'mac-ci']])
        self.assertEqual(claims, [])

    def test_strict_invalid_record_on_claim_write_has_its_own_refusal_code(self):
        # #1362: a record that fails strict re-validation on the merge claim write
        # is refused as MERGE_RECORD_INVALID, not as a MERGE_CLAIM_CONFLICT race.
        for store_code, code in (('TASK_STORE_INVALID', 'MERGE_RECORD_INVALID'),
                                 ('TASK_STORE_CONFLICT', 'MERGE_CLAIM_CONFLICT'),
                                 (None, 'MERGE_CLAIM_CONFLICT')):
            error = LLMToolError('Task store write refused; details omitted')
            if store_code is not None:
                error.task_store_error_code = store_code
            with self.subTest(store_code=store_code):
                result, _reads, calls, claims = self.merge(claim_error=error)
                self.assertEqual((result['step'], result['codes']), ('MERGE_REFUSED', [code]))
                self.assertFalse(any('merge' in call for call in calls))
                self.assertEqual(claims, [])

    def test_lineage_parked_root_or_ended_task_refuses_merge(self):
        # #1502 WP-D D10: a PARKED ROOT is never merged, nor is an ended Task.
        plain = base_record
        line = {'lineage_id': '1' * 32, 'kind': 'root', 'parent': None, 'replaces': [],
                'state': 'OPEN', 'reason': None, 'base_sha': None,
                'recorded_at': '2026-11-13T00:00:00Z'}
        for state, code in (('PARKED', 'MERGE_ROOT_PARKED'), ('DROPPED', 'MERGE_LINEAGE_ENDED')):
            with self.subTest(state=state), patch(f'{__name__}.base_record', lambda **changes:
                    plain(lineage=dict(line, state=state), **changes)):
                self.assert_refused(self.merge(), code)

    def test_lineage_refusal_reads_no_review_comment_and_no_claim(self):
        # #1502 WP-D D10 (security v91): the lineage gate runs before any review read.
        class Record(dict):
            def get(self, key, default=None):
                assert key not in ('review_dispatch_claim', 'completion_events'), key
                return super().get(key, default)

        def no_read(*_args, **_kwargs):
            raise AssertionError('read before the lineage gate')
        for state, code in (('PARKED', 'MERGE_ROOT_PARKED'), ('DROPPED', 'MERGE_LINEAGE_ENDED')):
            record = Record(base_record(lineage={'state': state}))
            store = type('Store', (), {'get': lambda *_args: record})()
            with self.subTest(state=state), \
                 patch.object(task_advance, '_review_outcomes', no_read), \
                 patch.object(task_advance, '_d6_snapshot', no_read):
                result = task_advance.advance(task_id='1' * 32, store=store, pr_number=17,
                                              merge=True, github_get=no_read)
                self.assertEqual((result['step'], result['codes']), ('MERGE_REFUSED', [code]))
                self.assertEqual(task_advance._merge_once(
                    store=store, record=record, number=17, head=HEAD, events=[],
                    pr={'number': 17, 'head': {'sha': HEAD}}, github_get=no_read,
                    gh_runner=no_read, root='/repo')['codes'], [code])

    def lineage_merge(self, closure, **kwargs):
        """Merge an OPEN lineage member; lineage_close_merged is replaced by closure."""
        plain = base_record
        line = {'lineage_id': '9' * 32, 'kind': 'child', 'parent': '9' * 32, 'replaces': [],
                'state': 'OPEN', 'reason': None, 'base_sha': MAIN_SHA,
                'recorded_at': '2026-11-13T00:00:00Z'}
        with patch(f'{__name__}.base_record',
                   lambda **changes: plain(lineage=dict(line), **changes)), \
             patch.object(task_submission_cli, 'lineage_close_merged',
                          side_effect=closure) as close:
            return self.merge(**kwargs), close

    def test_lineage_close_failure_keeps_the_merged_step(self):
        # #1502 WP-D D10f2: the closure is reported and never changes the merge result.
        failed = {'code': 'LINEAGE_CLOSE_FAILED'}
        closed = {'task_id': '1' * 32, 'state': 'CLOSED', 'owner_notice': None, 'root': None}
        cases = (('closed', lambda *_args: dict(closed), closed, []),
                 ('failed', lambda *_args: dict(failed), failed, ['LINEAGE_CLOSE_FAILED']),
                 ('raised', RuntimeError('store unavailable'), dict(failed, cause='UNKNOWN'),
                  ['LINEAGE_CLOSE_FAILED']),
                 ('nothing to close', lambda *_args: None, None, []))
        for name, closure, reported, codes in cases:
            with self.subTest(name):
                (result, _reads, calls, claims), close = self.lineage_merge(closure)
                self.assertEqual((result['step'], result['next']), ('MERGED', 'MERGED'))
                self.assertEqual(result['lineage'], reported)
                self.assertEqual(result['codes'], codes)
                self.assertEqual(result['result']['pr'], 17)
                self.assertEqual(close.call_count, 1)
                self.assertEqual(close.call_args.args[1], '1' * 32)
                self.assertEqual(sum(call[1] == 'merge' for call in calls), 1)
                self.assertEqual([claim['state'] for claim in claims], ['CLAIMED', 'MERGED'])

    def test_no_lineage_or_no_merge_makes_no_lineage_call(self):
        # #1502 WP-D D10f2: a Task without lineage is unchanged.
        with patch.object(task_submission_cli, 'lineage_close_merged') as close:
            result = self.merge()[0]
        self.assertEqual((result['step'], result['codes']), ('MERGED', []))
        self.assertNotIn('lineage', result)
        close.assert_not_called()
        # A lineage member whose advance stops before MERGED makes no call.
        (waiting, _reads, _calls, claims), close = self.lineage_merge(
            lambda *_args: None, check_runs=[self.LINUX], labels=())
        self.assertEqual(waiting['step'], 'WAITING_CI')
        self.assertNotIn('lineage', waiting)
        self.assertEqual(claims, [])
        close.assert_not_called()
        # A CLOSED lineage with no MERGED attempt is refused as before, with no call.
        record = base_record(lineage={'state': 'CLOSED'})
        store = type('Store', (), {'get': lambda *_args: record})()
        with patch.object(task_submission_cli, 'lineage_close_merged') as close:
            ended = task_advance.advance(task_id='1' * 32, store=store, pr_number=17,
                                         merge=True, github_get=lambda _path: {})
        self.assertEqual((ended['step'], ended['codes']), ('MERGE_REFUSED', ['MERGE_LINEAGE_ENDED']))
        self.assertNotIn('lineage', ended)
        close.assert_not_called()

    def test_diverged_pr_with_clean_mergeable_state_merges(self):
        with patch.object(task_advance.merge_import_gate, 'check',
                          return_value=None) as import_gate:
            result, _reads, calls, claims = self.merge(
                compare_reply={'status': 'diverged', 'ahead_by': 5, 'behind_by': 3},
                mergeable_state='clean', labels=('mac-ci',))
        import_gate.assert_called_once()
        self.assertEqual(import_gate.call_args.args[1:], (MAIN_SHA, HEAD))
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(calls[0], ['pr', 'merge', '17', '--squash',
                                    '--match-head-commit', HEAD])
        self.assertEqual(sum(call[1] == 'merge' for call in calls), 1)
        self.assertEqual([claim['state'] for claim in claims],
                         ['CLAIMED', 'MERGED'])
        self.assertEqual(result['result']['main_behind_by'], 3)

    def test_current_main_still_reaches_the_mac_label_step(self):
        result, _reads, calls, claims = self.merge(check_runs=[self.LINUX], labels=())
        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertEqual(calls, [['pr', 'edit', '17', '--add-label', 'mac-ci']])
        self.assertEqual(claims, [])

    def test_main_read_failure_or_malformed_reply_fails_closed(self):
        cases = (
            ('main read raises', {'main_reply': RuntimeError('offline')}),
            ('main reply is a list', {'main_reply': []}),
            ('main reply has no commit', {'main_reply': {'name': 'main'}}),
            ('main commit is not an object', {'main_reply': {'commit': MAIN_SHA}}),
            ('main SHA is missing', {'main_reply': {'commit': {}}}),
            ('main SHA is not text', {'main_reply': {'commit': {'sha': 7}}}),
            ('main SHA is short', {'main_reply': {'commit': {'sha': 'e' * 39}}}),
            ('main SHA is long', {'main_reply': {'commit': {'sha': 'e' * 41}}}),
            ('main SHA is not hex', {'main_reply': {'commit': {'sha': 'z' * 40}}}),
            ('compare read raises', {'compare_reply': RuntimeError('offline')}),
            ('compare reply is a list', {'compare_reply': []}),
            ('compare status is missing', {'compare_reply': {'ahead_by': 1}}),
            ('compare status is unknown', {'compare_reply': {'status': 'unknown'}}),
            ('compare status is not text', {'compare_reply': {'status': ['ahead']}}),
        )
        for name, kwargs in cases:
            with self.subTest(name):
                self.assert_refused(self.merge(**kwargs), 'MERGE_CHECKS_UNAVAILABLE')

    def test_malformed_main_sha_is_never_used_in_a_compare_read(self):
        _result, reads, _calls, _claims = self.merge(
            main_reply={'commit': {'sha': 'z' * 40}})
        self.assertFalse(any(path.startswith('compare/') for path in reads))


class TaskAdvanceMacLabelTests(_FormalReviewRequiredCase):
    def _advance_with_missing_gates(self, missing, label_result=None,
                                    label_error=None):
        claim = {'pr': 17, 'head_sha': HEAD, 'version': 1,
                 'state': 'COMPLETED', 'review_result': {'verdict': 'PASS'}}
        event = {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}

        class Store:
            def __init__(self):
                self.record = base_record(review_dispatch_claim=[claim],
                                          completion_events=[event])

            def get(self, _task_id):
                return self.record

        store = Store()

        def complete(_args, *, store):
            store.record['completion']['missing_gates'] = missing
            return 0

        def label(**kwargs):
            self.label_kwargs = kwargs
            if label_error is not None:
                raise label_error
            return label_result

        get = lambda _path: PR
        runner = lambda *_args: subprocess.CompletedProcess([], 0)
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, 'label_mac_ci_for_skipped_check',
                          side_effect=label) as label_call:
            result = task_advance.advance(
                task_id=store.record['task_id'], store=store, pr_number=17,
                github_get=get, cwd='/repo/task', merge_gh_runner=runner,
                run_task_complete_call=complete)
        return result, label_call, store, get, runner

    def test_waiting_ci_label_result_appends_ready_code_and_uses_bound_arguments(self):
        result, label_call, store, get, runner = self._advance_with_missing_gates(
            ['CI_WORKFLOW_JOBS_INVALID'], {'step': 'WAITING_CI', 'codes': []})

        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertIn('MAC_CI_LABEL_READY', result['codes'])
        label_call.assert_called_once_with(task_id=store.record['task_id'],
            store=store, pr_number=17, github_get=get,
            merge_gh_runner=runner, cwd='/repo/task')

    def test_merge_refused_label_result_keeps_waiting_ci_and_appends_codes(self):
        result, label_call, *_ = self._advance_with_missing_gates(
            ['CI_WORKFLOW_JOBS_INVALID'],
            {'step': 'MERGE_REFUSED', 'codes': ['MERGE_MAC_CI_LABEL_FAILED']})

        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertIn('MERGE_MAC_CI_LABEL_FAILED', result['codes'])
        label_call.assert_called_once()

    def test_none_label_result_leaves_completion_codes_unchanged(self):
        result, label_call, *_ = self._advance_with_missing_gates(
            ['CI_WORKFLOW_JOBS_INVALID', 'REQUIRED_CI_FAILED'], None)

        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], ['CI_WORKFLOW_JOBS_INVALID',
                                           'REQUIRED_CI_FAILED'])
        label_call.assert_called_once()

    def test_label_exception_keeps_waiting_ci_and_appends_failure_code(self):
        result, label_call, *_ = self._advance_with_missing_gates(
            ['CI_WORKFLOW_JOBS_INVALID'], label_error=RuntimeError('label failed'))

        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertEqual(result['codes'], ['CI_WORKFLOW_JOBS_INVALID',
                                           'MAC_CI_LABEL_FAILED'])
        label_call.assert_called_once()

    def test_other_missing_gates_do_not_call_mac_label_helper(self):
        result, label_call, *_ = self._advance_with_missing_gates(
            ['EXECUTOR_RESULT_PENDING'])

        self.assertEqual(result['step'], 'WAITING_EXECUTOR')
        label_call.assert_not_called()

    def test_label_helper_uses_only_the_mac_ci_pr_edit_arguments(self):
        record = base_record()

        class Store:
            def get(self, _task_id):
                return record

        current_pr = dict(PR, state='open', mergeable=True, labels=[])
        calls = []

        def runner(root, argv):
            calls.append((root, argv))
            return subprocess.CompletedProcess(argv, 0)

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=current_pr), \
             patch.object(task_advance, '_merge_checks',
                          return_value='MERGE_MACOS_CHECK_SKIPPED'):
            result = task_advance.label_mac_ci_for_skipped_check(
                task_id=record['task_id'], store=Store(), pr_number=17,
                github_get=lambda _path: current_pr,
                merge_gh_runner=runner, cwd='/repo/task')

        self.assertEqual(result['step'], 'WAITING_CI')
        self.assertEqual(calls, [('/repo/task',
            ['pr', 'edit', '17', '--add-label', 'mac-ci'])])


class TaskAdvanceCodexVerdictTests(_FormalReviewRequiredCase):
    def _advance_dispatch_result(self, reply, gh_runner):
        record = base_record()

        class Store:
            def get(self, _task_id):
                return record

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=record['task_id'], store=Store(), pr_number=17,
                github_get=green_linux_ci,
                dispatch_review_call=lambda **_kwargs: reply,
                publish_gh_runner=gh_runner)
        return result

    def test_completed_review_posts_verbatim_comment_and_bounds_result(self):
        review_text = 'Verdict: PASS\nFORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
        calls = []

        def runner(root, argv):
            calls.append((root, argv))
            return subprocess.CompletedProcess(argv, 0)

        result = self._advance_dispatch_result(
            {'state': 'COMPLETED', 'verdict': 'PASS', 'review_text': review_text}, runner)

        self.assertEqual(calls, [('/repo/task',
            ['pr', 'comment', '17', '--body', review_text])])
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['result'], {'state': 'COMPLETED', 'verdict': 'PASS'})

    def test_withheld_and_dispatched_results_do_not_post_comments(self):
        for reply in (
                {'state': 'COMPLETED', 'verdict': 'BLOCKED',
                 'review_dispatch_code': 'REVIEW_TEXT_WITHHELD'},
                {'state': 'COMPLETED', 'verdict': 'PASS', 'review_text': ''},
                {'state': 'DISPATCHED', 'verdict': 'PENDING'}):
            with self.subTest(state=reply['state'], verdict=reply['verdict']):
                calls = []
                result = self._advance_dispatch_result(reply, lambda *_args: calls.append(_args))
                self.assertEqual(calls, [])
                self.assertEqual(result['step'], 'DISPATCH_REVIEW')
                self.assertNotIn('review_text', result['result'])

    def test_comment_failure_and_exception_keep_dispatch_step_and_append_code(self):
        review = {'state': 'COMPLETED', 'verdict': 'FAIL', 'review_text': 'Verdict: FAIL'}
        runners = (
            lambda *_args: subprocess.CompletedProcess([], 1),
            lambda *_args: (_ for _ in ()).throw(RuntimeError('comment failed')),
        )
        for runner in runners:
            with self.subTest(runner=runner):
                result = self._advance_dispatch_result(review, runner)
                self.assertEqual(result['step'], 'DISPATCH_REVIEW')
                self.assertIn('REVIEW_VERDICT_COMMENT_FAILED', result['codes'])
                self.assertEqual(result['result'], {'state': 'COMPLETED', 'verdict': 'FAIL'})

    def test_verdict_post_state_decides_whether_advance_posts(self):
        # #1705: advance posts only when dispatch_review handed the post to it.
        review_text = 'Verdict: FAIL\n'
        cases = (
            ({'state': 'CALLER_POSTING'}, 1),
            ({'state': 'RECEIPT_UNAVAILABLE', 'code': 'VERDICT_POST_LOCK_UNAVAILABLE'}, 1),
            ({'state': 'POSTED', 'comment_id': 5}, 0),
            ({'state': 'ALREADY_POSTED', 'comment_id': 5}, 0),
            ({'state': 'POSTED_UNVERIFIED'}, 0),
            ({'state': 'IN_PROGRESS'}, 0),
            ({'state': 'WITHHELD'}, 0),
            ({'state': 'SOMETHING_NEW'}, 0),
            ({}, 0),
            (None, 0),
            ('CALLER_POSTING', 0),
        )
        for verdict_post, expected in cases:
            with self.subTest(verdict_post=verdict_post):
                calls = []

                def runner(root, argv):
                    calls.append(argv)
                    return subprocess.CompletedProcess(argv, 0)

                reply = {'state': 'COMPLETED', 'verdict': 'FAIL', 'review_text': review_text,
                         'verdict_post': verdict_post}
                result = self._advance_dispatch_result(reply, runner)
                self.assertEqual(calls, [['pr', 'comment', '17', '--body', review_text]] *
                                 expected)
                self.assertEqual(result['step'], 'DISPATCH_REVIEW')
                self.assertNotIn('review_text', result['result'])
                self.assertEqual(result['result']['verdict_post'], verdict_post)
                self.assertNotIn('REVIEW_VERDICT_COMMENT_FAILED', result['codes'])


TASK, RUN, DIGEST = '1' * 32, '2' * 32, 'd' * 64
THREAD = '0123456789abcdef0123'
MARKER = '<!-- activity: type=review_verdict actor=Codex target=PM status=FIX -->'
STATUS = f'Verdict: FAIL | Version: v1 | HEAD: {HEAD}'
BINDING = (f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} '
           f'contract={DIGEST} head={HEAD}')
MODEL_TEXT = 'SECRET-MODEL-TEXT /Users/someone/private/path'


def codex_jsonl(*events):
    return '\n'.join(json.dumps(event) for event in events).encode('utf-8')


def thread_started(thread=THREAD):
    return {'type': 'thread.started', 'thread_id': thread}


def agent_message(text):
    return {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': text}}


def bound_verdict(**changes):
    verdict = {'task_id': TASK, 'run_id': RUN, 'contract_digest': DIGEST, 'head': HEAD,
               'verdict': 'FAIL', 'review': '\n'.join((MARKER, STATUS, BINDING))}
    verdict.update(changes)
    return json.dumps(verdict)


def unusable_claim(version=1, reason='NO_FINAL_MESSAGE', head=HEAD):
    claim = {'executor_task': 'executor-1', 'pr': 17, 'head_sha': head,
             'version': version, 'state': 'UNKNOWN', 'reviewer_task': f'reviewer-{version}',
             'native_session_id': None, 'account_mode': 'ROLES',
             'claimed_at': '2026-11-07T00:00:00Z', 'updated_at': '2026-11-07T00:00:01Z'}
    if reason is not None:
        claim['failure_reason'] = reason
    return claim


class ClaimStore:
    def __init__(self, record):
        self.record = record
        self.writes = 0

    def get(self, _task_id):
        return self.record

    def compare_and_update(self, _task_id, *, expected, **changes):
        if any(self.record.get(key) != value for key, value in expected.items()):
            raise RuntimeError('conflict')
        self.writes += 1
        self.record = dict(self.record, **changes)
        self.record['record_sha256'] = f'{self.writes:064x}'
        return self.record


# #1502 WP-F: a fixed rule prefix stands in for the main-pinned Reviewer cards,
# so no dispatch_review here reads GitHub or Git for rules.
_STUB_RULES_PREFIX = 'RULES stub for task advance tests\nRULES_END\n\n'
_STUB_RULES_SHA256 = hashlib.sha256(_STUB_RULES_PREFIX.encode('utf-8')).hexdigest()


def _stub_review_rules():
    return patch.object(review_dispatch, '_review_rules',
                        return_value=(_STUB_RULES_PREFIX, _STUB_RULES_SHA256))


class CodexReviewFailureReasonTests(_FormalReviewRequiredCase):
    """#1105: each refusal of a finished Codex run names its fixed check."""

    def _reason(self, raw):
        with self.assertRaises(LLMToolError) as caught:
            review_dispatch._parse_codex_review(raw, task_id=TASK, run_id=RUN,
                                                contract_digest=DIGEST, head=HEAD)
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        return caught.exception.review_failure_reason

    def test_each_refusal_point_records_its_fixed_reason(self):
        two_lines = '\n'.join((MARKER, STATUS))
        cases = {
            'OUTPUT_UNREADABLE': 'not bytes',
            'OUTPUT_NOT_JSONL': b'not json at all\n',
            'THREAD_ID_INVALID': codex_jsonl(thread_started('bad')),
            'MESSAGE_NOT_TEXT': codex_jsonl(thread_started(), {
                'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 5}}),
            'NO_FINAL_MESSAGE': codex_jsonl(thread_started()),
            'NO_THREAD_ID': codex_jsonl(agent_message(bound_verdict())),
            'VERDICT_NOT_JSON': codex_jsonl(thread_started(), agent_message(MODEL_TEXT)),
            'VERDICT_WRONG_FIELDS': codex_jsonl(thread_started(), agent_message(
                json.dumps({'verdict': 'PASS', 'review': MODEL_TEXT}))),
            'VERDICT_BINDING_MISMATCH': codex_jsonl(thread_started(), agent_message(
                bound_verdict(head='b' * 40))),
            'VERDICT_STATUS_INVALID': codex_jsonl(thread_started(), agent_message(
                bound_verdict(verdict='MAYBE'))),
            'VERDICT_TEXT_INVALID': codex_jsonl(thread_started(), agent_message(
                bound_verdict(review=7))),
            'REVIEW_HEADER_MISMATCH': codex_jsonl(thread_started(), agent_message(
                bound_verdict(review=MODEL_TEXT))),
            'REVIEW_BINDING_LINE_MISSING': codex_jsonl(thread_started(), agent_message(
                bound_verdict(review=two_lines + '\n' + MODEL_TEXT))),
        }
        for expected, raw in cases.items():
            with self.subTest(reason=expected):
                self.assertEqual(self._reason(raw), expected)
        with patch('llmtool.review_result._comment_verdict', return_value=None):
            rejected = self._reason(codex_jsonl(thread_started(),
                                                agent_message(bound_verdict())))
        self.assertEqual(rejected, 'REVIEW_CLASSIFIER_REJECTED')
        # #3240: the AGY Reviewer reply parser has its own refusal point. A reply
        # that holds two candidate verdict objects is refused as ambiguous.
        agy_cases = {'VERDICT_AMBIGUOUS':
                     'First: ' + bound_verdict() + ' Second: ' + bound_verdict(verdict='PASS')}
        agy_reached = set()
        for expected, response in agy_cases.items():
            with self.subTest(agy_reason=expected):
                reason = self._agy_reason(response)
                self.assertEqual(reason, expected)
                agy_reached.add(reason)
        bridge_reasons = {'SESSION_NOT_STARTED', 'PROMPT_NOT_DELIVERED'}
        self.assertEqual(set(cases) | agy_reached | {rejected} |
                         review_dispatch._D6_CREATE_FAILURE_REASONS |
                         {'REVIEW_PROMPT_REFUSED', 'REVIEW_SAME_FAMILY_LABEL_MISSING'} |
                         bridge_reasons,
                         review_dispatch.REVIEW_FAILURE_REASONS)

    def _agy_reason(self, response):
        raw = json.dumps({'conversation_id': THREAD, 'status': 'SUCCESS',
                          'response': response}).encode('utf-8')
        task = {'task_id': TASK, 'run_id': RUN,
                'task_binding': {'contract_digest': DIGEST}}
        with self.assertRaises(LLMToolError) as caught:
            review_dispatch._parse_agy_review(raw, task=task, head=HEAD, version=1)
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_NOT_POSTED')
        return caught.exception.review_failure_reason

    def _dispatch(self, runner):
        record = base_record(
            record_sha256='f' * 64, task_binding={'contract_digest': DIGEST},
            developer={'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude'})
        store = ClaimStore(record)
        executor = type('Executor', (), {'common_dir': '/repo/.git', 'root': '/repo/task'})()
        reviewer = type('Reviewer', (), {'root': '/repo/reviewer'})()
        policy = type('Policy', (), {'allowed': True, 'reason_code': None})()
        role = {'source': 'roles', 'provider': 'codex', 'config_dir': None,
                'model': None, 'effort': None}
        with patch.object(review_dispatch, '_preflight',
                          return_value=(record, executor, HEAD, 'c' * 40, 'codex-reviewer')), \
             patch.object(review_dispatch, '_policy', return_value=policy), \
             patch.object(review_dispatch.role_config, 'resolve_role', return_value=role), \
             patch('llmtool.codex_direct_developer.validate_profile'), \
             patch.object(review_dispatch, '_resolve_github_login', return_value='login'), \
             patch.object(review_dispatch.task_completion, 'read_d6_registration',
                          return_value=reviewer), \
             _stub_review_rules():
            with self.assertRaises(LLMToolError) as caught:
                review_dispatch.dispatch_review(
                    store=store, task_id=TASK, executor_task='executor-1', pr_number=17,
                    version=1, github_get=green_linux_ci,
                    create_d6=lambda **_kwargs: None,
                    prompt_renderer=lambda *_args: 'prompt', codex_runner=runner,
                    bind_session=lambda **_kwargs: self.fail('an unusable run was bound'))
        return store.record['review_dispatch_claim'], caught.exception

    def test_unusable_run_records_only_the_fixed_reason_in_the_claim(self):
        raw = codex_jsonl(thread_started(), agent_message(MODEL_TEXT))

        def runner(*, head, version, **_kwargs):
            return review_dispatch._parse_codex_review(
                raw, task_id=TASK, run_id=RUN, contract_digest=DIGEST,
                head=head, version=version)

        claims, error = self._dispatch(runner)
        self.assertEqual(error.review_dispatch_code, 'REVIEW_NOT_POSTED')
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]['state'], 'UNKNOWN')
        self.assertEqual(claims[0]['failure_reason'], 'VERDICT_NOT_JSON')
        self.assertEqual(claims[0]['rules_sha256'], _STUB_RULES_SHA256)
        stored = json.dumps(claims)
        self.assertNotIn('SECRET-MODEL-TEXT', stored)
        self.assertNotIn('/Users/someone', stored)

    def test_failures_without_a_fixed_reason_store_none(self):
        for code in ('REVIEW_NOT_POSTED', 'REVIEWER_TIMEOUT'):
            with self.subTest(code=code):
                def runner(**_kwargs):
                    review_dispatch._refuse(code, 'Codex Reviewer exited unsuccessfully')
                claims, error = self._dispatch(runner)
                self.assertEqual(error.review_dispatch_code, code)
                self.assertEqual(claims[0]['state'], 'UNKNOWN')
                self.assertNotIn('failure_reason', claims[0])

    def test_failure_reason_persists_through_real_task_store(self):
        from llmtool.task_store import TaskStore, new_id
        request = 'Bounded non-sensitive review retry task.'
        task_id, run_id = new_id(), new_id()
        task = task_submission_cli._record(
            task_id, run_id, 'pm-' + new_id(), 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        task.update(pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                                      'base_url': None},
                    response='PM returned a bounded task.', error_code=None,
                    pm_assignment={'schema_version': 1, 'route': 'codex', 'risk': 'LOW',
                                   'goal': 'Retry an unusable review.',
                                   'acceptance': ['the failure reason is recorded']})
        with tempfile.TemporaryDirectory() as temp:
            store = TaskStore(Path(temp).resolve() / 'tasks')
            store.create(task)
            # The first write checks the plain claim shape, the second the new
            # field, on the store's one allowed path: CLAIMED, then UNKNOWN.
            plain = dict(unusable_claim(reason=None), state='CLAIMED')
            store.compare_and_update(task_id, expected={
                'record_sha256': store.get(task_id)['record_sha256']},
                review_dispatch_claim=[plain])
            store.compare_and_update(task_id, expected={'review_dispatch_claim': [plain]},
                                     review_dispatch_claim=[unusable_claim()])
            self.assertEqual(store.get(task_id)['review_dispatch_claim'][0]['failure_reason'],
                             'NO_FINAL_MESSAGE')


class TaskAdvanceRepeatedVerdictPostTests(_FormalReviewRequiredCase):
    """#1705: repeated advances on one COMPLETED Codex review post one comment."""

    LOGIN = 'reviewer-user'

    def test_two_consecutive_advances_on_a_completed_review_post_one_comment(self):
        text = '\n'.join((MARKER, STATUS, BINDING))
        record = base_record(
            record_sha256='f' * 64, task_binding={'contract_digest': DIGEST},
            developer={'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude'})
        store = ClaimStore(record)
        executor = type('Executor', (), {'common_dir': '/repo/.git', 'root': '/repo/task'})()
        reviewer = type('Reviewer', (), {'root': '/repo/reviewer'})()
        policy = type('Policy', (), {'allowed': True, 'reason_code': None})()
        role = {'source': 'roles', 'provider': 'codex', 'config_dir': None,
                'model': None, 'effort': None}
        now = [1000.0]
        pr_comments, gh_calls, codex_runs, dispatch_posts = [], [], [], []

        def gh_runner(_root, argv):
            gh_calls.append(argv)
            if argv[:2] == ['pr', 'comment']:
                pr_comments.append({'id': 700 + len(pr_comments),
                                    'user': {'login': self.LOGIN}, 'body': argv[-1]})
            return subprocess.CompletedProcess(argv, 0)

        def run_codex(**_kwargs):
            codex_runs.append(1)
            return {'thread_id': THREAD, 'review_text': text, 'verdict': 'FAIL'}

        def dispatch(**kwargs):
            # A concurrent advance chose the same version before the claim
            # existed, so every later call replays the one COMPLETED claim.
            return review_dispatch.dispatch_review(
                **dict(kwargs, version=1), github_get=green_linux_ci,
                create_d6=lambda **_kwargs: None,
                prompt_renderer=lambda *_args: 'prompt', codex_runner=run_codex,
                bind_session=lambda **_kwargs: None,
                comment_lister=lambda _pr: list(pr_comments),
                comment_poster=lambda *args: dispatch_posts.append(args),
                post_clock=lambda: now[0])

        def advance():
            return task_advance.advance(
                task_id=TASK, store=store, pr_number=17, github_get=green_linux_ci,
                dispatch_review_call=dispatch, publish_gh_runner=gh_runner)

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(review_dispatch, '_verdict_post_dir',
                             lambda _store: review_dispatch._private_post_dir(
                                 Path(temp).resolve() / 'posts')), \
                patch.object(review_dispatch, '_preflight',
                             return_value=(record, executor, HEAD, 'c' * 40,
                                           'codex-reviewer')), \
                patch.object(review_dispatch, '_policy', return_value=policy), \
                patch.object(review_dispatch.role_config, 'resolve_role', return_value=role), \
                patch('llmtool.codex_direct_developer.validate_profile'), \
                patch.object(review_dispatch, '_resolve_github_login',
                             return_value=self.LOGIN), \
                patch.object(review_dispatch.task_completion, 'read_d6_registration',
                             return_value=reviewer), \
                _stub_review_rules(), \
                patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance, 'decide', return_value='DISPATCH_REVIEW'):
            first = advance()
            second = advance()
            # After the caller window a replay re-reads the PR and verifies the
            # caller's comment; advance must not post it again either.
            now[0] += review_dispatch._VERDICT_POST_STALE_SECONDS + 1
            third = advance()

        self.assertEqual(codex_runs, [1])
        self.assertEqual(gh_calls, [['pr', 'comment', '17', '--body', text]])
        self.assertEqual(len(pr_comments), 1)
        self.assertEqual(dispatch_posts, [])
        self.assertEqual(first['result']['verdict_post'], {'state': 'CALLER_POSTING'})
        self.assertEqual(second['result']['verdict_post'], {'state': 'IN_PROGRESS'})
        self.assertEqual(third['result']['verdict_post'],
                         {'state': 'ALREADY_POSTED', 'comment_id': 700})
        for result in (first, second, third):
            self.assertEqual(result['step'], 'DISPATCH_REVIEW')
            self.assertEqual(result['result']['state'], 'COMPLETED')
            self.assertNotIn('review_text', result['result'])
            self.assertNotIn('REVIEW_VERDICT_COMMENT_FAILED', result['codes'])
        claims = store.record['review_dispatch_claim']
        self.assertEqual([claim['state'] for claim in claims], ['COMPLETED'])


class TaskAdvanceUnusableReviewTests(_FormalReviewRequiredCase):
    """#1105: one safe redispatch on the same head, then a named stop."""

    def setUp(self):
        # The real receipt store survives between advances, so the fake one must
        # too; otherwise every advance looks like the refusal's first re-run.
        self.reruns = {}

    def _advance(self, store, *, comments=(), pr=PR, dispatch=None):
        dispatched, reads = [], []
        contract = 'd' * 64
        store.record.setdefault('task_binding', {'contract_digest': contract})
        reruns = self.reruns

        def github_get(path):
            reads.append(path)
            if path.startswith('issues/'):
                if comments is None:
                    raise RuntimeError('comments unavailable')
                return list(comments)
            return green_linux_ci(path, pr)

        def read_receipt(*, store, task_id, claim):
            receipt = {'task_id': task_id, 'pr': claim.get('pr'),
                       'head': claim.get('head_sha'), 'version': claim.get('version'),
                       'reviewer_task': claim.get('reviewer_task'),
                       'failure_reason': claim.get('failure_reason'),
                       'not_a_verdict': True, 'contract_digest': contract}
            if claim.get('version') in reruns:
                receipt['rerun'] = {'version': reruns[claim['version']], 'at': 'then'}
            elif reruns:
                receipt['automatic_rerun'] = True
            return receipt

        def mark_rerun(*, store, task_id, claim, contract_digest, rerun_version):
            reruns[claim['version']] = rerun_version
            return True

        def default_dispatch(**kwargs):
            return {'state': 'COMPLETED', 'verdict': 'FAIL'}

        def record_dispatch(**kwargs):
            dispatched.append(kwargs)
            return (dispatch or default_dispatch)(**kwargs)

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(review_dispatch, 'read_refusal_receipt',
                          side_effect=read_receipt), \
             patch.object(review_dispatch, 'mark_refusal_rerun',
                          side_effect=mark_rerun):
            result = task_advance.advance(task_id=TASK, store=store, pr_number=17,
                                          github_get=github_get,
                                          dispatch_review_call=record_dispatch)
        return result, dispatched, reads

    def test_decide_offers_one_redispatch_then_stops(self):
        one = base_record(review_dispatch_claim=[unusable_claim()])
        self.assertEqual(task_advance.decide(one, d6(), PR, {}), 'REVIEW_REDISPATCH')
        two = base_record(review_dispatch_claim=[
            unusable_claim(1, 'VERDICT_NOT_JSON'), unusable_claim(2)])
        self.assertEqual(task_advance.decide(two, d6(), PR, {}), 'REVIEW_UNUSABLE_STOPPED')
        merged = dict(PR, merged=True)
        self.assertEqual(task_advance.decide(one, d6(), merged, {}), 'PR_MERGED_NO_REVIEW')

    def test_unusable_run_with_no_posted_verdict_redispatches_once_on_same_head(self):
        store = ClaimStore(base_record(review_dispatch_claim=[unusable_claim()]))
        result, dispatched, reads = self._advance(store)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['codes'], ['REVIEW_REDISPATCHED', 'NO_FINAL_MESSAGE'])
        self.assertEqual(len(dispatched), 1)
        self.assertEqual((dispatched[0]['pr_number'], dispatched[0]['version']), (17, 2))
        self.assertIn('issues/17/comments?per_page=100', reads)

    def test_redispatch_version_is_new_across_all_claims(self):
        older = dict(unusable_claim(1, None, head='b' * 40), state='COMPLETED')
        store = ClaimStore(base_record(review_dispatch_claim=[older, unusable_claim(2)]))
        result, dispatched, _ = self._advance(store)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(dispatched[0]['version'], 3)

    def test_other_version_comment_does_not_block_redispatch(self):
        store = ClaimStore(base_record(review_dispatch_claim=[unusable_claim()]))
        other = {'body': f'Verdict: FAIL | Version: v7 | HEAD: {HEAD}'}
        result, dispatched, _ = self._advance(store, comments=[other])
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatched), 1)

    def test_possible_post_keeps_outcome_unknown_and_refuses(self):
        cases = {
            'verdict comment': [{'body': '\n'.join((MARKER, STATUS, BINDING))}],
            'binding line only': [{'body': BINDING}],
            'unreadable body': [{'body': None}],
            'full page': [{'body': 'unrelated'}] * 100,
            'read failed': None,
        }
        for name, comments in cases.items():
            with self.subTest(case=name):
                store = ClaimStore(base_record(review_dispatch_claim=[unusable_claim()]))
                result, dispatched, _ = self._advance(store, comments=comments)
                self.assertEqual(dispatched, [])
                self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
                self.assertEqual(result['codes'],
                                 ['REVIEW_OUTCOME_UNKNOWN', 'NO_FINAL_MESSAGE'])

    def test_unknown_without_fixed_reason_refuses_without_reading_comments(self):
        for reason in (None, MODEL_TEXT):
            with self.subTest(reason=reason):
                store = ClaimStore(base_record(
                    review_dispatch_claim=[unusable_claim(reason=reason)]))
                result, dispatched, reads = self._advance(store)
                self.assertEqual(dispatched, [])
                self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
                self.assertEqual(result['codes'], ['REVIEW_OUTCOME_UNKNOWN'])
                self.assertFalse(any(path.startswith('issues/') for path in reads))

    def test_merged_pr_never_redispatches(self):
        store = ClaimStore(base_record(review_dispatch_claim=[unusable_claim()]))
        result, dispatched, _ = self._advance(store, pr=dict(PR, merged=True))
        self.assertEqual(dispatched, [])
        self.assertEqual(result['step'], 'PR_MERGED_NO_REVIEW')

    def test_second_unusable_run_stops_with_named_code_and_no_third_run(self):
        store = ClaimStore(base_record(review_dispatch_claim=[unusable_claim()]))

        def unusable_again(**kwargs):
            store.record = dict(store.record, review_dispatch_claim=(
                store.record['review_dispatch_claim'] +
                [unusable_claim(kwargs['version'], 'VERDICT_NOT_JSON')]))
            review_dispatch._refuse('REVIEW_NOT_POSTED', reason='VERDICT_NOT_JSON')

        first, dispatched, _ = self._advance(store, dispatch=unusable_again)
        self.assertEqual(first['step'], 'DISPATCH_REVIEW')
        self.assertEqual(first['codes'], ['REVIEW_REDISPATCHED', 'NO_FINAL_MESSAGE',
                                          'REVIEW_NOT_POSTED', 'VERDICT_NOT_JSON'])
        self.assertEqual(len(dispatched), 1)
        second, again, reads = self._advance(store, dispatch=unusable_again)
        self.assertEqual(again, [])
        self.assertEqual(second['step'], 'REVIEW_UNUSABLE_STOPPED')
        self.assertEqual(second['next'], 'REVIEW_UNUSABLE_STOPPED')
        self.assertEqual(second['codes'], ['REVIEW_UNUSABLE_STOPPED',
                                           task_advance.REVIEW_RERUN_ALREADY_DONE,
                                           'VERDICT_NOT_JSON'])
        self.assertFalse(any(path.startswith('issues/') for path in reads))


class CreatedPrPublicationTests(_FormalReviewRequiredCase):
    """#1139: only a verified PR this publish created may be closed."""

    REPO, BRANCH, STALE = 'owner/repo', 'feature/task', 'b' * 40
    TITLE, BODY = 'Task summary', 'Task body'
    URL = 'https://github.com/owner/repo/pull/41'
    FIELDS = {'task_id', 'repository', 'branch', 'pr', 'creation_url', 'expected_head',
              'observed_head', 'recheck', 'close_attempted', 'record_comment',
              'outcome', 'next_action'}

    def setUp(self):
        pause = patch.object(task_advance, '_publish_pause')
        pause.start()
        self.addCleanup(pause.stop)

    def view(self, **changes):
        view = {'number': 41, 'url': self.URL, 'headRefName': self.BRANCH,
                'headRefOid': self.STALE, 'isCrossRepository': False, 'state': 'OPEN',
                'author': {'login': 'ai-bot'}, 'title': self.TITLE, 'body': self.BODY}
        view.update(changes)
        return view

    def publish(self, *, before=(), listing=None, create_out=URL + '\n', create_code=0,
                view=None, view_code=0, repo=REPO, login='ai-bot', close_code=0,
                comment_code=0):
        calls, lists = [], [0]
        listing = [{'number': 41, 'headRefOid': self.STALE}] if listing is None else listing

        def reply(args, text='', code=0):
            return subprocess.CompletedProcess(['gh', *args], code, text.encode(), b'')

        def gh(_root, args):
            args = list(args)
            calls.append(args)
            if args[:2] == ['pr', 'list']:
                lists[0] += 1
                value = list(before) if lists[0] == 1 else listing
                return reply(args, value if type(value) is str else json.dumps(value))
            if args[:2] == ['pr', 'create']:
                return reply(args, create_out, create_code)
            if args[:2] == ['pr', 'view']:
                value = self.view() if view is None else view
                return reply(args, json.dumps(value), view_code)
            if args[:2] == ['repo', 'view']:
                return reply(args, json.dumps({'nameWithOwner': repo}))
            if args[:2] == ['api', 'user']:
                return reply(args, json.dumps({'login': login}))
            if args[:2] == ['pr', 'close']:
                return reply(args, '', close_code)
            if args[:2] == ['pr', 'comment']:
                return reply(args, '', comment_code)
            raise AssertionError(f'unexpected gh call: {args}')

        try:
            return task_advance._publish_pr(gh, '/d6', self.BRANCH, '1' * 32, HEAD,
                                            self.TITLE, self.BODY), None, calls
        except task_advance._PublishRefusal as exc:
            return None, exc, calls

    @staticmethod
    def sent(calls, verb):
        return [args for args in calls if args[:2] == ['pr', verb]]

    def test_unverified_or_foreign_pr_is_never_closed(self):
        cases = (
            ('another Task PR', {'view': self.view(title='Other task', body='Other body')},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:title', 41),
            ('another Task body', {'view': self.view(body='Other body')},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:body', 41),
            ('another call PR in listing and view',
             {'listing': [{'number': 40, 'headRefOid': HEAD}], 'view': self.view(number=40)},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:number', 41),
            ('another user PR', {'login': 'someone-else'},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:author', 41),
            ('no author', {'view': self.view(author=None)},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:author', 41),
            ('another repository', {'repo': 'other/repo'},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:nameWithOwner', 41),
            ('url in another repository',
             {'view': self.view(url='https://github.com/other/repo/pull/41')},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:url', 41),
            ('another branch', {'view': self.view(headRefName='other/branch')},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:headRefName', 41),
            ('cross-repository PR', {'view': self.view(isCrossRepository=True)},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:isCrossRepository', 41),
            ('closed PR', {'view': self.view(state='CLOSED')},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:state', 41),
            ('unreadable head', {'view': self.view(headRefOid='zz')},
             'PUBLISH_MOVED_PR_OPEN', 'FAIL:headRefOid', 41),
            ('failed view', {'view_code': 1}, 'PUBLISH_MOVED_PR_OPEN', 'FAIL:view', 41),
            ('malformed view', {'view': []}, 'PUBLISH_MOVED_PR_OPEN', 'FAIL:view', 41),
            ('failed list after create', {'listing': 'not json'},
             'PUBLISH_GITHUB_FAILED', 'FAIL:list', 41),
            ('create without URL', {'create_out': ''},
             'PUBLISH_GITHUB_FAILED', 'FAIL:creation_url', None),
            ('create with a non-URL last line', {'create_out': self.URL + '\nWarning: x\n'},
             'PUBLISH_GITHUB_FAILED', 'FAIL:creation_url', None),
        )
        for label, kwargs, code, recheck, number in cases:
            with self.subTest(label):
                value, exc, calls = self.publish(**kwargs)
                self.assertIsNone(value)
                self.assertEqual(exc.code, code)
                self.assertEqual(self.sent(calls, 'close'), [])
                self.assertEqual(self.sent(calls, 'comment'), [])
                operation = exc.operation
                self.assertEqual(set(operation), self.FIELDS)
                self.assertEqual((operation['recheck'], operation['pr'],
                                  operation['close_attempted'], operation['record_comment']),
                                 (recheck, number, False, 'NOT_POSTED'))
                self.assertNotEqual(operation['outcome'], 'CLOSED')
                if number is None:
                    self.assertEqual(self.sent(calls, 'view'), [])

    def test_verified_created_pr_closes_once_with_exact_args_then_records(self):
        for label, close_code, comment_code, code, outcome, comment in (
                ('closed', 0, 0, 'PUBLISH_HEAD_MOVED', 'CLOSED', 'POSTED'),
                ('close failed', 1, 0, 'PUBLISH_MOVED_PR_OPEN', 'CLOSE_FAILED_LEFT_OPEN', 'POSTED'),
                ('record comment failed', 0, 1, 'PUBLISH_HEAD_MOVED', 'CLOSED', 'FAILED')):
            with self.subTest(label):
                value, exc, calls = self.publish(close_code=close_code,
                                                 comment_code=comment_code)
                self.assertIsNone(value)
                self.assertEqual(exc.code, code)
                self.assertEqual(self.sent(calls, 'close'),
                                 [['pr', 'close', '41', '--repo', self.REPO]])
                self.assertTrue(all('--delete-branch' not in args for args in calls))
                self.assertFalse(any(args[0] in ('branch', 'push', 'api') and
                                     args[:2] != ['api', 'user'] for args in calls))
                comments = self.sent(calls, 'comment')
                self.assertEqual(len(comments), 1)
                self.assertEqual(comments[0][:5], ['pr', 'comment', '41', '--repo', self.REPO])
                self.assertEqual(comments[0][5], '--body')
                self.assertGreater(calls.index(comments[0]), calls.index(self.sent(calls, 'close')[0]))
                marker, record = comments[0][6].split('\n', 1)
                self.assertEqual(marker, task_advance._ACTIVITY_MARKER)
                self.assertEqual(json.loads(record)['outcome'], outcome)
                operation = exc.operation
                self.assertEqual(operation, {
                    'task_id': '1' * 32, 'repository': self.REPO, 'branch': self.BRANCH,
                    'pr': 41, 'creation_url': self.URL, 'expected_head': HEAD,
                    'observed_head': self.STALE, 'recheck': 'PASS', 'close_attempted': True,
                    'record_comment': comment, 'outcome': outcome,
                    'next_action': operation['next_action']})
                self.assertIsInstance(operation['next_action'], str)

    def test_matching_created_pr_is_returned_and_nothing_is_closed(self):
        cases = (
            ('listing matches', {'listing': [{'number': 41, 'headRefOid': HEAD}]}, True),
            ('listing matches without URL',
             {'create_out': '', 'listing': [{'number': 41, 'headRefOid': HEAD}]}, True),
            ('other PR listed first',
             {'listing': [{'number': 40, 'headRefOid': HEAD},
                          {'number': 41, 'headRefOid': HEAD}]}, True),
            ('view head caught up',
             {'listing': [{'number': 40, 'headRefOid': HEAD}],
              'view': self.view(headRefOid=HEAD)}, False),
        )
        for label, kwargs, listed in cases:
            with self.subTest(label):
                value, exc, calls = self.publish(**kwargs)
                self.assertIsNone(exc)
                self.assertEqual(value, 41)
                self.assertEqual(self.sent(calls, 'close'), [])
                self.assertEqual(self.sent(calls, 'view') == [], listed)

    def test_existing_pr_or_failed_create_keeps_todays_refusal(self):
        for label, kwargs in (
                ('PR open before this call', {'before': [{'number': 41, 'headRefOid': self.STALE}]}),
                ('failed create', {'create_code': 1})):
            with self.subTest(label):
                value, exc, calls = self.publish(**kwargs)
                self.assertIsNone(value)
                self.assertEqual(exc.code, 'PUBLISH_GITHUB_FAILED')
                self.assertIsNone(exc.operation)
                self.assertEqual(self.sent(calls, 'close'), [])
                self.assertEqual(self.sent(calls, 'view'), [])
        _, _, calls = self.publish(before=[{'number': 41, 'headRefOid': self.STALE}])
        self.assertEqual(self.sent(calls, 'create'), [])

    def test_refusal_result_carries_and_saves_the_operation(self):
        operation = dict.fromkeys(self.FIELDS)
        operation.update(pr=41, recheck='FAIL:state', close_attempted=False)
        class Store:
            def __init__(self, fail=False):
                self.fail, self.saved = fail, []
            def record_publish_operation(self, task_id, item):
                if self.fail:
                    raise RuntimeError('busy')
                self.saved.append((task_id, item))
        store = Store()
        plain = task_advance._publish_refusal_result(
            store, 't', task_advance._PublishRefusal('PUBLISH_GITHUB_FAILED'))
        self.assertEqual(plain, {'task_id': 't', 'codes': ['PUBLISH_GITHUB_FAILED']})
        self.assertEqual(store.saved, [])
        result = task_advance._publish_refusal_result(
            store, 't', task_advance._PublishRefusal('PUBLISH_MOVED_PR_OPEN', operation))
        self.assertEqual(result['codes'], ['PUBLISH_MOVED_PR_OPEN'])
        self.assertEqual(result['publish_operation'], operation)
        self.assertEqual(result['open_pr']['number'], 41)
        self.assertNotIn('pr', result)
        self.assertEqual(store.saved, [('t', operation)])
        failed = task_advance._publish_refusal_result(
            Store(fail=True), 't', task_advance._PublishRefusal('PUBLISH_HEAD_MOVED', operation))
        self.assertEqual(failed['codes'], ['PUBLISH_HEAD_MOVED', 'PUBLISH_OPERATION_RECORD_FAILED'])
        self.assertEqual(failed['publish_operation'], operation)
        self.assertNotIn('open_pr', failed)


class MergeNewerClaimVetoTests(_FormalReviewRequiredCase):
    """#1139: any newer claim on the same PR and head vetoes an older PASS."""

    @staticmethod
    def claim(version, state='COMPLETED', verdict='PASS', head=HEAD, pr=17):
        claim = {'pr': pr, 'head_sha': head, 'version': version, 'state': state}
        if verdict is not None:
            claim['review_result'] = {'verdict': verdict}
        return claim

    @staticmethod
    def event(version, outcome='REVIEW_PASS', head=HEAD):
        return {'source': 'REVIEWER', 'source_sha': head, 'version': version,
                'outcome': outcome}

    def decide(self, claims, events):
        return task_advance._merge_pass_claim(
            {'review_dispatch_claim': claims}, 17, HEAD, events)

    def test_newer_claim_in_any_state_or_bad_version_refuses(self):
        cases = [(f'newer {state} without event', [self.claim(1), self.claim(2, state, None)],
                  [self.event(1)]) for state in
                 ('CLAIMED', 'RUNNING', 'UNKNOWN', 'DISPATCHED', 'COMPLETED')]
        cases += [
            ('newer claim with FAIL event',
             [self.claim(1), self.claim(2, verdict='FIX')],
             [self.event(1), self.event(2, 'REVIEW_FAIL')]),
            ('newer CLAIMED with FAIL event',
             [self.claim(1), self.claim(2, 'CLAIMED', None)],
             [self.event(1), self.event(2, 'REVIEW_FAIL')]),
        ]
        cases += [(f'version {version!r}', [self.claim(1), self.claim(version, 'CLAIMED', None)],
                   [self.event(1)]) for version in (None, '2', 2.0, True)]
        cases.append(('missing version', [self.claim(1), {'pr': 17, 'head_sha': HEAD,
                                                          'state': 'CLAIMED'}], [self.event(1)]))
        for label, claims, events in cases:
            with self.subTest(label):
                self.assertEqual(self.decide(claims, events), 'MERGE_NEWER_REVIEW_EXISTS')

    def test_highest_pass_merges_and_other_heads_do_not_veto(self):
        cases = (
            ('single PASS', [self.claim(1)], [self.event(1)], 1),
            ('FAIL v1 then PASS v2', [self.claim(1, verdict='FIX'), self.claim(2)],
             [self.event(1, 'REVIEW_FAIL'), self.event(2)], 2),
            ('newer claim on another head', [self.claim(1), self.claim(2, 'CLAIMED', None,
                                                                    head='b' * 40)],
             [self.event(1)], 1),
            ('newer claim on another PR', [self.claim(1), self.claim(2, 'CLAIMED', None, pr=18)],
             [self.event(1)], 1),
            ('bad version on another head', [self.claim(1), self.claim('x', head='b' * 40)],
             [self.event(1)], 1),
            ('older claim in any state', [self.claim(0, 'UNKNOWN', None), self.claim(1)],
             [self.event(1)], 1),
            ('no PASS claim', [self.claim(1, verdict='FIX')], [self.event(1, 'REVIEW_FAIL')],
             'MERGE_REVIEW_NOT_PASS'),
            ('no PASS with newer claim', [self.claim(1, verdict='FIX'),
                                          self.claim(2, 'CLAIMED', None)],
             [self.event(1, 'REVIEW_FAIL')], 'MERGE_REVIEW_NOT_PASS'),
        )
        for label, claims, events, expected in cases:
            with self.subTest(label):
                self.assertEqual(self.decide(claims, events), expected)

    def test_merge_once_refusal_sends_no_claim_and_no_merge(self):
        class Store:
            def __init__(self):
                self.attempts = []
            def compare_and_update(self, _task_id, *, expected, merge_attempt):
                self.attempts.append(merge_attempt)
        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
              'mergeable': True, 'labels': [{'name': 'mac-ci'}], 'body': ''}
        github_get = with_current_main(lambda path: (
            {'total_count': 2, 'check_runs': [
                {'head_sha': HEAD, 'name': name, 'status': 'completed', 'conclusion': 'success'}
                for name in ('check (Linux 3.14)', 'check (macOS 3.13)')]}
            if path.startswith('commits/') else
            [{'filename': 'src/module.py'}] if path.endswith('/files?per_page=100') else
            [] if path.endswith('/comments?per_page=100') else pr))
        for label, newer in (('newer CLAIMED', self.claim(2, 'CLAIMED', None)),
                             ('non-integer version', self.claim('2', 'RUNNING', None))):
            with self.subTest(label):
                store, calls = Store(), []
                record = {'task_id': '1' * 32, 'record_sha256': 'r' * 64,
                          'review_dispatch_claim': [self.claim(1), newer]}
                result = task_advance._merge_once(store=store, record=record, number=17,
                    head=HEAD, pr=pr, events=[self.event(1)], github_get=github_get,
                    gh_runner=lambda _root, args: calls.append(args), root='/repo')
                self.assertEqual(result['codes'], ['MERGE_NEWER_REVIEW_EXISTS'])
                self.assertEqual(store.attempts, [])
                self.assertEqual(calls, [])


class ScriptsOnlyCiTests(_FormalReviewRequiredCase):
    """#1208: a scripts/-only PR requires Linux CI and macOS CI like any code PR."""

    PR = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'mergeable': True}

    @staticmethod
    def reader(paths, names, conclusion='success'):
        runs = [{'id': index + 1, 'head_sha': HEAD, 'name': name, 'status': 'completed',
                 'conclusion': conclusion} for index, name in enumerate(names)]
        def get(path):
            if path.startswith('commits/'):
                return {'total_count': len(runs), 'check_runs': runs}
            if path.endswith('/files?per_page=100'):
                return [{'filename': item} for item in paths]
            raise AssertionError(path)
        return get

    def test_merge_and_review_ci_rules_by_changed_paths(self):
        scripts = ['scripts/llmtool_monitor.py', 'scripts/tool.sh']
        code_checks = ['check (Linux 3.14)', 'check (macOS 3.13)']
        cases = (
            ('scripts only with Linux and macOS', scripts, code_checks, 'success',
             None, (None, None)),
            ('scripts only without checks', scripts, [], 'success',
             'MERGE_CHECKS_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')),
            ('scripts only with Linux only', scripts, ['check (Linux 3.14)'], 'success',
             'MERGE_REQUIRED_CHECK_MISSING', (None, None)),
            ('scripts only with macOS only', scripts, ['check (macOS 3.13)'], 'success',
             'MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')),
            ('scripts only with skipped checks', scripts, code_checks, 'skipped',
             'MERGE_REQUIRED_CHECK_SKIPPED', ('CI_FAILED', 'LINUX_CI_FAILED')),
            ('one other path', scripts + ['src/module.py'], ['check (macOS 3.13)'], 'success',
             'MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')),
            ('docs only', ['docs/guide.md'], ['check (macOS 3.13)'], 'success',
             'MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')),
        )
        for label, paths, names, conclusion, merge_code, review in cases:
            with self.subTest(label):
                get = self.reader(paths, names, conclusion)
                self.assertEqual(task_advance._merge_checks({}, 17, HEAD, self.PR, get),
                                 merge_code)
                self.assertEqual(task_advance._review_ci_gate(17, HEAD, get), review)

    def test_review_of_scripts_only_pr_waits_for_exact_head_linux_check(self):
        scripts = ['scripts/llmtool_monitor.py', 'scripts/tool.sh']
        get_waiting = self.reader(scripts, ['check (macOS 3.13)'], 'success')
        self.assertEqual(task_advance._review_ci_gate(17, HEAD, get_waiting),
                         ('WAITING_CI', 'LINUX_CI_PENDING'))
        get_ready = self.reader(scripts, ['check (Linux 3.14)'], 'success')
        self.assertEqual(task_advance._review_ci_gate(17, HEAD, get_ready),
                         (None, None))


class PrFilesPaginationAndAiLoopTests(_FormalReviewRequiredCase):
    """#1502 WP-G: every page of PR files is read; an ai-loop-only PR needs the ai-loop check."""

    PR = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'mergeable': True}
    LINUX = 'check (Linux 3.14)'
    MAC = 'check (macOS 3.13)'
    AI_LOOP = 'ai-loop helper tests (Python 3.14)'
    FIRST_PAGE = 'pulls/17/files?per_page=100'

    @classmethod
    def reader(cls, entries, names, *, conclusion='success', bad_page=None, reads=None):
        """Fake GitHub: check runs plus PR files served 100 per page."""
        runs = [check_run(index + 1, name=name, conclusion=conclusion)
                for index, name in enumerate(names)]
        files = [{'filename': item} if type(item) is str else item for item in entries]

        def get(path):
            if reads is not None:
                reads.append(path)
            if path.startswith('commits/'):
                return {'total_count': len(runs), 'check_runs': runs}
            if path == cls.FIRST_PAGE:
                page = 1
            elif path.startswith(cls.FIRST_PAGE + '&page='):
                page = int(path[len(cls.FIRST_PAGE + '&page='):])
            else:
                raise AssertionError(path)
            if page == bad_page:
                if bad_page == 2:
                    raise RuntimeError('page read failed')
                return {'message': 'not a list'}
            return files[(page - 1) * 100:page * 100]
        return get

    def gates(self, entries, names, **kwargs):
        get = self.reader(entries, names, **kwargs)
        return (task_advance._merge_checks({}, 17, HEAD, self.PR, get),
                task_advance._review_ci_gate(17, HEAD, get))

    @staticmethod
    def code_paths(count):
        return [f'src/module_{index}.py' for index in range(count)]

    def test_99_100_and_250_files_are_read_in_full(self):
        for count, pages in ((99, 1), (100, 2), (250, 3)):
            with self.subTest(count=count):
                reads = []
                get = self.reader(self.code_paths(count), [self.LINUX], reads=reads)
                self.assertIsNone(task_advance._merge_checks({}, 17, HEAD, self.PR, get))
                self.assertEqual(task_advance._review_ci_gate(17, HEAD, get), (None, None))
                file_reads = [path for path in reads if path.startswith('pulls/')]
                expected = [self.FIRST_PAGE] + [f'{self.FIRST_PAGE}&page={page}'
                                                for page in range(2, pages + 1)]
                self.assertEqual(file_reads, expected * 2)

    def test_paths_after_page_one_decide_the_required_checks(self):
        # 100 docs files then 150 code files: only the later pages make it a code PR.
        entries = [f'docs/page_{index}.md' for index in range(100)] + self.code_paths(150)
        self.assertEqual(self.gates(entries, ['check (docs)']),
                         ('MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')))
        self.assertEqual(self.gates(entries, ['check (docs)', self.LINUX]),
                         (None, (None, None)))
        # A TUI file on page 2 still needs Owner acceptance.
        tui = self.code_paths(110)
        tui[105] = 'tools/llmtool/llmtool/tui_view.py'
        self.assertEqual(self.gates(tui, [self.LINUX, self.MAC])[0],
                         'MERGE_OWNER_ACCEPTANCE_MANUAL')

    def test_page_read_error_or_malformed_page_fails_closed(self):
        for bad_page in (2, 3):
            with self.subTest(bad_page=bad_page):
                self.assertEqual(
                    self.gates(self.code_paths(250), [self.LINUX], bad_page=bad_page),
                    ('MERGE_CHECKS_UNAVAILABLE', ('WAITING_CI', 'LINUX_CI_UNAVAILABLE')))

    def test_more_files_than_github_lists_stops_after_30_reads(self):
        reads = []
        get = self.reader(self.code_paths(3000), [self.LINUX], reads=reads)
        self.assertEqual(task_advance._pr_files(17, get),
                         (None, task_advance.PR_FILES_TOO_MANY))
        self.assertEqual(len(reads), 30)
        self.assertEqual(reads[-1], f'{self.FIRST_PAGE}&page=30')
        self.assertEqual(task_advance._merge_checks({}, 17, HEAD, self.PR, get),
                         'MERGE_PR_FILES_TOO_MANY')
        self.assertEqual(task_advance._review_ci_gate(17, HEAD, get),
                         ('STOPPED', 'PR_FILES_TOO_MANY'))

    def test_advance_stops_without_review_when_files_are_too_many(self):
        with patch.object(task_advance, '_pr_files',
                          return_value=(None, task_advance.PR_FILES_TOO_MANY)):
            result, dispatched, _calls, repaired, _gh = advance_with_ci_repair(
                ({'total_count': 1, 'check_runs': [check_run()]}, []))
        self.assertEqual((result['step'], result['codes']), ('STOPPED', ['PR_FILES_TOO_MANY']))
        self.assertEqual((dispatched, repaired), ([], []))

    def test_ai_loop_only_pr_requires_only_the_ai_loop_check(self):
        ai_loop = ['tools/ai-loop/loop.py', 'tools/ai-loop/test_loop.py']
        cases = (
            ('ai-loop check passed', [self.AI_LOOP], 'success', (None, (None, None))),
            ('no checks yet', [], 'success',
             ('MERGE_CHECKS_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING'))),
            ('only the classify job', ['classify changed paths'], 'success',
             ('MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING'))),
            ('ai-loop check failed', [self.AI_LOOP], 'failure',
             ('MERGE_CHECKS_NOT_GREEN', ('CI_FAILED', 'LINUX_CI_FAILED'))),
            ('ai-loop check skipped', [self.AI_LOOP], 'skipped',
             ('MERGE_REQUIRED_CHECK_SKIPPED', ('CI_FAILED', 'LINUX_CI_FAILED'))),
        )
        for label, names, conclusion, expected in cases:
            with self.subTest(label):
                self.assertEqual(self.gates(ai_loop, names, conclusion=conclusion), expected)

    def test_mixed_and_code_prs_still_require_linux(self):
        mixed = ['tools/ai-loop/loop.py', 'src/module.py']
        moved_in = [{'filename': 'tools/ai-loop/loop.py', 'previous_filename': 'src/loop.py'}]
        for label, entries in (('mixed', mixed), ('code', ['src/module.py']),
                               ('rename into ai-loop', moved_in)):
            with self.subTest(label):
                self.assertEqual(
                    self.gates(entries, [self.AI_LOOP]),
                    ('MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')))
                self.assertEqual(self.gates(entries, [self.AI_LOOP, self.LINUX]),
                                 (None, (None, None)))

    def test_rename_source_counts_in_every_change_class(self):
        # CI diffs with --no-renames, so both sides of a rename are classified
        # and the workflow's flags are the union of both: every enabled flag
        # adds its own check (sec v93).
        docs = ['check (docs)']
        docs_and_ai_loop = ['check (docs)', self.AI_LOOP]
        code_and_docs = [self.LINUX, 'check (docs)']
        code_and_ai_loop = [self.LINUX, self.AI_LOOP]
        cases = (
            ('code to docs', 'docs/module.md', 'src/module.py', code_and_docs),
            ('ai-loop to docs', 'docs/loop.md', 'tools/ai-loop/loop.py', docs_and_ai_loop),
            ('code to ai-loop', 'tools/ai-loop/loop.py', 'src/loop.py', code_and_ai_loop),
            ('docs to code', 'src/guide.py', 'docs/guide.md', code_and_docs),
            ('docs to ai-loop', 'tools/ai-loop/loop.py', 'docs/loop.md', docs_and_ai_loop),
            ('ai-loop Markdown to docs', 'docs/README.md', 'tools/ai-loop/README.md',
             docs_and_ai_loop),
            ('ai-loop to code', 'src/loop.py', 'tools/ai-loop/loop.py', code_and_ai_loop),
            ('gateway to code', 'src/app.py', 'tools/api-agent-gateway/app.py',
             [self.LINUX, 'gateway tests (Linux 3.14)']),
            ('gateway to docs', 'docs/app.md', 'tools/api-agent-gateway/app.py',
             [self.LINUX, 'check (docs)', 'gateway tests (Linux 3.14)']),
            ('ai-loop to gateway', 'tools/api-agent-gateway/loop.py', 'tools/ai-loop/loop.py',
             [self.LINUX, 'gateway tests (Linux 3.14)', self.AI_LOOP]),
            ('docs to docs', 'docs/new.md', 'docs/old.md', docs),
            ('ai-loop to ai-loop', 'tools/ai-loop/b.py', 'tools/ai-loop/a.py',
             [self.AI_LOOP]),
        )
        for label, new, old, expected in cases:
            with self.subTest(label):
                self.assertEqual(task_advance._required_linux_checks([new], [old]), expected)
                renamed = [{'filename': new, 'previous_filename': old}]
                alone = task_advance._required_linux_checks([new])
                if alone != expected:
                    # Only the checks the destination alone would pick: refused.
                    self.assertEqual(
                        self.gates(renamed, alone),
                        ('MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')))
                self.assertEqual(self.gates(renamed, expected), (None, (None, None)))

    def test_ai_loop_markdown_needs_docs_and_ai_loop_checks(self):
        # The workflow sets docs=true and ai_loop=true for tools/ai-loop/*.md.
        both = ['check (docs)', self.AI_LOOP]
        for label, entries in (
                ('ai-loop README', ['tools/ai-loop/README.md']),
                ('ai-loop README and helper', ['tools/ai-loop/README.md',
                                               'tools/ai-loop/loop.py']),
                ('docs and ai-loop helper', ['docs/guide.md', 'tools/ai-loop/loop.py'])):
            with self.subTest(label):
                self.assertEqual(task_advance._required_linux_checks(entries), both)
                self.assertEqual(
                    self.gates(entries, ['check (docs)']),
                    ('MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')))
                self.assertEqual(
                    self.gates(entries, [self.AI_LOOP]),
                    ('MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')))
                self.assertEqual(self.gates(entries, both), (None, (None, None)))
        self.assertEqual(task_advance._required_linux_checks(['tools/ai-loop/loop.py']),
                         [self.AI_LOOP])
        self.assertEqual(task_advance._required_linux_checks(['docs/guide.md']),
                         ['check (docs)'])
        self.assertEqual(task_advance._required_linux_checks(
            ['tools/ai-loop/README.md', 'src/module.py']),
            [self.LINUX, 'check (docs)', self.AI_LOOP])

    def test_review_needs_every_required_check(self):
        entries = ['tools/ai-loop/README.md']

        def gate(runs):
            def get(path):
                if path.startswith('commits/'):
                    return {'total_count': len(runs), 'check_runs': runs}
                if path == self.FIRST_PAGE:
                    return [{'filename': item} for item in entries]
                raise AssertionError(path)
            latest = {}
            return task_advance._review_ci_gate(17, HEAD, get, latest), latest

        docs_ok = check_run(1, name='check (docs)')
        self.assertEqual(
            gate([docs_ok, check_run(2, name=self.AI_LOOP, status='in_progress',
                                     conclusion=None)])[0],
            ('WAITING_CI', 'LINUX_CI_PENDING'))
        failed = check_run(2, name=self.AI_LOOP, conclusion='failure')
        result, latest = gate([docs_ok, failed])
        self.assertEqual(result, ('CI_FAILED', 'LINUX_CI_FAILED'))
        self.assertEqual(latest['name'], self.AI_LOOP)
        # A failure is routed even while the other required check is pending.
        result, latest = gate([failed])
        self.assertEqual(result, ('CI_FAILED', 'LINUX_CI_FAILED'))
        self.assertEqual(latest['id'], 2)
        self.assertEqual(gate([docs_ok, check_run(2, name=self.AI_LOOP)])[0], (None, None))

    def test_llmtool_code_renamed_to_docs_needs_linux_and_mac(self):
        renamed = [{'filename': 'docs/advance.md',
                    'previous_filename': 'tools/llmtool/llmtool/advance_x.py'}]
        self.assertEqual(self.gates(renamed, ['check (docs)']),
                         ('MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')))
        self.assertEqual(self.gates(renamed, ['check (docs)', self.LINUX])[0],
                         'MERGE_REQUIRED_CHECK_MISSING')
        self.assertEqual(self.gates(renamed, ['check (docs)', self.LINUX, self.MAC]),
                         (None, (None, None)))


class RequiredLinuxChecksUnionTests(_FormalReviewRequiredCase):
    """#1502 WP-G2 sec v93: the gates require every check the CI flags enable."""

    PR = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'mergeable': True}
    FIRST_PAGE = 'pulls/17/files?per_page=100'
    LINUX = 'check (Linux 3.14)'
    DOCS = 'check (docs)'
    GATEWAY = 'gateway tests (Linux 3.14)'
    AI_LOOP = 'ai-loop helper tests (Python 3.14)'
    ORDER = (LINUX, DOCS, GATEWAY, AI_LOOP)
    CODE_PATH = 'src/module.py'
    DOCS_PATH = 'docs/guide.md'
    GATEWAY_PATH = 'tools/api-agent-gateway/app.py'
    AI_LOOP_PATH = 'tools/ai-loop/loop.py'
    CANONICAL = Path(__file__).resolve().parents[1] / 'scripts' / 'ci_path_classes.py'
    CASES = (
        ('code', [CODE_PATH], [LINUX]),
        ('docs', [DOCS_PATH], [DOCS]),
        ('gateway', [GATEWAY_PATH], [LINUX, GATEWAY]),
        ('gateway Markdown', ['tools/api-agent-gateway/README.md'], [LINUX, DOCS, GATEWAY]),
        ('ai-loop', [AI_LOOP_PATH], [AI_LOOP]),
        ('code + docs', [CODE_PATH, DOCS_PATH], [LINUX, DOCS]),
        ('code + gateway', [CODE_PATH, GATEWAY_PATH], [LINUX, GATEWAY]),
        ('code + ai-loop', [CODE_PATH, AI_LOOP_PATH], [LINUX, AI_LOOP]),
        ('docs + ai-loop', [DOCS_PATH, AI_LOOP_PATH], [DOCS, AI_LOOP]),
        ('all four', [CODE_PATH, DOCS_PATH, GATEWAY_PATH, AI_LOOP_PATH],
         [LINUX, DOCS, GATEWAY, AI_LOOP]),
    )

    @classmethod
    def canonical(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location('ci_path_classes_parity', cls.CANONICAL)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def make_run(run_id, name, *, head=HEAD, status='completed', conclusion='success'):
        return {'id': run_id, 'head_sha': head, 'name': name, 'status': status,
                'conclusion': conclusion}

    def gates(self, entries, runs):
        files = [{'filename': item} if type(item) is str else item for item in entries]

        def get(path):
            if path.startswith('commits/'):
                return {'total_count': len(runs), 'check_runs': runs}
            if path == self.FIRST_PAGE:
                return files
            raise AssertionError(path)
        return (task_advance._merge_checks({}, 17, HEAD, self.PR, get),
                task_advance._review_ci_gate(17, HEAD, get))

    def test_required_set_is_the_union_of_enabled_flags(self):
        for label, paths, expected in self.CASES:
            with self.subTest(label):
                self.assertEqual(task_advance._required_linux_checks(paths), expected)

    def test_rename_source_flags_join_the_union(self):
        cases = (
            ('code renamed to docs', self.DOCS_PATH, self.CODE_PATH, [self.LINUX, self.DOCS]),
            ('gateway renamed to ai-loop', self.AI_LOOP_PATH, self.GATEWAY_PATH,
             [self.LINUX, self.GATEWAY, self.AI_LOOP]),
            ('ai-loop renamed to docs', self.DOCS_PATH, self.AI_LOOP_PATH,
             [self.DOCS, self.AI_LOOP]),
        )
        for label, new, old, expected in cases:
            with self.subTest(label):
                self.assertEqual(task_advance._required_linux_checks([new], [old]), expected)
                renamed = [{'filename': new, 'previous_filename': old}]
                runs = [self.make_run(index + 1, name) for index, name in enumerate(expected)]
                self.assertEqual(self.gates(renamed, runs), (None, (None, None)))
                self.assertEqual(
                    self.gates(renamed, runs[:-1]),
                    ('MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')))

    def test_parity_with_the_canonical_classifier(self):
        canonical = self.canonical()
        samples = ['src/module.py', 'docs/guide.md', 'README.md', 'tools/llmtool/README.md',
                   'tools/llmtool/llmtool/deep/z.md', 'tools/llmtool/llmtool/x.py',
                   'tools/api-agent-gateway/app.py', 'tools/api-agent-gateway/README.md',
                   'tools/ai-loop/loop.py', 'tools/ai-loop/README.md',
                   '.github/workflows/llmtool-linux-ci.yml', '.claude/skills/x/SKILL.md',
                   '.claude/skills/x/tool.py', '.claude/skills/x/data.json', 'scripts/tool.sh']
        sets = [[path] for path in samples] + [
            [first, second] for index, first in enumerate(samples)
            for second in samples[index + 1:]]
        for paths in sets:
            with self.subTest(paths=paths):
                data = b''.join(path.encode() + b'\0' for path in paths)
                flags = canonical.linux_flags(data)
                expected = [name for flag, name in zip(flags, self.ORDER) if flag]
                self.assertEqual(task_advance._required_linux_checks(paths), expected)
                # Rename sources are classified like changed paths.
                self.assertEqual(task_advance._required_linux_checks(paths[:1], paths[1:]),
                                 expected)

    def test_flags_come_from_the_canonical_classifier_file(self):
        module = task_advance._ci_path_classes()
        self.assertEqual(Path(module.__file__).resolve(), self.CANONICAL)

        class Fake:
            calls = []

            @classmethod
            def linux_flags(cls, data):
                cls.calls.append(data)
                return (False, False, True, True)

        with patch.object(task_advance, '_ci_path_classes', return_value=Fake):
            self.assertEqual(task_advance._required_linux_checks(['a.py'], ['b.py']),
                             [self.GATEWAY, self.AI_LOOP])
        self.assertEqual(Fake.calls, [b'a.py\0b.py\0'])

    def test_unclassifiable_paths_fail_closed(self):
        runs = [self.make_run(1, self.LINUX)]
        unavailable = ('MERGE_CHECKS_UNAVAILABLE', ('WAITING_CI', 'LINUX_CI_UNAVAILABLE'))
        with patch.object(task_advance, '_ci_path_classes', side_effect=ImportError('gone')):
            self.assertIsNone(task_advance._required_linux_checks([self.CODE_PATH]))
            self.assertEqual(self.gates([self.CODE_PATH], runs), unavailable)
        for flags in ((True, False, False), (False, False, False, False), None):
            with self.subTest(flags=flags):
                class Fake:
                    @staticmethod
                    def linux_flags(_data, flags=flags):
                        return flags
                with patch.object(task_advance, '_ci_path_classes', return_value=Fake):
                    self.assertEqual(self.gates([self.CODE_PATH], runs), unavailable)
        self.assertEqual(self.gates(['src/a\0b.py'], runs), unavailable)

    def test_all_required_checks_green_passes_both_gates(self):
        for label, paths, expected in self.CASES:
            with self.subTest(label):
                runs = [self.make_run(index + 1, name) for index, name in enumerate(expected)]
                self.assertEqual(self.gates(paths, runs), (None, (None, None)))

    def test_any_dropped_or_unhealthy_required_check_blocks_both_gates(self):
        # Each required check in turn is missing, pending, skipped, failed or
        # only present for a stale head while every other required check passed.
        states = (
            ('missing', None,
             ('MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING'))),
            ('pending', {'status': 'in_progress', 'conclusion': None},
             ('MERGE_CHECKS_NOT_GREEN', ('WAITING_CI', 'LINUX_CI_PENDING'))),
            ('skipped', {'conclusion': 'skipped'},
             ('MERGE_REQUIRED_CHECK_SKIPPED', ('CI_FAILED', 'LINUX_CI_FAILED'))),
            ('failed', {'conclusion': 'failure'},
             ('MERGE_CHECKS_NOT_GREEN', ('CI_FAILED', 'LINUX_CI_FAILED'))),
            ('stale head', {'head': 'b' * 40},
             ('MERGE_CHECKS_NOT_GREEN', ('WAITING_CI', 'LINUX_CI_PENDING'))),
        )
        for label, paths, expected in self.CASES:
            if len(expected) < 2:
                continue
            for target in expected:
                for state, change, codes in states:
                    with self.subTest(case=label, check=target, state=state):
                        runs = []
                        for index, name in enumerate(expected):
                            if name != target:
                                runs.append(self.make_run(index + 1, name))
                            elif change is not None:
                                runs.append(self.make_run(index + 1, name, **change))
                        self.assertEqual(self.gates(paths, runs), codes)

    def test_code_check_alone_no_longer_satisfies_a_mixed_pr(self):
        # The sec v93 regression: only check (Linux 3.14) used to be required.
        for label, paths, expected in self.CASES:
            if expected[0] != self.LINUX or len(expected) < 2:
                continue
            with self.subTest(label):
                self.assertEqual(
                    self.gates(paths, [self.make_run(1, self.LINUX)]),
                    ('MERGE_REQUIRED_CHECK_MISSING', ('WAITING_CI', 'LINUX_CI_PENDING')))


class IntegrationDeltaRealGitTests(_FormalReviewRequiredCase):
    """#1139: an integration head closes only when it adds clean merges of main."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Delta Test')
        self.git('config', 'user.email', 'delta-test@example.invalid')
        self.git('config', 'commit.gpgsign', 'false')
        self.commit('base.txt', 'base')
        self.git('checkout', '-b', 'side')
        self.commit('side.txt', 'side, never on main before the merge')
        self.side = self.rev('HEAD')
        self.git('checkout', '-b', 'feature', 'main')
        self.commit('feature.txt', 'reviewed')
        self.reviewed = self.rev('HEAD')
        self.git('checkout', 'main')
        self.commit('main.txt', 'main moved')
        self.git('checkout', 'feature')

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.root, check=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True).stdout

    def rev(self, ref):
        return self.git('rev-parse', ref).strip()

    def commit(self, name, text):
        with open(os.path.join(self.root, name), 'w', encoding='utf-8') as stream:
            stream.write(text + '\n')
        self.git('add', '--', name)
        self.git('commit', '-m', text)

    def integrate(self):
        """Merge feature into main as the integration PR; return (head, merge_sha)."""
        head = self.rev('feature')
        self.git('checkout', 'main')
        self.git('merge', '--no-ff', '--no-edit', 'feature')
        merge = self.rev('HEAD')
        self.git('checkout', 'feature')
        return head, merge

    def verified(self, head, merge, runner=None):
        return task_advance._integration_delta_verified(
            self.root, self.reviewed, head, merge, 27, runner)

    def test_clean_main_merge_closes(self):
        self.git('merge', '--no-edit', 'main')
        calls = []
        def runner(root, args):
            calls.append(list(args))
            return task_advance._publish_run_git(root, args)
        self.assertTrue(self.verified(*self.integrate(), runner))
        self.assertTrue(calls)
        self.assertFalse(any(args[0] == 'fetch' for args in calls))

    def test_extra_commit_after_reviewed_head_refuses(self):
        self.git('merge', '--no-edit', 'main')
        self.commit('feature.txt', 'unreviewed developer commit')
        self.assertFalse(self.verified(*self.integrate()))

    def test_merge_with_extra_change_refuses(self):
        self.git('merge', '--no-ff', '--no-commit', 'main')
        with open(os.path.join(self.root, 'extra.txt'), 'w', encoding='utf-8') as stream:
            stream.write('hidden in the merge\n')
        self.git('add', '--', 'extra.txt')
        self.git('commit', '--no-edit')
        self.assertFalse(self.verified(*self.integrate()))

    def test_merge_of_commit_outside_the_anchor_refuses(self):
        # After the integration merge, main contains side; the anchor is the
        # merge's first parent, which does not.
        self.git('merge', '--no-edit', 'side')
        self.assertFalse(self.verified(*self.integrate()))

    def test_missing_commit_fetches_once_then_refuses(self):
        _head, merge = self.integrate()
        calls = []
        def runner(root, args):
            calls.append(list(args))
            return task_advance._publish_run_git(root, args)
        self.assertFalse(self.verified('f' * 40, merge, runner))
        self.assertEqual([args for args in calls if args[0] == 'fetch'],
                         [['fetch', '--no-auto-gc', 'origin', 'main', 'refs/pull/27/head']])

    def test_exact_reviewed_head_and_failures(self):
        def broken(_root, _args):
            raise OSError('git unavailable')
        self.assertTrue(task_advance._integration_delta_verified(
            self.root, self.reviewed, self.reviewed, 'd' * 40, 27, broken))
        self.git('merge', '--no-edit', 'main')
        head, merge = self.integrate()
        for label, args in (
                ('runner raises', (self.root, self.reviewed, head, merge, 27, broken)),
                ('bad number', (self.root, self.reviewed, head, merge, 0, None)),
                ('bad merge sha', (self.root, self.reviewed, head, 'zz', 27, None)),
                ('missing root', (os.path.join(self.root, 'absent'), self.reviewed, head,
                                  merge, 27, None))):
            with self.subTest(label):
                self.assertFalse(task_advance._integration_delta_verified(*args))
        self.assertTrue(self.verified(head, merge))

    def test_ready_for_integration_unverified_delta_does_not_close(self):
        ready = base_record(review_dispatch_claim=[{
            'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}],
            completion={'executor_task_id': 'executor-1', 'state': 'PM_EVIDENCE_READY',
                        'evidence': {'result': {'result_head': HEAD},
                                     'review_pr_ci': {'stage': 'READY'}}})
        integration = {'number': 27, 'merged': True,
                       'head': {'sha': 'c' * 40}, 'merge_commit_sha': 'd' * 40}
        saved = []
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot',
                          side_effect=lambda n, _: PR if n == 17 else integration), \
             patch.object(task_advance, '_integration_delta_verified',
                          return_value=False) as delta, \
             patch.object(task_advance, '_review_outcomes', return_value=[{
                 'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                 'outcome': 'REVIEW_PASS'}]):
            result = task_advance.advance(task_id=ready['task_id'], store=type('S', (), {
                'get': lambda self, _id: ready})(), pr_number=17, integration_pr=27,
                github_get=lambda url: {'status': 'ahead'} if url.startswith('compare/') else [],
                record_github_event_call=lambda *args: saved.append(args))
        delta.assert_called()
        self.assertNotEqual(result['step'], 'CLOSED')
        self.assertIn('INTEGRATION_DELTA_UNVERIFIED', result['codes'])
        self.assertEqual(saved, [])


class ReviewerFallbackTests(_FormalReviewRequiredCase):
    GEMINI = {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'agy',
              'model': 'gemini-3.8-flash-medium'}
    CLAUDE = {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'claude',
              'model': 'claude-opus-5-5'}

    def advance(self, developer, *answers):
        calls = []
        pending = list(answers)

        def dispatch(**kwargs):
            calls.append(kwargs)
            answer = pending.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, str):
                err = LLMToolError('refused')
                err.review_dispatch_code = answer
                raise err
            return answer

        record = base_record(developer=dict(developer))
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(review_dispatch, '_policy',
                          return_value=type('Policy', (), {'allowed': True})()):
            # The worker-dispatch policy read depends on the checkout layout (it
            # refuses on EC2); pin it allowed so the family rule alone decides.
            result = task_advance.advance(
                task_id=record['task_id'], store=ClaimStore(record),
                pr_number=17, github_get=green_linux_ci,
                dispatch_review_call=dispatch)
        return result, calls

    def test_refused_default_falls_back_once_to_the_other_eligible_reviewer(self):
        result, calls = self.advance(
            self.GEMINI, 'ROLE_MODEL_NOT_ALLOWED', {'state': 'DISPATCHED'})
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['codes'], ['ROLE_MODEL_NOT_ALLOWED', 'REVIEWER_FALLBACK'])
        self.assertEqual(result['result'], {'state': 'DISPATCHED'})
        self.assertEqual([call.get('reviewer') for call in calls],
                         ['codex-reviewer', 'claude-reviewer'])
        self.assertEqual(calls[0]['version'], calls[1]['version'])

    def test_refused_alternate_stops_once_as_reviewer_unavailable(self):
        result, calls = self.advance(
            self.GEMINI, 'REVIEWER_ACCOUNT_UNCONFIGURED', 'REVIEWER_NOT_ALLOWED')
        self.assertEqual((result['step'], result['next']),
                         ('REVIEWER_UNAVAILABLE', 'REVIEWER_UNAVAILABLE'))
        self.assertEqual(result['codes'], [
            'REVIEWER_ACCOUNT_UNCONFIGURED', 'REVIEWER_FALLBACK',
            'REVIEWER_NOT_ALLOWED', 'REVIEWER_UNAVAILABLE'])
        self.assertEqual(len(calls), 2)

    def test_claude_author_never_falls_back_to_claude_reviewer(self):
        result, calls = self.advance(self.CLAUDE, 'REVIEWER_NOT_ALLOWED')
        self.assertEqual(result['step'], 'REVIEWER_UNAVAILABLE')
        self.assertEqual(result['codes'],
                         ['REVIEWER_NOT_ALLOWED', 'REVIEWER_UNAVAILABLE'])
        self.assertEqual(len(calls), 1)
        self.assertNotIn('claude-reviewer', [call.get('reviewer') for call in calls])

    def test_non_route_refusal_of_the_alternate_keeps_its_diagnostics(self):
        refusal = {'failure_reason': 'REVIEW_HEADER_MISMATCH',
                   'excerpt': 'synthetic header mismatch excerpt',
                   'receipt_path': '/repo/test_receipt.json'}
        error = LLMToolError('refused')
        error.review_dispatch_code = 'REVIEW_NOT_POSTED'
        error.review_failure_reason = 'REVIEW_HEADER_MISMATCH'
        error.review_refusal = dict(refusal)
        result, calls = self.advance(self.GEMINI, 'ROLE_MODEL_NOT_ALLOWED', error)
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['codes'], ['ROLE_MODEL_NOT_ALLOWED', 'REVIEWER_FALLBACK',
                                           'REVIEW_NOT_POSTED', 'REVIEW_HEADER_MISMATCH'])
        self.assertEqual(result['review_refusal'], refusal)
        self.assertEqual(len(calls), 2)

    def test_other_refusals_make_no_fallback(self):
        result, calls = self.advance(self.GEMINI, 'REVIEW_NOT_POSTED')
        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['codes'], ['REVIEW_NOT_POSTED'])
        self.assertEqual(len(calls), 1)

    def test_drive_stops_at_reviewer_unavailable_without_another_step(self):
        calls = []

        def advance_stub(**kwargs):
            calls.append(kwargs)
            return {'task_id': 't', 'step': 'REVIEWER_UNAVAILABLE', 'result': None,
                    'codes': ['REVIEWER_NOT_ALLOWED', 'REVIEWER_UNAVAILABLE']}

        result = task_drive.drive(task_id='t', max_steps=5, advance_call=advance_stub)
        self.assertEqual(result['step'], 'REVIEWER_UNAVAILABLE')
        self.assertEqual(len(calls), 1)


class TaskAdvanceReviewRefusalTests(_FormalReviewRequiredCase):
    """#763 sub-PR 1180-c: review_refusal dict on refused DISPATCH_REVIEW."""

    def test_key_on_refused_review(self):
        record = base_record()
        store = ClaimStore(record)
        refusal = {
            'failure_reason': 'REVIEW_HEADER_MISMATCH',
            'excerpt': 'synthetic header mismatch excerpt',
            'receipt_path': '/repo/test_receipt.json',
        }

        def dispatch_stub(**_kwargs):
            err = LLMToolError('refused')
            err.review_dispatch_code = 'REVIEW_NOT_POSTED'
            err.review_failure_reason = 'REVIEW_HEADER_MISMATCH'
            err.review_refusal = dict(refusal)
            raise err

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=record['task_id'], store=store, pr_number=17,
                github_get=green_linux_ci, dispatch_review_call=dispatch_stub)

        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['next'], 'DISPATCH_REVIEW')
        self.assertIsNone(result['result'])
        self.assertEqual(result['codes'], ['REVIEW_NOT_POSTED', 'REVIEW_HEADER_MISMATCH'])
        self.assertEqual(result['review_refusal'], refusal)

    def test_key_with_label_and_none_receipt(self):
        record = base_record()
        store = ClaimStore(record)
        refusal = {
            'failure_reason': 'REVIEW_PROMPT_REFUSED',
            'label': 'SYNTHETIC_SCREEN_LABEL',
            'receipt_path': None,
        }

        def dispatch_stub(**_kwargs):
            err = LLMToolError('refused')
            err.review_dispatch_code = 'REVIEW_NOT_POSTED'
            err.review_failure_reason = 'REVIEW_PROMPT_REFUSED'
            err.review_refusal = dict(refusal)
            raise err

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=record['task_id'], store=store, pr_number=17,
                github_get=green_linux_ci, dispatch_review_call=dispatch_stub)

        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['review_refusal'], refusal)

    def test_absence_on_other_results(self):
        record = base_record()
        store = ClaimStore(record)

        # Successful review dispatch has no review_refusal key
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            ok_result = task_advance.advance(
                task_id=record['task_id'], store=store, pr_number=17,
                github_get=green_linux_ci,
                dispatch_review_call=lambda **_k: {'state': 'DISPATCHED'})
        self.assertEqual(ok_result['step'], 'DISPATCH_REVIEW')
        self.assertNotIn('review_refusal', ok_result)

        # Error without review_refusal attribute
        def no_refusal_err(**_k):
            err = LLMToolError('refused')
            err.review_dispatch_code = 'REVIEW_NOT_POSTED'
            err.review_failure_reason = 'REVIEW_HEADER_MISMATCH'
            raise err

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            no_attr_result = task_advance.advance(
                task_id=record['task_id'], store=store, pr_number=17,
                github_get=green_linux_ci, dispatch_review_call=no_refusal_err)
        self.assertEqual(no_attr_result['step'], 'DISPATCH_REVIEW')
        self.assertNotIn('review_refusal', no_attr_result)

        # Malformed review_refusal dicts
        malformed_cases = (
            None,
            'not a dict',
            [],
            {'failure_reason': 123, 'excerpt': 'sample'},
            {'failure_reason': '', 'excerpt': 'sample'},
            {'failure_reason': 'REVIEW_HEADER_MISMATCH'},
            {'failure_reason': 'REVIEW_HEADER_MISMATCH', 'excerpt': 'sample', 'label': 'label'},
            {'failure_reason': 'REVIEW_HEADER_MISMATCH', 'excerpt': 123},
            {'failure_reason': 'REVIEW_HEADER_MISMATCH', 'label': 123},
            {'failure_reason': 'REVIEW_HEADER_MISMATCH', 'excerpt': 'sample', 'receipt_path': 123},
            {'failure_reason': 'REVIEW_HEADER_MISMATCH', 'excerpt': 'sample', 'extra_field': 'bad'},
        )
        for malformed in malformed_cases:
            with self.subTest(malformed=malformed):
                def malformed_err(**_k):
                    err = LLMToolError('refused')
                    err.review_dispatch_code = 'REVIEW_NOT_POSTED'
                    err.review_failure_reason = 'REVIEW_HEADER_MISMATCH'
                    err.review_refusal = malformed
                    raise err

                with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                     patch.object(task_advance, '_pr_snapshot', return_value=PR), \
                     patch.object(task_advance, '_review_outcomes', return_value=[]):
                    bad_result = task_advance.advance(
                        task_id=record['task_id'], store=store, pr_number=17,
                        github_get=green_linux_ci, dispatch_review_call=malformed_err)
                self.assertEqual(bad_result['step'], 'DISPATCH_REVIEW')
                self.assertNotIn('review_refusal', bad_result)

        # Other advance results have no review_refusal key
        rec_waiting_owner = base_record(remote_test_outcomes=[
            {'result': 'TIMEOUT', 'executor_task': 'executor-1',
             'sha': HEAD, 'modules': ['test_task_advance']},
            {'result': 'TIMEOUT', 'executor_task': 'executor-1',
             'sha': HEAD, 'modules': ['test_task_advance']},
        ])
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR):
            attn_result = task_advance.advance(
                task_id=rec_waiting_owner['task_id'],
                store=ClaimStore(rec_waiting_owner), pr_number=17)
        self.assertEqual(attn_result['step'], 'WAITING_OWNER')
        self.assertNotIn('review_refusal', attn_result)

    def test_real_task_store_accepts_claim_unchanged(self):
        from llmtool.task_store import TaskStore, new_id
        request = 'Bounded non-sensitive review retry task.'
        task_id, run_id = new_id(), new_id()
        task = task_submission_cli._record(
            task_id, run_id, 'pm-' + new_id(), 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        task.update(pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                                      'base_url': None},
                    response='PM returned a bounded task.', error_code=None,
                    pm_assignment={'schema_version': 1, 'route': 'codex', 'risk': 'LOW',
                                   'goal': 'Retry an unusable review.',
                                   'acceptance': ['the failure reason is recorded']})

        with tempfile.TemporaryDirectory() as temp:
            store = TaskStore(Path(temp).resolve() / 'tasks')
            store.create(task)

            plain = dict(unusable_claim(reason=None), state='CLAIMED')
            store.compare_and_update(task_id, expected={
                'record_sha256': store.get(task_id)['record_sha256']},
                review_dispatch_claim=[plain])
            claim = unusable_claim(reason='REVIEW_HEADER_MISMATCH')
            store.compare_and_update(task_id, expected={'review_dispatch_claim': [plain]},
                                     review_dispatch_claim=[claim])

            persisted = store.get(task_id)
            persisted_claim = persisted['review_dispatch_claim'][0]
            self.assertEqual(persisted_claim['state'], 'UNKNOWN')
            self.assertEqual(persisted_claim['failure_reason'], 'REVIEW_HEADER_MISMATCH')
            self.assertNotIn('review_refusal', persisted_claim)
            self.assertNotIn('excerpt', persisted_claim)
            self.assertNotIn('review_refusal', persisted)

    def test_no_gh_call_carries_excerpt(self):
        record = base_record()
        store = ClaimStore(record)
        excerpt = 'synthetic refusal excerpt that must never leak to github'
        calls = []

        def gh_runner(root, args):
            calls.append(list(args))
            return subprocess.CompletedProcess(args, 0, b'[]', b'')

        def dispatch_stub(**_kwargs):
            err = LLMToolError('refused')
            err.review_dispatch_code = 'REVIEW_NOT_POSTED'
            err.review_failure_reason = 'REVIEW_HEADER_MISMATCH'
            err.review_refusal = {
                'failure_reason': 'REVIEW_HEADER_MISMATCH',
                'excerpt': excerpt,
                'receipt_path': None,
            }
            raise err

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=record['task_id'], store=store, pr_number=17,
                github_get=green_linux_ci, dispatch_review_call=dispatch_stub,
                publish_gh_runner=gh_runner, merge_gh_runner=gh_runner)

        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(result['review_refusal']['excerpt'], excerpt)
        for call_args in calls:
            for item in call_args:
                self.assertNotIn(excerpt, str(item))

    def test_pass_shaped_refused_output_is_not_verdict_at_decide_or_merge_gate(self):
        claim = {
            'executor_task': 'executor-1', 'pr': 17, 'head_sha': HEAD,
            'version': 1, 'state': 'UNKNOWN', 'failure_reason': 'REVIEW_HEADER_MISMATCH',
            'review_result': {'verdict': 'PASS'},
        }
        record = base_record(review_dispatch_claim=[claim])

        # decide() gives REVIEW_REDISPATCH for 1 claim, not READY_FOR_INTEGRATION or RUN_TASK_COMPLETE
        self.assertEqual(task_advance.decide(record, d6(), PR, {}), 'REVIEW_REDISPATCH')

        # On second claim on same head, decide() gives REVIEW_UNUSABLE_STOPPED
        claim2 = dict(claim, version=2)
        record2 = base_record(review_dispatch_claim=[claim, claim2])
        self.assertEqual(task_advance.decide(record2, d6(), PR, {}), 'REVIEW_UNUSABLE_STOPPED')

        # Merge gate: _merge_pass_claim ignores UNKNOWN claims and returns None
        self.assertIsNone(task_advance._merge_pass_claim(record, 17, HEAD, []))

        # _merge_once returns MERGE_REVIEW_NOT_PASS
        merge_result = task_advance._merge_once(
            store=ClaimStore(record), record=record, number=17, head=HEAD, pr=PR,
            events=[], github_get=green_linux_ci,
            gh_runner=lambda *_a: subprocess.CompletedProcess([], 0), root='/repo')
        self.assertEqual(merge_result['step'], 'MERGE_REFUSED')
        self.assertEqual(merge_result['codes'], ['MERGE_REVIEW_NOT_PASS'])

    def test_task_drive_around_real_advance_stops_after_one_advance(self):
        import inspect
        from argparse import Namespace
        record = base_record()
        store = ClaimStore(record)
        dispatched = []

        def counted_dispatch(*args, **kwargs):
            dispatched.append((args, kwargs))
            err = LLMToolError('refused')
            err.review_dispatch_code = 'REVIEW_NOT_POSTED'
            err.review_failure_reason = 'REVIEW_HEADER_MISMATCH'
            err.review_refusal = {
                'failure_reason': 'REVIEW_HEADER_MISMATCH',
                'excerpt': 'synthetic header mismatch excerpt',
                'receipt_path': None,
            }
            raise err

        sig = inspect.signature(task_drive.drive)
        drive_args = []
        drive_kwargs = {}
        first = next(iter(sig.parameters.values()), None)
        if first and first.name == 'args':
            drive_args.append(Namespace(task_id=record['task_id'], store=store, pr=17))
        elif first and first.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            drive_args.append(record['task_id'])
        else:
            drive_kwargs['task_id'] = record['task_id']

        if 'store' in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            drive_kwargs['store'] = store
        if 'github_get' in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            drive_kwargs['github_get'] = green_linux_ci
        if 'pr_number' in sig.parameters:
            drive_kwargs['pr_number'] = 17
        elif 'pr' in sig.parameters:
            drive_kwargs['pr'] = 17
        if 'dispatch_review_call' in sig.parameters:
            drive_kwargs['dispatch_review_call'] = counted_dispatch
        if 'sleep' in sig.parameters:
            drive_kwargs['sleep'] = lambda _seconds: None

        snapshot = dict(d6(), branch='feature/task')
        with patch.object(task_advance.task_completion, '_github_get', side_effect=green_linux_ci), \
             patch.object(task_advance, '_d6_snapshot', return_value=snapshot), \
             patch.object(task_advance, '_pr_snapshot', return_value=PR), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_review_ci_gate', return_value=(None, None)), \
             patch.object(task_advance, '_find_published_pr', return_value=17), \
             patch.object(task_advance, 'review_dispatch', review_dispatch), \
             patch.object(review_dispatch, 'dispatch_review', side_effect=counted_dispatch):
            task_drive.drive(*drive_args, **drive_kwargs)

        self.assertEqual(len(dispatched), 1)


class TaskAdvanceLineageCloseTests(_FormalReviewRequiredCase):
    """#1502 WP-D D10f2: a merge by task advance closes the lineage Task once, no notice."""

    PM = 'pm-lineage-advance-test'
    AT = '2026-11-13T00:00:00Z'
    LINUX = {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
             'conclusion': 'success'}
    MACOS = dict(LINUX, name='check (macOS 3.13)')

    def setUp(self):
        from llmtool.task_store import TaskStore
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        self.merges, self.closes = [], []

    def task(self):
        from llmtool.task_store import new_id
        request = 'Bounded lineage advance test Task.'
        task = task_submission_cli._record(
            new_id(), new_id(), self.PM, 'pm-profile', request, state='PM_RESPONDED',
            provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        task.update(pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                                      'base_url': None}, response='PM reply.')
        self.store.create(task)
        return task['task_id']

    def parked_root(self):
        from llmtool.task_store import record_lineage
        root = self.task()
        record_lineage(self.store, root, {
            'lineage_id': root, 'kind': 'root', 'parent': None, 'replaces': [],
            'state': 'PARKED', 'reason': 'split', 'base_sha': None, 'recorded_at': self.AT})
        return root

    def member(self, root):
        from llmtool.task_store import record_lineage
        task_id = self.task()
        record_lineage(self.store, task_id, {
            'lineage_id': root, 'kind': 'child', 'parent': root, 'replaces': [],
            'state': 'OPEN', 'reason': None, 'base_sha': MAIN_SHA, 'recorded_at': self.AT})
        return task_id

    def lineage(self, task_id):
        return self.store.get(task_id)['lineage']

    def advance(self, task_id, pr_merged=False):
        """Run advance --merge with the PASS review evidence held in memory only.

        pr_merged: GitHub reports the PR already merged at HEAD (a rerun).
        """
        real_store, real_close = self.store, task_submission_cli.lineage_close_merged
        reviewed = {
            'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                           'evidence': {'result': {'result_head': HEAD}}},
            'review_dispatch_claim': [{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                       'state': 'COMPLETED',
                                       'review_result': {'verdict': 'PASS'}}],
            'completion_events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                                   'outcome': 'REVIEW_PASS'}],
            'review_repair_claims': []}

        class ReviewedStore:
            def get(self, wanted):
                record = real_store.get(wanted)
                return dict(record, **reviewed) if wanted == task_id else record

            def __getattr__(self, name):
                return getattr(real_store, name)

        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
              'mergeable': True, 'mergeable_state': 'clean', 'labels': [{'name': 'mac-ci'}]}
        if pr_merged:
            pr.update(state='closed', merged=True, mergeable=None,
                      merge_commit_sha='e' * 40)

        def github_get(path):
            if path == 'branches/main':
                return {'commit': {'sha': MAIN_SHA}}
            if path.startswith('compare/'):
                return {'status': 'ahead'}
            if path.startswith('commits/'):
                return {'total_count': 2, 'check_runs': [self.LINUX, self.MACOS]}
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'tools/llmtool/llmtool/module.py'}]
            if path == 'pulls/17':
                return pr
            return []

        def gh_runner(_root, args):
            if args[1] == 'merge':
                self.merges.append(task_id)
            return type('R', (), {'returncode': 0})()

        def close(_store, wanted):
            self.closes.append(wanted)
            return real_close(real_store, wanted)

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_submission_cli, 'lineage_close_merged', side_effect=close):
            return task_advance.advance(task_id=task_id, store=ReviewedStore(), pr_number=17,
                                        merge=True, github_get=github_get,
                                        merge_gh_runner=gh_runner)

    def test_merged_member_closes_and_the_last_member_closes_its_parked_root(self):
        root = self.parked_root()
        first, second = self.member(root), self.member(root)
        result = self.advance(first)
        self.assertEqual((result['step'], result['codes']), ('MERGED', []))
        self.assertEqual(result['lineage'], {'task_id': first, 'state': 'CLOSED',
                                             'owner_notice': None, 'root': None})
        self.assertEqual(self.lineage(first)['state'], 'CLOSED')
        self.assertEqual(self.lineage(root)['state'], 'PARKED')
        result = self.advance(second)
        self.assertEqual((result['step'], result['codes']), ('MERGED', []))
        self.assertEqual(result['lineage'], {
            'task_id': second, 'state': 'CLOSED', 'owner_notice': None,
            'root': {'task_id': root, 'state': 'CLOSED', 'owner_notice': None}})
        self.assertEqual(self.lineage(second)['state'], 'CLOSED')
        self.assertEqual(self.lineage(root)['state'], 'CLOSED')
        self.assertEqual(self.store.get(second)['merge_attempt']['state'], 'MERGED')
        self.assertEqual(self.merges, [first, second])
        self.assertEqual(self.closes, [first, second])

    def test_replay_retries_a_failed_roll_up_and_never_closes_twice(self):
        root = self.parked_root()
        only = self.member(root)

        def failing(_store, _lineage_id):
            raise LLMToolError('LINEAGE_ROLL_UP_FAILED')
        with patch.object(task_submission_cli, '_lineage_roll_up', side_effect=failing):
            first = self.advance(only)
        self.assertEqual((first['step'], first['next']), ('MERGED', 'MERGED'))
        self.assertEqual(first['lineage'], {'code': 'LINEAGE_CLOSE_FAILED',
                                            'cause': 'LINEAGE_ROLL_UP_FAILED'})
        self.assertEqual(first['codes'], ['LINEAGE_CLOSE_FAILED'])
        self.assertEqual(self.store.get(only)['merge_attempt']['state'], 'MERGED')
        closed_line = self.lineage(only)
        self.assertEqual(closed_line['state'], 'CLOSED')
        self.assertEqual(self.lineage(root)['state'], 'PARKED')
        # The replay merges nothing and retries only the roll-up.
        replay = self.advance(only)
        self.assertEqual(replay['codes'], ['MERGE_LINEAGE_ENDED'])
        self.assertEqual(replay['lineage'], {
            'task_id': only, 'state': 'CLOSED', 'owner_notice': None,
            'root': {'task_id': root, 'state': 'CLOSED', 'owner_notice': None}})
        self.assertEqual(self.lineage(root)['state'], 'CLOSED')
        self.assertEqual(self.lineage(only), closed_line)
        # Once rolled up, a further replay closes nothing.
        again = self.advance(only)
        self.assertEqual(again['codes'], ['MERGE_LINEAGE_ENDED'])
        self.assertIsNone(again['lineage'])
        self.assertEqual(self.lineage(only), closed_line)
        self.assertEqual(self.lineage(root)['state'], 'CLOSED')
        self.assertEqual(self.merges, [only])
        self.assertEqual(self.closes, [only, only, only])

    def recorded_merge(self, task_id, pr_head=HEAD):
        """#2491: publish PR 17 at HEAD and record advance's verified merge event."""
        from llmtool import github_events
        self.store.record_published_pr(task_id, 17, HEAD)
        record = self.store.get(task_id)
        github_events._record(self.store, record, 'github-task-advance', 'a' * 32,
                              17, None, 'merge', 'MERGED', 'e' * 40)

    def advance_plain(self, task_id, pr):
        """advance without --merge and without a D6 (retired), GitHub returning pr."""
        def github_get(path):
            if path == 'pulls/17':
                return pr
            return []
        with patch.object(task_advance, '_d6_snapshot', return_value=None):
            return task_advance.advance(task_id=task_id, store=self.store, pr_number=17,
                                        github_get=github_get)

    def test_member_merged_outside_advance_merge_closes_from_the_recorded_merge(self):
        # #2491 (Task 271a1d00): the PR was merged outside `advance --merge`, advance
        # recorded the verified merge event but no merge_attempt, and the D6 was
        # retired; nothing could close the member, so its ROOT stayed PARKED.
        root = self.parked_root()
        only = self.member(root)
        self.recorded_merge(only)
        merged = {'number': 17, 'head': {'sha': HEAD}, 'state': 'closed', 'merged': True}
        result = self.advance_plain(only, merged)
        self.assertEqual((result['step'], result['codes']), ('CLOSED', []))
        self.assertEqual(self.lineage(only)['state'], 'CLOSED')
        self.assertEqual(self.lineage(root)['state'], 'CLOSED')

    def test_recorded_merge_close_fails_closed_unless_github_agrees(self):
        root = self.parked_root()
        only = self.member(root)
        self.recorded_merge(only)
        for name, pr in (('not merged', {'number': 17, 'head': {'sha': HEAD}, 'merged': False}),
                         ('other head', {'number': 17, 'head': {'sha': 'f' * 40}, 'merged': True})):
            with self.subTest(name):
                self.advance_plain(only, pr)
                self.assertEqual(self.lineage(only)['state'], 'OPEN')
                self.assertEqual(self.lineage(root)['state'], 'PARKED')

    def test_member_without_a_recorded_merge_is_not_closed(self):
        root = self.parked_root()
        only = self.member(root)
        self.store.record_published_pr(only, 17, HEAD)
        merged = {'number': 17, 'head': {'sha': HEAD}, 'state': 'closed', 'merged': True}
        self.advance_plain(only, merged)
        self.assertEqual(self.lineage(only)['state'], 'OPEN')

    def test_rerun_after_a_close_that_failed_before_closing_replays_the_close(self):
        # #2566: the merge succeeded but the close failed before CLOSED was saved
        # (a slow split held the lineage lock). A rerun of advance --merge saw the
        # merged PR and refused MERGE_PR_NOT_OPEN, so nothing could close it. Now
        # the rerun merges nothing, replays the close once, and the cause is shown.
        root = self.parked_root()
        only = self.member(root)

        @contextlib.contextmanager
        def busy(_store):
            from llmtool import task_store
            task_store._fail('LINEAGE_LOCK_BUSY')
            yield
        with patch.object(task_submission_cli, '_lineage_lock', busy):
            first = self.advance(only)
        self.assertEqual((first['step'], first['codes']), ('MERGED', ['LINEAGE_CLOSE_FAILED']))
        self.assertEqual(first['lineage'], {'code': 'LINEAGE_CLOSE_FAILED',
                                            'cause': 'LINEAGE_LOCK_BUSY'})
        self.assertEqual(self.lineage(only)['state'], 'OPEN')
        self.assertEqual(self.store.get(only)['merge_attempt']['state'], 'MERGED')
        replay = self.advance(only, pr_merged=True)
        self.assertEqual((replay['step'], replay['codes']), ('MERGED', []))
        self.assertTrue(replay['result']['replay'])
        self.assertEqual(replay['lineage'], {
            'task_id': only, 'state': 'CLOSED', 'owner_notice': None,
            'root': {'task_id': root, 'state': 'CLOSED', 'owner_notice': None}})
        self.assertEqual([self.lineage(only)['state'], self.lineage(root)['state']],
                         ['CLOSED', 'CLOSED'])
        # A further rerun closes nothing and never merges again.
        again = self.advance(only, pr_merged=True)
        self.assertEqual(again['codes'], ['MERGE_LINEAGE_ENDED'])
        self.assertIsNone(again['lineage'])
        self.assertEqual(self.merges, [only])

    def test_a_merged_pr_without_a_stored_merged_attempt_is_still_refused(self):
        # Fail closed: only a stored MERGED attempt for this PR and head replays.
        root = self.parked_root()
        only = self.member(root)
        result = self.advance(only, pr_merged=True)
        self.assertEqual((result['step'], result['codes']), ('MERGE_REFUSED', ['MERGE_PR_NOT_OPEN']))
        self.assertEqual(self.lineage(only)['state'], 'OPEN')
        self.assertEqual((self.merges, self.closes), ([], []))

    def test_a_split_after_advance_read_the_root_open_still_refuses_the_merge(self):
        # #1502 D10c2 (security v91, CWE-362): advance read the ROOT OPEN and passed
        # the D10f1 gate; the split parks it just before the merge claim. The claim
        # re-reads the lineage under the Task lock and refuses; nothing is merged.
        # PR #1794 v91 F1: a real split now refuses SPLIT_ROOT_ADVANCING while the
        # advance holds the ROOT lease (SplitRootVsAdvanceTests); this park lands
        # anyway, with only the lease step skipped (defence in depth).
        from llmtool import task_store
        root, child = self.task(), self.task()
        real_gate = task_advance._merge_main_gate
        splits = []

        def split_then_gate(*args, **kwargs):
            with patch.object(task_store, '_with_root_advance_lease',
                              lambda _store, _task_id, write: write()):
                splits.append(task_submission_cli.lineage_split(
                    self.store, root, [child], pm_session=self.PM, reason='Review FAIL 3.',
                    main_sha_reader=lambda: MAIN_SHA))
            return real_gate(*args, **kwargs)
        with patch.object(task_advance, '_merge_main_gate', side_effect=split_then_gate):
            result = self.advance(root)
        self.assertEqual(len(splits), 1)
        self.assertEqual((result['step'], result['codes']),
                         ('MERGE_REFUSED', ['MERGE_ROOT_PARKED']))
        self.assertEqual(self.merges, [])
        self.assertEqual(self.closes, [])
        self.assertNotIn('merge_attempt', self.store.get(root))
        self.assertEqual(self.lineage(root)['state'], 'PARKED')
        self.assertEqual(self.lineage(child)['state'], 'OPEN')


class SplitAdvanceStore:
    """#1781 (I4): the real TaskStore, with the advanced Task's evidence held in memory.

    advance reads the overlay; its advance lease, every per-action re-check and
    every split write use the real store. Re-check number inject_at runs inject()
    first, so the split lands right before the external action that re-check guards.
    """

    def __init__(self, real, task_id, overlay, log, *, inject_at=None, inject=None):
        self.real, self.task_id, self.overlay, self.log = real, task_id, overlay, log
        self.inject_at, self.inject, self.checks = inject_at, inject, 0
        self.published = []

    def __getattr__(self, name):
        return getattr(self.real, name)

    def get(self, task_id):
        record = self.real.get(task_id)
        return dict(record, **self.overlay) if task_id == self.task_id else record

    def record_published_pr(self, task_id, pr, head):
        self.published.append((task_id, pr, head))

    def check_external_action(self, task_id):
        self.checks += 1
        self.log.append(('check', self.checks))
        if self.checks == self.inject_at:
            self.inject()
        return self.real.check_external_action(task_id)


class SplitVsAdvanceTests(_FormalReviewRequiredCase):
    """#1781 (security v91, I4): a split injected at each external step of task advance.

    Two injections at each step, right before its external action:
    - a real `lineage_split` of the advanced Task. The advance holds the Task's
      advance lease, so the reservation refuses SPLIT_CHILD_ADVANCING, writes
      nothing, and the advance runs exactly as it does with no split;
    - a reservation that lands anyway: the store's own RESERVE write with every
      store check, only the lease step skipped (defence in depth). The re-check
      under the Task lock refuses TASK_LINEAGE_PENDING (the merge claim refuses
      it in its own locked write), and neither that action nor any later one runs.
    """

    PM = 'pm-split-advance-test'
    AT = '2026-11-13T00:00:00Z'
    EXEC = '3' * 32
    BRANCH = 'feat/split-advance'
    WRITE_PATHS = ['allowed.txt', 'tools/llmtool/tests/test_task_advance.py']
    REFUSED = {'step': 'REFUSED', 'result': None, 'next': 'REFUSED',
               'codes': ['TASK_LINEAGE_PENDING'], 'acked': []}

    def setUp(self):
        from llmtool.task_store import TaskStore
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = temp.name
        self.real = TaskStore(Path(temp.name).resolve() / 'tasks')

    def task(self):
        from llmtool.task_store import new_id
        request = 'Bounded split vs advance test Task.'
        task = task_submission_cli._record(
            new_id(), new_id(), self.PM, 'pm-profile', request, state='PM_RESPONDED',
            provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        task.update(pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                                      'base_url': None}, response='PM reply.')
        self.real.create(task)
        return task['task_id']

    def real_split(self, root, child, seen):
        def inject():
            try:
                task_submission_cli.lineage_split(
                    self.real, root, [child], pm_session=self.PM, reason='Review FAIL 3.',
                    main_sha_reader=lambda: MAIN_SHA)
            except LLMToolError as exc:
                seen.append(getattr(exc, 'task_store_error_code', None) or str(exc))
            else:
                seen.append('SPLIT_WROTE')
        return inject

    def reservation_past_lease(self, root, child):
        from llmtool.task_store import new_id

        def inject():
            self.real._update(
                child, expected={'record_sha256': self.real.get(child)['record_sha256']},
                changes={'lineage': {
                    'lineage_id': root, 'kind': 'child', 'parent': root, 'replaces': [],
                    'state': 'PENDING', 'reason': None, 'base_sha': MAIN_SHA,
                    'recorded_at': self.AT, 'split_op': new_id()}},
                trusted_split='RESERVE')
        return inject

    def assert_no_split(self, *task_ids):
        for task_id in task_ids:
            self.assertNotIn('lineage', self.real.get(task_id))

    def assert_reserved(self, child):
        self.assertEqual(self.real.get(child)['lineage']['state'], 'PENDING')

    @staticmethod
    def guarded(log):
        """The action each re-check guarded: the log entry right after it."""
        return [log[index + 1] for index, item in enumerate(log[:-1]) if item[0] == 'check']

    # Publish: git add, git commit, git push, gh pr create.

    def publish_case(self):
        base = tempfile.mkdtemp(dir=self.tmp)
        repo = os.path.realpath(os.path.join(base, 'task'))
        bare = os.path.join(base, 'remote.git')
        os.mkdir(repo)

        def git(args, cwd=repo):
            return subprocess.run(['git', *args], cwd=cwd, check=True, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True).stdout
        git(['init', '--bare', bare], cwd=base)
        git(['init', '-b', self.BRANCH])
        git(['config', 'user.name', 'Task Test'])
        git(['config', 'user.email', 'task-test@example.invalid'])
        path = os.path.join(repo, 'allowed.txt')
        with open(path, 'w', encoding='utf-8') as stream:
            stream.write('base\n')
        git(['add', '--', 'allowed.txt'])
        git(['commit', '-m', 'base'])
        git(['remote', 'add', 'origin', bare])
        git(['push', 'origin', 'HEAD:refs/heads/main'])
        git(['push', '-u', 'origin', self.BRANCH])
        with open(path, 'w', encoding='utf-8') as stream:
            stream.write('published\n')
        return {'base': base, 'repo': repo, 'git': git,
                'root': self.task(), 'child': self.task()}

    def run_publish(self, case, *, inject_at=None, inject=None):
        log, opened = [], []
        overlay = {'developer': {'state': 'DEVELOPER_RESPONDED',
                                 'write_paths': list(self.WRITE_PATHS)},
                   'completion': {'executor_task_id': self.EXEC, 'state': 'WAITING_REVIEW',
                                  'evidence': {}},
                   'review_dispatch_claim': [], 'review_repair_claims': [],
                   'completion_events': [], 'remote_test_outcomes': [],
                   'remote_test_receipts': []}
        store = SplitAdvanceStore(self.real, case['child'], overlay, log,
                                  inject_at=inject_at, inject=inject)

        def head():
            return case['git'](['rev-parse', 'HEAD']).strip()

        def git_runner(root, args):
            log.append(('git', args[0]))
            return subprocess.run(['git', *args], cwd=root, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  check=False)

        def gh(_root, args):
            log.append(('gh', ' '.join(args[:2])))
            stdout = b''
            if args[:2] == ['pr', 'list']:
                stdout = json.dumps([{'number': 23, 'headRefOid': head()}]
                                    if opened else []).encode()
            elif args[:2] == ['pr', 'create']:
                opened.append(head())
            return subprocess.CompletedProcess(['gh', *args], 0, stdout, b'')

        def remote_test(args, *, store):
            log.append(('ec2', 'remote-test'))
            overlay['remote_test_receipts'].append(remote_receipt(
                store.get(case['child']), source_sha=args.sha, executor_task=self.EXEC))
            return 0

        binding = {'root': case['repo'], 'task_id': self.EXEC, 'branch': self.BRANCH,
                   'common_dir': os.path.join(case['base'], 'canonical', '.git'),
                   'result_head': head(), 'recorded_result_head': None,
                   'dirty': True, 'state': 'DIRTY'}
        with patch.object(task_advance, '_d6_snapshot', return_value=binding), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_submission_cli, 'run_task_remote_test', side_effect=remote_test):
            result = task_advance.advance(
                task_id=case['child'], store=store, publish_git_runner=git_runner,
                publish_gh_runner=gh, record_result_call=lambda **_kwargs: head(),
                github_get=lambda path: self.fail(f'unexpected read: {path}'))
        return result, log, opened, store

    MOVED_URL, STALE = 'https://github.com/owner/repo/pull/41', 'f' * 40

    def run_moved_publish(self, case, *, inject_at=None, inject=None):
        """Publish whose created PR #41 never reaches the tip: the recovery close runs.

        Returns (result, log, closed PR numbers, posted comments).
        """
        log, closed, comments, sent = [], [], [], {}
        overlay = {'developer': {'state': 'DEVELOPER_RESPONDED',
                                 'write_paths': list(self.WRITE_PATHS)},
                   'completion': {'executor_task_id': self.EXEC, 'state': 'WAITING_REVIEW',
                                  'evidence': {}},
                   'review_dispatch_claim': [], 'review_repair_claims': [],
                   'completion_events': [], 'remote_test_outcomes': [],
                   'remote_test_receipts': []}
        store = SplitAdvanceStore(self.real, case['child'], overlay, log,
                                  inject_at=inject_at, inject=inject)

        def head():
            return case['git'](['rev-parse', 'HEAD']).strip()

        def git_runner(root, args):
            log.append(('git', args[0]))
            return subprocess.run(['git', *args], cwd=root, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  check=False)

        def gh(_root, args):
            args = list(args)
            log.append(('gh', ' '.join(args[:2])))
            reply = {'pr list': (json.dumps([{'number': 41, 'headRefOid': self.STALE}]
                                            if sent else [])),
                     'repo view': json.dumps({'nameWithOwner': 'owner/repo'}),
                     'api user': json.dumps({'login': 'ai-bot'})}.get(' '.join(args[:2]), '')
            if args[:2] == ['pr', 'create']:
                sent.update(title=args[args.index('--title') + 1],
                            body=args[args.index('--body') + 1])
                reply = self.MOVED_URL + '\n'
            elif args[:2] == ['pr', 'view']:
                reply = json.dumps({
                    'number': 41, 'url': self.MOVED_URL, 'headRefName': self.BRANCH,
                    'headRefOid': self.STALE, 'isCrossRepository': False, 'state': 'OPEN',
                    'author': {'login': 'ai-bot'}, 'title': sent['title'],
                    'body': sent['body']})
            elif args[:2] == ['pr', 'close']:
                closed.append(int(args[2]))
            elif args[:2] == ['pr', 'comment']:
                comments.append(args)
            return subprocess.CompletedProcess(['gh', *args], 0, reply.encode(), b'')

        def remote_test(args, *, store):
            log.append(('ec2', 'remote-test'))
            overlay['remote_test_receipts'].append(remote_receipt(
                store.get(case['child']), source_sha=args.sha, executor_task=self.EXEC))
            return 0

        binding = {'root': case['repo'], 'task_id': self.EXEC, 'branch': self.BRANCH,
                   'common_dir': os.path.join(case['base'], 'canonical', '.git'),
                   'result_head': head(), 'recorded_result_head': None,
                   'dirty': True, 'state': 'DIRTY'}
        with patch.object(task_advance, '_d6_snapshot', return_value=binding), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_publish_pause'), \
             patch.object(task_submission_cli, 'run_task_remote_test', side_effect=remote_test):
            result = task_advance.advance(
                task_id=case['child'], store=store, publish_git_runner=git_runner,
                publish_gh_runner=gh, record_result_call=lambda **_kwargs: head(),
                github_get=lambda path: self.fail(f'unexpected read: {path}'))
        return result, log, closed, comments

    def moved_baseline(self, case):
        """Run the moved publish once; return the re-check number guarding the close."""
        result, log, closed, comments = self.run_moved_publish(case)
        self.assertEqual(result['codes'], ['PUBLISH_HEAD_MOVED'])
        self.assertEqual(result['publish_operation']['outcome'], 'CLOSED')
        self.assertEqual((closed, len(comments)), ([41], 1))
        close = log.index(('gh', 'pr close'))
        self.assertEqual(log[close - 1][0], 'check')  # the close is a guarded action
        self.assertNotEqual(log[log.index(('gh', 'pr comment')) - 1][0], 'check')
        return log[close - 1][1]

    def test_a_reservation_right_before_the_recovery_close_is_refused(self):
        # PR #1789 codex-reviewer v1 F1: the publish-recovery `gh pr close` is an
        # external mutation and is re-checked under the Task lock right before it.
        at = self.moved_baseline(self.publish_case())
        case = self.publish_case()
        result, log, closed, comments = self.run_moved_publish(
            case, inject_at=at, inject=self.reservation_past_lease(case['root'], case['child']))
        # The PENDING Task takes no store write either, so its record also refuses.
        self.assertEqual(result['codes'],
                         ['TASK_LINEAGE_PENDING', 'PUBLISH_OPERATION_RECORD_FAILED'])
        self.assertEqual(log[-1], ('check', at))
        self.assertEqual((closed, comments), ([], []))
        operation = result['publish_operation']
        self.assertEqual((operation['pr'], operation['close_attempted'],
                          operation['outcome'], operation['record_comment']),
                         (41, False, 'CLOSE_REFUSED_LEFT_OPEN', 'NOT_POSTED'))
        self.assert_reserved(case['child'])

    def test_a_split_at_each_publish_step_is_refused(self):
        baseline, log, opened, store = self.run_publish(self.publish_case())
        self.assertEqual((baseline['codes'], baseline['pr']), ([], 23))
        self.assertEqual(len(opened), 1)
        steps = self.guarded(log)
        self.assertEqual(steps, [('git', 'add'), ('git', 'commit'), ('git', 'push'),
                                 ('gh', 'pr create')])
        self.assertEqual(store.checks, len(steps))
        for at, step in enumerate(steps, start=1):
            with self.subTest(step=step, injection='split'):
                case, seen = self.publish_case(), []
                result, split_log, split_opened, _ = self.run_publish(
                    case, inject_at=at, inject=self.real_split(case['root'], case['child'], seen))
                self.assertEqual(seen, ['SPLIT_CHILD_ADVANCING'])
                self.assertEqual((result['codes'], result['pr']), ([], 23))
                self.assertEqual(split_log, log)
                self.assertEqual(len(split_opened), 1)
                self.assert_no_split(case['root'], case['child'])
            with self.subTest(step=step, injection='reservation'):
                case = self.publish_case()
                result, refused_log, refused_opened, _ = self.run_publish(
                    case, inject_at=at,
                    inject=self.reservation_past_lease(case['root'], case['child']))
                self.assertEqual(result, dict(self.REFUSED, task_id=case['child']))
                # The guarded action and every later one never ran.
                self.assertEqual(refused_log, log[:log.index(('check', at)) + 1])
                self.assertEqual(refused_opened, [])
                self.assert_reserved(case['child'])

    # Review dispatch and repair dispatch.

    REVIEW_STEPS = (
        ('DISPATCH_REVIEW', {}, ('review', 'dispatch')),
        ('REPAIR_REVIEW',
         {'review_dispatch_claim': [{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                     'state': 'COMPLETED'}],
          'completion_events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                                 'outcome': 'REVIEW_FAIL'}]},
         ('review', 'repair')),
    )

    def run_review(self, child, changes, *, inject_at=None, inject=None):
        log = []
        overlay = {key: value for key, value in base_record(**changes).items()
                   if key not in ('task_id', 'run_id')}
        store = SplitAdvanceStore(self.real, child, overlay, log,
                                  inject_at=inject_at, inject=inject)

        def dispatch(**_kwargs):
            log.append(('review', 'dispatch'))
            return {}

        def repair(**_kwargs):
            log.append(('review', 'repair'))
            return {'repair_task_id': 'repair-1'}
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=child, store=store, pr_number=17,
                github_get=lambda path: green_linux_ci(path, dict(PR)),
                dispatch_review_call=dispatch, repair_review_call=repair)
        return result, log

    def test_a_split_at_review_or_repair_dispatch_is_refused(self):
        for step, changes, action in self.REVIEW_STEPS:
            with self.subTest(step=step):
                baseline, log = self.run_review(self.task(), changes)
                self.assertEqual(baseline['step'], step)
                self.assertEqual(self.guarded(log), [action])
                root, child, seen = self.task(), self.task(), []
                result, split_log = self.run_review(
                    child, changes, inject_at=1, inject=self.real_split(root, child, seen))
                self.assertEqual(seen, ['SPLIT_CHILD_ADVANCING'])
                self.assertEqual(result['step'], step)
                self.assertEqual(split_log, log)
                self.assert_no_split(root, child)
                root, child = self.task(), self.task()
                result, refused_log = self.run_review(
                    child, changes, inject_at=1, inject=self.reservation_past_lease(root, child))
                self.assertEqual(result, dict(self.REFUSED, task_id=child))
                self.assertEqual(refused_log, [('check', 1)])
                self.assert_reserved(child)

    # Merge: the merge claim is the locked re-check; gh pr merge follows it.

    def run_merge(self, child, *, at_gate=None):
        log = []
        overlay = {
            'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                           'evidence': {'result': {'result_head': HEAD}}},
            'review_dispatch_claim': [{'pr': 17, 'head_sha': HEAD, 'version': 1,
                                       'state': 'COMPLETED',
                                       'review_result': {'verdict': 'PASS'}}],
            'completion_events': [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
                                   'outcome': 'REVIEW_PASS'}],
            'review_repair_claims': []}
        store = SplitAdvanceStore(self.real, child, overlay, log)
        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
              'mergeable': True, 'mergeable_state': 'clean', 'labels': [{'name': 'mac-ci'}]}
        linux = {'head_sha': HEAD, 'name': 'check (Linux 3.14)', 'status': 'completed',
                 'conclusion': 'success'}

        def github_get(path):
            if path == 'branches/main':
                return {'commit': {'sha': MAIN_SHA}}
            if path.startswith('compare/'):
                return {'status': 'ahead'}
            if path.startswith('commits/'):
                return {'total_count': 2,
                        'check_runs': [linux, dict(linux, name='check (macOS 3.13)')]}
            if path.endswith('/files?per_page=100'):
                return [{'filename': 'tools/llmtool/llmtool/module.py'}]
            if path == 'pulls/17':
                return pr
            return []

        def gh(_root, args):
            log.append(('gh', ' '.join(args[:2])))
            return subprocess.CompletedProcess(['gh', *args], 0, b'', b'')
        real_gate = task_advance._merge_main_gate

        def gate(*args, **kwargs):
            log.append(('merge', 'gate'))
            if at_gate is not None:
                at_gate()
            return real_gate(*args, **kwargs)
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance, '_merge_main_gate', side_effect=gate):
            result = task_advance.advance(task_id=child, store=store, pr_number=17,
                                          merge=True, github_get=github_get,
                                          merge_gh_runner=gh)
        return result, log

    def test_a_split_at_the_merge_claim_is_refused(self):
        child = self.task()
        baseline, log = self.run_merge(child)
        self.assertEqual((baseline['step'], baseline['codes']), ('MERGED', []))
        self.assertIn(('gh', 'pr merge'), log)
        self.assertEqual(self.real.get(child)['merge_attempt']['state'], 'MERGED')

        root, child, seen = self.task(), self.task(), []
        result, split_log = self.run_merge(child, at_gate=self.real_split(root, child, seen))
        self.assertEqual(seen, ['SPLIT_CHILD_ADVANCING'])
        self.assertEqual((result['step'], result['codes']), ('MERGED', []))
        self.assertEqual(split_log, log)
        self.assert_no_split(root, child)

        root, child = self.task(), self.task()
        result, refused_log = self.run_merge(
            child, at_gate=self.reservation_past_lease(root, child))
        self.assertEqual((result['step'], result['codes']),
                         ('MERGE_REFUSED', ['TASK_LINEAGE_PENDING']))
        self.assertNotIn(('gh', 'pr merge'), refused_log)
        self.assertNotIn('merge_attempt', self.real.get(child))
        self.assert_reserved(child)


class EndVsAdvanceTests(_FormalReviewRequiredCase):
    """PR #1789 v91 F1 (CWE-841): a lineage end injected at each external advance step.

    The advanced Task is an OPEN child of a real split. Two injections at each
    step, right before its external action:
    - a real `lineage_end` (task drop). The advance holds the Task's advance
      lease, so the end refuses LINEAGE_TASK_ADVANCING, writes nothing, and the
      advance runs exactly as it does with no end;
    - an end that lands anyway: the store's own lineage write with every store
      check, only the lease step skipped (defence in depth). The re-check under
      the Task lock refuses TASK_LINEAGE_ENDED (the merge claim refuses
      MERGE_LINEAGE_ENDED in its own locked write), and neither that action nor
      any later one runs.
    An already-ended Task is refused before any action (DROPPED, STOPPED,
    FAILED_FINAL) or at its first external action (CLOSED).
    The harness is SplitVsAdvanceTests' own (same store wrapper and runners).
    """

    PM, AT, EXEC = SplitVsAdvanceTests.PM, SplitVsAdvanceTests.AT, SplitVsAdvanceTests.EXEC
    BRANCH, WRITE_PATHS = SplitVsAdvanceTests.BRANCH, SplitVsAdvanceTests.WRITE_PATHS
    REVIEW_STEPS = SplitVsAdvanceTests.REVIEW_STEPS
    REFUSED = dict(SplitVsAdvanceTests.REFUSED, codes=['TASK_LINEAGE_ENDED'])
    REASON = 'Not needed after review.'
    setUp = SplitVsAdvanceTests.setUp
    task = SplitVsAdvanceTests.task
    publish_case = SplitVsAdvanceTests.publish_case
    run_publish = SplitVsAdvanceTests.run_publish
    run_review = SplitVsAdvanceTests.run_review
    run_merge = SplitVsAdvanceTests.run_merge
    guarded = staticmethod(SplitVsAdvanceTests.guarded)
    MOVED_URL, STALE = SplitVsAdvanceTests.MOVED_URL, SplitVsAdvanceTests.STALE
    run_moved_publish = SplitVsAdvanceTests.run_moved_publish
    moved_baseline = SplitVsAdvanceTests.moved_baseline

    def split(self, root, child):
        task_submission_cli.lineage_split(
            self.real, root, [child], pm_session=self.PM, reason='Review FAIL 3.',
            main_sha_reader=lambda: MAIN_SHA)
        self.assertEqual(self.state(child), 'OPEN')

    def member(self):
        root, child = self.task(), self.task()
        self.split(root, child)
        return root, child

    def state(self, task_id):
        return self.real.get(task_id)['lineage']['state']

    def real_end(self, child, seen):
        def inject():
            try:
                task_submission_cli.lineage_end(self.real, child, 'DROPPED',
                                                pm_session=self.PM, reason=self.REASON,
                                                final=True)
            except LLMToolError as exc:
                seen.append(getattr(exc, 'task_store_error_code', None) or str(exc))
            else:
                seen.append('END_WROTE')
        return inject

    def end_past_lease(self, child, state='DROPPED'):
        from llmtool.task_store import record_lineage

        def inject():
            line = self.real.get(child)['lineage']
            record_lineage(self.real, child, dict(line, state=state, reason=self.REASON))
        return inject

    # Publish: git add, git commit, git push, gh pr create.

    def ended_publish_case(self):
        case = self.publish_case()
        self.split(case['root'], case['child'])
        return case

    def test_an_end_at_each_publish_step_is_refused(self):
        baseline, log, opened, store = self.run_publish(self.ended_publish_case())
        self.assertEqual((baseline['codes'], baseline['pr']), ([], 23))
        self.assertEqual(len(opened), 1)
        steps = self.guarded(log)
        self.assertEqual(steps, [('git', 'add'), ('git', 'commit'), ('git', 'push'),
                                 ('gh', 'pr create')])
        self.assertEqual(store.checks, len(steps))
        for at, step in enumerate(steps, start=1):
            with self.subTest(step=step, injection='end'):
                case, seen = self.ended_publish_case(), []
                result, end_log, end_opened, _ = self.run_publish(
                    case, inject_at=at, inject=self.real_end(case['child'], seen))
                self.assertEqual(seen, ['LINEAGE_TASK_ADVANCING'])
                self.assertEqual((result['codes'], result['pr']), ([], 23))
                self.assertEqual(end_log, log)
                self.assertEqual(len(end_opened), 1)
                self.assertEqual(self.state(case['child']), 'OPEN')
            with self.subTest(step=step, injection='end past lease'):
                case = self.ended_publish_case()
                result, refused_log, refused_opened, _ = self.run_publish(
                    case, inject_at=at, inject=self.end_past_lease(case['child']))
                self.assertEqual(result, dict(self.REFUSED, task_id=case['child']))
                # The guarded action and every later one never ran.
                self.assertEqual(refused_log, log[:log.index(('check', at)) + 1])
                self.assertEqual(refused_opened, [])
                self.assertEqual(self.state(case['child']), 'DROPPED')

    def test_an_end_right_before_the_recovery_close_is_refused(self):
        # PR #1789 codex-reviewer v1 F1: the publish-recovery `gh pr close` goes
        # through the same per-action re-check as every other external step.
        at = self.moved_baseline(self.ended_publish_case())
        with self.subTest(injection='end'):
            case, seen = self.ended_publish_case(), []
            result, _log, closed, comments = self.run_moved_publish(
                case, inject_at=at, inject=self.real_end(case['child'], seen))
            self.assertEqual(seen, ['LINEAGE_TASK_ADVANCING'])  # the lease keeps it out
            self.assertEqual(result['codes'], ['PUBLISH_HEAD_MOVED'])
            self.assertEqual((closed, len(comments)), ([41], 1))
            self.assertEqual(self.state(case['child']), 'OPEN')
        with self.subTest(injection='end past lease'):
            case = self.ended_publish_case()
            result, log, closed, comments = self.run_moved_publish(
                case, inject_at=at, inject=self.end_past_lease(case['child']))
            self.assertEqual(result['codes'], ['TASK_LINEAGE_ENDED'])
            self.assertNotIn('open_pr', result)
            # The PR stays open: no close and no record comment were sent.
            self.assertEqual(log[-1], ('check', at))
            self.assertEqual((closed, comments), ([], []))
            operation = result['publish_operation']
            self.assertEqual((operation['pr'], operation['recheck'],
                              operation['close_attempted'], operation['outcome'],
                              operation['record_comment']),
                             (41, 'PASS', False, 'CLOSE_REFUSED_LEFT_OPEN', 'NOT_POSTED'))
            self.assertIn('TASK_LINEAGE_ENDED', operation['next_action'])
            # The refusal is recorded on the Task.
            self.assertEqual(self.real.get(case['child'])['publish_operations'], [operation])
            self.assertEqual(self.state(case['child']), 'DROPPED')

    def test_an_end_at_review_or_repair_dispatch_is_refused(self):
        for step, changes, action in self.REVIEW_STEPS:
            with self.subTest(step=step):
                baseline, log = self.run_review(self.member()[1], changes)
                self.assertEqual(baseline['step'], step)
                self.assertEqual(self.guarded(log), [action])
                child, seen = self.member()[1], []
                result, end_log = self.run_review(
                    child, changes, inject_at=1, inject=self.real_end(child, seen))
                self.assertEqual(seen, ['LINEAGE_TASK_ADVANCING'])
                self.assertEqual(result['step'], step)
                self.assertEqual(end_log, log)
                self.assertEqual(self.state(child), 'OPEN')
                child = self.member()[1]
                result, refused_log = self.run_review(
                    child, changes, inject_at=1, inject=self.end_past_lease(child))
                self.assertEqual(result, dict(self.REFUSED, task_id=child))
                self.assertEqual(refused_log, [('check', 1)])
                self.assertEqual(self.state(child), 'DROPPED')

    def test_an_end_at_the_merge_claim_is_refused(self):
        root, child = self.member()
        baseline, log = self.run_merge(child)
        self.assertEqual((baseline['step'], baseline['codes']), ('MERGED', []))
        self.assertIn(('gh', 'pr merge'), log)
        self.assertEqual([self.state(child), self.state(root)], ['CLOSED', 'CLOSED'])

        root, child = self.member()
        seen = []
        result, end_log = self.run_merge(child, at_gate=self.real_end(child, seen))
        self.assertEqual(seen, ['LINEAGE_TASK_ADVANCING'])
        self.assertEqual((result['step'], result['codes']), ('MERGED', []))
        self.assertEqual(end_log, log)
        self.assertEqual([self.state(child), self.state(root)], ['CLOSED', 'CLOSED'])

        root, child = self.member()
        result, refused_log = self.run_merge(child, at_gate=self.end_past_lease(child))
        self.assertEqual((result['step'], result['codes']),
                         ('MERGE_REFUSED', ['MERGE_LINEAGE_ENDED']))
        self.assertNotIn(('gh', 'pr merge'), refused_log)
        self.assertNotIn('merge_attempt', self.real.get(child))
        self.assertEqual(self.state(child), 'DROPPED')

    # An already-ended Task.

    def ended(self, state):
        """An ended lineage Task, ended the way the PM or a merge ends it."""
        root, child = self.member()
        if state in ('DROPPED', 'STOPPED'):
            task_submission_cli.lineage_end(self.real, child, state, pm_session=self.PM,
                                            reason=self.REASON, final=(state == 'DROPPED'))
            return child
        if state == 'CLOSED':
            self.end_past_lease(child, 'CLOSED')()  # as lineage_close_merged writes it
            return child
        replan = self.task()
        task_submission_cli.lineage_replan(self.real, child, replan, [child],
                                           pm_session=self.PM, reason=self.REASON,
                                           main_sha_reader=lambda: MAIN_SHA)
        task_submission_cli.lineage_end(self.real, replan, 'FAILED_FINAL',
                                        pm_session=self.PM, reason=self.REASON)
        return replan

    def test_an_ended_task_is_refused_before_any_action_or_read(self):
        for state in ('DROPPED', 'STOPPED', 'FAILED_FINAL'):
            with self.subTest(state=state, step='publish'):
                case = self.publish_case()
                case['child'] = self.ended(state)
                result, log, opened, store = self.run_publish(case)
                self.assertEqual(result, dict(self.REFUSED, task_id=case['child']))
                self.assertEqual((log, opened, store.checks), ([], [], 0))
                self.assertEqual(self.state(case['child']), state)
            for step, changes, _action in self.REVIEW_STEPS:
                with self.subTest(state=state, step=step):
                    task_id = self.ended(state)
                    result, log = self.run_review(task_id, changes)
                    self.assertEqual(result, dict(self.REFUSED, task_id=task_id))
                    self.assertEqual(log, [])
            with self.subTest(state=state, step='merge'):
                task_id = self.ended(state)
                result, log = self.run_merge(task_id)
                self.assertEqual((result['step'], result['codes']),
                                 ('MERGE_REFUSED', ['MERGE_LINEAGE_ENDED']))
                self.assertEqual(log, [])  # refused before the merge gate or any claim
                self.assertNotIn('merge_attempt', self.real.get(task_id))

    def test_a_closed_task_takes_no_external_action(self):
        with self.subTest(step='publish'):
            case = self.publish_case()
            case['child'] = self.ended('CLOSED')
            result, log, opened, store = self.run_publish(case)
            self.assertEqual(result, dict(self.REFUSED, task_id=case['child']))
            # Reads may come first; the first re-check (before git add) stops it.
            self.assertEqual((log[-1], store.checks, opened), (('check', 1), 1, []))
            self.assertNotIn(('git', 'add'), log)
        for step, changes, _action in self.REVIEW_STEPS:
            with self.subTest(step=step):
                task_id = self.ended('CLOSED')
                result, log = self.run_review(task_id, changes)
                self.assertEqual(result, dict(self.REFUSED, task_id=task_id))
                self.assertEqual(log, [('check', 1)])
        with self.subTest(step='merge'):
            task_id = self.ended('CLOSED')
            result, log = self.run_merge(task_id)
            self.assertEqual((result['step'], result['codes']),
                             ('MERGE_REFUSED', ['MERGE_LINEAGE_ENDED']))
            self.assertEqual(log, [])
            self.assertNotIn('merge_attempt', self.real.get(task_id))

    def test_the_mac_ci_label_is_refused_for_an_ended_task(self):
        # task drive calls the label helper outside advance; it re-checks the Task too.
        task_id = self.ended('DROPPED')
        calls = []
        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
              'mergeable': True, 'labels': []}
        record = dict(self.real.get(task_id), completion={'executor_task_id': 'executor-1'})
        store = type('Store', (), {
            'get': lambda _self, _task_id: record,
            'check_external_action': lambda _self, wanted: self.real.check_external_action(
                wanted)})()
        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
             patch.object(task_advance, '_merge_checks', return_value='MERGE_MACOS_CHECK_SKIPPED'):
            result = task_advance.label_mac_ci_for_skipped_check(
                task_id=task_id, store=store, pr_number=17,
                github_get=lambda _path: dict(pr),
                merge_gh_runner=lambda _root, args: calls.append(args))
        self.assertEqual((result['step'], result['codes']),
                         ('MERGE_REFUSED', ['TASK_LINEAGE_ENDED']))
        self.assertEqual(calls, [])


class SplitRootVsAdvanceTests(_FormalReviewRequiredCase):
    """PR #1794 v91 F1 (CWE-362, I4 allowlist): a split of the advanced Task as ROOT.

    The advanced Task (the harness's case['child']) becomes the ROOT of a split
    onto one fresh Task. Two injections right before each external step:
    - a real `lineage_split`. The advance holds the ROOT's advance lease, so the
      ROOT PARKED commit refuses SPLIT_ROOT_ADVANCING, the fresh Task's
      reservation is removed, nothing is written, and the advance runs exactly as
      it does with no split;
    - a split that commits anyway: the real split with only the ROOT lease step
      skipped (defence in depth). The re-check under the Task lock refuses
      TASK_LINEAGE_PARKED (the merge claim refuses MERGE_ROOT_PARKED in its own
      locked write), and neither that action nor any later one runs.
    An advance of a PARKED ROOT, or of a Task in an unknown lineage state, is
    refused before any read or action.
    The harness is SplitVsAdvanceTests' own (same store wrapper and runners).
    """

    PM, AT, EXEC = SplitVsAdvanceTests.PM, SplitVsAdvanceTests.AT, SplitVsAdvanceTests.EXEC
    BRANCH, WRITE_PATHS = SplitVsAdvanceTests.BRANCH, SplitVsAdvanceTests.WRITE_PATHS
    REVIEW_STEPS = SplitVsAdvanceTests.REVIEW_STEPS
    REFUSED = dict(SplitVsAdvanceTests.REFUSED, codes=['TASK_LINEAGE_PARKED'])
    REASON = 'Review FAIL 3.'
    setUp = SplitVsAdvanceTests.setUp
    task = SplitVsAdvanceTests.task
    publish_case = SplitVsAdvanceTests.publish_case
    run_publish = SplitVsAdvanceTests.run_publish
    run_review = SplitVsAdvanceTests.run_review
    run_merge = SplitVsAdvanceTests.run_merge
    guarded = staticmethod(SplitVsAdvanceTests.guarded)
    MOVED_URL, STALE = SplitVsAdvanceTests.MOVED_URL, SplitVsAdvanceTests.STALE
    run_moved_publish = SplitVsAdvanceTests.run_moved_publish
    moved_baseline = SplitVsAdvanceTests.moved_baseline

    def split(self, root, fresh):
        return task_submission_cli.lineage_split(
            self.real, root, [fresh], pm_session=self.PM, reason=self.REASON,
            main_sha_reader=lambda: MAIN_SHA)

    def real_split(self, root, seen):
        """A real split of root onto a fresh Task; returns (inject, fresh)."""
        fresh = self.task()

        def inject():
            try:
                self.split(root, fresh)
            except LLMToolError as exc:
                seen.append(getattr(exc, 'task_store_error_code', None) or str(exc))
            else:
                seen.append('SPLIT_WROTE')
        return inject, fresh

    def split_past_lease(self, root):
        """The real split with only the ROOT lease step skipped; returns (inject, fresh)."""
        from llmtool import task_store
        fresh = self.task()

        def inject():
            with patch.object(task_store, '_with_root_advance_lease',
                              lambda _store, _task_id, write: write()):
                self.split(root, fresh)
        return inject, fresh

    def assert_untouched(self, *task_ids):
        for task_id in task_ids:
            self.assertNotIn('lineage', self.real.get(task_id))

    def assert_parked(self, root, fresh):
        self.assertEqual(self.real.get(root)['lineage']['state'], 'PARKED')
        self.assertEqual(self.real.get(fresh)['lineage']['state'], 'OPEN')

    # Publish: git add, git commit, git push, gh pr create.

    def test_a_root_split_at_each_publish_step_is_refused(self):
        baseline, log, opened, store = self.run_publish(self.publish_case())
        self.assertEqual((baseline['codes'], baseline['pr']), ([], 23))
        self.assertEqual(len(opened), 1)
        steps = self.guarded(log)
        self.assertEqual(steps, [('git', 'add'), ('git', 'commit'), ('git', 'push'),
                                 ('gh', 'pr create')])
        self.assertEqual(store.checks, len(steps))
        for at, step in enumerate(steps, start=1):
            with self.subTest(step=step, injection='split'):
                case, seen = self.publish_case(), []
                inject, fresh = self.real_split(case['child'], seen)
                result, split_log, split_opened, _ = self.run_publish(
                    case, inject_at=at, inject=inject)
                self.assertEqual(seen, ['SPLIT_ROOT_ADVANCING'])
                self.assertEqual((result['codes'], result['pr']), ([], 23))
                self.assertEqual(split_log, log)
                self.assertEqual(len(split_opened), 1)
                self.assert_untouched(case['child'], fresh)
            with self.subTest(step=step, injection='split past lease'):
                case = self.publish_case()
                inject, fresh = self.split_past_lease(case['child'])
                result, refused_log, refused_opened, _ = self.run_publish(
                    case, inject_at=at, inject=inject)
                self.assertEqual(result, dict(self.REFUSED, task_id=case['child']))
                # The guarded action and every later one never ran.
                self.assertEqual(refused_log, log[:log.index(('check', at)) + 1])
                self.assertEqual(refused_opened, [])
                self.assert_parked(case['child'], fresh)

    def test_a_root_split_right_before_the_recovery_close_is_refused(self):
        at = self.moved_baseline(self.publish_case())
        with self.subTest(injection='split'):
            case, seen = self.publish_case(), []
            inject, fresh = self.real_split(case['child'], seen)
            result, _log, closed, comments = self.run_moved_publish(
                case, inject_at=at, inject=inject)
            self.assertEqual(seen, ['SPLIT_ROOT_ADVANCING'])  # the lease keeps it out
            self.assertEqual(result['codes'], ['PUBLISH_HEAD_MOVED'])
            self.assertEqual((closed, len(comments)), ([41], 1))
            self.assert_untouched(case['child'], fresh)
        with self.subTest(injection='split past lease'):
            case = self.publish_case()
            inject, fresh = self.split_past_lease(case['child'])
            result, log, closed, comments = self.run_moved_publish(
                case, inject_at=at, inject=inject)
            self.assertEqual(result['codes'], ['TASK_LINEAGE_PARKED'])
            self.assertNotIn('open_pr', result)
            # The PR stays open: no close and no record comment were sent.
            self.assertEqual(log[-1], ('check', at))
            self.assertEqual((closed, comments), ([], []))
            operation = result['publish_operation']
            self.assertEqual((operation['pr'], operation['close_attempted'],
                              operation['outcome'], operation['record_comment']),
                             (41, False, 'CLOSE_REFUSED_LEFT_OPEN', 'NOT_POSTED'))
            self.assertIn('TASK_LINEAGE_PARKED', operation['next_action'])
            # The refusal is recorded on the Task.
            self.assertEqual(self.real.get(case['child'])['publish_operations'], [operation])
            self.assert_parked(case['child'], fresh)

    def test_a_root_split_at_review_or_repair_dispatch_is_refused(self):
        for step, changes, action in self.REVIEW_STEPS:
            with self.subTest(step=step):
                baseline, log = self.run_review(self.task(), changes)
                self.assertEqual(baseline['step'], step)
                self.assertEqual(self.guarded(log), [action])
                root, seen = self.task(), []
                inject, fresh = self.real_split(root, seen)
                result, split_log = self.run_review(root, changes, inject_at=1, inject=inject)
                self.assertEqual(seen, ['SPLIT_ROOT_ADVANCING'])
                self.assertEqual(result['step'], step)
                self.assertEqual(split_log, log)
                self.assert_untouched(root, fresh)
                root = self.task()
                inject, fresh = self.split_past_lease(root)
                result, refused_log = self.run_review(root, changes, inject_at=1, inject=inject)
                self.assertEqual(result, dict(self.REFUSED, task_id=root))
                self.assertEqual(refused_log, [('check', 1)])
                self.assert_parked(root, fresh)

    def test_a_root_split_at_the_merge_claim_is_refused(self):
        baseline, log = self.run_merge(self.task())
        self.assertEqual((baseline['step'], baseline['codes']), ('MERGED', []))
        self.assertIn(('gh', 'pr merge'), log)

        root, seen = self.task(), []
        inject, fresh = self.real_split(root, seen)
        result, split_log = self.run_merge(root, at_gate=inject)
        self.assertEqual(seen, ['SPLIT_ROOT_ADVANCING'])
        self.assertEqual((result['step'], result['codes']), ('MERGED', []))
        self.assertEqual(split_log, log)
        self.assert_untouched(root, fresh)
        self.assertEqual(self.real.get(root)['merge_attempt']['state'], 'MERGED')

        root = self.task()
        inject, fresh = self.split_past_lease(root)
        result, refused_log = self.run_merge(root, at_gate=inject)
        self.assertEqual((result['step'], result['codes']),
                         ('MERGE_REFUSED', ['MERGE_ROOT_PARKED']))
        self.assertNotIn(('gh', 'pr merge'), refused_log)
        self.assertNotIn('merge_attempt', self.real.get(root))
        self.assert_parked(root, fresh)

    # A PARKED ROOT, and an unknown lineage state.

    def parked(self):
        root = self.task()
        self.split(root, self.task())
        self.assertEqual(self.real.get(root)['lineage']['state'], 'PARKED')
        return root

    def test_an_advance_of_a_parked_root_is_refused_before_any_read_or_action(self):
        with self.subTest(step='publish'):
            case = self.publish_case()
            case['child'] = self.parked()
            result, log, opened, store = self.run_publish(case)
            self.assertEqual(result, dict(self.REFUSED, task_id=case['child']))
            self.assertEqual((log, opened, store.checks), ([], [], 0))
        for step, changes, _action in self.REVIEW_STEPS:
            with self.subTest(step=step):
                root = self.parked()
                result, log = self.run_review(root, changes)
                self.assertEqual(result, dict(self.REFUSED, task_id=root))
                self.assertEqual(log, [])
        with self.subTest(step='merge'):
            root = self.parked()
            result, log = self.run_merge(root)
            self.assertEqual((result['step'], result['codes']),
                             ('MERGE_REFUSED', ['MERGE_ROOT_PARKED']))
            self.assertEqual(log, [])  # refused before the merge gate or any claim
            self.assertNotIn('merge_attempt', self.real.get(root))
        with self.subTest(step='mac-ci label'):
            # task drive calls the label helper outside advance; it re-checks too.
            root, calls = self.parked(), []
            pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
                  'mergeable': True, 'labels': []}
            record = dict(self.real.get(root), completion={'executor_task_id': 'executor-1'})
            store = type('Store', (), {
                'get': lambda _self, _task_id: record,
                'check_external_action': lambda _self, wanted: self.real.check_external_action(
                    wanted)})()
            with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                 patch.object(task_advance, '_merge_checks',
                              return_value='MERGE_MACOS_CHECK_SKIPPED'):
                result = task_advance.label_mac_ci_for_skipped_check(
                    task_id=root, store=store, pr_number=17,
                    github_get=lambda _path: dict(pr),
                    merge_gh_runner=lambda _root, args: calls.append(args))
            self.assertEqual((result['step'], result['codes']),
                             ('MERGE_REFUSED', ['TASK_LINEAGE_PARKED']))
            self.assertEqual(calls, [])

    UNKNOWN_LINEAGES = ({'state': 'MYSTERY'}, {'kind': 'root'}, {'state': None},
                        'OPEN', None, [])

    def test_an_unknown_lineage_state_is_refused_before_any_read_or_action(self):
        def no_read(*_args, **_kwargs):
            raise AssertionError('read before the lineage gate')
        for line in self.UNKNOWN_LINEAGES:
            record = base_record(lineage=line)
            store = type('Store', (), {'get': lambda _self, _task_id, record=record: record})()
            for merge, step, code in ((False, 'REFUSED', 'TASK_LINEAGE_UNKNOWN'),
                                      (True, 'MERGE_REFUSED', 'MERGE_LINEAGE_UNKNOWN')):
                with self.subTest(lineage=line, merge=merge), \
                     patch.object(task_advance, '_review_outcomes', no_read), \
                     patch.object(task_advance, '_d6_snapshot', no_read):
                    result = task_advance.advance(task_id='1' * 32, store=store, pr_number=17,
                                                  merge=merge, github_get=no_read)
                    self.assertEqual((result['step'], result['codes']), (step, [code]))

    def test_an_unknown_lineage_state_at_the_recheck_refuses_the_action(self):
        # The advance read the Task with no lineage; the locked re-check right before
        # the review dispatch reads an unknown lineage state and refuses it.
        for step, changes, action in self.REVIEW_STEPS:
            with self.subTest(step=step):
                task_id = self.task()
                real_read = self.real._read_at

                def read(directory, wanted, *, task_id=task_id, real_read=real_read,
                         **kwargs):
                    record = real_read(directory, wanted, **kwargs)
                    return (dict(record, lineage={'state': 'MYSTERY'}) if wanted == task_id
                            else record)

                def inject(read=read):
                    self.real._read_at = read
                try:
                    result, log = self.run_review(task_id, changes, inject_at=1, inject=inject)
                finally:
                    self.real.__dict__.pop('_read_at', None)
                self.assertEqual(result, dict(self.REFUSED, task_id=task_id,
                                              codes=['TASK_LINEAGE_UNKNOWN']))
                self.assertEqual(log, [('check', 1)])
                self.assertNotIn(action, log)
                self.assertNotIn('lineage', self.real.get(task_id))


if __name__ == '__main__':
    unittest.main()

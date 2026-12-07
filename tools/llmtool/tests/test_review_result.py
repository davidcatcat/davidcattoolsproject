import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from llmtool import cli, review_result, task_store, task_submission_cli
from llmtool.errors import LLMToolError


TASK, RUN, HEAD, CONTRACT = 'a' * 32, 'b' * 32, 'c' * 40, 'd' * 64
EXECUTOR, REVIEWER, PR = 'executor-d6', 'reviewer-d6', 42


def _store(root, *, claim_state='DISPATCHED', account_mode='DEFAULT_SECOND_ACCOUNT'):
    contract = {
        'schema_version': 1, 'contract_version': 1, 'task_id': TASK,
        'goal': 'test review results', 'authorized_scope': ['pm-planning'],
        'criteria': [{'criterion_id': 'pm_response', 'description': 'Record result.',
                      'kind': 'ARTIFACT'}], 'forbidden_scope': [], 'previous_digest': None,
    }
    parsed = task_store.parse_task_contract(json.dumps(contract))
    stamp = '2026-10-27T00:00:00Z'
    claim = {'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD, 'version': 1,
             'state': claim_state, 'reviewer_task': REVIEWER,
             'native_session_id': None if claim_state == 'CLAIMED' else 'review-session',
             'account_mode': account_mode,
             'claimed_at': stamp, 'updated_at': stamp}
    record = {
        'schema_version': 2, 'task_id': TASK, 'run_id': RUN,
        'pm_session_id': 'pm-test', 'pm_provider_profile': 'test',
        'pm_provider_type': 'test', 'pm_model': None,
        'pm_route_binding': {'type': 'test', 'model': None, 'base_url': None},
        'backend_session_semantics': 'NOT_STARTED', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': stamp, 'updated_at': stamp,
        'task_contract': contract, 'task_binding': vars(parsed.binding(RUN)),
        'request': 'test review results',
        'request_sha256': hashlib.sha256(b'test review results').hexdigest(),
        'response': None, 'usage': None, 'error_code': None,
        'developer': None, 'pm_assignment': None, 'completion': None,
        'review_dispatch_claim': [claim],
    }
    store = task_store.TaskStore(Path(root).resolve())
    store.create(record)
    return store


def _developer_record(family):
    cli_family = family in ('codex', 'opencode', 'agy')
    waiting = family == 'claude'
    artifact = None if waiting else 'diff'
    return {
        'assignment_id': 'e' * 32, 'selection_source': 'PM',
        'state': 'DEVELOPER_PENDING' if waiting else 'DEVELOPER_RESPONDED',
        'provider_profile': family,
        'provider_type': {'claude': None, 'codex': 'codex-cli',
                          'company-gw': 'openai-compatible',
                          'gw-agent': 'openai-compatible',
                          'opencode': 'opencode-cli', 'agy': 'agy-cli'}[family],
        'model': ('claude-sonnet-5-5-medium' if family == 'agy' else
                  'opencode/deepseek-v4.1-flash-free' if family == 'opencode' else
                  'qwen3.8-27b' if family == 'gw-agent' else
                  None if family in ('claude', 'company-gw') else 'gpt-6-luna'),
        'backend_session_semantics': ('CLI_REPORTED_SESSION_ID' if cli_family
                                      else 'NO_NATIVE_SESSION_ID_EXPOSED'),
        'session_id': 'developer-session', 'source_sha': HEAD,
        'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': ['tools/llmtool'], 'write_paths': ['tools/llmtool'],
        'acceptance': ['Record a bounded review disposition.'], 'context_sha256': 'f' * 64,
        'egress_basis': 'Bounded task context', 'input_bytes': 1,
        'max_tokens': None if cli_family else 1000,
        'artifact_format': 'unified_diff', 'artifact': artifact,
        'artifact_sha256': hashlib.sha256(artifact.encode()).hexdigest()
        if artifact is not None else None,
        'usage': None, 'error_code': None,
        'created_at': '2026-10-27T00:00:00Z',
        **({'owner_assignment_ref':
            'https://github.com/davidcatcat/davidcattoolsproject/issues/525#issuecomment-6468216854'}
           if family == 'claude' else {}),
    }


def _bind_reviewer(base, reviewer_task=REVIEWER, native_session_id='review-session',
                   session_ref='claude-reviewer-session'):
    common = os.path.join(os.path.realpath(base), 'repo', '.git')
    worktrees = os.path.join(common, 'llmtool-worktrees')
    os.makedirs(worktrees, mode=0o700, exist_ok=True)
    os.chmod(worktrees, 0o700)
    root = os.path.join(os.path.realpath(base), 'd6-' + reviewer_task)
    os.makedirs(root, mode=0o700, exist_ok=True)
    os.chmod(root, 0o700)
    root_stat = os.stat(root)
    record = {
        'schema_version': 1,
        'task_id': reviewer_task,
        'trusted_agent_id': 'claude-reviewer',
        'session_ref': session_ref,
        'root_realpath': root,
        'physical_identity': {
            'device': root_stat.st_dev,
            'inode': root_stat.st_ino,
            'uid': root_stat.st_uid,
            'mode': '0o700',
        },
        'git_common_dir': common,
        'branch': 'review/' + TASK,
        'base_sha': HEAD,
        'head_sha': HEAD,
        'state': 'ACTIVE',
        'lock_state': 'LOCKED',
        'native_session_id': native_session_id,
    }
    record_path = os.path.join(worktrees, f'{reviewer_task}.json')
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(record_path, flags, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(record, f)
    os.chmod(record_path, 0o600)
    return common


class FamilyStore:
    def __init__(self, store, family):
        self.store, self.family = store, family

    def get(self, task_id):
        record = self.store.get(task_id)
        record['developer'] = _developer_record(self.family)
        return record

    def record_completion_event(self, *args, **kwargs):
        return self.store.record_completion_event(*args, **kwargs)

    def compare_and_update(self, *args, **kwargs):
        return self.store.compare_and_update(*args, **kwargs)


def _comment(status='PASS', *, actor='Claude', head=HEAD, version=1,
             comment_id=7, created='2026-10-27T01:00:00Z', extra=''):
    stamp = 'PASS' if status == 'PASS' else 'FAIL' if status in ('FAIL', 'FIX') else status
    marker_status = 'PASS' if status == 'PASS' else 'FIX' if status == 'FIX' else 'FAIL'
    body = (f'<!-- activity: type=review_verdict actor={actor} target=PM status={marker_status} -->\n'
            f'Verdict: {stamp} | Version: v{version} | HEAD: {head}\n')
    if actor in ('Claude', 'Codex'):
        if actor == 'Codex' and status == 'PASS':
            body += ('FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
                     f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} '
                     f'contract={CONTRACT} head={head}\n')
        else:
            body += (f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={RUN} '
                     f'contract={CONTRACT} head={head}\n')
            if status == 'PASS':
                body += 'FORMAL SECURITY/FUNCTIONAL/QA ACCEPT\n'
    body += extra
    return {'id': comment_id, 'body': body, 'created_at': created, 'updated_at': created,
            'user': {'login': 'shared-agent'}}


class ReviewResultTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = _store(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def run_result(self, comments, *, github_get=None, **kwargs):
        digest = self.store.get(TASK)['task_binding']['contract_digest']
        comments = [dict(comment, body=comment['body'].replace(CONTRACT, digest))
                    for comment in comments]
        return review_result.record_review_result(
            store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
            github_get=(lambda path: comments) if github_get is None else github_get,
            **kwargs)

    def test_formal_claude_pass_is_recorded_and_replay_is_idempotent(self):
        self.store = FamilyStore(self.store, 'codex')
        first = self.run_result([_comment()])
        second = self.run_result([_comment()])
        self.assertEqual(first['state'], 'REVIEW_PASS')
        self.assertTrue(first['created'])
        self.assertFalse(second['created'])
        event = self.store.get(TASK)['completion_events'][0]
        self.assertEqual(event['source'], 'REVIEWER')
        self.assertEqual(event['source_sha'], HEAD)

    def test_bad_arguments_name_their_code(self):
        # #1235: bad arguments are refused by code and record no event.
        for change, code in (({'version': 0}, 'REVIEW_RESULT_ARGUMENT_INVALID'),
                             ({'version': True}, 'REVIEW_RESULT_ARGUMENT_INVALID'),
                             ({'pr_number': 0}, 'REVIEW_RESULT_ARGUMENT_INVALID'),
                             ({'reviewer_session_done': 1}, 'REVIEW_RESULT_ARGUMENT_INVALID')):
            with self.subTest(change=sorted(change)):
                args = dict(store=self.store, task_id=TASK, executor_task=EXECUTOR,
                            pr_number=PR, github_get=lambda path: [])
                args.update(change)
                with self.assertRaises(LLMToolError) as raised:
                    review_result.record_review_result(**args)
                self.assertEqual(raised.exception.review_dispatch_code, code)
        self.assertEqual(self.store.get(TASK).get('completion_events') or [], [])

    def test_unknown_task_or_claim_names_its_code(self):
        # #1235: no Task, no matching claim or a bad claim head is refused by code.
        other_id = FamilyStore(self.store, 'codex')
        other_id.get = lambda task_id: dict(self.store.get(task_id), task_id='e' * 32)
        bad_head = FamilyStore(self.store, 'codex')
        bad_head.get = lambda task_id: dict(self.store.get(task_id), review_dispatch_claim=[
            dict(self.store.get(task_id)['review_dispatch_claim'][0], head_sha='x')])
        for store, change, code in (
                (other_id, {}, 'REVIEW_RESULT_TASK_INVALID'),
                (self.store, {'executor_task': 'other-d6'}, 'REVIEW_RESULT_CLAIM_MISSING'),
                (self.store, {'pr_number': PR + 1}, 'REVIEW_RESULT_CLAIM_MISSING'),
                (self.store, {'version': 2}, 'REVIEW_RESULT_CLAIM_MISSING'),
                (bad_head, {}, 'REVIEW_RESULT_CLAIM_INVALID')):
            with self.subTest(code=code, change=sorted(change)):
                args = dict(store=store, task_id=TASK, executor_task=EXECUTOR,
                            pr_number=PR, github_get=lambda path: [])
                args.update(change)
                with self.assertRaises(LLMToolError) as raised:
                    review_result.record_review_result(**args)
                self.assertEqual(raised.exception.review_dispatch_code, code)
        self.assertEqual(self.store.get(TASK).get('completion_events') or [], [])

    def test_claude_pass_is_rejected_for_claude_developer_task(self):
        self.store = FamilyStore(self.store, 'claude')
        self.assertEqual(self.run_result([_comment(actor='Claude')])['state'], 'NOT_READY')

    def test_completed_codex_claim_is_recorded_without_github_fetch(self):
        codex_root = Path(self.temp.name) / 'codex'
        codex_root.mkdir(mode=0o700)
        codex_store = _store(codex_root, claim_state='CLAIMED', account_mode='CODEX_CLI')
        record = codex_store.get(TASK)
        digest = record['task_binding']['contract_digest']
        claim = record['review_dispatch_claim'][0]
        review_text = _comment(actor='Codex')['body'].replace(CONTRACT, digest)
        completed = dict(claim, state='COMPLETED', native_session_id='review-session')
        completed['review_result'] = {
            'task_id': TASK, 'run_id': RUN, 'contract_digest': digest,
            'head': HEAD, 'verdict': 'PASS', 'review_text': review_text,
        }
        codex_store.compare_and_update(
            TASK, expected={'record_sha256': record['record_sha256']},
            review_dispatch_claim=[completed])
        self.store = FamilyStore(codex_store, 'claude')
        result = self.run_result([], github_get=lambda _path: self.fail('unexpected GitHub read'))
        self.assertEqual(result['state'], 'REVIEW_PASS')

    def test_fail_and_blocked_no_verdict(self):
        failed = self.run_result([_comment('FIX')])
        self.assertEqual(failed['state'], 'REVIEW_FAIL')
        self.assertEqual(self.run_result([], reviewer_session_done=True)['state'], 'REVIEW_BLOCKED')

    def test_no_verdict_yet_does_not_record_event(self):
        result = self.run_result([])
        self.assertEqual(result, {'state': 'NOT_READY', 'event': None})
        self.assertEqual(self.store.get(TASK).get('completion_events', []), [])

    def test_wrong_head_and_version_are_ignored(self):
        result = self.run_result([_comment(head='e' * 40), _comment(version=2)])
        self.assertEqual(result['state'], 'NOT_READY')

    def test_later_fail_supersedes_pass(self):
        later = _comment('FAIL', comment_id=8, created='2026-10-27T02:00:00Z')
        self.assertEqual(self.run_result([_comment(), later])['state'], 'REVIEW_FAIL')

    def test_codex_pass_is_advisory(self):
        self.assertEqual(self.run_result([_comment(actor='Codex')])['state'], 'NOT_READY')

    def test_bound_codex_pass_is_formal_only_for_claude_task(self):
        self.store = FamilyStore(self.store, 'claude')
        self.assertEqual(self.run_result([_comment(actor='Codex')])['state'], 'REVIEW_PASS')

    def test_codex_binding_is_found_after_other_nonempty_lines(self):
        self.store = FamilyStore(self.store, 'claude')
        comment = _comment(actor='Codex')
        lines = comment['body'].splitlines()
        binding = next(line for line in lines if line.startswith('LLMTOOL-REVIEW-BINDING'))
        lines.remove(binding)
        lines.extend(('Finding: reviewed the bound diff', binding))
        comment['body'] = '\n'.join(lines)
        self.assertEqual(self.run_result([comment])['state'], 'REVIEW_PASS')

    def test_codex_pass_with_mismatched_binding_is_advisory(self):
        self.store = FamilyStore(self.store, 'claude')
        comment = _comment(actor='Codex')
        comment['body'] = comment['body'].replace(f'task={TASK}', 'task=wrong')
        self.assertEqual(self.run_result([comment])['state'], 'NOT_READY')

    def test_claude_verdict_bound_to_another_task_is_ignored(self):
        # #1898: another Task's or run's Claude verdict at this head is never this Task's FAIL.
        self.store = FamilyStore(self.store, 'codex')
        other_task = _comment()
        other_task['body'] = other_task['body'].replace(f'task={TASK}', 'task=' + 'e' * 32)
        other_run = _comment('FAIL', comment_id=8)
        other_run['body'] = other_run['body'].replace(f'run={RUN}', 'run=' + 'f' * 32)
        self.assertEqual(self.run_result([other_task, other_run])['state'], 'NOT_READY')
        own = _comment(comment_id=9, created='2026-10-27T02:00:00Z')
        self.assertEqual(self.run_result([other_task, own])['state'], 'REVIEW_PASS')
        unbound = _comment(comment_id=10, created='2026-10-27T03:00:00Z')
        unbound['body'] = '\n'.join(line for line in unbound['body'].splitlines()
                                    if not line.startswith('LLMTOOL-REVIEW-BINDING'))
        self.assertEqual(self.run_result([other_task, own, unbound])['state'], 'REVIEW_FAIL')

    def test_bound_codex_nonpass_is_recorded_only_for_claude_task(self):
        self.store = FamilyStore(self.store, 'claude')
        self.assertEqual(self.run_result([_comment('FIX', actor='Codex')])['state'],
                         'REVIEW_FAIL')

    def test_unbound_codex_nonpass_is_ignored(self):
        self.store = FamilyStore(self.store, 'claude')
        comment = _comment('FIX', actor='Codex')
        comment['body'] = comment['body'].replace(f'run={RUN}', 'run=wrong')
        self.assertEqual(self.run_result([comment])['state'], 'NOT_READY')

    def test_codex_pass_is_formal_for_other_developer_families(self):
        for family in ('agy', 'opencode', 'company-gw', 'gw-agent'):
            self.store = FamilyStore(self.store, family)
            self.assertEqual(self.run_result([_comment(actor='Codex')])['state'],
                             'REVIEW_PASS')

    def test_codex_pass_stays_advisory_for_same_family_tasks(self):
        for family in ('codex',):
            self.store = FamilyStore(self.store, family)
            self.assertEqual(self.run_result([_comment(actor='Codex')])['state'],
                             'NOT_READY')

    def test_event_survives_taskstore_restart(self):
        self.run_result([_comment()])
        restarted = task_store.TaskStore(Path(self.temp.name).resolve())
        events = restarted.get(TASK)['completion_events']
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['source'], 'REVIEWER')

    def test_cli_route_reaches_handler(self):
        with patch.object(task_submission_cli, 'run_task_review_result', return_value=17) as handler:
            self.assertEqual(cli.main(['task', 'review-result', TASK,
                                       '--executor-task', EXECUTOR, '--pr', str(PR)]), 17)
        handler.assert_called_once()

    def test_review_dispatch_cli_accepts_explicit_reviewer(self):
        with patch('llmtool.source_freshness.require_fresh_source', return_value='OK'), \
                patch.object(task_submission_cli, 'run_task_review_dispatch', return_value=17) as handler:
            self.assertEqual(cli.main(['task', 'review-dispatch', TASK,
                                       '--executor-task', EXECUTOR, '--pr', str(PR),
                                       '--reviewer', 'codex-reviewer']), 17)
        self.assertEqual(handler.call_args.args[0].reviewer, 'codex-reviewer')


class ReconcileStore(FamilyStore):
    def compare_and_update(self, *args, **kwargs):
        return self.store.compare_and_update(*args, **kwargs)


class UnknownClaimReconcileTests(unittest.TestCase):
    """#1636: only one bound Claude PASS after the claim settles an UNKNOWN claim."""

    def run_result(self, comments, **kwargs):
        kwargs.setdefault('common_dir', self.common)
        return ReviewResultTests.run_result(self, comments, **kwargs)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.common = _bind_reviewer(self.temp.name)
        self.store = ReconcileStore(_store(self.temp.name, claim_state='UNKNOWN'), 'gw-agent')

    def state(self, version=1):
        return next(item['state'] for item in self.store.get(TASK)['review_dispatch_claim']
                    if item['version'] == version)

    def test_one_bound_pass_after_the_claim_settles_it_once(self):
        self.assertEqual(self.run_result([_comment()])['state'], 'REVIEW_PASS')
        self.assertEqual(self.state(), 'DISPATCHED')
        self.assertFalse(self.run_result([_comment()])['created'])
        self.assertEqual(self.state(), 'DISPATCHED')

    def test_other_verdicts_do_not_settle(self):
        late = '2026-10-27T02:00:00Z'
        for comments in ([_comment(head='e' * 40)], [_comment(version=2)], [_comment('FAIL')],
                         [_comment('FIX')], [_comment(), _comment(comment_id=8, created=late)],
                         [_comment(), _comment('FAIL', comment_id=8)], [_comment(actor='Codex')],
                         [_comment(created='2026-10-26T23:59:59Z')],
                         [_comment(created='2026-10-27T00:00:00Z')],
                         [dict(_comment(), updated_at=late)]):
            with self.subTest(comments=comments):
                self.run_result(comments)
                self.assertEqual(self.state(), 'UNKNOWN')


class UnknownClaimReconcileShapeTests(unittest.TestCase):
    """#1636: claim shape, another claim, same family and a store conflict."""

    run_result = UnknownClaimReconcileTests.run_result
    setUp = UnknownClaimReconcileTests.setUp
    state = UnknownClaimReconcileTests.state

    def test_claim_with_failure_reason_or_no_session_does_not_settle(self):
        for name, change in (('r', {'failure_reason': 'NO_FINAL_MESSAGE',
                                    'native_session_id': 'review-session'}), ('n', {})):
            with self.subTest(change=change):
                Path(self.temp.name, name).mkdir(mode=0o700)
                store = _store(Path(self.temp.name, name), claim_state='CLAIMED')
                record = store.get(TASK)
                store.compare_and_update(
                    TASK, expected={'record_sha256': record['record_sha256']},
                    review_dispatch_claim=[dict(record['review_dispatch_claim'][0],
                                                state='UNKNOWN', **change)])
                self.store = ReconcileStore(store, 'gw-agent')
                self.assertEqual(self.run_result([_comment()])['state'], 'REVIEW_PASS')
                self.assertEqual(self.state(), 'UNKNOWN')

    def test_pass_for_another_reviewer_claim_settles_only_that_claim(self):
        _bind_reviewer(self.temp.name, 'reviewer-other', 'other')
        first = self.store.get(TASK)['review_dispatch_claim'][0]
        second = dict(first, version=2, reviewer_task='reviewer-other', state='CLAIMED',
                      native_session_id=None)
        for claims in ([first, second],
                       [first, dict(second, state='UNKNOWN', native_session_id='other')]):
            self.store.compare_and_update(
                TASK, expected={'record_sha256': self.store.get(TASK)['record_sha256']},
                review_dispatch_claim=claims)
        self.run_result([_comment(version=2)])
        self.assertEqual(self.state(1), 'UNKNOWN')
        self.run_result([_comment(version=2)], version=2)
        self.assertEqual((self.state(1), self.state(2)), ('UNKNOWN', 'DISPATCHED'))

    def test_claude_developer_task_or_store_conflict_does_not_settle(self):
        self.store.family = 'claude'
        self.run_result([_comment()])
        self.assertEqual(self.state(), 'UNKNOWN')
        self.store.family = 'gw-agent'
        with patch.object(self.store.store, 'compare_and_update', side_effect=RuntimeError):
            with self.assertRaises(LLMToolError) as caught:
                self.run_result([_comment()])
        self.assertEqual(caught.exception.review_dispatch_code,
                         'REVIEW_RESULT_CLAIM_RECONCILE_FAILED')
        self.assertEqual(self.state(), 'UNKNOWN')


class InlineCopyTests(unittest.TestCase):
    """#1235 C6a 2b: advisory inline copies when a new verdict is recorded."""

    FINDING = 'Finding: F1 [High] tools/a.py:3 the guard is missing\n'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = _store(self.temp.name)
        self.posts = []

    def tearDown(self):
        self.temp.cleanup()

    def io(self, files=('tools/a.py',)):
        return {
            'file_lister': lambda _pr: list(files),
            'comment_lister': lambda _pr: [],
            'poster': lambda pr, comment: self.posts.append((pr, comment)),
        }

    def comments(self, extra=''):
        digest = self.store.get(TASK)['task_binding']['contract_digest']
        return [dict(comment, body=comment['body'].replace(CONTRACT, digest))
                for comment in [_comment('FIX', extra=extra)]]

    def record(self, comments, **kw):
        kw.setdefault('github_get', lambda _path: comments)
        return review_result.record_review_result(
            store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR, **kw)

    def test_new_verdict_posts_each_finding_once_and_replay_posts_nothing(self):
        first = self.record(self.comments(self.FINDING), inline_io=self.io())
        self.assertEqual(first['state'], 'REVIEW_FAIL')
        self.assertEqual(first['inline_copies'], {'posted': 1, 'skipped': 0, 'failed': 0})
        second = self.record(self.comments(self.FINDING), inline_io=self.io())
        self.assertFalse(second['created'])
        self.assertNotIn('inline_copies', second)
        self.assertEqual(len(self.posts), 1)
        pr, payload = self.posts[0]
        self.assertEqual((pr, payload['path'], payload['line'], payload['commit_id']),
                         (PR, 'tools/a.py', 3, HEAD))

    def test_io_failure_is_counted_and_never_changes_the_result(self):
        def bad_lister(_pr):
            raise OSError('synthetic lister failure')
        bad_io = dict(self.io(), file_lister=bad_lister)
        result = self.record(self.comments(self.FINDING), inline_io=bad_io)
        self.assertEqual(result['state'], 'REVIEW_FAIL')
        self.assertTrue(result['created'])
        self.assertEqual(result['inline_copies'], {'posted': 0, 'skipped': 0, 'failed': 1})
        self.assertEqual(len(self.store.get(TASK)['completion_events']), 1)

    def test_injected_reader_without_io_never_builds_gh_io(self):
        with patch.object(review_result, '_production_inline_io',
                          side_effect=AssertionError('unexpected gh io build')):
            result = self.record(self.comments(self.FINDING))
        self.assertEqual(result['state'], 'REVIEW_FAIL')
        self.assertNotIn('inline_copies', result)

    def test_production_reader_builds_io_only_for_a_finding_line(self):
        for extra, built in (('', False), (self.FINDING, True)):
            with self.subTest(extra=extra, built=built):
                with tempfile.TemporaryDirectory() as temp_dir:
                    self.store = _store(temp_dir)
                    self.posts = []
                    comments = self.comments(extra)
                    with patch.object(review_result.task_completion, '_github_get',
                                      return_value=comments), \
                            patch.object(review_result, '_production_inline_io',
                                         return_value=self.io()) as factory:
                        result = self.record(comments, github_get=None)
                        self.assertEqual(factory.called, built)
                        self.assertEqual('inline_copies' in result, built)

    def test_production_io_setup_failure_is_counted(self):
        comments = self.comments(self.FINDING)
        with patch.object(review_result.task_completion, '_github_get',
                          return_value=comments), \
                patch.object(review_result, '_production_inline_io',
                             side_effect=RuntimeError('synthetic setup failure')):
            result = self.record(comments, github_get=None)
        self.assertEqual(result['state'], 'REVIEW_FAIL')
        self.assertEqual(result['inline_copies'], {'posted': 0, 'skipped': 0, 'failed': 1})


class StableFindingIdTests(unittest.TestCase):
    """#1502 WP-D section 4.12: finding IDs, severity and blocking."""

    def test_ids_map_to_severity_and_low_or_advisory_never_block(self):
        body = ('Verdict: FAIL\nFinding: F1 [High] a.py:3 wrong\n'
                'Finding: F2 [Low] a.py:9 style\nFinding: F3 [Advisory] b.py:1 note\n'
                'Finding: F10 [Medium] c.py:2 gap\nFinding: F4 [Blocker] d.py:5 crash\n')
        self.assertEqual(review_result.finding_ids(body),
                         {'F1': 'High', 'F2': 'Low', 'F3': 'Advisory',
                          'F10': 'Medium', 'F4': 'Blocker'})
        self.assertEqual(review_result.blocking_findings(body), ['F1', 'F4', 'F10'])

    def test_diagnosis_findings_bind_exact_completed_formal_fail(self):
        head = 'a' * 40
        claim = {'state': 'COMPLETED', 'review_kind': 'formal', 'executor_task': 'developer-d6',
                 'head_sha': head, 'version': 1, 'pr': 2405, 'updated_at': '2026-11-20T00:00:00Z',
                 'review_result': {'head': head, 'task_id': 'task', 'verdict': 'FAIL',
                                   'review_text': 'Finding: F1 [High] a.py:2 missing authorization'}}
        task = {'task_id': 'task', 'review_dispatch_claim': [claim]}
        self.assertEqual(review_result.diagnosis_findings(task, head, 'developer-d6', pr=2405),
                         ('High a.py:2 missing authorization',))
        self.assertIsNone(review_result.diagnosis_findings(task, head, 'other-d6'))
        self.assertIsNone(review_result.diagnosis_findings(task, 'b' * 40, 'developer-d6'))
        self.assertIsNone(review_result.diagnosis_findings(task, head, 'developer-d6', pr=2422))
        self.assertIsNone(review_result.diagnosis_findings(
            task, head, 'developer-d6', before='2026-11-19T23:59:59Z'))
        claim['review_result']['review_text'] = 'Finding: F1 [High] a.py:2 wrong authorization target'
        self.assertEqual(review_result.diagnosis_findings(task, head, 'developer-d6'),
                         ('High a.py:2 wrong authorization target',))

    def test_diagnosis_reads_a_bound_security_fix_when_no_formal_review_binds_the_head(self):
        # #3783: formal review waits for a security PASS, so a security FAIL is
        # the only FAIL a Debug or an RCA can explain at that head.
        head = 'a' * 40
        text = ('Verdict: FAIL | Version: v91 | HEAD: ' + head +
                '\nFinding: F1 [High] a.py:2 secret kept\nFinding: F2 [Low] b.py:1 note')
        security = {'state': 'COMPLETED', 'review_kind': 'security',
                    'executor_task': 'developer-d6', 'head_sha': head, 'version': 91,
                    'pr': 3783, 'updated_at': '2026-12-07T18:01:06Z',
                    'review_result': {'head': head, 'task_id': 'task', 'verdict': 'FIX',
                                      'review_text': text}}
        task = {'task_id': 'task', 'review_dispatch_claim': [security]}
        self.assertEqual(review_result.diagnosis_findings(task, head, 'developer-d6', pr=3783),
                         ('High a.py:2 secret kept',))
        self.assertEqual(review_result.diagnosis_findings(
            task, head, 'developer-d6', pr=3783, version=91), ('High a.py:2 secret kept',))
        from llmtool import high_debug
        self.assertTrue(high_debug._review_fail_at_head(task, head, 'developer-d6', 3783))
        self.assertIsNone(review_result.diagnosis_findings(task, 'b' * 40, 'developer-d6'))
        self.assertIsNone(review_result.diagnosis_findings(task, head, 'other-d6'))
        self.assertIsNone(review_result.diagnosis_findings(
            task, head, 'developer-d6', before='2026-12-07T18:00:00Z'))
        security['review_result']['verdict'] = 'PASS'
        self.assertIsNone(review_result.diagnosis_findings(task, head, 'developer-d6'))
        self.assertFalse(high_debug._review_fail_at_head(task, head, 'developer-d6', 3783))
        # A formal claim at the head always wins over the security claim.
        security['review_result']['verdict'] = 'FIX'
        formal = {'state': 'COMPLETED', 'review_kind': 'formal', 'executor_task': 'developer-d6',
                  'head_sha': head, 'version': 1, 'pr': 3783,
                  'updated_at': '2026-12-06T00:00:00Z',
                  'review_result': {'head': head, 'task_id': 'task', 'verdict': 'PASS',
                                    'review_text': 'Verdict: PASS'}}
        task['review_dispatch_claim'].append(formal)
        self.assertIsNone(review_result.diagnosis_findings(task, head, 'developer-d6'))
        self.assertEqual(review_result.diagnosis_findings(
            task, head, 'developer-d6', version=91), ('High a.py:2 secret kept',))

    def test_diagnosis_reads_a_codex_fix_as_the_formal_fail_and_nothing_else(self):
        # A Codex Reviewer stores verdict FIX for a posted "Verdict: FAIL" (#2666 v3).
        head = 'a' * 40
        text = ('Verdict: FAIL | Version: v3 | HEAD: ' + head +
                '\nFinding: F1 [High] a.py:2 refusal replaced')
        claim = {'state': 'COMPLETED', 'executor_task': 'developer-d6',
                 'head_sha': head, 'version': 3, 'pr': 2666, 'updated_at': '2026-11-24T00:00:00Z',
                 'review_result': {'head': head, 'task_id': 'task', 'verdict': 'FIX',
                                   'review_text': text}}
        task = {'task_id': 'task', 'review_dispatch_claim': [claim]}
        self.assertEqual(review_result.diagnosis_review_body(task, head, 'developer-d6', pr=2666),
                         text)
        self.assertEqual(review_result.diagnosis_findings(task, head, 'developer-d6', pr=2666),
                         ('High a.py:2 refusal replaced',))
        from llmtool import high_debug
        self.assertTrue(high_debug._review_fail_at_head(task, head, 'developer-d6', 2666))
        for verdict in ('PASS', 'BLOCKED', 'fix', None):
            with self.subTest(verdict=verdict):
                claim['review_result']['verdict'] = verdict
                self.assertIsNone(review_result.diagnosis_review_body(task, head, 'developer-d6'))
                self.assertFalse(high_debug._review_fail_at_head(task, head, 'developer-d6', 2666))
        claim['review_result']['verdict'] = 'FIX'
        for state in ('DISPATCHED', 'UNKNOWN'):
            with self.subTest(state=state):
                claim['state'] = state
                self.assertIsNone(review_result.diagnosis_review_body(task, head, 'developer-d6'))

    def test_only_low_findings_leave_no_blocking_finding(self):
        self.assertEqual(review_result.blocking_findings(
            'Finding: F1 [Low] a.py:1 x\nFinding: F2 [Advisory] a.py:2 y\n'), [])

    def test_legacy_or_malformed_verdicts_are_none(self):
        for body in ('no findings\n', 'Finding: a.py:1 bug\n',
                     'Finding: F1 [High] a.py:1 x\nFinding: F1 [Low] a.py:2 y\n',
                     'Finding: F1 [Severe] a.py:1 x\n', 'Finding: F0 [High] a.py:1 x\n',
                     'Finding: F1 [High] a.py:1 x\nFinding: [P1] issue\n', None):
            with self.subTest(body=body):
                self.assertIsNone(review_result.finding_ids(body))
                self.assertIsNone(review_result.blocking_findings(body))


class PriorityFindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = _store(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _findings(self, extra):
        verdict = review_result._comment_verdict(
            _comment('FAIL', extra=extra), head=HEAD, version=1,
            task=self.store.get(TASK))
        return verdict[3]

    def test_plain_and_bold_priority_lines_count(self):
        self.assertEqual(self._findings('[P0] issue\n**[P1] issue\n'), 2)

    def test_priority_line_with_existing_prefix_counts_once(self):
        self.assertEqual(self._findings('- [P0] issue\n'), 1)
        self.assertEqual(self._findings('Finding: [P1] issue\n'), 1)

    def test_mid_line_and_invalid_priority_tags_count_zero(self):
        self.assertEqual(self._findings('issue [P0]\n[P4] issue\n[Px] issue\n'), 0)

    def test_no_finding_line_counts_zero(self):
        self.assertEqual(self._findings('no findings\n'), 0)


class ReviewKindTests(unittest.TestCase):
    def test_review_kind_helper(self):
        # Explicit review_kind values
        self.assertEqual(review_result.review_kind({'review_kind': 'formal'}), 'formal')
        self.assertEqual(review_result.review_kind({'review_kind': 'security'}), 'security')
        self.assertEqual(review_result.review_kind({'review_kind': 'formal', 'version': 95}), 'formal')
        self.assertEqual(review_result.review_kind({'review_kind': 'security', 'version': 1}), 'security')
        # Invalid review_kind values return None
        self.assertIsNone(review_result.review_kind({'review_kind': 'invalid'}))
        self.assertIsNone(review_result.review_kind({'review_kind': 123}))
        self.assertIsNone(review_result.review_kind({'review_kind': None}))
        # Unkinded version ranges
        self.assertEqual(review_result.review_kind({'version': 1}), 'formal')
        self.assertEqual(review_result.review_kind({'version': 90}), 'formal')
        # Legacy unkinded claim at version >= 91 fails closed
        self.assertIsNone(review_result.review_kind({'version': 91}))
        self.assertIsNone(review_result.review_kind({'version': 100}))
        # Non-dict inputs return None
        self.assertIsNone(review_result.review_kind(None))
        self.assertIsNone(review_result.review_kind('formal'))
        self.assertIsNone(review_result.review_kind([1, 2]))

    def test_claim_lookup_by_kind_and_hand_built_security_never_returned_for_formal(self):
        formal_claim = {
            'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD, 'version': 1,
            'state': 'CLAIMED', 'reviewer_task': REVIEWER,
            'native_session_id': None, 'account_mode': 'DEFAULT_SECOND_ACCOUNT',
            'review_kind': 'formal',
            'claimed_at': '2026-10-27T00:00:00Z', 'updated_at': '2026-10-27T00:00:00Z',
        }
        security_claim = {
            'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD, 'version': 91,
            'state': 'CLAIMED', 'reviewer_task': 'reviewer-sec',
            'native_session_id': None, 'account_mode': 'CODEX_CLI',
            'review_kind': 'security',
            'claimed_at': '2026-10-27T00:00:00Z', 'updated_at': '2026-10-27T00:00:00Z',
        }
        legacy_unkinded_v91 = {
            'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD, 'version': 92,
            'state': 'CLAIMED', 'reviewer_task': 'reviewer-old',
            'native_session_id': None, 'account_mode': 'CODEX_CLI',
            'claimed_at': '2026-10-27T00:00:00Z', 'updated_at': '2026-10-27T00:00:00Z',
        }
        task = {
            'task_id': TASK, 'run_id': RUN,
            'task_binding': {'contract_digest': CONTRACT},
            'review_dispatch_claim': [formal_claim, security_claim, legacy_unkinded_v91],
        }

        # Formal lookup finds formal claim
        claim, head = review_result._claim_for(
            task, executor_task=EXECUTOR, pr_number=PR, version=1, kind='formal')
        self.assertEqual(claim, formal_claim)
        self.assertEqual(head, HEAD)

        # Formal lookup for security version 91 refuses: hand-built security claim never returned for formal
        with self.assertRaises(LLMToolError) as caught:
            review_result._claim_for(
                task, executor_task=EXECUTOR, pr_number=PR, version=91, kind='formal')
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_RESULT_CLAIM_MISSING')

        # Security lookup finds security claim
        claim, head = review_result._claim_for(
            task, executor_task=EXECUTOR, pr_number=PR, version=91, kind='security')
        self.assertEqual(claim, security_claim)
        self.assertEqual(head, HEAD)

        # Security lookup for formal version 1 refuses
        with self.assertRaises(LLMToolError) as caught:
            review_result._claim_for(
                task, executor_task=EXECUTOR, pr_number=PR, version=1, kind='security')
        self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_RESULT_CLAIM_MISSING')

        # Legacy unkinded claim at v91+ fails closed for both kinds
        for kind in ('formal', 'security'):
            with self.subTest(kind=kind), self.assertRaises(LLMToolError) as caught:
                review_result._claim_for(
                    task, executor_task=EXECUTOR, pr_number=PR, version=92, kind=kind)
            self.assertEqual(caught.exception.review_dispatch_code, 'REVIEW_RESULT_CLAIM_MISSING')

    def test_record_review_result_kind_argument_validation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = _store(temp_dir)
            with self.assertRaises(LLMToolError) as caught:
                review_result.record_review_result(
                    store=store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                    version=1, kind='invalid', github_get=lambda p: [])
            self.assertEqual(caught.exception.review_dispatch_code,
                             'REVIEW_KIND_UNSUPPORTED')

    def test_record_review_result_refuses_unsupported_kind_before_any_read_or_write(self):
        # #3628: record_review_result accepts only 'formal', 'security', or None
        # (which selects from the version). Even with a hand-built COMPLETED
        # security PASS claim present, any other explicit kind is refused with
        # one stable code before the store or GitHub is read and before any
        # event.
        security_claim = {
            'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD, 'version': 91,
            'state': 'COMPLETED', 'reviewer_task': 'reviewer-sec',
            'native_session_id': 'review-session', 'account_mode': 'CODEX_CLI',
            'review_kind': 'security',
            'claimed_at': '2026-10-27T00:00:00Z', 'updated_at': '2026-10-27T00:00:00Z',
            'review_result': {
                'task_id': TASK, 'run_id': RUN, 'contract_digest': CONTRACT,
                'head': HEAD, 'verdict': 'PASS',
                'review_text': _comment(version=91)['body']},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            store = _store(temp_dir)
            before = store.get(TASK)
            calls = []

            class SpyStore:
                def get(self, task_id):
                    calls.append('get')
                    record = store.get(task_id)
                    record['review_dispatch_claim'] = (
                        list(record['review_dispatch_claim']) + [security_claim])
                    return record

                def record_completion_event(self, *args, **kwargs):
                    calls.append('record_completion_event')
                    return store.record_completion_event(*args, **kwargs)

                def compare_and_update(self, *args, **kwargs):
                    calls.append('compare_and_update')
                    return store.compare_and_update(*args, **kwargs)

            def github_get(path):
                calls.append('github_get')
                return []

            for kind in ('invalid', '', 'FORMAL', 'SECURITY', 1):
                with self.subTest(kind=kind):
                    calls.clear()
                    with self.assertRaises(LLMToolError) as caught:
                        review_result.record_review_result(
                            store=SpyStore(), task_id=TASK, executor_task=EXECUTOR,
                            pr_number=PR, version=91, kind=kind,
                            reviewer_session_done=True, github_get=github_get,
                            inline_io={'file_lister': lambda *_: calls.append('inline'),
                                       'comment_lister': lambda *_: calls.append('inline'),
                                       'poster': lambda *_: calls.append('inline')})
                    self.assertEqual(caught.exception.review_dispatch_code,
                                     'REVIEW_KIND_UNSUPPORTED')
                    self.assertEqual(calls, [])
                    after = store.get(TASK)
                    self.assertEqual(after, before)
                    self.assertEqual(after.get('completion_events', []), [])

    def test_record_review_result_replay_legacy_claim_and_event_succeeds_without_rewriting_record(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            # A legacy record: a Codex claim written CLAIMED, then COMPLETED with
            # its stored verdict, all before review_kind existed. TaskStore only
            # accepts the COMPLETED claim through the CLAIMED -> COMPLETED step.
            store = _store(temp_dir, claim_state='CLAIMED', account_mode='CODEX_CLI')
            task = store.get(TASK)
            digest = task['task_binding']['contract_digest']
            claimed = task['review_dispatch_claim'][0]
            self.assertNotIn('review_kind', claimed)

            body = _comment(actor='Codex')['body'].replace(CONTRACT, digest)
            legacy_claim = dict(claimed, state='COMPLETED', native_session_id='review-session')
            legacy_claim['review_result'] = {
                'task_id': TASK, 'run_id': RUN, 'contract_digest': digest,
                'head': HEAD, 'verdict': 'PASS', 'review_text': body,
            }
            identity = {'task': TASK, 'run': RUN, 'head': HEAD,
                        'version': 1, 'outcome': 'REVIEW_PASS', 'comment_id': 0}
            event_id = hashlib.sha256(json.dumps(
                identity, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:32]
            payload = {'outcome': 'REVIEW_PASS', 'head': HEAD, 'version': 1,
                       'comment_id': 0, 'findings_count': 0}
            payload_sha256 = hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()

            seeded = store.record_completion_event(
                TASK, event_id=event_id, run_id=RUN,
                session_id='review-' + event_id, source='REVIEWER', source_sha=HEAD,
                sequence=0, payload_sha256=payload_sha256)
            self.assertTrue(seeded['created'])
            self.assertNotIn('review_kind', seeded['event'])

            store.compare_and_update(
                TASK, expected={'record_sha256': store.get(TASK)['record_sha256']},
                review_dispatch_claim=[legacy_claim])

            seeded_task = store.get(TASK)
            self.assertEqual(seeded_task['review_dispatch_claim'][0]['state'], 'COMPLETED')
            self.assertNotIn('review_kind', seeded_task['review_dispatch_claim'][0])
            self.assertNotIn('review_kind', seeded_task['completion_events'][0])
            seeded_claims = seeded_task['review_dispatch_claim']
            seeded_events = seeded_task['completion_events']

            # A Codex verdict counts only for a cross-family (Claude) Developer.
            family_store = FamilyStore(store, 'claude')
            res = review_result.record_review_result(
                store=family_store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                version=1, kind='formal')
            self.assertFalse(res['created'])
            self.assertEqual(res['state'], 'REVIEW_PASS')
            self.assertEqual(res['event_id'], event_id)

            after_task = store.get(TASK)
            self.assertNotIn('review_kind', after_task['review_dispatch_claim'][0])
            self.assertNotIn('review_kind', after_task['completion_events'][0])
            self.assertEqual(len(after_task['completion_events']), 1)
            self.assertEqual(after_task['review_dispatch_claim'], seeded_claims)
            self.assertEqual(after_task['completion_events'], seeded_events)

            # #3628: a formal claim at version 1 is never returned for kind='security'.
            with self.assertRaises(LLMToolError) as caught:
                review_result.record_review_result(
                    store=family_store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                    version=1, kind='security')
            self.assertEqual(caught.exception.review_dispatch_code,
                             'REVIEW_RESULT_CLAIM_MISSING')
            self.assertEqual(store.get(TASK)['completion_events'], seeded_events)
            self.assertEqual(store.get(TASK)['review_dispatch_claim'], seeded_claims)

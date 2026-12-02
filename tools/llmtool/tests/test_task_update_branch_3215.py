"""#3215: ``llmtool task update-branch`` refuses while a review repair is in flight.

What runs for real: run_task_update_branch, the claim scan, review_repair's
live claim states, pm_caller's session resolution and the CLI parser and
dispatch table. What is injected: the Task store (an in-memory fake that
records every call), the ``gh`` runner (a fake that records every call) and
the environment mapping. No network, no real ``gh``, no real Task store.

Test data (Owner #763 A): plain prose identifiers and SHA digests of fixed
prose only. No credential-shaped strings.
"""

import copy
import hashlib
import io
import json
import subprocess
import unittest
from argparse import Namespace
from unittest.mock import patch

from llmtool import cli
from llmtool import pm_caller
from llmtool import review_repair
from llmtool import task_submission_cli
from llmtool import task_update_branch
from llmtool.errors import LLMToolError

PR = 3215
OTHER_PR = 3216
REPO = 'example-owner/example-repo'
PM_SESSION = 'pm-update-branch-fixture'
OLD_HEAD = hashlib.sha1(b'update branch fixture old head').hexdigest()
NEW_HEAD = hashlib.sha1(b'update branch fixture new head').hexdigest()
TASK_A = 'a' * 32
TASK_B = 'b' * 32
REPAIR_A = 'c' * 32
REPAIR_B = 'd' * 32


OTHER_PM_SESSION = 'pm-other-owner-fixture'


def _claim(pr, state, repair_task_id):
    return {'pr': pr, 'state': state, 'repair_task_id': repair_task_id,
            'head_sha': OLD_HEAD, 'version': 1, 'attempt': 1}


def _published_task(task_id=TASK_A, owner=PM_SESSION, pr=PR, **extra):
    """A stored Task tied to ``pr`` through its published PR, owned by ``owner``."""
    record = {'task_id': task_id, 'pm_session_id': owner,
              'published_pr': {'pr': pr, 'head_sha': OLD_HEAD}}
    record.update(extra)
    return record


def _owned_store():
    """A store whose only PR Task belongs to the caller and has no claims."""
    return FakeStore({TASK_A: _published_task()})


class FakeStore:
    """Read-only in-memory store; any write method call is recorded."""

    def __init__(self, records, unreadable=(), ids_error=False):
        self.records = copy.deepcopy(records)
        self.unreadable = set(unreadable)
        self.ids_error = ids_error
        self.calls = []

    def task_ids(self):
        self.calls.append(('task_ids',))
        if self.ids_error:
            raise LLMToolError('store unavailable')
        return sorted(self.records)

    def get(self, task_id):
        self.calls.append(('get', task_id))
        if task_id in self.unreadable:
            raise LLMToolError('record unreadable')
        return copy.deepcopy(self.records[task_id])

    def update(self, *args, **kwargs):
        self.calls.append(('update', args, kwargs))
        raise AssertionError('the command must not write the Task store')

    def compare_and_update(self, *args, **kwargs):
        self.calls.append(('compare_and_update', args, kwargs))
        raise AssertionError('the command must not write the Task store')

    def writes(self):
        return [call for call in self.calls if call[0] not in ('task_ids', 'get')]


class FakeGh:
    """Records every gh call; ``view_heads`` are returned in order by pr view."""

    def __init__(self, view_heads=(OLD_HEAD, NEW_HEAD), update_returncode=0,
                 view_returncode=0):
        self.calls = []
        self.view_heads = list(view_heads)
        self.update_returncode = update_returncode
        self.view_returncode = view_returncode

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ['pr', 'view']:
            head = self.view_heads.pop(0) if self.view_heads else ''
            return subprocess.CompletedProcess(
                ['gh', *args], self.view_returncode, stdout=(head + '\n').encode(), stderr=b'')
        if args[:2] == ['pr', 'update-branch']:
            return subprocess.CompletedProcess(
                ['gh', *args], self.update_returncode, stdout=b'', stderr=b'')
        raise AssertionError('unexpected gh call: ' + ' '.join(args))

    def update_calls(self):
        return [call for call in self.calls if call[:2] == ['pr', 'update-branch']]


def _run(store, gh, *, pr=PR, pm_session=PM_SESSION, environ=None, repo_slug=REPO):
    out = io.StringIO()
    args = Namespace(pr=pr, pm_session=pm_session)
    status = task_update_branch.run_task_update_branch(
        args, store=store, gh_runner=gh, stdout=out,
        environ={} if environ is None else environ, repo_slug=repo_slug)
    lines = out.getvalue().splitlines()
    return status, lines


class RefusalWhileRepairInFlightTests(unittest.TestCase):
    def test_live_states_are_the_review_repair_states(self):
        self.assertEqual(review_repair._LIVE_CLAIM_STATES,
                         ('CLAIMED', 'DISPATCHED', 'UNKNOWN'))

    def test_each_live_claim_state_on_the_requested_pr_refuses_without_gh(self):
        for state in review_repair._LIVE_CLAIM_STATES:
            with self.subTest(state=state):
                store = FakeStore({
                    TASK_A: _published_task(
                        review_repair_claims=[_claim(PR, state, REPAIR_A)]),
                })
                gh = FakeGh()
                status, lines = _run(store, gh)
                self.assertEqual(status, 1)
                self.assertEqual(len(lines), 1)
                result = json.loads(lines[0])
                self.assertEqual(result['code'], 'UPDATE_BRANCH_REPAIR_IN_FLIGHT')
                self.assertEqual(result['pr'], PR)
                self.assertEqual(result['in_flight'], [
                    {'task_id': TASK_A, 'repair_task_id': REPAIR_A, 'state': state}])
                self.assertEqual(gh.calls, [])
                self.assertEqual(store.writes(), [])

    def test_every_live_claim_is_listed_across_tasks(self):
        store = FakeStore({
            TASK_A: _published_task(
                review_repair_claims=[_claim(PR, 'CLAIMED', REPAIR_A)]),
            TASK_B: _published_task(
                TASK_B, review_repair_claims=[_claim(PR, 'FAILED', 'e' * 32),
                                              _claim(PR, 'UNKNOWN', REPAIR_B)]),
        })
        gh = FakeGh()
        status, lines = _run(store, gh)
        self.assertEqual(status, 1)
        result = json.loads(lines[0])
        self.assertEqual([(item['task_id'], item['repair_task_id'])
                          for item in result['in_flight']],
                         [(TASK_A, REPAIR_A), (TASK_B, REPAIR_B)])
        self.assertEqual(gh.calls, [])

    def test_a_live_claim_without_a_repair_task_id_refuses_without_gh(self):
        for repair_task_id in (None, '', 5):
            with self.subTest(repair_task_id=repair_task_id):
                claim = _claim(PR, 'CLAIMED', repair_task_id)
                store = FakeStore({
                    TASK_A: _published_task(review_repair_claims=[claim])})
                gh = FakeGh()
                status, lines = _run(store, gh)
                self.assertEqual(status, 1)
                result = json.loads(lines[0])
                self.assertEqual(result, {'pr': PR,
                                          'code': 'UPDATE_BRANCH_TASK_UNREADABLE'})
                self.assertEqual(gh.calls, [])
                self.assertEqual(store.writes(), [])


class UpdateWithoutLiveClaimTests(unittest.TestCase):
    def test_claims_on_another_pr_or_in_a_terminal_state_do_not_block(self):
        store = FakeStore({
            TASK_A: _published_task(
                review_repair_claims=[_claim(OTHER_PR, 'CLAIMED', REPAIR_A),
                                      _claim(PR, 'COMPLETED', REPAIR_B),
                                      _claim(PR, 'FAILED', 'e' * 32)]),
            TASK_B: {'task_id': TASK_B, 'pm_session_id': OTHER_PM_SESSION},
        })
        gh = FakeGh()
        status, lines = _run(store, gh)
        self.assertEqual(status, 0)
        self.assertEqual(len(gh.update_calls()), 1)
        self.assertEqual(gh.update_calls()[0],
                         ['pr', 'update-branch', str(PR), '--repo', REPO])
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {
            'pr': PR, 'old_head': OLD_HEAD, 'new_head': NEW_HEAD,
            'code': 'UPDATE_BRANCH_OK'})
        self.assertEqual(store.writes(), [])

    def test_a_task_owned_by_the_caller_without_claims_updates_the_branch(self):
        store = _owned_store()
        gh = FakeGh()
        status, lines = _run(store, gh)
        self.assertEqual(status, 0)
        self.assertEqual(len(gh.update_calls()), 1)
        self.assertEqual(json.loads(lines[0])['code'], 'UPDATE_BRANCH_OK')
        self.assertEqual(store.writes(), [])

    def test_an_unchanged_head_has_its_own_success_code(self):
        gh = FakeGh(view_heads=(OLD_HEAD, OLD_HEAD))
        status, lines = _run(_owned_store(), gh)
        self.assertEqual(status, 0)
        result = json.loads(lines[0])
        self.assertEqual(result['code'], 'UPDATE_BRANCH_HEAD_UNCHANGED')
        self.assertEqual(result['old_head'], result['new_head'])


class RepositoryBindingTests(unittest.TestCase):
    def test_every_gh_call_names_the_trusted_repository(self):
        gh = FakeGh()
        status, _lines = _run(_owned_store(), gh)
        self.assertEqual(status, 0)
        self.assertEqual(len(gh.calls), 3)
        for call in gh.calls:
            with self.subTest(call=call):
                index = call.index('--repo')
                self.assertEqual(call[index + 1], REPO)

    def test_an_unknown_repository_refuses_without_gh(self):
        for slug in ('', 'no-slash', 'a/b/c', 'bad slug/repo'):
            with self.subTest(slug=slug):
                gh = FakeGh()
                status, lines = _run(_owned_store(), gh, repo_slug=slug)
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(lines[0]),
                                 {'pr': PR, 'code': 'UPDATE_BRANCH_REPO_UNKNOWN'})
                self.assertEqual(gh.calls, [])

    def test_the_slug_comes_from_the_trust_config_when_not_injected(self):
        gh = FakeGh()
        with patch.object(task_update_branch, '_trusted_repo_slug', return_value=REPO):
            status, _lines = _run(_owned_store(), gh, repo_slug=None)
        self.assertEqual(status, 0)
        self.assertTrue(all(call[call.index('--repo') + 1] == REPO for call in gh.calls))

    def test_an_unreadable_trust_config_refuses_without_gh(self):
        gh = FakeGh()
        with patch.object(task_update_branch, '_trusted_repo_slug', return_value=None):
            status, lines = _run(_owned_store(), gh, repo_slug=None)
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(lines[0])['code'], 'UPDATE_BRANCH_REPO_UNKNOWN')
        self.assertEqual(gh.calls, [])


class UnreadableTaskTests(unittest.TestCase):
    def test_an_unreadable_record_refuses_without_gh(self):
        store = FakeStore({
            TASK_A: {'task_id': TASK_A},
            TASK_B: {'task_id': TASK_B},
        }, unreadable=(TASK_B,))
        gh = FakeGh()
        status, lines = _run(store, gh)
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(lines[0]),
                         {'pr': PR, 'code': 'UPDATE_BRANCH_TASK_UNREADABLE'})
        self.assertEqual(gh.calls, [])
        self.assertEqual(store.writes(), [])

    def test_an_unlistable_store_refuses_without_gh(self):
        gh = FakeGh()
        status, lines = _run(FakeStore({}, ids_error=True), gh)
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(lines[0])['code'], 'UPDATE_BRANCH_TASK_UNREADABLE')
        self.assertEqual(gh.calls, [])

    def test_malformed_claims_refuse_without_gh(self):
        bad_claim_sets = (
            'not a list',
            ['not a dict'],
            [{'pr': 'x', 'state': 'CLAIMED'}],
            [{'pr': OTHER_PR, 'state': None}],
        )
        for claims in bad_claim_sets:
            with self.subTest(claims=claims):
                store = FakeStore({
                    TASK_A: {'task_id': TASK_A, 'review_repair_claims': claims}})
                gh = FakeGh()
                status, lines = _run(store, gh)
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(lines[0])['code'],
                                 'UPDATE_BRANCH_TASK_UNREADABLE')
                self.assertEqual(gh.calls, [])

    def test_a_non_dict_record_refuses_without_gh(self):
        store = FakeStore({TASK_A: ['not a record']})
        gh = FakeGh()
        status, lines = _run(store, gh)
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(lines[0])['code'], 'UPDATE_BRANCH_TASK_UNREADABLE')
        self.assertEqual(gh.calls, [])


class GhFailureTests(unittest.TestCase):
    def test_a_failed_update_has_a_distinct_code_and_no_new_head(self):
        gh = FakeGh(update_returncode=1)
        status, lines = _run(_owned_store(), gh)
        self.assertEqual(status, 1)
        self.assertEqual(len(gh.update_calls()), 1)
        result = json.loads(lines[0])
        self.assertEqual(result['code'], 'UPDATE_BRANCH_GH_FAILED')
        self.assertEqual(result['old_head'], OLD_HEAD)
        self.assertIsNone(result['new_head'])
        self.assertNotIn(NEW_HEAD, lines[0])

    def test_a_runner_exception_is_a_failed_update(self):
        calls = []

        def runner(args):
            calls.append(list(args))
            if args[:2] == ['pr', 'view']:
                return subprocess.CompletedProcess(
                    ['gh', *args], 0, stdout=(OLD_HEAD + '\n').encode(), stderr=b'')
            raise subprocess.TimeoutExpired(['gh', *args], 1)

        status, lines = _run(_owned_store(), runner)
        self.assertEqual(status, 1)
        result = json.loads(lines[0])
        self.assertEqual(result['code'], 'UPDATE_BRANCH_GH_FAILED')
        self.assertIsNone(result['new_head'])

    def test_an_unreadable_old_head_refuses_before_the_update(self):
        for head in ('', 'not a head', OLD_HEAD[:-1]):
            with self.subTest(head=head):
                gh = FakeGh(view_heads=(head,))
                status, lines = _run(_owned_store(), gh)
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(lines[0])['code'],
                                 'UPDATE_BRANCH_HEAD_UNREADABLE')
                self.assertEqual(gh.update_calls(), [])

    def test_a_failed_head_read_refuses_before_the_update(self):
        gh = FakeGh(view_returncode=1)
        status, lines = _run(_owned_store(), gh)
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(lines[0])['code'], 'UPDATE_BRANCH_HEAD_UNREADABLE')
        self.assertEqual(gh.update_calls(), [])

    def test_an_unreadable_new_head_is_reported_unknown(self):
        gh = FakeGh(view_heads=(OLD_HEAD, 'not a head'))
        status, lines = _run(_owned_store(), gh)
        self.assertEqual(status, 1)
        result = json.loads(lines[0])
        self.assertEqual(result['code'], 'UPDATE_BRANCH_HEAD_UNKNOWN_AFTER')
        self.assertIsNone(result['new_head'])
        self.assertEqual(len(gh.update_calls()), 1)

    def test_an_invalid_pr_number_refuses_without_gh(self):
        for pr in (0, -1, None, True, '5'):
            with self.subTest(pr=pr):
                gh = FakeGh()
                status, lines = _run(FakeStore({}), gh, pr=pr)
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(lines[0])['code'], 'UPDATE_BRANCH_PR_INVALID')
                self.assertEqual(gh.calls, [])


class PmCallerTests(unittest.TestCase):
    def _assert_refused(self, code, **kwargs):
        store = _owned_store()
        gh = FakeGh()
        status, lines = _run(store, gh, **kwargs)
        self.assertEqual(status, 1)
        self.assertEqual(len(lines), 1)
        result = json.loads(lines[0])
        self.assertEqual(result, pm_caller.refusal(None, code))
        self.assertEqual(gh.calls, [])
        self.assertEqual(store.calls, [])

    def test_a_missing_pm_session_refuses_without_gh(self):
        self._assert_refused(pm_caller.SESSION_MISSING, pm_session=None, environ={})

    def test_a_pm_session_that_differs_from_the_runtime_session_refuses_without_gh(self):
        self._assert_refused(
            pm_caller.SESSION_CONFLICT, pm_session=PM_SESSION,
            environ={'CLAUDE_CODE_SESSION_ID': 'pm-another-session-fixture'})

    def test_a_fenced_pm_session_refuses_without_gh(self):
        with patch.object(pm_caller, 'fence_refusal_code',
                          return_value=pm_caller.SESSION_FENCED):
            self._assert_refused(pm_caller.SESSION_FENCED)

    def test_a_matching_runtime_session_is_accepted(self):
        gh = FakeGh()
        status, lines = _run(_owned_store(), gh, pm_session=PM_SESSION,
                             environ={'CLAUDE_CODE_SESSION_ID': PM_SESSION})
        self.assertEqual(status, 0)
        self.assertEqual(len(gh.update_calls()), 1)


class PrOwnerBindingTests(unittest.TestCase):
    """The caller must be the PM of the Task(s) tied to the PR (review F1)."""

    def _assert_not_owner(self, store):
        gh = FakeGh()
        # An explicit valid session and no runtime session: the case the review found.
        status, lines = _run(store, gh, pm_session=PM_SESSION, environ={})
        self.assertEqual(status, 1)
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]),
                         pm_caller.refusal(None, pm_caller.NOT_TASK_OWNER))
        self.assertEqual(gh.calls, [])
        self.assertEqual(store.writes(), [])

    def test_a_different_valid_session_with_no_runtime_session_is_refused(self):
        self._assert_not_owner(FakeStore({
            TASK_A: _published_task(owner=OTHER_PM_SESSION)}))

    def test_a_task_tied_only_by_a_claim_binds_the_caller_too(self):
        self._assert_not_owner(FakeStore({
            TASK_A: {'task_id': TASK_A, 'pm_session_id': OTHER_PM_SESSION,
                     'review_repair_claims': [_claim(PR, 'COMPLETED', REPAIR_A)]}}))

    def test_a_task_without_an_owner_is_refused(self):
        record = _published_task()
        del record['pm_session_id']
        self._assert_not_owner(FakeStore({TASK_A: record}))

    def test_one_foreign_task_among_owned_tasks_is_refused(self):
        self._assert_not_owner(FakeStore({
            TASK_A: _published_task(),
            TASK_B: _published_task(TASK_B, owner=OTHER_PM_SESSION)}))

    def test_a_live_claim_is_listed_even_when_another_pm_owns_the_task(self):
        for state in review_repair._LIVE_CLAIM_STATES:
            with self.subTest(state=state):
                store = FakeStore({
                    TASK_A: _published_task(
                        owner=OTHER_PM_SESSION,
                        review_repair_claims=[_claim(PR, state, REPAIR_A)])})
                gh = FakeGh()
                status, lines = _run(store, gh)
                self.assertEqual(status, 1)
                self.assertEqual(len(lines), 1)
                self.assertEqual(json.loads(lines[0]), {
                    'pr': PR, 'code': 'UPDATE_BRANCH_REPAIR_IN_FLIGHT',
                    'in_flight': [{'task_id': TASK_A, 'repair_task_id': REPAIR_A,
                                   'state': state}]})
                self.assertEqual(gh.calls, [])
                self.assertEqual(store.writes(), [])

    def test_a_foreign_owner_without_a_live_claim_is_refused_before_gh(self):
        for state in ('COMPLETED', 'FAILED'):
            with self.subTest(state=state):
                store = FakeStore({
                    TASK_A: _published_task(
                        owner=OTHER_PM_SESSION,
                        review_repair_claims=[_claim(PR, state, REPAIR_A)])})
                gh = FakeGh()
                status, lines = _run(store, gh)
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(lines[0]),
                                 pm_caller.refusal(None, pm_caller.NOT_TASK_OWNER))
                self.assertNotIn('in_flight', lines[0])
                self.assertEqual(gh.calls, [])
                self.assertEqual(store.writes(), [])

    def test_tasks_of_another_pr_and_owner_do_not_bind_the_caller(self):
        store = FakeStore({
            TASK_A: _published_task(),
            TASK_B: _published_task(TASK_B, owner=OTHER_PM_SESSION, pr=OTHER_PR)})
        gh = FakeGh()
        status, _lines = _run(store, gh)
        self.assertEqual(status, 0)
        self.assertEqual(len(gh.update_calls()), 1)

    def test_a_pr_that_no_stored_task_is_tied_to_is_refused(self):
        for store in (FakeStore({}),
                      FakeStore({TASK_A: _published_task(pr=OTHER_PR)}),
                      FakeStore({TASK_A: {'task_id': TASK_A,
                                          'pm_session_id': PM_SESSION}})):
            with self.subTest(records=sorted(store.records)):
                gh = FakeGh()
                status, lines = _run(store, gh)
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(lines[0]),
                                 {'pr': PR, 'code': 'UPDATE_BRANCH_PR_OWNER_UNKNOWN'})
                self.assertEqual(gh.calls, [])
                self.assertEqual(store.writes(), [])


class CliWiringTests(unittest.TestCase):
    def test_the_parser_accepts_pr_and_pm_session(self):
        parsed = cli.parser_for_cli().parse_args(
            ['task', 'update-branch', '--pr', str(PR), '--pm-session', PM_SESSION])
        self.assertEqual((parsed.command, parsed.action), ('task', 'update-branch'))
        self.assertEqual(parsed.pr, PR)
        self.assertEqual(parsed.pm_session, PM_SESSION)
        self.assertIsNone(
            cli.parser_for_cli().parse_args(
                ['task', 'update-branch', '--pr', '7']).pm_session)

    def test_the_parser_requires_pr(self):
        with self.assertRaises(SystemExit):
            cli.parser_for_cli().parse_args(['task', 'update-branch'])

    def test_the_dispatch_table_names_the_handler(self):
        self.assertEqual(cli.TASK_ACTIONS['update-branch'],
                         ('run_task_update_branch', False))
        self.assertIs(task_submission_cli.run_task_update_branch,
                      task_update_branch.run_task_update_branch)

    def test_main_dispatches_to_the_handler(self):
        called = []
        with patch.object(task_submission_cli, 'run_task_update_branch',
                          side_effect=lambda args: called.append(args) or 0):
            status = cli.main(['task', 'update-branch', '--pr', str(PR),
                               '--pm-session', PM_SESSION])
        self.assertEqual(status, 0)
        self.assertEqual(len(called), 1)
        self.assertEqual(called[0].pr, PR)


if __name__ == '__main__':
    unittest.main()

"""Issue #3364 package B: task supersede-closure ends Tasks of a PR that was closed
without merge once the work was replaced.

All GitHub reads go through a stubbed gh runner; nothing here touches the network.
The fixtures carry no secret-shaped text: only Task IDs, PR and Issue numbers, SHAs
and a placeholder repository name.
"""

import io
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace

import test_merge_closure_3308 as base
from llmtool import supersede_closure, task_status
from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError

CLOSED_PR = 2001
SUCCESSOR_PR = 2002
ISSUE = 3364
REPO = 'example/repo'
MERGED_AT = '2026-01-02T03:04:05Z'
ROOT_ID = '7' * 32


class FakeGh:
    """A stubbed gh runner: it answers `pr view` and `issue view` and records every call."""

    def __init__(self):
        self.prs, self.issues, self.calls = {}, {}, []
        self.fail, self.raw, self.hook = set(), {}, None

    def pr(self, number, state='CLOSED', merged=False):
        self.prs[number] = (state, MERGED_AT if merged else None)

    def issue(self, number, state='CLOSED'):
        self.issues[number] = state

    def __call__(self, root, args):
        self.calls.append(tuple(args))
        kind, verb, number = args[0], args[1], int(args[2])
        if kind not in ('pr', 'issue') or verb != 'view':
            raise AssertionError('GitHub is only read')
        if kind == 'issue' and self.hook is not None:
            hook, self.hook = self.hook, None
            hook()
        if (kind, number) in self.raw:
            return SimpleNamespace(returncode=0, stdout=self.raw[(kind, number)])
        table = self.prs if kind == 'pr' else self.issues
        if (kind, number) in self.fail or number not in table:
            return SimpleNamespace(returncode=1, stdout=b'')
        if kind == 'pr':
            state, merged_at = table[number]
            payload = {'number': number, 'state': state, 'mergedAt': merged_at}
        else:
            payload = {'number': number, 'state': table[number]}
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode('utf-8'))


class SupersedeBase(base.MergeClosureBase):
    session = 'pm-supersede-closure-3364'

    def setUp(self):
        super().setUp()
        self.gh = FakeGh()
        self.gh.pr(CLOSED_PR)
        self.gh.issue(ISSUE)

    def target(self, pr=CLOSED_PR, issue=ISSUE, **extra):
        """A Task bound to a PR, normally with its Issue."""
        if issue is not None:
            extra['issue'] = issue
        return self.mk(published_pr=base.published(pr), **extra)['task_id']

    def set_lineage(self, task_id, state, kind='child', replaces=()):
        self.store.update(task_id, lineage={
            'lineage_id': ROOT_ID, 'kind': kind, 'parent': ROOT_ID,
            'replaces': list(replaces), 'state': state,
            'reason': 'test reason' if state == 'DROPPED' else None,
            'base_sha': None, 'recorded_at': base.STAMP})

    def run_cli(self, *, execute=False, max_tasks=None, pm_session=None, gh=None):
        out = io.StringIO()
        args = SimpleNamespace(pm_session=pm_session or self.session, execute=execute,
                               max_tasks=max_tasks)
        code = cli.run_task_supersede_closure(
            args, store=self.store, stdout=out, gh_runner=self.gh if gh is None else gh,
            root='.', repo=REPO)
        return code, json.loads(out.getvalue())

    def snapshot(self):
        return {task_id: self.store.get(task_id) for task_id in self.store.task_ids()}

    def ended_ids(self, out):
        return sorted(item['task_id'] for item in out['tasks'] if item['state'] == 'ENDED')

    def assert_untouched(self, task_id):
        record = self.store.get(task_id)
        self.assertIsNone(record.get('abandonment'))
        self.assertNotEqual(self.state(task_id), 'ABANDONED')

    def assert_never_ended(self, task_id, *, execute=True):
        before = self.snapshot()
        code, out = self.run_cli(execute=execute)
        self.assertEqual(out['ended'], 0)
        self.assertEqual(self.snapshot(), before)
        self.assert_untouched(task_id)
        return code, out


class DryRunAndExecuteTests(SupersedeBase):
    def test_dry_run_is_the_default_and_writes_nothing(self):
        task_id = self.target()
        before = self.snapshot()
        out = io.StringIO()
        # No execute attribute at all: the default is a dry run.
        code = cli.run_task_supersede_closure(
            SimpleNamespace(pm_session=self.session), store=self.store, stdout=out,
            gh_runner=self.gh, root='.', repo=REPO)
        report = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(report['dry_run'])
        self.assertEqual((report['visited'], report['ended'], report['would_end']), (1, 0, 1))
        self.assertEqual(report['tasks'],
                         [{'task_id': task_id, 'pr': CLOSED_PR, 'state': 'WOULD_END'}])
        self.assertEqual(self.snapshot(), before)
        code, again = self.run_cli(execute=False)
        self.assertEqual((code, again['would_end'], again['ended']), (0, 1, 0))
        self.assertEqual(self.snapshot(), before)

    def test_execute_ends_the_task_with_one_fixed_reason(self):
        task_id = self.target()
        code, out = self.run_cli(execute=True)
        self.assertEqual(code, 0)
        self.assertFalse(out['dry_run'])
        self.assertEqual((out['visited'], out['ended'], out['unchanged'], out['refusals']),
                         (1, 1, 0, {}))
        self.assertEqual(self.ended_ids(out), [task_id])
        self.assertEqual(self.state(task_id), 'ABANDONED')
        stored = self.store.get(task_id)['abandonment']
        self.assertEqual(stored['reason'], supersede_closure.supersede_reason(CLOSED_PR))
        self.assertEqual(stored['pm_session_id'], self.session)
        self.assertIn(f'#{CLOSED_PR}', stored['reason'])
        self.assertIn('supersede closure', stored['reason'])
        self.assertTrue(all(char.isprintable() for char in stored['reason']))

    def test_a_second_execute_run_ends_nothing(self):
        self.target()
        self.target(pr=CLOSED_PR)
        first_code, first = self.run_cli(execute=True)
        self.assertEqual((first_code, first['ended']), (0, 2))
        stored = self.snapshot()
        code, second = self.run_cli(execute=True)
        self.assertEqual(code, 0)
        self.assertEqual((second['visited'], second['ended'], second['unchanged'],
                          second['refusals'], second['tasks']), (0, 0, 0, {}, []))
        self.assertEqual(self.snapshot(), stored)

    def test_github_is_only_read_and_only_through_the_repo_flag(self):
        self.target()
        self.run_cli(execute=True)
        self.assertTrue(self.gh.calls)
        for call in self.gh.calls:
            self.assertEqual(call[0] in ('pr', 'issue') and call[1], 'view')
            self.assertEqual(call[call.index('--repo') + 1], REPO)

    def test_report_names_visited_ended_unchanged_and_refusals(self):
        self.target()
        _, out = self.run_cli()
        for key in ('visited', 'ended', 'unchanged', 'refusals', 'skipped', 'max_tasks',
                    'max_reached', 'scanned', 'unreadable', 'foreign'):
            self.assertIn(key, out)
        self.assertEqual(out['max_tasks'], supersede_closure.SUPERSEDE_CLOSURE_MAX)

    def test_a_dropped_or_closed_lineage_is_ended_and_so_is_an_absent_one(self):
        absent = self.target()
        dropped = self.target()
        closed = self.target()
        self.set_lineage(dropped, 'DROPPED')
        self.set_lineage(closed, 'CLOSED')
        _, out = self.run_cli(execute=True)
        self.assertEqual(self.ended_ids(out), sorted([absent, dropped, closed]))


class SelectionRuleTests(SupersedeBase):
    """One test per selection rule: a Task that fails it is never ended."""

    def test_foreign_session_task_is_left_alone_and_reported(self):
        foreign = self.target(pm_session_id='pm-someone-else')
        before = self.snapshot()
        code, out = self.run_cli(execute=True)
        self.assertEqual((code, out['ended'], out['visited']), (0, 0, 0))
        self.assertEqual((out['foreign'], out['foreign_tasks']), (1, [foreign]))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.gh.calls, [])
        self.assert_untouched(foreign)
        # The owner session ends it; the other session still sees nothing to do.
        code, mine = self.run_cli(execute=True, pm_session='pm-someone-else')
        self.assertEqual((mine['ended'], mine['foreign']), (1, 0))

    def test_open_pr_is_never_ended(self):
        self.gh.pr(CLOSED_PR, state='OPEN')
        task_id = self.target()
        self.assert_never_ended(task_id)

    def test_merged_pr_is_never_ended(self):
        self.gh.pr(CLOSED_PR, state='MERGED', merged=True)
        task_id = self.target()
        self.assert_never_ended(task_id)

    def test_task_without_a_bound_pr_is_never_ended(self):
        task_id = self.mk(issue=ISSUE)['task_id']
        self.assert_never_ended(task_id)
        self.assertEqual(self.gh.calls, [])

    def test_closed_pr_whose_issue_is_open_and_without_successor_is_never_ended(self):
        self.gh.issue(ISSUE, state='OPEN')
        task_id = self.target()
        self.assert_never_ended(task_id)

    def test_closed_pr_without_an_issue_or_successor_is_never_ended(self):
        task_id = self.target(issue=None)
        self.assert_never_ended(task_id)

    def test_closed_pr_whose_successor_is_still_open_is_never_ended(self):
        self.gh.issue(ISSUE, state='OPEN')
        self.gh.pr(SUCCESSOR_PR, state='OPEN')
        task_id = self.target()
        successor = self.mk(published_pr=base.published(SUCCESSOR_PR))['task_id']
        self.set_lineage(successor, 'OPEN', kind='replan', replaces=[task_id])
        self.assert_never_ended(task_id)
        self.assert_untouched(successor)

    def test_closed_pr_whose_ended_successor_pr_is_not_merged_is_never_ended(self):
        self.gh.issue(ISSUE, state='OPEN')
        self.gh.pr(SUCCESSOR_PR, state='OPEN')
        task_id = self.target()
        successor = self.mk(published_pr=base.published(SUCCESSOR_PR))['task_id']
        self.set_lineage(successor, 'DROPPED', kind='replan', replaces=[task_id])
        self.assert_never_ended(task_id)

    def test_task_continued_by_another_task_is_never_ended(self):
        task_id = self.target()
        follower = self.mk(continues=task_id)['task_id']
        code, out = self.assert_never_ended(task_id)
        self.assertEqual(code, 0)
        self.assert_untouched(follower)

    def test_open_lineage_is_never_ended(self):
        for state in ('OPEN', 'PARKED'):
            with self.subTest(state=state):
                task_id = self.target()
                if state == 'OPEN':
                    self.set_lineage(task_id, 'OPEN')
                else:
                    # A ROOT is PARKED only on its own lineage id.
                    self.store.update(task_id, lineage={
                        'lineage_id': task_id, 'kind': 'root', 'parent': None,
                        'replaces': [], 'state': 'PARKED', 'reason': None,
                        'base_sha': None, 'recorded_at': base.STAMP})
                self.assert_never_ended(task_id)
                # Park the Task out of the way for the next subtest.
                self.store.abandon(task_id, pm_session_id=self.session,
                                   reason='abandoned in test')

    def test_task_an_open_task_replaces_is_never_ended(self):
        task_id = self.target()
        replacer = self.mk()['task_id']
        self.set_lineage(replacer, 'OPEN', kind='replan', replaces=[task_id])
        self.assert_never_ended(task_id)
        self.assert_untouched(replacer)

    def test_task_a_not_terminal_task_replaces_is_never_ended_whatever_its_lineage_state(self):
        # A replacer whose lineage was dropped, stopped, failed or closed is still an open
        # Task while it is not abandoned, merged into another Task or completed.
        for state in ('OPEN', 'CLOSED', 'DROPPED', 'STOPPED', 'FAILED_FINAL'):
            with self.subTest(state=state):
                task_id = self.target()
                replacer = self.mk()['task_id']
                self.set_lineage(replacer, state, kind='replan', replaces=[task_id])
                self.assert_never_ended(task_id)
                self.assert_untouched(replacer)
                self.assert_never_ended(task_id, execute=False)
                # Park the target out of the way for the next subtest.
                self.store.abandon(task_id, pm_session_id=self.session,
                                   reason='abandoned in test')

    def test_task_whose_only_replacer_is_terminal_is_ended(self):
        task_id = self.target()
        replacer = self.mk()['task_id']
        self.set_lineage(replacer, 'DROPPED', kind='replan', replaces=[task_id])
        self.store.abandon(replacer, pm_session_id=self.session, reason='abandoned in test')
        _, out = self.run_cli(execute=True)
        self.assertEqual(self.ended_ids(out), [task_id])

    def test_foreign_session_task_without_a_bound_pr_is_left_alone_and_reported(self):
        unbound = self.mk(issue=ISSUE, pm_session_id='pm-someone-else')['task_id']
        before = self.snapshot()
        code, out = self.run_cli(execute=True)
        self.assertEqual((code, out['ended'], out['visited']), (0, 0, 0))
        self.assertEqual((out['foreign'], out['foreign_tasks']), (1, [unbound]))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.gh.calls, [])
        self.assert_untouched(unbound)

    def test_terminal_foreign_session_task_is_not_reported(self):
        done = self.mk(issue=ISSUE, pm_session_id='pm-someone-else')['task_id']
        self.store.abandon(done, pm_session_id='pm-someone-else', reason='abandoned in test')
        _, out = self.run_cli(execute=True)
        self.assertEqual((out['foreign'], out['foreign_tasks']), (0, []))

    def test_already_terminal_tasks_are_never_selected(self):
        abandoned = self.target()
        self.store.abandon(abandoned, pm_session_id=self.session, reason='abandoned in test')
        marked = self.target()
        self.store.mark_merged_into(marked, merged_task_id='1' * 32, pr=base.PR)
        merged = self.mk(published_pr=base.published(CLOSED_PR), issue=ISSUE,
                         merge_attempt=base.merged_attempt(CLOSED_PR))['task_id']
        before = self.snapshot()
        code, out = self.run_cli(execute=True)
        self.assertEqual((code, out['visited'], out['ended'], out['refusals']), (0, 0, 0, {}))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.state(merged), 'COMPLETED')

    def test_unmerged_merge_attempt_is_a_doubt_and_skips_the_task(self):
        task_id = self.target()
        index = supersede_closure._Index(self.store)
        record = dict(self.store.get(task_id),
                      merge_attempt=dict(base.merged_attempt(CLOSED_PR), state='CLAIMED'))
        self.assertEqual(supersede_closure._local_check(record, index),
                         (supersede_closure._DOUBT, None))

    def test_successor_pr_merged_ends_the_task_even_with_an_open_issue(self):
        self.gh.issue(ISSUE, state='OPEN')
        self.gh.pr(SUCCESSOR_PR, state='MERGED', merged=True)
        task_id = self.target()
        successor = self.mk(published_pr=base.published(SUCCESSOR_PR), issue=ISSUE,
                            merge_attempt=base.merged_attempt(SUCCESSOR_PR))['task_id']
        self.set_lineage(successor, 'CLOSED', kind='replan', replaces=[task_id])
        _, out = self.run_cli(execute=True)
        self.assertEqual(self.ended_ids(out), [task_id])
        self.assertEqual(self.state(successor), 'COMPLETED')

    def test_closed_issue_ends_the_task_without_any_successor(self):
        task_id = self.target()
        _, out = self.run_cli(execute=True)
        self.assertEqual(self.ended_ids(out), [task_id])


class BoundPrTests(SupersedeBase):
    def test_a_repair_task_is_bound_through_its_continues_link(self):
        original = self.target(issue=None)
        repair = self.mk(continues=original, issue=ISSUE)['task_id']
        _, out = self.run_cli(execute=True)
        # The continued Task is never ended; the repair Task carries the bound PR.
        self.assertEqual(self.ended_ids(out), [repair])
        self.assert_untouched(original)
        self.assertEqual({call[2] for call in self.gh.calls if call[0] == 'pr'},
                         {str(CLOSED_PR)})

    def test_a_repair_task_is_bound_through_the_claim_that_names_it(self):
        repair = self.mk(issue=ISSUE)['task_id']
        claim = dict(base.repair_claim(repair), pr=CLOSED_PR, family=f'pr-{CLOSED_PR}')
        owner = self.mk(published_pr=base.published(CLOSED_PR),
                        review_repair_claims=[claim])['task_id']
        _, out = self.run_cli(execute=True)
        self.assertEqual(self.ended_ids(out), [repair])
        self.assert_untouched(owner)

    def test_two_different_bound_prs_are_a_doubt_and_skip_the_task(self):
        original = self.target(issue=None)
        repair = self.mk(continues=original, issue=ISSUE)['task_id']
        claim = dict(base.repair_claim(repair), pr=SUCCESSOR_PR, family=f'pr-{SUCCESSOR_PR}')
        self.mk(published_pr=base.published(SUCCESSOR_PR), review_repair_claims=[claim])
        self.gh.pr(SUCCESSOR_PR, state='OPEN')
        code, out = self.run_cli(execute=True)
        self.assertEqual(out['ended'], 0)
        self.assertEqual(out['skipped'], 1)
        self.assertEqual(out['refusals'], {supersede_closure.SUPERSEDE_CLOSURE_READ_DOUBT: 1})
        self.assertEqual(code, 1)
        self.assert_untouched(repair)


class ReadDoubtTests(SupersedeBase):
    def doubt(self, task_id, code=1):
        before = self.snapshot()
        got, out = self.run_cli(execute=True)
        self.assertEqual(got, code)
        self.assertEqual((out['ended'], out['skipped']), (0, 1))
        self.assertEqual(out['refusals'], {supersede_closure.SUPERSEDE_CLOSURE_READ_DOUBT: 1})
        self.assertEqual(self.snapshot(), before)
        self.assert_untouched(task_id)

    def test_failed_pr_read_skips_the_task_and_is_counted(self):
        task_id = self.target()
        self.gh.fail.add(('pr', CLOSED_PR))
        self.doubt(task_id)

    def test_failed_issue_read_skips_the_task_and_is_counted(self):
        task_id = self.target()
        self.gh.fail.add(('issue', ISSUE))
        self.doubt(task_id)

    def test_unparsable_or_mismatched_answers_skip_the_task(self):
        task_id = self.target()
        answers = (b'not json', b'[]', b'{}', b'', b'\xff',
                   json.dumps({'number': CLOSED_PR + 1, 'state': 'CLOSED',
                               'mergedAt': None}).encode(),
                   json.dumps({'number': CLOSED_PR, 'state': 'CLOSED',
                               'mergedAt': MERGED_AT}).encode(),
                   json.dumps({'number': CLOSED_PR, 'state': 'MERGED',
                               'mergedAt': None}).encode(),
                   json.dumps({'number': CLOSED_PR, 'state': 'WEIRD',
                               'mergedAt': None}).encode())
        for answer in answers:
            with self.subTest(answer=answer):
                self.gh.raw[('pr', CLOSED_PR)] = answer
                self.doubt(task_id)

    def test_a_raising_runner_skips_the_task(self):
        task_id = self.target()

        def broken(root, args):
            raise OSError('gh unavailable')
        before = self.snapshot()
        code, out = self.run_cli(execute=True, gh=broken)
        self.assertEqual((code, out['ended'], out['skipped']), (1, 0, 1))
        self.assertEqual(self.snapshot(), before)
        self.assert_untouched(task_id)

    def test_unknown_repository_makes_every_read_a_doubt(self):
        task_id = self.target()
        out = supersede_closure.supersede_closure(
            self.store, self.session, gh_runner=self.gh, root='.', repo=None, execute=True)
        self.assertEqual((out['ended'], out['skipped']), (0, 1))
        self.assertEqual(self.gh.calls, [])
        self.assert_untouched(task_id)

    def test_an_unreadable_record_skips_every_candidate(self):
        task_id = self.target()
        path = Path(self.root).resolve() / 'tasks' / ('f' * 32 + '.json')
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(b'{')
        self.doubt_with_unreadable(task_id)

    def doubt_with_unreadable(self, task_id):
        code, out = self.run_cli(execute=True)
        self.assertEqual((code, out['ended'], out['skipped'], out['unreadable']), (1, 0, 1, 1))
        self.assert_untouched(task_id)


class CapTests(SupersedeBase):
    def test_the_cap_is_honoured_and_reported(self):
        ids = [self.target() for _ in range(3)]
        code, out = self.run_cli(execute=True, max_tasks=2)
        self.assertEqual((code, out['max_tasks'], out['max_reached']), (0, 2, True))
        self.assertEqual((out['visited'], out['ended']), (2, 2))
        self.assertEqual(len([task for task in ids if self.state(task) == 'ABANDONED']), 2)
        # The next run finishes the rest, and then nothing is left.
        _, rest = self.run_cli(execute=True, max_tasks=2)
        self.assertEqual((rest['ended'], rest['max_reached']), (1, False))
        self.assertTrue(all(self.state(task) == 'ABANDONED' for task in ids))

    def test_the_dry_run_honours_the_cap_too(self):
        for _ in range(3):
            self.target()
        _, out = self.run_cli(max_tasks=1)
        self.assertEqual((out['would_end'], out['max_reached'], out['ended']), (1, True, 0))

    def test_the_default_cap_is_fifty_and_the_flag_only_lowers_it(self):
        self.assertEqual(supersede_closure.SUPERSEDE_CLOSURE_MAX, 50)
        self.target()
        for bad in (0, 51, -1, True, '3'):
            with self.subTest(bad=bad):
                before = self.snapshot()
                code, out = self.run_cli(execute=True, max_tasks=bad)
                self.assertEqual((code, out), (1, {'code': 'SUPERSEDE_CLOSURE_ARGS_INVALID'}))
                self.assertEqual(self.snapshot(), before)
        code, out = self.run_cli(max_tasks=50)
        self.assertEqual((code, out['max_tasks']), (0, 50))


class RecordVersionTests(SupersedeBase):
    def test_a_record_changed_after_the_scan_is_not_ended(self):
        task_id = self.target()
        self.gh.hook = lambda: self.store.mark_merged_into(
            task_id, merged_task_id='1' * 32, pr=base.PR)
        code, out = self.run_cli(execute=True)
        self.assertEqual(code, 1)
        self.assertEqual((out['visited'], out['ended'], out['unchanged']), (1, 0, 1))
        self.assertEqual(out['refusals'],
                         {supersede_closure.SUPERSEDE_CLOSURE_RECORD_CHANGED: 1})
        self.assertIsNone(self.store.get(task_id).get('abandonment'))
        self.assertEqual(out['tasks'][0]['state'], 'UNCHANGED')

    def test_the_writer_refuses_a_record_that_is_not_the_expected_version(self):
        task_id = self.target()
        stale = self.store.get(task_id)['record_sha256']
        self.store.mark_merged_into(task_id, merged_task_id='1' * 32, pr=base.PR)
        with self.assertRaises(LLMToolError) as caught:
            self.store.abandon(task_id, pm_session_id=self.session, reason='abandoned in test',
                               expected_record_sha256=stale)
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_RECORD_CHANGED')
        self.assertIsNone(self.store.get(task_id).get('abandonment'))

    def test_the_writer_ends_the_task_at_the_expected_version(self):
        task_id = self.target()
        current = self.store.get(task_id)['record_sha256']
        saved = self.store.abandon(task_id, pm_session_id=self.session,
                                   reason='abandoned in test', expected_record_sha256=current)
        self.assertEqual(saved['abandonment']['reason'], 'abandoned in test')

    def test_the_writer_refuses_a_malformed_expected_version(self):
        task_id = self.target()
        for bad in ('', 'abc', 'A' * 64, 5, ['0' * 64]):
            with self.subTest(bad=bad):
                with self.assertRaises(LLMToolError) as caught:
                    self.store.abandon(task_id, pm_session_id=self.session,
                                       reason='abandoned in test', expected_record_sha256=bad)
                self.assertEqual(caught.exception.task_store_error_code,
                                 'TASK_ABANDONMENT_INVALID')
        self.assert_untouched(task_id)

    def test_existing_abandon_callers_keep_their_behaviour(self):
        task_id = self.target()
        saved = self.store.abandon(task_id, pm_session_id=self.session,
                                   reason='abandoned in test')
        self.assertEqual(task_status.derive_state(saved), 'ABANDONED')
        again = self.store.abandon(task_id, pm_session_id=self.session,
                                   reason='abandoned in test')
        self.assertEqual(again['record_sha256'], saved['record_sha256'])
        with self.assertRaises(LLMToolError) as caught:
            self.store.abandon(task_id, pm_session_id=self.session, reason='another reason')
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_ABANDONMENT_CONFLICT')
        with self.assertRaises(LLMToolError) as caught:
            self.store.abandon(task_id, pm_session_id='pm-someone-else', reason='abandoned')
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_PM_SESSION_DENIED')

    def test_a_failed_write_is_one_counted_refusal_and_the_rest_still_end(self):
        first, second = self.target(), self.target()
        real = self.store.abandon
        failing = sorted((first, second))[0]

        def flaky(task_id, **kwargs):
            if task_id == failing:
                raise LLMToolError('TEST_ABANDON_REFUSED')
            return real(task_id, **kwargs)
        self.store.abandon = flaky
        code, out = self.run_cli(execute=True)
        self.assertEqual(code, 1)
        self.assertEqual((out['visited'], out['ended']), (2, 1))
        self.assertEqual(out['refusals'], {supersede_closure.SUPERSEDE_CLOSURE_FAILED: 1})
        self.assert_untouched(failing)


if __name__ == '__main__':
    unittest.main()

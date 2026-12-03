"""Tests for the merge-time renamed-import check (#3210, G-3210b).

The Git and GitHub reads are injected: a fake Git runner stands in for the D6
and read_merged_python_sources is replaced, so nothing here touches a
repository or the network. Source fixtures are tiny synthetic modules; none
holds a credential-shaped string.
"""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

root_dir = str(Path(__file__).resolve().parents[1])
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)

from llmtool import merge_import_gate, merge_tree_sources, task_advance
from llmtool.errors import LLMToolError

MAIN = '2' * 40
OTHER_MAIN = '3' * 40
HEAD = 'a' * 40
ROOT = '/fake/d6'

HELPER = 'tools/llmtool/llmtool/helper_mod.py'
USER = 'tools/llmtool/llmtool/user_mod.py'
BROKEN = 'tools/llmtool/llmtool/broken_mod.py'
MARKER = 'MARKER_THAT_MUST_NOT_BE_REPORTED'

HELPER_SOURCE = 'def new_name():\n    return 1\n'
USER_OK = 'from llmtool.helper_mod import new_name\n'
USER_RENAMED = f'from llmtool.helper_mod import old_name  # {MARKER}\n'
# Labelled synthetic: a file that does not parse is never a finding.
BROKEN_SOURCE = 'def broken(:\n'


def merged(**files):
    return merge_tree_sources.MergedSources(sources=dict(files))


class Proc:
    def __init__(self, returncode=0, stdout=b''):
        self.returncode = returncode
        self.stdout = stdout


class FakeGit:
    """A D6 stand-in: knows which commits it holds and what a fetch brings."""

    def __init__(self, have=(MAIN,), fetch_adds=(), fetch_head=None, fetch_ok=True,
                 fetch_raises=False):
        self.have = set(have)
        self.fetch_adds = set(fetch_adds)
        self.fetch_head = fetch_head
        self.fetch_ok = fetch_ok
        self.fetch_raises = fetch_raises
        self.calls = []

    def __call__(self, root, args):
        self.calls.append((root, list(args)))
        if args[:2] == ['cat-file', '-e']:
            sha = args[2].split('^')[0]
            return Proc(0 if sha in self.have else 1)
        if args == ['-c', 'gc.auto=0', '-c', 'maintenance.auto=0', 'fetch', 'origin', 'main']:
            if self.fetch_raises:
                raise OSError('fetch unavailable')
            if not self.fetch_ok:
                return Proc(1)
            self.have |= self.fetch_adds
            return Proc(0)
        if args == ['rev-parse', '--verify', 'FETCH_HEAD^{commit}']:
            if self.fetch_head is None:
                return Proc(1)
            return Proc(0, self.fetch_head.encode() + b'\n')
        raise AssertionError(f'unexpected Git command: {args}')

    @property
    def fetches(self):
        return [call for _root, call in self.calls if 'fetch' in call]


def run_check(git, reader=None, *, main=MAIN):
    reader = reader or (lambda *_args: merged(**{HELPER: HELPER_SOURCE, USER: USER_OK}))
    with patch.object(merge_tree_sources, 'read_merged_python_sources',
                      side_effect=reader) as read:
        result = merge_import_gate.check(ROOT, main, HEAD, git_runner=git)
    return result, read


class CheckTests(unittest.TestCase):
    def test_behind_and_clean_proceeds(self):
        git = FakeGit()
        result, read = run_check(git)
        self.assertIsNone(result)
        read.assert_called_once_with(ROOT, MAIN, HEAD)
        self.assertEqual(git.fetches, [])

    def test_unparsable_file_alone_is_not_a_refusal(self):
        git = FakeGit()
        result, _read = run_check(git, lambda *_a: merged(
            **{HELPER: HELPER_SOURCE, USER: USER_OK, BROKEN: BROKEN_SOURCE}))
        self.assertIsNone(result)

    def test_renamed_name_is_refused_and_named(self):
        result, _read = run_check(FakeGit(), lambda *_a: merged(
            **{HELPER: HELPER_SOURCE, USER: USER_RENAMED}))
        self.assertEqual(result['step'], 'MERGE_REFUSED')
        self.assertEqual(result['codes'], [merge_import_gate.IMPORT_NAME_REFUSED])
        self.assertEqual(result['result']['findings'], [
            {'path': USER, 'module': 'llmtool.helper_mod', 'name': 'old_name'}])
        self.assertEqual((result['result']['main'], result['result']['head']), (MAIN, HEAD))

    def test_every_finding_is_named_and_no_source_text_is_carried(self):
        other = 'tools/llmtool/llmtool/other_mod.py'
        result, _read = run_check(FakeGit(), lambda *_a: merged(**{
            HELPER: HELPER_SOURCE, USER: USER_RENAMED,
            other: f'from llmtool.helper_mod import gone_name  # {MARKER}\n'}))
        findings = result['result']['findings']
        self.assertEqual(
            sorted((item['path'], item['name']) for item in findings),
            [(other, 'gone_name'), (USER, 'old_name')])
        self.assertNotIn(MARKER, json.dumps(result))

    def test_main_missing_after_one_fetch_is_refused(self):
        git = FakeGit(have=(), fetch_head=MAIN)
        result, read = run_check(git)
        self.assertEqual(result['codes'], [merge_import_gate.MAIN_UNAVAILABLE])
        self.assertEqual(len(git.fetches), 1)
        self.assertEqual(git.fetches[0],
                         ['-c', 'gc.auto=0', '-c', 'maintenance.auto=0', 'fetch', 'origin', 'main'])
        read.assert_not_called()

    def test_main_missing_then_fetched_proceeds_with_one_fetch(self):
        git = FakeGit(have=(), fetch_adds=(MAIN,), fetch_head=MAIN)
        result, read = run_check(git)
        self.assertIsNone(result)
        self.assertEqual(len(git.fetches), 1)
        read.assert_called_once_with(ROOT, MAIN, HEAD)

    def test_fetched_main_that_differs_is_refused(self):
        git = FakeGit(have=(), fetch_adds=(MAIN, OTHER_MAIN), fetch_head=OTHER_MAIN)
        result, read = run_check(git)
        self.assertEqual(result['codes'], [merge_import_gate.MAIN_CHANGED])
        self.assertEqual(len(git.fetches), 1)
        read.assert_not_called()

    def test_fetch_failure_is_refused(self):
        for name, git in (
                ('nonzero exit', FakeGit(have=(), fetch_ok=False)),
                ('raises', FakeGit(have=(), fetch_raises=True)),
                ('no fetched head', FakeGit(have=(), fetch_adds=(MAIN,), fetch_head=None))):
            with self.subTest(name):
                result, read = run_check(git)
                self.assertEqual(result['codes'], [merge_import_gate.MAIN_UNAVAILABLE])
                read.assert_not_called()

    def test_main_sha_that_is_not_a_commit_hash_is_refused_with_no_git(self):
        for main in (None, 7, 'e' * 39, 'z' * 40, ''):
            with self.subTest(main=main):
                git = FakeGit()
                result, read = run_check(git, main=main)
                self.assertEqual(result['codes'], [merge_import_gate.MAIN_UNAVAILABLE])
                self.assertEqual(git.calls, [])
                read.assert_not_called()

    def test_sources_refusal_keeps_its_code_visible(self):
        for code in sorted(merge_tree_sources.REFUSAL_CODES):
            error = LLMToolError('Merged sources are unavailable; details omitted')
            error.completion_code = code
            with self.subTest(code=code):
                result, _read = run_check(FakeGit(), side_effect_raises(error))
                self.assertEqual(result['step'], 'MERGE_REFUSED')
                self.assertEqual(result['codes'], [merge_import_gate.SOURCES_REFUSED, code])
                self.assertEqual(result['result'], {'sources_code': code})

    def test_unexpected_read_failure_fails_closed_as_a_git_failure(self):
        result, _read = run_check(FakeGit(), side_effect_raises(RuntimeError('boom')))
        self.assertEqual(result['codes'], [merge_import_gate.SOURCES_REFUSED,
                                           merge_tree_sources.GIT_FAILED])

    def test_conflict_github_did_not_report_is_refused(self):
        conflict = merge_tree_sources.MergeConflict(paths=('tools/llmtool/llmtool/a.py',))
        result, _read = run_check(FakeGit(), lambda *_a: conflict)
        self.assertEqual(result['codes'], [merge_import_gate.CONFLICT])
        self.assertEqual(result['result'], {'conflict_paths': ['tools/llmtool/llmtool/a.py']})

    def test_unusable_read_result_fails_closed(self):
        result, _read = run_check(FakeGit(), lambda *_a: {'sources': {}})
        self.assertEqual(result['codes'], [merge_import_gate.CHECK_FAILED])

    def test_checker_failure_fails_closed(self):
        with patch.object(merge_import_gate.import_name_check, 'renamed_name_references',
                          side_effect=RuntimeError('boom')):
            result, _read = run_check(FakeGit())
        self.assertEqual(result['codes'], [merge_import_gate.CHECK_FAILED])


def side_effect_raises(error):
    def reader(*_args):
        raise error
    return reader


# --- wiring in task_advance._merge_once ------------------------------------


class Store:
    def __init__(self):
        self.updates = []

    def compare_and_update(self, task_id, expected=None, **kwargs):
        self.updates.append((task_id, expected, kwargs))
        return True


def pr_payload(mergeable=True):
    return {'number': 1, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
            'mergeable': mergeable, 'mergeable_state': 'clean'}


def github_get_for(compare_reply):
    def github_get(path):
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            return {'total_count': 1, 'check_runs': [{
                'id': 101, 'name': 'check (docs)', 'head_sha': HEAD,
                'status': 'completed', 'conclusion': 'success'}]}
        if path == 'pulls/1/files?per_page=100':
            return [{'filename': 'docs/guide.md'}]
        if path == 'issues/1/comments?per_page=100':
            return []
        if path == 'pulls/1':
            return pr_payload()
        if path == 'branches/main':
            return {'commit': {'sha': MAIN}}
        if path.startswith('compare/'):
            return compare_reply
        return {}
    return github_get


def merge_once(compare_reply, reader, git, *, plan=False):
    record = {
        'task_id': 'task-merge-import-gate-1', 'record_sha256': '1' * 64,
        'review_dispatch_claim': [{'pr': 1, 'head_sha': HEAD, 'state': 'COMPLETED',
                                   'version': 1, 'review_result': {'verdict': 'PASS'}}],
    }
    events = [{'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1,
               'outcome': 'REVIEW_PASS'}]
    store, gh_calls = Store(), []

    def gh_runner(_root, args):
        gh_calls.append(list(args))
        return Proc(0)

    kwargs = {'plan': True} if plan else {}
    with patch.object(task_advance, '_publish_run_git', git), \
         patch.object(merge_tree_sources, 'read_merged_python_sources',
                      side_effect=reader) as read:
        outcome = task_advance._merge_once(
            store=store, record=record, number=1, head=HEAD, pr=pr_payload(),
            events=events, github_get=github_get_for(compare_reply),
            gh_runner=gh_runner, root=ROOT, sleep_fn=lambda _seconds: None, **kwargs)
    return outcome, store, gh_calls, read


BEHIND = {'status': 'behind', 'behind_by': 2}
DIVERGED = {'status': 'diverged', 'ahead_by': 5, 'behind_by': 3}
CLEAN = lambda *_a: merged(**{HELPER: HELPER_SOURCE, USER: USER_OK})
RENAMED = lambda *_a: merged(**{HELPER: HELPER_SOURCE, USER: USER_RENAMED})


class WiringTests(unittest.TestCase):
    def test_behind_and_clean_merges(self):
        for name, compare in (('behind', BEHIND), ('diverged', DIVERGED)):
            with self.subTest(name):
                outcome, store, gh_calls, read = merge_once(compare, CLEAN, FakeGit())
                self.assertEqual(outcome['step'], 'MERGED')
                read.assert_called_once_with(ROOT, MAIN, HEAD)
                self.assertEqual(sum(call[:2] == ['pr', 'merge'] for call in gh_calls), 1)
                self.assertTrue(store.updates)

    def test_behind_with_a_renamed_name_is_refused_before_any_claim_or_merge(self):
        for name, compare in (('behind', BEHIND), ('diverged', DIVERGED)):
            with self.subTest(name):
                outcome, store, gh_calls, _read = merge_once(compare, RENAMED, FakeGit())
                self.assertEqual(outcome['step'], 'MERGE_REFUSED')
                self.assertEqual(outcome['codes'], [merge_import_gate.IMPORT_NAME_REFUSED])
                self.assertEqual(outcome['result']['findings'], [
                    {'path': USER, 'module': 'llmtool.helper_mod', 'name': 'old_name'}])
                self.assertEqual(gh_calls, [])
                self.assertEqual(store.updates, [])

    def test_ahead_or_identical_runs_no_check_and_no_git(self):
        for status in ('ahead', 'identical'):
            with self.subTest(status):
                git = FakeGit()
                with patch.object(merge_import_gate, 'check') as check:
                    outcome, _store, _gh, read = merge_once({'status': status}, RENAMED, git)
                self.assertEqual(outcome['step'], 'MERGED')
                check.assert_not_called()
                read.assert_not_called()
                self.assertEqual(git.calls, [])

    def test_main_missing_after_fetch_is_refused_before_any_claim_or_merge(self):
        git = FakeGit(have=(), fetch_head=MAIN)
        outcome, store, gh_calls, read = merge_once(BEHIND, CLEAN, git)
        self.assertEqual(outcome['step'], 'MERGE_REFUSED')
        self.assertEqual(outcome['codes'], [merge_import_gate.MAIN_UNAVAILABLE])
        self.assertEqual(len(git.fetches), 1)
        read.assert_not_called()
        self.assertEqual((gh_calls, store.updates), ([], []))

    def test_main_fetched_into_the_d6_then_merges(self):
        git = FakeGit(have=(), fetch_adds=(MAIN,), fetch_head=MAIN)
        outcome, _store, _gh, read = merge_once(BEHIND, CLEAN, git)
        self.assertEqual(outcome['step'], 'MERGED')
        self.assertEqual(len(git.fetches), 1)
        self.assertEqual(git.fetches[0],
                         ['-c', 'gc.auto=0', '-c', 'maintenance.auto=0', 'fetch', 'origin', 'main'])
        read.assert_called_once_with(ROOT, MAIN, HEAD)

    def test_sources_refusal_is_refused_before_any_claim_or_merge(self):
        error = LLMToolError('Merged sources are unavailable; details omitted')
        error.completion_code = merge_tree_sources.LIMIT_EXCEEDED
        outcome, store, gh_calls, _read = merge_once(
            BEHIND, side_effect_raises(error), FakeGit())
        self.assertEqual(outcome['step'], 'MERGE_REFUSED')
        self.assertEqual(outcome['codes'], [merge_import_gate.SOURCES_REFUSED,
                                            merge_tree_sources.LIMIT_EXCEEDED])
        self.assertEqual((gh_calls, store.updates), ([], []))

    def test_main_gate_reports_main_only_when_behind(self):
        for compare, expected in ((BEHIND, {'main_sha': MAIN}),
                                  (DIVERGED, {'main_sha': MAIN}),
                                  ({'status': 'ahead'}, {}),
                                  ({'status': 'identical'}, {})):
            with self.subTest(compare=compare):
                main_out = {}
                code, _behind_by = task_advance._merge_main_gate(
                    HEAD, github_get_for(compare), pr_payload(), main_out=main_out)
                self.assertIsNone(code)
                self.assertEqual(main_out, expected)

    def test_main_gate_without_main_out_is_unchanged(self):
        self.assertEqual(task_advance._merge_main_gate(
            HEAD, github_get_for(BEHIND), pr_payload()), (None, 2))
        self.assertEqual(task_advance._merge_main_gate(
            HEAD, github_get_for({'status': 'ahead'}), pr_payload()), (None, 0))


class PlanModeTests(unittest.TestCase):
    def test_plan_reports_the_same_refusal_and_writes_nothing(self):
        real = merge_once(BEHIND, RENAMED, FakeGit())
        planned, store, gh_calls, _read = merge_once(BEHIND, RENAMED, FakeGit(), plan=True)
        self.assertEqual(planned, real[0])
        self.assertEqual((gh_calls, store.updates), ([], []))

    def test_plan_with_a_clean_merge_proceeds_and_writes_nothing(self):
        planned, store, gh_calls, read = merge_once(BEHIND, CLEAN, FakeGit(), plan=True)
        self.assertEqual(planned['step'], 'MERGED')
        read.assert_called_once_with(ROOT, MAIN, HEAD)
        self.assertEqual((gh_calls, store.updates), ([], []))

    def test_plan_may_fetch_main_into_the_d6_but_writes_no_task_state(self):
        git = FakeGit(have=(), fetch_adds=(MAIN,), fetch_head=MAIN)
        planned, store, gh_calls, _read = merge_once(BEHIND, CLEAN, git, plan=True)
        self.assertEqual(planned['step'], 'MERGED')
        self.assertEqual(len(git.fetches), 1)
        self.assertEqual((gh_calls, store.updates), ([], []))

    def test_plan_with_main_missing_after_fetch_is_refused_like_a_real_run(self):
        real = merge_once(BEHIND, CLEAN, FakeGit(have=(), fetch_head=MAIN))
        planned, store, gh_calls, _read = merge_once(
            BEHIND, CLEAN, FakeGit(have=(), fetch_head=MAIN), plan=True)
        self.assertEqual(planned, real[0])
        self.assertEqual(planned['codes'], [merge_import_gate.MAIN_UNAVAILABLE])
        self.assertEqual((gh_calls, store.updates), ([], []))

    def test_plan_for_an_ahead_head_runs_no_check(self):
        git = FakeGit()
        planned, _store, _gh, read = merge_once({'status': 'ahead'}, RENAMED, git, plan=True)
        self.assertEqual(planned['step'], 'MERGED')
        read.assert_not_called()
        self.assertEqual(git.calls, [])


if __name__ == '__main__':
    unittest.main()

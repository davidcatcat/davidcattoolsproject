"""#3202: a review repair whose findings name a file outside read and write is refused.

The refusal happens before any claim, repair Task or count, with a fixed code
that lists the paths and names the spec-correction route. Short repository
paths and module paths resolve to exactly one file at the reviewed commit; an
ambiguous name is reported and never guessed; a name that is no file is
ignored. Initial dispatch keeps its advisory behaviour.
"""

import io
import os
import subprocess
import tempfile
import types
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

from llmtool import read_scope_advice, review_repair, task_advance, task_submission_cli
from llmtool.errors import LLMToolError

import review_trust_fixture
import worker_policy_fixture
from test_review_repair import EXECUTOR, HEAD, PR, TASK, TempTaskStore, _record

BASE = 'tools/llmtool/llmtool/developer_routes/base.py'
CLAUDE = 'tools/llmtool/llmtool/developer_routes/claude.py'
ROUTES_INIT = 'tools/llmtool/llmtool/developer_routes/__init__.py'
PKG_INIT = 'tools/llmtool/llmtool/__init__.py'
REPAIR = 'tools/llmtool/llmtool/review_repair.py'
HELPERS_A = 'tools/llmtool/llmtool/a_area/helpers.py'
HELPERS_B = 'tools/llmtool/llmtool/b_area/helpers.py'
TEST_REPAIR = 'tools/llmtool/tests/test_review_repair.py'
FILES = sorted([BASE, CLAUDE, ROUTES_INIT, PKG_INIT, REPAIR, HELPERS_A, HELPERS_B,
                TEST_REPAIR, 'docs/ci/README.md'])


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class ResolveNamedTest(unittest.TestCase):
    def resolve(self, text):
        return read_scope_advice.resolve_named([text], FILES)

    def test_full_path_resolves_to_one_file(self):
        self.assertEqual(self.resolve('see ' + BASE + ' for the fix'), ([BASE], []))

    def test_short_path_resolves_to_the_same_file(self):
        self.assertEqual(self.resolve('F1 developer_routes/base.py:42 is wrong'), ([BASE], []))
        self.assertEqual(self.resolve('Edit developer_routes/base.py.'), ([BASE], []))

    def test_full_and_short_path_give_one_entry(self):
        self.assertEqual(self.resolve(BASE + ' and developer_routes/base.py'), ([BASE], []))

    def test_module_path_resolves(self):
        self.assertEqual(self.resolve('llmtool.developer_routes.base misses a check'),
                         ([BASE], []))
        self.assertEqual(self.resolve('in developer_routes.claude'), ([CLAUDE], []))

    def test_package_module_path_resolves_to_its_init(self):
        self.assertEqual(self.resolve('llmtool.developer_routes exports it'),
                         ([ROUTES_INIT], []))

    def test_ambiguous_short_path_is_reported_and_not_guessed(self):
        resolved, ambiguous = self.resolve('helpers.py is wrong')
        self.assertEqual(resolved, [])
        self.assertEqual(ambiguous, [('helpers.py', (HELPERS_A, HELPERS_B))])
        resolved, ambiguous = self.resolve('__init__.py is wrong')
        self.assertEqual(resolved, [])
        self.assertEqual([label for label, _matches in ambiguous], ['__init__.py'])

    def test_a_longer_short_path_removes_the_ambiguity(self):
        self.assertEqual(self.resolve('a_area/helpers.py'), ([HELPERS_A], []))

    def test_nonexistent_names_are_ignored(self):
        text = ('developer_routes/missing.py, llmtool.no_such_module, os.path, e.g. and '
                'tools/llmtool/llmtool/gone.py; see https://example.invalid/x/base.py')
        self.assertEqual(self.resolve(text), ([], []))

    def test_no_files_resolves_nothing(self):
        self.assertEqual(read_scope_advice.resolve_named([BASE], []), ([], []))
        self.assertEqual(read_scope_advice.resolve_named([BASE], None), ([], []))

    def test_missing_read_paths_with_files_finds_short_paths(self):
        found = read_scope_advice.missing_read_paths(
            texts=['developer_routes/base.py', 'helpers.py'], read_paths=[REPAIR],
            write_paths=[], exists=lambda _path: False, files=FILES)
        self.assertEqual(found, [BASE])

    def test_missing_read_paths_without_files_is_unchanged(self):
        found = read_scope_advice.missing_read_paths(
            texts=['developer_routes/base.py ' + BASE], read_paths=[], write_paths=[],
            exists=lambda path: path == BASE)
        self.assertEqual(found, [BASE])
        self.assertEqual(read_scope_advice.missing_read_paths(
            texts=['developer_routes/base.py'], read_paths=[], write_paths=[],
            exists=lambda _path: True), [])


class OutOfScopeTest(unittest.TestCase):
    def check(self, text, read=(), write=()):
        return read_scope_advice.out_of_scope_paths(
            texts=[text], read_paths=list(read), write_paths=list(write), files=FILES)

    def test_file_in_neither_list_is_missing(self):
        self.assertEqual(self.check('developer_routes/base.py', read=[REPAIR]), ([BASE], []))

    def test_file_in_read_or_write_is_not_missing(self):
        self.assertEqual(self.check('developer_routes/base.py', read=[BASE]), ([], []))
        self.assertEqual(self.check('developer_routes/base.py', write=[BASE]), ([], []))

    def test_directory_entry_covers_files_under_it(self):
        self.assertEqual(
            self.check('developer_routes/base.py', read=['tools/llmtool/llmtool']), ([], []))
        self.assertEqual(
            self.check('developer_routes/base.py', read=['tools/llmtool/llm']), ([BASE], []))

    def test_ambiguous_name_is_never_missing(self):
        missing, ambiguous = self.check('helpers.py')
        self.assertEqual(missing, [])
        self.assertEqual([label for label, _matches in ambiguous], ['helpers.py'])


class RepoFilesTest(unittest.TestCase):
    def test_lists_code_and_doc_files_at_the_commit_only(self):
        with tempfile.TemporaryDirectory() as root:
            env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                       GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')
            subprocess.run(['git', 'init', '-q', root], check=True, env=env)
            Path(root, 'pkg').mkdir()
            Path(root, 'pkg/a.py').write_text('x')
            Path(root, 'pkg/data.bin').write_text('x')
            subprocess.run(['git', '-C', root, 'add', '-A'], check=True, env=env)
            subprocess.run(['git', '-C', root, '-c', 'commit.gpgsign=false', 'commit', '-qm', 'a'],
                           check=True, env=env)
            Path(root, 'pkg/untracked.py').write_text('x')
            self.assertEqual(read_scope_advice.repo_files(root), ['pkg/a.py'])

    def test_unreadable_listing_gives_none(self):
        failed = types.SimpleNamespace(returncode=128, stdout=b'')
        self.assertIsNone(read_scope_advice.repo_files('/x', runner=lambda *a, **k: failed))

        def boom(*_args, **_kwargs):
            raise OSError('no git')
        self.assertIsNone(read_scope_advice.repo_files('/x', runner=boom))


def _verdict(*finding_lines):
    body = ('<!-- activity: type=review_verdict actor=Claude target=PM status=FIX -->\n'
            f'Verdict: FAIL | Version: v1 | HEAD: {HEAD}\n' +
            ''.join(line + '\n' for line in finding_lines))
    return {'id': 9, 'body': body, 'created_at': '2026-10-27T01:00:00Z',
            'updated_at': '2026-10-27T01:00:00Z'}


class RepairScopeGateTest(unittest.TestCase):
    """repair_review with a review FAIL whose findings name files."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        record = _record()
        record['developer']['read_paths'] = [REPAIR]
        record['developer']['write_paths'] = [REPAIR]
        self.store = TempTaskStore(self.temp.name, record)
        self.calls = []
        self.recorded = []
        which = patch.object(review_repair.shutil, 'which', return_value='/usr/bin/codex')
        which.start()
        self.addCleanup(which.stop)
        worker_policy_fixture.install(self)
        self.addCleanup(self.temp.cleanup)
        self.files = FILES
        files = patch.object(review_repair, '_reviewed_commit_files',
                             side_effect=lambda *_a, **_k: self.files)
        files.start()
        self.addCleanup(files.stop)

    def dispatch(self, *finding_lines, **kwargs):
        def adapter(**request):
            self.calls.append(request)
            return {'status': 'DISPATCHED', 'head': HEAD}

        def recorder(**request):
            self.recorded.append(request)
            return {'task_id': request['repair_task_id'], 'pm_assignment': {
                'acceptance': list(request['developer']['acceptance']) + ['bounded']}}
        comment = _verdict(*finding_lines)
        decision = type('Decision', (), {'allowed': True})()
        with patch.object(review_repair.worker_dispatch, 'evaluate', return_value=decision):
            return review_repair.repair_review(
                store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
                github_get=lambda _path: [comment], dispatch_adapter=adapter,
                current_head=lambda _task, _executor: HEAD, repair_task_recorder=recorder,
                **kwargs)

    def refused(self, *finding_lines, **kwargs):
        before = self.store.get(TASK)
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(LLMToolError) as caught:
            self.dispatch(*finding_lines, **kwargs)
        # Nothing was claimed, counted, recorded or dispatched.
        self.assertEqual(self.store.get(TASK), before)
        self.assertFalse(self.store.get(TASK).get('review_repair_claims'))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.store.task_ids(), [TASK])
        return caught.exception, err.getvalue()

    def test_full_path_outside_scope_is_refused_with_code_and_paths(self):
        error, shown = self.refused('Finding: F1 [High] ' + BASE + ':10 misses a check')
        self.assertEqual(error.review_repair_code, 'REPAIR_READ_SCOPE_MISSING')
        self.assertEqual(error.review_repair_paths, (BASE,))
        for text in (str(error), shown):
            self.assertIn('REPAIR_READ_SCOPE_MISSING', text)
            self.assertIn(BASE, text)
            self.assertIn('correct the Task spec', text)
            self.assertIn('read_paths', text)

    def test_short_path_resolving_to_one_file_is_refused(self):
        error, _shown = self.refused('Finding: F1 [High] developer_routes/base.py:10 is wrong')
        self.assertEqual(error.review_repair_code, 'REPAIR_READ_SCOPE_MISSING')
        self.assertEqual(error.review_repair_paths, (BASE,))

    def test_full_and_short_path_to_one_file_list_it_once(self):
        error, _shown = self.refused(
            'Finding: F1 [High] ' + BASE + ' is wrong',
            'Finding: F2 [Medium] developer_routes/base.py also')
        self.assertEqual(error.review_repair_paths, (BASE,))

    def test_module_path_is_refused(self):
        error, _shown = self.refused('Finding: F1 [High] llmtool.developer_routes.claude fails')
        self.assertEqual(error.review_repair_paths, (CLAUDE,))

    def test_every_outside_file_is_listed_sorted(self):
        error, shown = self.refused(
            'Finding: F1 [High] developer_routes/claude.py wrong',
            'Finding: F2 [High] developer_routes/base.py wrong')
        self.assertEqual(error.review_repair_paths, (BASE, CLAUDE))
        self.assertIn(BASE + ', ' + CLAUDE, shown)

    def test_advance_path_is_refused_the_same_way(self):
        error, _shown = self.refused(
            'Finding: F1 [High] developer_routes/base.py:10 is wrong', auto=True)
        self.assertEqual(error.review_repair_code, 'REPAIR_READ_SCOPE_MISSING')
        self.assertEqual(task_advance._refusal(error, 'review_repair_code'),
                         'REPAIR_READ_SCOPE_MISSING')

    def test_ambiguous_short_path_is_not_guessed_and_repair_proceeds(self):
        result = self.dispatch('Finding: F1 [High] helpers.py is wrong')
        self.assertEqual(result['attempt'], 1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.store.get(TASK)['review_repair_claims']), 1)

    def test_nonexistent_path_is_ignored_and_repair_proceeds(self):
        result = self.dispatch(
            'Finding: F1 [High] developer_routes/missing.py:3 is wrong',
            'Finding: F2 [High] tools/llmtool/llmtool/gone.py is wrong')
        self.assertEqual(result['attempt'], 1)
        self.assertEqual(len(self.calls), 1)

    def test_path_already_in_read_proceeds(self):
        result = self.dispatch('Finding: F1 [High] review_repair.py:10 is wrong')
        self.assertEqual(result['attempt'], 1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.store.get(TASK)['review_repair_claims'][0]['state'], 'DISPATCHED')

    def test_path_already_in_write_proceeds(self):
        record = self.store.get(TASK)
        record['developer']['read_paths'] = [TEST_REPAIR]
        record['developer']['write_paths'] = [BASE]
        self.store = TempTaskStore(self.temp.name, record)
        result = self.dispatch('Finding: F1 [High] developer_routes/base.py:10 is wrong')
        self.assertEqual(result['attempt'], 1)

    def test_path_under_a_read_directory_proceeds(self):
        record = self.store.get(TASK)
        record['developer']['read_paths'] = ['tools/llmtool/llmtool']
        self.store = TempTaskStore(self.temp.name, record)
        result = self.dispatch('Finding: F1 [High] developer_routes/base.py:10 is wrong')
        self.assertEqual(result['attempt'], 1)

    def test_non_blocking_finding_naming_an_outside_file_proceeds(self):
        result = self.dispatch(
            'Finding: F1 [High] review_repair.py:10 is wrong',
            'Finding: F2 [Low] developer_routes/base.py:10 style only',
            'Finding: F3 [Advisory] developer_routes/claude.py:10 style only')
        self.assertEqual(result['attempt'], 1)

    def test_prose_outside_finding_lines_does_not_refuse(self):
        result = self.dispatch('I also read developer_routes/base.py; it is fine.',
                               'Finding: F1 [High] review_repair.py:10 is wrong')
        self.assertEqual(result['attempt'], 1)

    def test_unknown_file_list_does_not_refuse(self):
        self.files = None
        result = self.dispatch('Finding: F1 [High] developer_routes/base.py:10 is wrong')
        self.assertEqual(result['attempt'], 1)

class ReviewedCommitFilesTest(unittest.TestCase):
    """The production lookup, with the setUp patch of the gate tests absent."""

    def test_lists_files_of_the_registered_d6_at_the_commit(self):
        seen = []
        registration = types.SimpleNamespace(root='/registered/d6')

        def listing(root, commit):
            seen.append((root, commit))
            return FILES
        with patch.object(review_repair, '_registered_d6',
                          return_value=(registration, object())), \
             patch.object(read_scope_advice, 'repo_files', side_effect=listing):
            files = review_repair._reviewed_commit_files({'task_id': TASK}, EXECUTOR, HEAD)
        self.assertEqual(files, FILES)
        self.assertEqual(seen, [('/registered/d6', HEAD)])

    def test_unregistered_d6_gives_none(self):
        with patch.object(review_repair, '_registered_d6',
                          side_effect=LLMToolError('moved')):
            self.assertIsNone(
                review_repair._reviewed_commit_files({'task_id': TASK}, EXECUTOR, HEAD))


def _git_repo(root, files):
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
               GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')
    subprocess.run(['git', 'init', '-q', root], check=True, env=env)
    for name in files:
        path = Path(root, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('x')
    subprocess.run(['git', '-C', root, 'add', '-A'], check=True, env=env)
    subprocess.run(['git', '-C', root, '-c', 'commit.gpgsign=false', 'commit', '-qm', 'a'],
                   check=True, env=env)


class InitialDispatchStaysAdvisoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        _git_repo(self.temp.name, FILES)
        self.store = Mock()
        self.store.get.return_value = {'pm_assignment': {'goal': 'g'}, 'request': 'r'}

    def args(self, acceptance):
        return types.SimpleNamespace(
            task_id='1' * 32, provider='agy', acceptance=acceptance, read_path=[REPAIR],
            write_path=[REPAIR], repair_packet=None, high_debug_task=None,
            read_scope_reason=None, read_scope_check=False, timeout=None,
            reassign_from=None, cwd=self.temp.name)

    def advice(self, acceptance):
        items = task_submission_cli._scope_advice_items(self.args(acceptance), self.store)
        return {(value['kind'], value['path']) for value in items}

    def test_short_and_module_paths_are_advice_items(self):
        found = self.advice(['Match developer_routes/base.py and llmtool.developer_routes.claude'])
        self.assertIn(('READ_MISSING', BASE), found)
        self.assertIn(('READ_MISSING', CLAUDE), found)

    def test_ambiguous_short_path_is_advice_and_not_missing(self):
        found = self.advice(['Check helpers.py'])
        self.assertIn(('READ_AMBIGUOUS', 'helpers.py'), found)
        self.assertNotIn(('READ_MISSING', HELPERS_A), found)
        self.assertNotIn(('READ_MISSING', HELPERS_B), found)

    def test_nonexistent_short_path_gives_no_advice(self):
        found = self.advice(['Check developer_routes/missing.py'])
        self.assertFalse([key for key in found if key[0] in ('READ_MISSING', 'READ_AMBIGUOUS')])

    def test_dispatch_still_runs_and_is_never_refused(self):
        err = io.StringIO()
        with redirect_stderr(err):
            result = task_submission_cli._delegate_with_scope_advice(
                self.args(['Match developer_routes/base.py']), self.store, lambda: 7)
        self.assertEqual(result, 7)
        self.assertIn('SCOPE_ADVICE', err.getvalue())
        self.assertIn(BASE, err.getvalue())
        self.assertNotIn('REPAIR_READ_SCOPE_MISSING', err.getvalue())

    def test_advice_still_works_when_the_files_cannot_be_listed(self):
        with patch.object(read_scope_advice, 'repo_files', return_value=None), \
             patch.object(read_scope_advice, 'git_exists', return_value=lambda path: path == BASE):
            found = self.advice(['Match ' + BASE + ' and developer_routes/base.py'])
        self.assertIn(('READ_MISSING', BASE), found)


if __name__ == '__main__':
    unittest.main()

"""#3560 reader for one GitHub check result and its push-workflow binding.

Every repository, commit, check name, workflow path and id here is made up for
these tests.  The tests drive the reader only through the injected read
function; they use no network, file, Git, ``gh`` or credential access, apart
from reading the module's own source and package files to pin its imports.
"""

import ast
from pathlib import Path
import re
import unittest
from unittest import mock

from llmtool import github_check_fetch as fetch_module
from llmtool import github_check_reader as g
from llmtool import github_check_result as result_module
from llmtool import github_run_binding as binding_module

REPO = 'example-owner/example-repo'
OTHER_REPO = 'example-owner/other-repo'
HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
CHECK = 'synthetic unit tests'
WORKFLOW = '.github/workflows/synthetic-ci.yml'
OTHER_WORKFLOW = '.github/workflows/synthetic-other.yml'
APP = 4242
OTHER_APP = 2424
SUITE = 9001
OTHER_SUITE = 9002

ALL_CODES = g.REFUSAL_CODES | binding_module.REFUSAL_CODES
BOUND = binding_module.GITHUB_RUN_BOUND


def _page(path):
    return int(re.search(r'[?&]page=(\d+)', path).group(1))


def _suite(path):
    return int(re.search(r'[?&]check_suite_id=(\d+)', path).group(1))


def _check_run(run_id, suite_id=SUITE, name=CHECK, head_sha=HEAD, app_id=APP,
               status='completed', conclusion='success'):
    return {
        'id': run_id,
        'name': name,
        'head_sha': head_sha,
        'status': status,
        'conclusion': conclusion,
        'app': {'id': app_id},
        'check_suite': {'id': suite_id},
    }


def _check_listing(*runs, total=None):
    items = list(runs)
    return {
        'total_count': len(items) if total is None else total,
        'check_runs': items,
    }


def _workflow_run(suite_id=SUITE, head_sha=HEAD, event='push', path=WORKFLOW,
                  repository=REPO, head_repository=REPO):
    return {
        'id': 501,
        'check_suite_id': suite_id,
        'head_sha': head_sha,
        'event': event,
        'path': path,
        'repository': {'full_name': repository},
        'head_repository': {'full_name': head_repository},
    }


def _workflow_listing(*runs, total=None):
    items = list(runs)
    return {
        'total_count': len(items) if total is None else total,
        'workflow_runs': items,
    }


class Read:
    """A recording injected read function over synthetic GitHub answers."""

    def __init__(self, check_pages, workflow_answer=None):
        self.check_pages = list(check_pages)
        self.workflow_answer = workflow_answer
        self.calls = []

    def __call__(self, path, max_bytes=None):
        self.calls.append((path, max_bytes))
        if 'check-runs' in path:
            page = _page(path)
            if 1 <= page <= len(self.check_pages):
                return self.check_pages[page - 1]
            raise RuntimeError('synthetic missing check-runs page')
        if 'actions/runs' in path:
            suite_id = _suite(path)
            page = _page(path)
            if self.workflow_answer is not None:
                return self.workflow_answer(suite_id, page)
            return _workflow_listing(_workflow_run(suite_id=suite_id))
        raise RuntimeError('synthetic unexpected read path')

    @property
    def paths(self):
        return [path for path, _ in self.calls]

    def binding_paths(self):
        return [path for path in self.paths if 'actions/runs' in path]


def _read(*check_pages, **kwargs):
    return g.read_check_result(
        Read(check_pages, kwargs.pop('workflow_answer', None)),
        kwargs.pop('repository', REPO),
        kwargs.pop('head_sha', HEAD),
        kwargs.pop('check_name', CHECK),
        kwargs.pop('app_id', APP),
        kwargs.pop('workflow_path', WORKFLOW),
        **kwargs,
    )


class PassTest(unittest.TestCase):
    def test_bound_push_pass_gives_the_pass_result_and_binding(self):
        answer = _read(_check_listing(_check_run(7)))
        self.assertIsInstance(answer, g.CheckRead)
        self.assertEqual(answer.result,
                         result_module.CheckResult(
                             result_module.CHECK_RESULT_PASS, 7))
        self.assertEqual((answer.status, answer.run_id), ('PASS', 7))
        self.assertEqual(answer.binding, binding_module.GITHUB_RUN_BOUND)
        self.assertEqual(answer['result'], answer.result)
        self.assertEqual(answer['binding'], binding_module.GITHUB_RUN_BOUND)

    def test_request_paths_name_only_validated_values(self):
        read = Read([_check_listing(_check_run(7))])
        answer = g.read_check_result(read, REPO, HEAD, CHECK, APP, WORKFLOW)
        self.assertEqual(answer.binding, binding_module.GITHUB_RUN_BOUND)
        check_paths = [path for path in read.paths if 'check-runs' in path]
        self.assertTrue(check_paths)
        self.assertTrue(check_paths[0].startswith(
            f'repos/{REPO}/commits/{HEAD}/check-runs'))
        self.assertIn('synthetic%20unit%20tests', check_paths[0])
        self.assertEqual([path for path in read.paths if 'actions/runs' in path],
                         [f'repos/{REPO}/actions/runs?check_suite_id={SUITE}'
                          '&per_page=100&page=1'])

    def test_raw_json_text_and_bytes_are_read_as_objects(self):
        import json
        listing = _check_listing(_check_run(7))
        for raw in (json.dumps(listing), json.dumps(listing).encode('utf-8')):
            with self.subTest(kind=type(raw).__name__):
                read = Read([])
                read.check_pages = []
                read.calls = []
                read.workflow_answer = None
                read.check_pages = [raw]
                answer = g.read_check_result(
                    read, REPO, HEAD, CHECK, APP, WORKFLOW)
                self.assertEqual(answer.status, 'PASS')
                self.assertEqual(answer.binding, binding_module.GITHUB_RUN_BOUND)

    def test_a_recorded_workflow_path_with_a_ref_suffix_binds(self):
        # GitHub's workflow-run ``path`` carries the ref it ran from, shown in
        # the REST documentation as ``.github/workflows/main.yml@main``.
        for suffix in ('@main', '@refs/heads/main'):
            with self.subTest(suffix=suffix):
                def workflow(suite_id, _page_number, suffix=suffix):
                    return _workflow_listing(
                        _workflow_run(suite_id=suite_id,
                                      path=WORKFLOW + suffix))

                read = Read([_check_listing(_check_run(7))], workflow)
                answer = g.read_check_result(
                    read, REPO, HEAD, CHECK, APP, WORKFLOW)
                self.assertEqual(answer.status, 'PASS')
                self.assertEqual(answer.binding,
                                 binding_module.GITHUB_RUN_BOUND)


class PaginationTest(unittest.TestCase):
    def test_a_multi_page_listing_reads_every_page(self):
        pages = [
            _check_listing(_check_run(10, conclusion='failure'), total=2),
            _check_listing(_check_run(20, conclusion='success'), total=2),
        ]
        read = Read(pages)
        answer = g.read_check_result(read, REPO, HEAD, CHECK, APP, WORKFLOW)
        self.assertEqual(answer.result,
                         result_module.CheckResult(
                             result_module.CHECK_RESULT_PASS, 20))
        self.assertEqual(answer.binding, binding_module.GITHUB_RUN_BOUND)
        self.assertEqual([_page(path) for path in read.paths
                          if 'check-runs' in path], [1, 2])

    def test_an_incomplete_listing_is_not_judged_from_a_part(self):
        pages = [
            _check_listing(_check_run(10), total=2),
            _check_listing(total=2),
        ]
        with mock.patch.object(g, 'check_result',
                               side_effect=AssertionError('judged a part')):
            answer = _read(*pages)
        self.assertIsNone(answer.result)
        self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_INCOMPLETE)

    def test_a_changed_page_count_is_incomplete(self):
        pages = [
            _check_listing(_check_run(10), total=2),
            _check_listing(_check_run(20), total=1),
        ]
        answer = _read(*pages)
        self.assertIsNone(answer.result)
        self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_INCOMPLETE)

    def test_count_mismatch_on_one_page_is_incomplete(self):
        for listing in (_check_listing(_check_run(1), total=0),):
            with self.subTest(total=listing['total_count']):
                answer = _read(listing)
                self.assertIsNone(answer.result)
                self.assertEqual(answer.binding,
                                 g.GITHUB_CHECK_READER_INCOMPLETE)

    def test_malformed_listing_envelopes_keep_the_result_refusal(self):
        values = (
            {'check_runs': []},
            {'total_count': 0},
            {'total_count': '0', 'check_runs': []},
            {'total_count': True, 'check_runs': []},
            {'total_count': -1, 'check_runs': []},
            {'total_count': 0, 'check_runs': {}},
        )
        for value in values:
            with self.subTest(value=value):
                judge = mock.Mock(wraps=result_module.check_result)
                with mock.patch.object(g, 'check_result', judge):
                    answer = _read(value)
                judge.assert_called_once()
                self.assertIsNone(answer.result)
                self.assertEqual(answer.binding,
                                 result_module.GITHUB_CHECK_RESULT_INVALID)

    def test_a_malformed_later_page_is_an_incomplete_read_not_a_part(self):
        pages = [
            _check_listing(_check_run(10), total=2),
            {'check_runs': []},
        ]
        with mock.patch.object(g, 'check_result',
                               side_effect=AssertionError('judged a part')):
            answer = _read(*pages)
        self.assertIsNone(answer.result)
        self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_INCOMPLETE)


class BindingTest(unittest.TestCase):
    def test_only_the_deciding_run_gets_a_binding_read(self):
        pages = [_check_listing(
            _check_run(10, suite_id=SUITE, conclusion='failure'),
            _check_run(20, suite_id=OTHER_SUITE, conclusion='success'),
        )]

        def workflow(suite_id, _page_number):
            if suite_id != OTHER_SUITE:
                raise RuntimeError('read the non-deciding run')
            return _workflow_listing(_workflow_run(suite_id=suite_id))

        read = Read(pages, workflow)
        answer = g.read_check_result(read, REPO, HEAD, CHECK, APP, WORKFLOW)
        self.assertEqual((answer.status, answer.run_id), ('PASS', 20))
        self.assertEqual(answer.binding, binding_module.GITHUB_RUN_BOUND)
        self.assertEqual(read.binding_paths(),
                         [f'repos/{REPO}/actions/runs?check_suite_id={OTHER_SUITE}'
                          '&per_page=100&page=1'])

    def test_a_result_with_no_run_reads_no_binding(self):
        read = Read([_check_listing()])
        answer = g.read_check_result(read, REPO, HEAD, CHECK, APP, WORKFLOW)
        self.assertEqual(answer.result,
                         result_module.CheckResult(
                             result_module.CHECK_RESULT_NOT_RUN, None))
        self.assertEqual(answer.binding, binding_module.GITHUB_RUN_BINDING_NO_RUN)
        self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_NO_RUN)
        self.assertEqual(read.binding_paths(), [])

    def test_fail_pending_and_not_run_match_the_pure_result_module(self):
        rows = (
            ('FAIL', _check_listing(_check_run(8, conclusion='failure'))),
            ('PENDING', _check_listing(
                _check_run(9, status='queued', conclusion=None))),
            ('NOT_RUN', _check_listing()),
        )
        for expected, listing in rows:
            with self.subTest(status=expected):
                read = Read([listing])
                answer = g.read_check_result(
                    read, REPO, HEAD, CHECK, APP, WORKFLOW)
                pure = result_module.check_result(listing, CHECK, HEAD, APP)
                self.assertEqual(answer.result, pure)
                self.assertEqual(answer.status, expected)
                if expected == 'NOT_RUN':
                    self.assertEqual(answer.binding,
                                     binding_module.GITHUB_RUN_BINDING_NO_RUN)

    def test_an_incomplete_workflow_listing_keeps_the_binding_refusal(self):
        def workflow(_suite_id, _page_number):
            return _workflow_listing(_workflow_run(), total=2)

        read = Read([_check_listing(_check_run(7))], workflow)
        answer = g.read_check_result(read, REPO, HEAD, CHECK, APP, WORKFLOW)
        self.assertEqual(answer.status, 'PASS')
        self.assertEqual(answer.binding,
                         binding_module.GITHUB_RUN_BINDING_INCOMPLETE)
        self.assertEqual([_page(path) for path in read.binding_paths()], [1])

    def test_a_different_workflow_file_with_a_ref_suffix_still_mismatches(self):
        def workflow(suite_id, _page_number):
            return _workflow_listing(
                _workflow_run(suite_id=suite_id,
                              path=OTHER_WORKFLOW + '@main'))

        read = Read([_check_listing(_check_run(7))], workflow)
        answer = g.read_check_result(read, REPO, HEAD, CHECK, APP, WORKFLOW)
        self.assertEqual(answer.status, 'PASS')
        self.assertEqual(answer.binding,
                         binding_module.GITHUB_RUN_BINDING_WORKFLOW_MISMATCH)


class DecidingRunTest(unittest.TestCase):
    """The newest check run that is not a non-push run decides."""

    PASSED = {'conclusion': 'success'}
    FAILED = {'conclusion': 'failure'}
    RUNNING = {'status': 'in_progress', 'conclusion': None}
    CANCELLED = {'conclusion': 'cancelled'}
    NOT_PUSH = binding_module.GITHUB_RUN_BINDING_EVENT_NOT_PUSH

    def _decide(self, *runs):
        """Read ``(id, suite, workflow-run changes, state)`` check runs."""
        workflows = {suite: changes for _, suite, changes, _ in runs}

        def workflow(suite_id, _page_number):
            changes = workflows[suite_id]
            if changes is None:
                raise RuntimeError('synthetic binding read failure')
            return _workflow_listing(
                _workflow_run(suite_id=suite_id, **changes))

        read = Read([_check_listing(*(
            _check_run(run_id, suite_id=suite, **state)
            for run_id, suite, _, state in runs))], workflow)
        answer = g.read_check_result(read, REPO, HEAD, CHECK, APP, WORKFLOW)
        return answer, [_suite(path) for path in read.binding_paths()]

    def test_the_push_run_decides_under_a_newer_pull_request_run(self):
        rows = (
            (self.PASSED, self.PASSED, 'PASS'),
            (self.PASSED, self.FAILED, 'PASS'),
            (self.PASSED, self.RUNNING, 'PASS'),
            (self.FAILED, self.PASSED, 'FAIL'),
            (self.RUNNING, self.PASSED, 'PENDING'),
            (self.CANCELLED, self.PASSED, 'NOT_RUN'),
        )
        for push, pull_request, status in rows:
            with self.subTest(push=push, pull_request=pull_request):
                answer, suites = self._decide(
                    (10, 1, {}, push),
                    (20, 2, {'event': 'pull_request'}, pull_request))
                self.assertEqual((answer.status, answer.run_id), (status, 10))
                self.assertEqual(answer.binding, BOUND)
                self.assertEqual(suites, [2, 1])

    def test_a_newer_failed_push_run_beats_an_older_passed_one(self):
        answer, suites = self._decide(
            (10, 1, {}, self.PASSED),
            (20, 2, {}, self.FAILED),
            (30, 3, {'event': 'pull_request'}, self.PASSED))
        self.assertEqual((answer.status, answer.run_id), ('FAIL', 20))
        self.assertEqual(answer.binding, BOUND)
        self.assertEqual(suites, [3, 2])

    def test_only_pull_request_runs_keep_the_newest_and_its_refusal(self):
        # Two of the check runs share a suite, which is read once.
        answer, suites = self._decide(
            (10, 1, {'event': 'pull_request'}, self.PASSED),
            (20, 2, {'event': 'pull_request'}, self.FAILED),
            (30, 2, {'event': 'pull_request'}, self.PASSED))
        self.assertEqual((answer.status, answer.run_id), ('PASS', 30))
        self.assertEqual(answer.binding, self.NOT_PUSH)
        self.assertEqual(suites, [2, 1])

    def test_another_refusal_at_the_newest_run_is_final(self):
        answer, suites = self._decide(
            (10, 1, {}, self.PASSED),
            (20, 2, {'path': OTHER_WORKFLOW}, self.PASSED))
        self.assertEqual((answer.status, answer.run_id), ('PASS', 20))
        self.assertEqual(answer.binding,
                         binding_module.GITHUB_RUN_BINDING_WORKFLOW_MISMATCH)
        self.assertEqual(suites, [2])

    def test_a_failed_read_at_the_second_run_gives_no_result(self):
        answer, suites = self._decide(
            (5, 3, {}, self.PASSED),
            (10, 1, None, self.PASSED),
            (20, 2, {'event': 'pull_request'}, self.PASSED))
        self.assertIsNone(answer.result)
        self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_READ_FAILED)
        self.assertEqual(suites, [2, 1])


class RefusalPassThroughTest(unittest.TestCase):
    def test_check_result_refusals_pass_through_unchanged(self):
        codes = (
            result_module.GITHUB_CHECK_RESULT_INCOMPLETE,
            result_module.GITHUB_CHECK_RESULT_INVALID,
        )
        for code in codes:
            with self.subTest(code=code):
                read = Read([_check_listing(_check_run(1))])
                refusal = result_module.GithubCheckResultError(code)
                with mock.patch.object(g, 'check_result', side_effect=refusal):
                    answer = g.read_check_result(
                        read, REPO, HEAD, CHECK, APP, WORKFLOW)
                self.assertIsNone(answer.result)
                self.assertEqual(answer.binding, code)

    def test_every_binding_refusal_code_passes_through(self):
        codes = sorted(binding_module.REFUSAL_CODES)
        self.assertTrue(codes)
        self.assertNotIn(BOUND, codes)
        for code in codes:
            with self.subTest(code=code):
                read = Read([_check_listing(_check_run(7))])
                with mock.patch.object(g, 'run_binding', return_value=code):
                    answer = g.read_check_result(
                        read, REPO, HEAD, CHECK, APP, WORKFLOW)
                self.assertEqual(answer.binding, code)
                self.assertEqual(answer.status, 'PASS')
                self.assertNotEqual(answer.binding, BOUND)

    def test_bound_answer_is_not_a_refusal(self):
        self.assertNotIn(BOUND, binding_module.REFUSAL_CODES)
        self.assertNotIn(BOUND, g.REFUSAL_CODES)


class ReadFailureTest(unittest.TestCase):
    def test_a_failed_read_has_its_own_code_and_no_result(self):
        def broken(_path, _max_bytes=None):
            raise RuntimeError('synthetic read failure')

        answer = g.read_check_result(
            broken, REPO, HEAD, CHECK, APP, WORKFLOW)
        self.assertIsNone(answer.result)
        self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_READ_FAILED)

    def test_a_non_object_answer_has_its_own_code(self):
        values = (
            [],
            [1, 2],
            'not json',
            '"a string"',
            '[]',
            '42',
            42,
            42.0,
            None,
        )
        for value in values:
            with self.subTest(value=repr(value)):
                answer = _read(value)
                self.assertIsNone(answer.result)
                self.assertEqual(answer.binding,
                                 g.GITHUB_CHECK_READER_NOT_OBJECT)

    def test_a_failed_binding_read_cannot_produce_a_pass(self):
        def broken(_suite_id, _page_number):
            raise RuntimeError('synthetic binding read failure')

        read = Read([_check_listing(_check_run(7))], broken)
        answer = g.read_check_result(read, REPO, HEAD, CHECK, APP, WORKFLOW)
        self.assertIsNone(answer.result)
        self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_READ_FAILED)

    def test_an_answer_over_the_size_bound_has_its_own_code(self):
        listing = _check_listing(_check_run(7))
        for bound in (1, 8, 32):
            with self.subTest(bound=bound):
                answer = _read(listing, max_bytes=bound)
                self.assertIsNone(answer.result)
                self.assertEqual(answer.binding,
                                 g.GITHUB_CHECK_READER_TOO_LARGE)

    def test_rate_limit_answers_have_their_own_code(self):
        class Limited(Exception):
            status = 429

        answers = (
            Limited('synthetic response'),
            RuntimeError('API rate limit exceeded'),
            {'message': 'API rate limit exceeded for synthetic caller'},
            {'status': 429},
        )
        for value in answers:
            with self.subTest(value=type(value).__name__):
                if isinstance(value, Exception):
                    def read(_path, _max_bytes=None, value=value):
                        raise value
                    answer = g.read_check_result(
                        read, REPO, HEAD, CHECK, APP, WORKFLOW)
                else:
                    answer = _read(value)
                self.assertIsNone(answer.result)
                self.assertEqual(answer.binding,
                                 g.GITHUB_CHECK_READER_RATE_LIMITED)

    def test_permission_answers_have_their_own_code(self):
        class Forbidden(Exception):
            status = 403

        answers = (
            Forbidden('synthetic response'),
            RuntimeError('Resource not accessible by integration'),
            {'message': 'Resource not accessible by integration'},
            {'status': 401},
        )
        for value in answers:
            with self.subTest(value=type(value).__name__):
                if isinstance(value, Exception):
                    def read(_path, _max_bytes=None, value=value):
                        raise value
                    answer = g.read_check_result(
                        read, REPO, HEAD, CHECK, APP, WORKFLOW)
                else:
                    answer = _read(value)
                self.assertIsNone(answer.result)
                self.assertEqual(answer.binding,
                                 g.GITHUB_CHECK_READER_PERMISSION_DENIED)

    def test_reader_failure_codes_are_fixed_distinct_and_never_bound(self):
        self.assertEqual(len(g.REFUSAL_CODES), 7)
        self.assertNotIn(BOUND, g.REFUSAL_CODES)
        self.assertNotIn(binding_module.GITHUB_RUN_BINDING_NO_RUN,
                         g.REFUSAL_CODES)
        for code in g.REFUSAL_CODES:
            with self.subTest(code=code):
                self.assertEqual(code, code.upper())
                self.assertTrue(code.startswith('GITHUB_CHECK_READER_'))


class ValidationTest(unittest.TestCase):
    def assertNoRead(self, **changes):
        read = Read([_check_listing(_check_run(7))])
        arguments = {
            'read': read,
            'repository': REPO,
            'head_sha': HEAD,
            'check_name': CHECK,
            'app_id': APP,
            'workflow_path': WORKFLOW,
            'max_bytes': g.DEFAULT_MAX_BYTES,
        }
        arguments.update(changes)
        answer = g.read_check_result(**arguments)
        self.assertIsNone(answer.result)
        self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_INVALID)
        self.assertEqual(read.calls, [])

    def test_malformed_expected_values_are_refused_before_any_read(self):
        rows = (
            ('repository', ''), ('repository', 'example-repo'),
            ('repository', 'owner/name/extra'), ('repository', '../name'),
            ('repository', 'owner?x/name'), ('repository', 'owner/name\n'),
            ('repository', 'owner/na me'), ('repository', 1),
            ('repository', 'owner/na\\me'), ('repository', 'owner/na&me'),
            ('repository', 'owner/na#me'), ('repository', 'owner/na%me'),
            ('repository', 'owner/na=me'),
            ('head_sha', ''), ('head_sha', 'a' * 39), ('head_sha', 'a' * 41),
            ('head_sha', 'A' * 40), ('head_sha', 'g' * 40), ('head_sha', None),
            ('check_name', ''), ('check_name', '   '),
            ('check_name', 'a\nb'), ('check_name', 'a\tb'),
            ('check_name', ' leading'), ('check_name', 'trailing '),
            ('check_name', 'x' * 201), ('check_name', 1),
            ('app_id', 0), ('app_id', -1), ('app_id', True), ('app_id', '4242'),
            ('app_id', 4242.0), ('app_id', None),
            ('workflow_path', ''), ('workflow_path', 'ci.yml'),
            ('workflow_path', '.github/workflows/ci.txt'),
            ('workflow_path', '.github/workflows/sub/ci.yml'),
            ('workflow_path', '.github/workflows/ci.yml?x=1'),
            ('workflow_path', '.github/workflows/ci.yml#x'),
            ('workflow_path', '.github/workflows/ci.yml\n'),
            ('workflow_path', 1),
            ('max_bytes', 0), ('max_bytes', -1), ('max_bytes', True),
            ('max_bytes', '10'), ('max_bytes', 10.0), ('max_bytes', None),
        )
        for name, value in rows:
            with self.subTest(name=name, value=value):
                self.assertNoRead(**{name: value})

    def test_a_non_callable_read_is_refused(self):
        for read in (None, 1, 'read', object()):
            with self.subTest(read=type(read).__name__):
                self.assertNoRead(read=read)

    def test_path_and_query_values_never_reach_the_read(self):
        values = ('../secret', 'owner/repo?x=1', 'owner/repo#x', 'owner/repo\n',
                  'name/with/slash', 'name?query', 'name&query', 'name#hash',
                  'name\ncontrol', 'name\tcontrol')
        for value in values:
            with self.subTest(value=repr(value)):
                self.assertNoRead(repository=value)
                if not value.isprintable():
                    self.assertNoRead(check_name=value)

    def test_reserved_characters_in_a_check_name_are_read_percent_encoded(self):
        rows = (
            ('a/b', 'a%2Fb'), ('a\\b', 'a%5Cb'), ('a?b', 'a%3Fb'),
            ('a#b', 'a%23b'), ('a&b', 'a%26b'), ('a%b', 'a%25b'),
            ('a=b', 'a%3Db'), ('../secret', '..%2Fsecret'),
            ('tests (shard 1/3)', 'tests%20%28shard%201%2F3%29'),
            ('a&check_name=b', 'a%26check_name%3Db'),
        )
        for name, quoted in rows:
            with self.subTest(name=name):
                read = Read([_check_listing(_check_run(7, name=name))])
                answer = g.read_check_result(
                    read, REPO, HEAD, name, APP, WORKFLOW)
                self.assertEqual((answer.status, answer.binding),
                                 ('PASS', BOUND))
                self.assertEqual(
                    read.paths[0],
                    f'repos/{REPO}/commits/{HEAD}/check-runs?filter=all'
                    f'&check_name={quoted}&per_page=100&page=1')
                # The fetch refuses a bad path before it tries to start gh.
                with self.assertRaises(
                        fetch_module.GithubCheckFetchError) as caught:
                    fetch_module.fetch_check_object(
                        read.paths[0], 1, {},
                        popen=mock.Mock(side_effect=OSError))
                self.assertEqual(caught.exception.code,
                                 fetch_module.GITHUB_CHECK_FETCH_START_FAILED)

    def test_unicode_control_characters_in_a_check_name_make_no_read(self):
        for value in ('name\u0085control', 'name\u200bcontrol',
                      'name\u2028control', 'name\u2029control'):
            with self.subTest(value=repr(value)):
                self.assertNoRead(check_name=value)

    def test_valid_values_still_read(self):
        answer = _read(_check_listing(_check_run(7)))
        self.assertEqual(answer.status, 'PASS')


class SafetyTest(unittest.TestCase):
    VALUES = (
        None, True, False, 0, -1, 1.5, float('nan'), '', 'x', b'bytes',
        [], (), {}, set(), object(), type, Exception('synthetic'),
        {'total_count': 0, 'check_runs': []},
    )

    def test_the_entry_never_raises(self):
        for value in self.VALUES:
            names = ('read', 'repository', 'head_sha', 'check_name', 'app_id',
                     'workflow_path', 'max_bytes')
            for name in names:
                with self.subTest(name=name, value=repr(value)):
                    arguments = {
                        'read': Read([_check_listing()]),
                        'repository': REPO,
                        'head_sha': HEAD,
                        'check_name': CHECK,
                        'app_id': APP,
                        'workflow_path': WORKFLOW,
                    }
                    arguments[name] = value
                    answer = g.read_check_result(**arguments)
                    self.assertIsInstance(answer, g.CheckRead)
                    self.assertIn(answer.binding,
                                  g.REFUSAL_CODES |
                                  binding_module.REFUSAL_CODES |
                                  {binding_module.GITHUB_RUN_BOUND})

    def test_all_arguments_of_odd_types_at_once(self):
        for value in self.VALUES:
            with self.subTest(value=repr(value)):
                answer = g.read_check_result(
                    value, value, value, value, value, value, value)
                self.assertIsInstance(answer, g.CheckRead)
                self.assertIsNone(answer.result)
                self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_INVALID)

    def test_answers_never_carry_response_text(self):
        marker = 'marker-response-text-not-shown'

        def broken(_path, _max_bytes=None):
            raise RuntimeError(marker)

        answer = g.read_check_result(
            broken, REPO, HEAD, CHECK, APP, WORKFLOW)
        self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_READ_FAILED)
        self.assertNotIn(marker, repr(answer))
        self.assertNotIn(marker, str(answer))

        answer = _read({'message': 'API rate limit exceeded ' + marker})
        self.assertEqual(answer.binding, g.GITHUB_CHECK_READER_RATE_LIMITED)
        self.assertNotIn(marker, repr(answer))

    def test_the_entry_writes_nothing(self):
        read = Read([_check_listing(_check_run(7))])
        with mock.patch('builtins.open', side_effect=AssertionError('file I/O')):
            answer = g.read_check_result(
                read, REPO, HEAD, CHECK, APP, WORKFLOW)
        self.assertEqual(answer.binding, binding_module.GITHUB_RUN_BOUND)

    def test_public_surface_is_one_entry(self):
        callables = [name for name in g.__all__
                     if callable(getattr(g, name))]
        self.assertEqual(callables, ['read_check_result'])
        for name in g.__all__:
            if name.startswith('GITHUB_CHECK_READER_'):
                self.assertEqual(getattr(g, name), name)

    def test_module_imports_only_stdlib_and_the_two_pure_judges(self):
        source = Path(g.__file__).read_text(encoding='utf-8')
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add('.' * node.level + (node.module or ''))
        self.assertEqual(imported, {
            'json', 're',
            '.github_check_result', '.github_run_binding',
        })

    def test_module_names_no_io_or_environment_access(self):
        source = Path(g.__file__).read_text(encoding='utf-8')
        tree = ast.parse(source)
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        attributes = {node.attr for node in ast.walk(tree)
                      if isinstance(node, ast.Attribute)}
        for forbidden in ('open', 'exec', 'eval', '__import__', 'os',
                          'subprocess', 'socket', 'environ', 'getenv'):
            with self.subTest(name=forbidden):
                self.assertNotIn(forbidden, names | attributes)

    def test_only_the_flow_and_project_merge_gate_modules_import_it(self):
        package = Path(g.__file__).resolve().parent
        importers = set()
        for path in sorted(package.rglob('*.py')):
            if path == Path(g.__file__).resolve():
                continue
            tree = ast.parse(path.read_text(encoding='utf-8'),
                             filename=str(path))
            for node in ast.walk(tree):
                modules = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or '']
                for module in modules:
                    if (module == 'github_check_reader'
                            or module.endswith('.github_check_reader')):
                        importers.add(path.name)
        self.assertEqual(sorted(importers),
                         ['github_check_flow.py', 'project_merge_gate.py'])


if __name__ == '__main__':
    unittest.main()

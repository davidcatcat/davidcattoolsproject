"""#3560 read function for the GitHub check reader, through a stand-in for gh.

Every repository, commit, check name, workflow path, id, environment name and
value here is made up for these tests.  ``gh`` is never started: a stand-in
for ``subprocess.Popen`` is injected and records each start.  No network, Git
or credential access is used, apart from reading package source files to pin
that nothing imports the module.
"""

import ast
import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest import mock

from llmtool import github_check_fetch as fetch
from llmtool import github_check_reader as reader
from llmtool import github_check_result as result_module
from llmtool import github_run_binding as binding_module

REPO = 'example-owner/example-repo'
HEAD = 'a' * 40
CHECK = 'synthetic unit tests'
WORKFLOW = '.github/workflows/synthetic-ci.yml'
APP = 4242
SUITE = 9001

CHECK_PATH = (f'repos/{REPO}/commits/{HEAD}/check-runs?filter=all'
              '&check_name=synthetic%20unit%20tests&per_page=100&page=1')
WORKFLOW_PATH = (f'repos/{REPO}/actions/runs?check_suite_id={SUITE}'
                 '&per_page=100&page=1')
JOBS_PATH = f'repos/{REPO}/actions/runs/501/jobs?filter=latest&per_page=100&page=1'
LOG_PATH = f'repos/{REPO}/actions/jobs/7/logs'

CALLER_ENV = {'PATH': '/synthetic/bin', 'GH_CONFIG_DIR': '/synthetic/gh-config',
              'LLMTOOL_SYNTHETIC_CALLER': 'synthetic-caller-value'}


def _json(value):
    return json.dumps(value).encode('utf-8')


CHECK_LISTING = _json({'total_count': 1, 'check_runs': [{
    'id': 7, 'name': CHECK, 'head_sha': HEAD, 'status': 'completed',
    'conclusion': 'success', 'app': {'id': APP},
    'check_suite': {'id': SUITE}}]})
WORKFLOW_LISTING = _json({'total_count': 1, 'workflow_runs': [{
    'id': 501, 'check_suite_id': SUITE, 'head_sha': HEAD, 'event': 'push',
    'path': WORKFLOW, 'repository': {'full_name': REPO},
    'head_repository': {'full_name': REPO}}]})


def _answers(path):
    if 'check-runs' in path:
        return 0, CHECK_LISTING, b''
    return 0, WORKFLOW_LISTING, b''


class _Process:
    def __init__(self, returncode, stdout, stderr, hang):
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self._returncode = returncode
        self._hang = hang
        self.waits = []
        self.killed = False

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self._hang and len(self.waits) == 1:
            raise subprocess.TimeoutExpired('gh', timeout)
        return -9 if self.killed else self._returncode

    def kill(self):
        self.killed = True


class FakeGh:
    """A stand-in for ``subprocess.Popen`` that answers per request path."""

    def __init__(self, answer=_answers, hang=False, start_error=None):
        self._answer = answer
        self._hang = hang
        self._start_error = start_error
        self.calls = []
        self.processes = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if self._start_error is not None:
            raise self._start_error
        process = _Process(*self._answer(argv[-1]), hang=self._hang)
        self.processes.append(process)
        return process


def _error(status_text, message):
    body = _json({'message': message})
    stderr = f'gh: {message} ({status_text})\n'.encode('utf-8')
    return lambda path: (1, body, stderr)


def _read_check(gh, *extra):
    read = fetch.github_check_read(CALLER_ENV, popen=gh)
    return reader.read_check_result(read, REPO, HEAD, CHECK, APP, WORKFLOW,
                                    *extra)


class ReaderOutcomeTest(unittest.TestCase):
    def test_answer_gives_the_result_and_binding(self):
        gh = FakeGh()
        answer = _read_check(gh)
        self.assertEqual(answer.result, result_module.CheckResult(
            result_module.CHECK_RESULT_PASS, 7))
        self.assertEqual(answer.binding, binding_module.GITHUB_RUN_BOUND)
        self.assertEqual(
            [argv for argv, _ in gh.calls],
            [['gh', 'api', '--method', 'GET', CHECK_PATH],
             ['gh', 'api', '--method', 'GET', WORKFLOW_PATH]])

    def test_http_errors_give_the_reader_outcomes(self):
        cases = (
            (_error('HTTP 403', 'API rate limit exceeded for a synthetic app'),
             reader.GITHUB_CHECK_READER_RATE_LIMITED),
            (_error('HTTP 403', 'Resource not accessible by integration'),
             reader.GITHUB_CHECK_READER_PERMISSION_DENIED),
            (_error('HTTP 404', 'Not Found'),
             reader.GITHUB_CHECK_READER_READ_FAILED),
        )
        for answer, code in cases:
            with self.subTest(code=code):
                gh = FakeGh(answer)
                result = _read_check(gh)
                self.assertIsNone(result.result)
                self.assertEqual(result.binding, code)
                self.assertEqual(len(gh.calls), 1)


class BoundTest(unittest.TestCase):
    def test_answer_over_the_bound_is_cut_and_too_large(self):
        gh = FakeGh()
        result = _read_check(gh, 64)
        self.assertIsNone(result.result)
        self.assertEqual(result.binding, reader.GITHUB_CHECK_READER_TOO_LARGE)
        self.assertTrue(gh.processes[0].killed)

        direct = fetch.fetch_check_object(CHECK_PATH, 64, CALLER_ENV,
                                          popen=FakeGh())
        self.assertEqual(direct, CHECK_LISTING[:65])

    def test_request_over_the_time_limit_ends_read_failed(self):
        gh = FakeGh(hang=True)
        result = _read_check(gh)
        self.assertIsNone(result.result)
        self.assertEqual(result.binding, reader.GITHUB_CHECK_READER_READ_FAILED)
        process = gh.processes[0]
        self.assertEqual(process.waits[0], fetch.TIMEOUT_SECONDS)
        self.assertTrue(process.killed)
        with self.assertRaises(fetch.GithubCheckFetchError) as caught:
            fetch.fetch_check_object(CHECK_PATH, 1024, CALLER_ENV,
                                     popen=FakeGh(hang=True))
        self.assertEqual(caught.exception.code,
                         fetch.GITHUB_CHECK_FETCH_TIMEOUT)


class RefusalTest(unittest.TestCase):
    def assertRefused(self, code, path=CHECK_PATH, **kwargs):
        gh = FakeGh()
        with self.assertRaises(fetch.GithubCheckFetchError) as caught:
            fetch.fetch_check_object(path, 1024, CALLER_ENV, popen=gh,
                                     **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)
        self.assertEqual(gh.calls, [])

    def test_a_path_outside_the_read_forms_is_refused_before_gh(self):
        for path in (
                f'repos/{REPO}/pulls/1/merge',
                'graphql',
                f'repos/{REPO}/commits/{HEAD}/check-runs?filter=all'
                '&check_name=synthetic',
                CHECK_PATH + '&extra=1',
                CHECK_PATH + '\n',
                CHECK_PATH.replace('example-owner', '..'),
                WORKFLOW_PATH.replace(f'repos/{REPO}', 'repos/../x'),
                JOBS_PATH.replace('/jobs?', '/attempts/1/jobs?'),
                JOBS_PATH.replace('filter=latest', 'filter=all'),
                f'repos/{REPO}/actions/runs/501/rerun',
                f'repos/{REPO}/actions/runs/501/logs',
                f'repos/{REPO}/actions/jobs/7',
                f'repos/{REPO}/actions/jobs/7/rerun',
                LOG_PATH + '?page=1',
                LOG_PATH + '\n',
                LOG_PATH.replace('/7/', '/07/'),
                LOG_PATH.replace('example-owner', '..'),
                '--method=PATCH',
                '/' + CHECK_PATH,
                None):
            with self.subTest(path=path):
                self.assertRefused(fetch.GITHUB_CHECK_FETCH_PATH_REFUSED, path)

    def test_any_method_but_a_read_is_refused_before_gh(self):
        for path in (CHECK_PATH, JOBS_PATH, LOG_PATH):
            for method in ('POST', 'PATCH', 'PUT', 'DELETE', 'get', None):
                with self.subTest(path=path, method=method):
                    self.assertRefused(fetch.GITHUB_CHECK_FETCH_METHOD_REFUSED,
                                       path, method=method)


class JobReadFormTest(unittest.TestCase):
    def test_only_the_log_request_allows_escape_sequences(self):
        for path, options in ((JOBS_PATH, []),
                              (LOG_PATH, ['--allow-escape-sequences'])):
            with self.subTest(path=path):
                gh = FakeGh(lambda _path: (0, b'\x1b[31mraw', b''))
                self.assertEqual(
                    fetch.fetch_check_object(path, 1024, CALLER_ENV, popen=gh),
                    b'\x1b[31mraw')
                self.assertEqual(
                    [argv for argv, _ in gh.calls],
                    [['gh', 'api', *options, '--method', 'GET', path]])


class EnvironmentTest(unittest.TestCase):
    def test_gh_gets_exactly_the_caller_environment(self):
        gh = FakeGh()
        with mock.patch.dict(os.environ, {
                'LLMTOOL_SYNTHETIC_PROCESS_ONLY': 'synthetic-process-value'}):
            read = fetch.github_check_read(CALLER_ENV, popen=gh)
            read(CHECK_PATH, 1024)
        _, kwargs = gh.calls[0]
        self.assertEqual(kwargs['env'], CALLER_ENV)
        self.assertNotIn('LLMTOOL_SYNTHETIC_PROCESS_ONLY', kwargs['env'])
        self.assertIs(kwargs['shell'], False)


class ErrorTextTest(unittest.TestCase):
    MARKERS = ('synthetic-caller-value', 'synthetic-header-value',
               'X-Synthetic-Header', '/synthetic/gh-config')

    def test_errors_carry_only_their_code(self):
        stderr = ('X-Synthetic-Header: synthetic-header-value\n'
                  'gh: failed near synthetic-caller-value\n').encode('utf-8')
        cases = (
            (FakeGh(lambda path: (1, b'', stderr)),
             fetch.GITHUB_CHECK_FETCH_READ_FAILED),
            (FakeGh(start_error=OSError('synthetic-caller-value')),
             fetch.GITHUB_CHECK_FETCH_START_FAILED),
            (FakeGh(hang=True), fetch.GITHUB_CHECK_FETCH_TIMEOUT),
        )
        for gh, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(fetch.GithubCheckFetchError) as caught:
                    fetch.fetch_check_object(CHECK_PATH, 1024, CALLER_ENV,
                                             popen=gh)
                error = caught.exception
                self.assertEqual((error.code, error.args), (code, (code,)))
                self.assertIsNone(error.__cause__)
                self.assertIsNone(error.__context__)
                for marker in self.MARKERS:
                    self.assertNotIn(marker, repr(error))


class ModuleBoundaryTest(unittest.TestCase):
    def test_nothing_in_the_package_imports_the_module(self):
        package = Path(fetch.__file__).resolve().parent
        importers = set()
        for path in sorted(package.rglob('*.py')):
            if path == Path(fetch.__file__).resolve():
                continue
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ''] + [
                        alias.name for alias in node.names]
                else:
                    continue
                if any(name.split('.')[-1] == 'github_check_fetch'
                       for name in names):
                    importers.add(path.name)
        self.assertEqual(importers, {
            'project_head_decision.py', 'project_merge_decision.py'})

    def test_module_reads_no_process_environment_and_prints_nothing(self):
        tree = ast.parse(Path(fetch.__file__).read_text(encoding='utf-8'))
        names = {node.id for node in ast.walk(tree)
                 if isinstance(node, ast.Name)}
        attributes = {node.attr for node in ast.walk(tree)
                      if isinstance(node, ast.Attribute)}
        imported = {alias.name for node in ast.walk(tree)
                    if isinstance(node, ast.Import) for alias in node.names}
        for forbidden in ('environ', 'getenv', 'print', 'open'):
            with self.subTest(name=forbidden):
                self.assertNotIn(forbidden, names | attributes)
        self.assertNotIn('os', imported)


if __name__ == '__main__':
    unittest.main()

"""#3494: a failed LOCAL-policy completion test run is repaired like an EC2 or CI failure.

The completion step stores its test evidence on the Task. When it ends in
WAITING_EXECUTOR with missing_gates exactly ['TEST_FAILED'], review_repair takes
that stored record as a third exclusive test-failure source: same '-ec2' family,
same test_fails count, no Debug gate. These tests cover the source object
(task_submission_cli.completion_test_failure_source), the repair claim and its
identity (review_repair), and the routing and scope stop in task_advance.

All records, GitHub reads and repair calls are synthetic. No test is run, no
Git write or network call happens. The sensitive-screen paths inject the screen
function; no credential-shaped text appears here.
"""

import contextlib
import copy
import hashlib
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from llmtool import (review_repair, start_failure, task_advance, task_completion, task_drive,
                     task_submission_cli)
from llmtool.errors import LLMToolError

import review_trust_fixture
import test_task_drive_permanent_stop_3490 as drive3490
import worker_policy_fixture
from test_review_repair import (EXECUTOR, HEAD, PR, RUN, TASK, TempTaskStore, _receipt,
                                _record)

EC2_FAMILY = f'pr-{PR}-ec2'
INVALID = 'COMPLETION_TEST_FAILURE_INVALID'
EXCERPT = 'FAIL: test_alpha (test_alpha_3494.AlphaTests)\nAssertionError: 1 != 2'
FAIL_PATH = 'tools/llmtool/tests/test_alpha_3494.py'
OTHER_FAIL_PATH = 'tools/llmtool/tests/test_gamma_3494.py'
PASS_PATH = 'tools/llmtool/tests/test_beta_3494.py'
OUT1, OUT2, CMD = '1' * 64, '2' * 64, '3' * 64
OTHER_HEAD = 'd' * 40

_code_tree_patch = None


def setUpModule():
    global _code_tree_patch
    review_trust_fixture.start_module()
    _code_tree_patch = patch('llmtool.source_freshness.code_tree', return_value='d' * 64)
    _code_tree_patch.start()


def tearDownModule():
    global _code_tree_patch
    if _code_tree_patch is not None:
        _code_tree_patch.stop()
    review_trust_fixture.stop_module()


_UNSET = object()


def _failing(path=FAIL_PATH, *, head=HEAD, exit_code=1, output=OUT1, excerpt=EXCERPT,
             stored=_UNSET):
    """A failing test entry as the completion step stores it.

    excerpt is the text; it is stored as the list of excerpt items the completion
    step writes (test_output_excerpts). stored replaces the stored value as is.
    """
    item = {'path': path, 'source_sha': head, 'exit_code': exit_code,
            'output_sha256': output, 'command_sha256': CMD, 'status': 'FAILED'}
    if stored is not _UNSET:
        item['output_excerpt'] = stored
    elif excerpt is not None:
        item['output_excerpt'] = [{'id': 'case', 'kind': 'FAIL', 'text': excerpt,
                                   'truncated': False, 'start_byte': 0, 'end_byte': 1}]
    return item


def _passing(path=PASS_PATH, *, head=HEAD):
    return {'path': path, 'source_sha': head, 'exit_code': 0, 'output_sha256': OUT2,
            'command_sha256': CMD, 'status': 'PASSED'}


def _completion(*, tests=None, head=HEAD, state='WAITING_EXECUTOR',
                gates=('TEST_FAILED',), executor=EXECUTOR, task=TASK, run=RUN):
    if tests is None:
        tests = [_failing(head=head), _passing(head=head)]
    return {
        'executor_task_id': executor, 'state': state, 'missing_gates': list(gates),
        'evidence': {'common_dir': '/tmp/git', 'task_id': task, 'run_id': run,
                     'result': {'result_head': head}, 'tests': tests},
    }


def _task(completion=None, developer=None):
    record = _record()
    record['completion'] = _completion() if completion is None else completion
    record['developer'].update(developer or {})
    return record


def _expected_source(entries=None):
    return {'task_id': TASK, 'run_id': RUN, 'executor_task': EXECUTOR, 'head': HEAD,
            'failing_tests': entries if entries is not None else [
                {'path': FAIL_PATH, 'exit_code': 1, 'output_sha256': OUT1,
                 'command_sha256': CMD, 'excerpt': EXCERPT}]}


def _source(task):
    return task_submission_cli.completion_test_failure_source(task, executor_task=EXECUTOR)


def _identity(head, pairs, *, task=TASK, pr=PR, executor=EXECUTOR):
    """The identity written out by hand, independent of the production helper."""
    text = json.dumps(
        {'kind': 'COMPLETION_TEST', 'task': task, 'pr': pr, 'executor_task': executor,
         'head': head, 'failures': sorted([path, digest] for path, digest in pairs)},
        ensure_ascii=True, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _error(code):
    error = LLMToolError('synthetic refusal')
    error.review_repair_code = code
    return error


# Each case changes a valid completion so that it is no longer admitted.
_COMPLETION_CASES = {
    'state not waiting executor': lambda c: c.update(state='WAITING_REVIEW'),
    'no missing gate': lambda c: c.update(missing_gates=[]),
    'extra missing gate': lambda c: c.update(missing_gates=['REVIEW_NOT_POSTED', 'TEST_FAILED']),
    'other missing gate': lambda c: c.update(missing_gates=['HOST_WORKER_RECEIPT_UNAVAILABLE']),
    'gates not a list': lambda c: c.update(missing_gates='TEST_FAILED'),
    'result head differs': lambda c: c['evidence']['result'].update(result_head=OTHER_HEAD),
    'entry head differs': lambda c: c['evidence']['tests'][0].update(source_sha=OTHER_HEAD),
    'evidence run differs': lambda c: c['evidence'].update(run_id='9' * 32),
    'evidence task differs': lambda c: c['evidence'].update(task_id='9' * 32),
    'no result': lambda c: c['evidence'].pop('result'),
    'no evidence': lambda c: c.update(evidence=None),
    'no tests': lambda c: c['evidence'].update(tests=[]),
    'only passing tests': lambda c: c['evidence'].update(tests=[_passing()]),
    'docs only record': lambda c: c['evidence'].update(tests=[{
        'status': 'NOT_APPLICABLE_DOCS_ONLY', 'changed_paths': ['README.md'],
        'source_sha': HEAD, 'docs_only': True}]),
    'deferred receipt record': lambda c: c['evidence'].update(tests=[{
        'status': 'DEFERRED_REMOTE_RECEIPT', 'path': FAIL_PATH, 'source_sha': HEAD,
        'exit_code': None}]),
    'entry not a dict': lambda c: c['evidence'].update(tests=['text']),
    'absolute path': lambda c: c['evidence']['tests'][0].update(path='/tmp/outside_test.py'),
    'parent path': lambda c: c['evidence']['tests'][0].update(path='../outside/test_x.py'),
    'inner parent path': lambda c: c['evidence']['tests'][0].update(
        path='tools/../../outside/test_x.py'),
    'empty path': lambda c: c['evidence']['tests'][0].update(path=''),
    'path not text': lambda c: c['evidence']['tests'][0].update(path=None),
    'backslash path': lambda c: c['evidence']['tests'][0].update(path='tools\\test_x.py'),
    'short output digest': lambda c: c['evidence']['tests'][0].update(output_sha256='1' * 63),
    'upper output digest': lambda c: c['evidence']['tests'][0].update(output_sha256='A' * 64),
    'no command digest': lambda c: c['evidence']['tests'][0].pop('command_sha256'),
    'exit code none': lambda c: c['evidence']['tests'][0].update(exit_code=None),
    'exit code bool': lambda c: c['evidence']['tests'][0].update(exit_code=True),
    'excerpt not text': lambda c: c['evidence']['tests'][0].update(output_excerpt=7),
    'excerpt item without text': lambda c: c['evidence']['tests'][0].update(
        output_excerpt=[{'id': 'case'}]),
    'excerpt item not a dict': lambda c: c['evidence']['tests'][0].update(
        output_excerpt=['text']),
    'excerpt item text not text': lambda c: c['evidence']['tests'][0].update(
        output_excerpt=[{'text': 5}]),
    'duplicate path': lambda c: c['evidence']['tests'].append(_failing(output=OUT2)),
    'too many failing tests': lambda c: c['evidence'].update(tests=[
        _failing(f'tools/llmtool/tests/test_many_{index}.py') for index in range(21)]),
}
# The repair step refuses these earlier, on its own developer-binding check.
_BINDING_FIRST = {'other executor task': 'REPAIR_DEVELOPER_BINDING_INVALID'}


class SourceObjectTests(unittest.TestCase):
    """Design item 1 and 2: the source object and its binding."""

    def test_source_holds_only_the_failing_entries_of_the_stored_record(self):
        source = _source(_task())
        self.assertEqual(source, _expected_source())

    def test_source_is_built_without_running_a_test(self):
        with patch.object(task_completion, 'run_bounded_tests',
                          side_effect=AssertionError('no new test run')):
            self.assertEqual(_source(_task()), _expected_source())

    def test_failing_entries_are_sorted_by_path(self):
        tests = [_failing(OTHER_FAIL_PATH, output=OUT2), _failing(), _passing()]
        source = _source(_task(_completion(tests=tests)))
        self.assertEqual([item['path'] for item in source['failing_tests']],
                         [FAIL_PATH, OTHER_FAIL_PATH])

    def test_excerpt_is_bounded_and_may_be_absent(self):
        long_text = '\n'.join(f'line {index}' for index in range(100))
        source = _source(_task(_completion(tests=[_failing(excerpt=long_text)])))
        excerpt = source['failing_tests'][0]['excerpt']
        self.assertEqual(excerpt.splitlines(), long_text.splitlines()[:40])
        wide = 'wide words in a long line ' * 400
        source = _source(_task(_completion(tests=[_failing(excerpt=wide)])))
        self.assertLessEqual(len(source['failing_tests'][0]['excerpt'].encode('utf-8')), 4096)
        source = _source(_task(_completion(tests=[_failing(excerpt=None)])))
        self.assertEqual(source['failing_tests'][0]['excerpt'], '')

    def test_excerpt_shapes_the_completion_step_may_store(self):
        two_items = [{'text': 'first excerpt'}, {'text': 'second excerpt'}]
        for label, stored, expected in (
                ('list of items joined', two_items, 'first excerpt\nsecond excerpt'),
                ('plain text', 'plain text', 'plain text'),
                ('empty list', [], ''),
                ('none', None, ''),
                ('whitespace only', [{'text': '  \n'}], '')):
            with self.subTest(label):
                source = _source(_task(_completion(tests=[_failing(stored=stored)])))
                self.assertEqual(source['failing_tests'][0]['excerpt'], expected)

    def test_excerpt_goes_through_the_screen(self):
        with patch.object(task_submission_cli, '_screen_text',
                          wraps=task_submission_cli._screen_text) as screen:
            _source(_task())
        self.assertIn(EXCERPT, [call.args[0] for call in screen.call_args_list])

    def test_screen_refusal_is_not_turned_into_a_source(self):
        error = LLMToolError('synthetic screen refusal')
        error.code = 'DELEGATE_TEXT_SENSITIVE'
        with patch.object(task_submission_cli, '_screen_text', side_effect=error):
            with self.assertRaises(LLMToolError) as caught:
                _source(_task())
        self.assertEqual(caught.exception.code, 'DELEGATE_TEXT_SENSITIVE')

    def test_unadmitted_completion_records_raise_one_named_code(self):
        for label, mutate in _COMPLETION_CASES.items():
            with self.subTest(label):
                completion = _completion()
                mutate(completion)
                with self.assertRaises(LLMToolError) as caught:
                    _source(_task(completion))
                self.assertEqual(caught.exception.review_repair_code, INVALID)

    def test_another_executor_task_raises_the_named_code(self):
        with self.assertRaises(LLMToolError) as caught:
            task_submission_cli.completion_test_failure_source(
                _task(), executor_task='other-d6')
        self.assertEqual(caught.exception.review_repair_code, INVALID)
        with self.assertRaises(LLMToolError) as caught:
            _source(_task(_completion(executor='other-d6')))
        self.assertEqual(caught.exception.review_repair_code, INVALID)

    def test_only_a_local_policy_task_is_admitted(self):
        for label, developer in {
                'remote receipt policy': {
                    'direct_result_callback': {'evidence': {'test_policy': 'REMOTE_RECEIPT'}}},
                'unknown policy': {
                    'direct_result_callback': {'evidence': {'test_policy': 'OTHER'}}},
                'claude route without a native session': {
                    'provider_profile': 'claude',
                    'backend_session_semantics': 'NO_NATIVE_SESSION_ID_EXPOSED'}}.items():
            with self.subTest(label):
                with self.assertRaises(LLMToolError) as caught:
                    _source(_task(developer=developer))
                self.assertEqual(caught.exception.review_repair_code, INVALID)
        with self.subTest('explicit local policy'):
            local = {'direct_result_callback': {'evidence': {'test_policy': 'LOCAL'}}}
            self.assertEqual(_source(_task(developer=local)), _expected_source())

    def test_a_failed_status_is_selected_whatever_its_exit_code(self):
        # No tests found or a missing target: the completion step stores FAILED
        # with exit code 0; selection is by status, not by exit code.
        source = _source(_task(_completion(tests=[_failing(exit_code=0), _passing()])))
        self.assertEqual(source, _expected_source([
            {'path': FAIL_PATH, 'exit_code': 0, 'output_sha256': OUT1,
             'command_sha256': CMD, 'excerpt': EXCERPT}]))

    def test_an_entry_of_no_known_status_is_refused_not_guessed(self):
        for label, entry in {
                'passed with a non-zero exit': dict(_passing(), exit_code=1),
                'no status with a non-zero exit': {
                    key: value for key, value in _failing().items() if key != 'status'},
                'unknown status': dict(_failing(), status='ERRORED')}.items():
            with self.subTest(label):
                with self.assertRaises(LLMToolError) as caught:
                    _source(_task(_completion(tests=[_failing(OTHER_FAIL_PATH), entry])))
                self.assertEqual(caught.exception.review_repair_code, INVALID)

    def test_completion_gate_counts_a_failed_status_with_exit_code_zero(self):
        failed = task_submission_cli.completion_tests_failed
        self.assertTrue(failed([_passing(), _failing(exit_code=0)]))
        self.assertTrue(failed([_failing()]))
        self.assertTrue(failed([{'path': FAIL_PATH, 'exit_code': 1}]))
        self.assertFalse(failed([_passing()]))
        self.assertFalse(failed([{'status': 'NOT_APPLICABLE_DOCS_ONLY', 'docs_only': True}]))
        self.assertFalse(failed([{'status': 'DEFERRED_REMOTE_RECEIPT', 'path': FAIL_PATH,
                                  'exit_code': None}]))

    def test_identity_ignores_order_excerpt_and_exit_code(self):
        pairs = [(FAIL_PATH, OUT1), (OTHER_FAIL_PATH, OUT2)]
        first = review_repair.completion_test_identity_sha(
            task_id=TASK, pr_number=PR, executor_task=EXECUTOR, head=HEAD, failures=pairs)
        second = review_repair.completion_test_identity_sha(
            task_id=TASK, pr_number=PR, executor_task=EXECUTOR, head=HEAD,
            failures=list(reversed(pairs)))
        self.assertEqual(first, second)
        self.assertEqual(first, _identity(HEAD, pairs))
        for label, changed in {
                'head': dict(head=OTHER_HEAD), 'task': dict(task_id='9' * 32),
                'pr': dict(pr_number=PR + 1), 'executor': dict(executor_task='other-d6'),
                'digest': dict(failures=[(FAIL_PATH, OUT2), (OTHER_FAIL_PATH, OUT2)]),
                'path': dict(failures=[(PASS_PATH, OUT1), (OTHER_FAIL_PATH, OUT2)])}.items():
            with self.subTest(label):
                arguments = dict(task_id=TASK, pr_number=PR, executor_task=EXECUTOR,
                                 head=HEAD, failures=pairs)
                arguments.update(changed)
                self.assertNotEqual(
                    review_repair.completion_test_identity_sha(**arguments), first)


class CompletionRepairTests(unittest.TestCase):
    """Design items 3 and 4, and the repair invariants, through repair_review."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = TempTaskStore(self.temp.name, _task())
        self.calls = []
        dispatch = review_repair.worker_dispatch
        worker_policy_fixture.install(self)
        for patcher in (
                patch.object(dispatch, 'evaluate',
                             return_value=type('Decision', (), {'allowed': True})()),
                patch.object(review_repair.shutil, 'which', return_value='/usr/bin/agy')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def source(self):
        return _source(self.store.get(TASK))

    def dispatch(self, *, head=HEAD, **kwargs):
        def adapter(**request):
            self.calls.append(request)
            return {'status': 'DISPATCHED', 'head': head}

        def recorder(**request):
            return {'task_id': request['repair_task_id'],
                    'pm_assignment': {'acceptance': ['Repair the failed test.']}}

        def no_github(_path):
            raise AssertionError('a completion test repair must not read review comments')

        return review_repair.repair_review(
            store=self.store, task_id=TASK, executor_task=EXECUTOR, pr_number=PR,
            github_get=no_github, dispatch_adapter=adapter,
            current_head=lambda _task, _executor: head,
            repair_task_recorder=recorder, **kwargs)

    def claims(self):
        return self.store.get(TASK).get('review_repair_claims')

    def fail_last_claim(self):
        record = self.store.get(TASK)
        record['review_repair_claims'][-1]['state'] = 'FAILED'
        self.store = TempTaskStore(self.temp.name, record)

    def replace_record(self, record):
        self.store = TempTaskStore(self.temp.name, record)

    def assert_refused(self, code, **kwargs):
        before = self.claims()
        calls = len(self.calls)
        with self.assertRaises(LLMToolError) as caught:
            self.dispatch(**kwargs)
        self.assertEqual(caught.exception.review_repair_code, code)
        self.assertEqual(self.claims(), before)
        self.assertEqual(len(self.calls), calls)

    def test_valid_source_dispatches_one_claim_in_the_test_family(self):
        result = self.dispatch(completion_test_failure=self.source())
        claims = self.claims()
        self.assertEqual(len(claims), 1)
        claim = claims[0]
        self.assertEqual(result['repair_task_id'], claim['repair_task_id'])
        self.assertEqual((claim['family'], claim['attempt'], claim['head_sha'],
                          claim['state'], claim['version']),
                         (EC2_FAMILY, 1, HEAD, 'DISPATCHED', 1))
        self.assertIsNone(claim['comment_id'])
        self.assertEqual(claim['packet_sha256'], _identity(HEAD, [(FAIL_PATH, OUT1)]))
        self.assertEqual(len(self.calls), 1)
        packet = self.calls[0]['packet']
        self.assertEqual((packet['failed_head'], packet['version'],
                          packet['verdict_comment_id'], packet['findings_count']),
                         (HEAD, 0, 0, 0))
        text = packet['reviewer_text_excerpt_untrusted_data']
        self.assertTrue(text.startswith(
            f'{review_repair.COMPLETION_TEST_PACKET_HEADER} task={TASK} '
            f'executor={EXECUTOR} head={HEAD}\n'))
        self.assertIn(f'failing_tests={FAIL_PATH}', text)
        self.assertIn('AssertionError: 1 != 2', text)
        self.assertNotIn(PASS_PATH, text)
        self.assertNotIn(OUT1, text)
        self.assertNotIn(CMD, text)
        self.assertLessEqual(len(text), review_repair.MAX_EXCERPT_CHARS)

    def test_claim_stays_out_of_the_review_family_and_uses_no_debug_gate(self):
        with patch.object(review_repair, '_review_gate',
                          side_effect=AssertionError('no Debug gate on a test repair')):
            self.dispatch(completion_test_failure=self.source())
        self.assertEqual([claim['family'] for claim in self.claims()], [EC2_FAMILY])
        self.assertNotIn('high_debug_report_sha256', self.claims()[0])

    def test_second_call_for_the_same_failure_replays_the_claim(self):
        source = self.source()
        first = self.dispatch(completion_test_failure=source)
        before = self.claims()
        replay = self.dispatch(completion_test_failure=source)
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['repair_task_id'], first['repair_task_id'])
        self.assertEqual(self.claims(), before)
        self.assertEqual(len(self.calls), 1)

    def test_replay_ignores_a_different_excerpt_and_exit_code(self):
        first = self.dispatch(completion_test_failure=self.source())
        changed = _task(_completion(tests=[_failing(exit_code=2, excerpt='different text')]))
        self.replace_record(dict(changed, review_repair_claims=self.claims()))
        replay = self.dispatch(completion_test_failure=self.source())
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['repair_task_id'], first['repair_task_id'])
        self.assertEqual(len(self.claims()), 1)
        self.assertEqual(len(self.calls), 1)

    def test_a_different_output_digest_is_another_failure(self):
        self.dispatch(completion_test_failure=self.source())
        changed = _task(_completion(tests=[_failing(output=OUT2)]))
        self.replace_record(dict(changed, review_repair_claims=self.claims()))
        self.dispatch(completion_test_failure=self.source())
        claims = self.claims()
        self.assertEqual([claim['attempt'] for claim in claims], [1, 2])
        self.assertEqual(len({claim['packet_sha256'] for claim in claims}), 2)

    def test_two_concurrent_advances_make_at_most_one_claim(self):
        stale = self.store.get(TASK)
        source = self.source()
        self.dispatch(completion_test_failure=source)
        real = self.store

        class StaleReadStore:
            """Reads this Task as it was before the first call claimed it."""

            def get(self, task_id):
                return copy.deepcopy(stale) if task_id == TASK else real.get(task_id)

            def __getattr__(self, name):
                return getattr(real, name)

        self.store = StaleReadStore()
        with self.assertRaises(LLMToolError) as caught:
            self.dispatch(completion_test_failure=source)
        self.assertEqual(caught.exception.review_repair_code, 'REPAIR_CLAIM_UNAVAILABLE')
        self.assertEqual(len(real.get(TASK)['review_repair_claims']), 1)
        self.assertEqual(len(self.calls), 1)

    def test_unadmitted_completion_records_never_produce_a_claim(self):
        source = self.source()
        cases = dict(_COMPLETION_CASES)
        cases['other executor task'] = lambda c: c.update(executor_task_id='other-d6')
        for label, mutate in cases.items():
            with self.subTest(label):
                completion = _completion()
                mutate(completion)
                self.replace_record(_task(completion))
                self.assert_refused(_BINDING_FIRST.get(label, INVALID),
                                    completion_test_failure=source)
                self.assertIsNone(self.claims())

    def test_a_source_that_differs_from_the_stored_record_is_refused(self):
        source = self.source()
        changed = copy.deepcopy(source)
        changed['failing_tests'][0]['excerpt'] = 'another excerpt'
        extra_field = dict(source, extra='x')
        other_path = copy.deepcopy(source)
        other_path['failing_tests'][0]['path'] = OTHER_FAIL_PATH
        other_task = dict(source, task_id='9' * 32)
        other_run = dict(source, run_id='9' * 32)
        other_executor = dict(source, executor_task='other-d6')
        other_head = dict(source, head=OTHER_HEAD)
        missing = {key: value for key, value in source.items() if key != 'head'}
        no_tests = dict(source, failing_tests=[])
        bad_exit = copy.deepcopy(source)
        bad_exit['failing_tests'][0]['exit_code'] = 0
        entry_extra = copy.deepcopy(source)
        entry_extra['failing_tests'][0]['status'] = 'FAILED'
        cases = {'changed excerpt': changed, 'extra field': extra_field,
                 'other path': other_path, 'other task': other_task, 'other run': other_run,
                 'other executor': other_executor, 'other head': other_head,
                 'missing field': missing, 'no failing tests': no_tests,
                 'exit code zero': bad_exit, 'entry extra field': entry_extra,
                 'not a dict': [source]}
        for label, bad in cases.items():
            with self.subTest(label):
                self.assert_refused(INVALID, completion_test_failure=bad)
                self.assertIsNone(self.claims())

    def test_a_record_for_another_head_than_the_d6_refuses_head_moved(self):
        self.replace_record(_task(_completion(head=OTHER_HEAD)))
        source = self.source()
        self.assertEqual(source['head'], OTHER_HEAD)
        self.assert_refused('REPAIR_HEAD_MOVED', completion_test_failure=source)
        self.assertIsNone(self.claims())

    def test_exclusive_with_the_other_two_sources(self):
        ci = {'head': HEAD, 'check_name': 'check (Linux 3.14)', 'check_run_id': 7,
              'conclusion': 'failure', 'excerpt': 'FAIL: test_example'}
        source = self.source()
        self.assert_refused(INVALID, completion_test_failure=source, ci_failure=ci)
        self.assert_refused(INVALID, completion_test_failure=source,
                            remote_test_receipt=_receipt())
        self.assertIsNone(self.claims())

    def test_excerpt_text_is_screened_in_the_packet_and_a_refusal_writes_nothing(self):
        source = self.source()
        with patch.object(task_submission_cli, '_screen_text',
                          wraps=task_submission_cli._screen_text) as screen:
            self.dispatch(completion_test_failure=source)
        self.assertIn(EXCERPT, [call.args[0] for call in screen.call_args_list])
        self.fail_last_claim()
        before = self.claims()
        error = LLMToolError('synthetic screen refusal')
        error.code = 'DELEGATE_TEXT_SENSITIVE'
        with patch.object(task_submission_cli, '_screen_text', side_effect=error):
            with self.assertRaises(LLMToolError) as caught:
                self.dispatch(completion_test_failure=source)
        self.assertEqual(caught.exception.code, 'DELEGATE_TEXT_SENSITIVE')
        self.assertEqual(self.claims(), before)
        self.assertEqual(len(self.calls), 1)

    def test_packet_is_bounded_and_names_only_listed_repository_paths(self):
        tests = [_failing(f'tools/llmtool/tests/test_many_{index}.py',
                          output=f'{index:064x}', excerpt='\n'.join(
                              f'detail {index} {line}' for line in range(40)))
                 for index in range(review_repair.COMPLETION_TEST_MAX_FAILING)]
        self.replace_record(_task(_completion(tests=tests)))
        self.dispatch(completion_test_failure=self.source())
        text = self.calls[0]['packet']['reviewer_text_excerpt_untrusted_data']
        self.assertLessEqual(len(text), review_repair.MAX_EXCERPT_CHARS)
        listed = text.splitlines()[1]
        self.assertTrue(listed.startswith('failing_tests=tools/llmtool/tests/test_many_0.py'))
        for path in listed[len('failing_tests='):].split(', '):
            self.assertTrue(review_repair.completion_test_path_ok(path))
            self.assertFalse(path.startswith('/'))
        encoded = json.dumps(self.calls[0]['packet'], ensure_ascii=True, sort_keys=True,
                             separators=(',', ':'))
        self.assertLessEqual(len(encoded.encode('utf-8')), 8192)

    def test_test_fail_max_reached_refuses_as_on_main(self):
        limit = review_repair._policy()['test_fail_max']
        self.assertEqual(limit, 5)
        for attempt in range(1, limit + 1):
            result = self.dispatch(completion_test_failure=self.source())
            with self.subTest(attempt=attempt):
                self.assertEqual((result['claim']['family'], result['claim']['attempt']),
                                 (EC2_FAMILY, attempt))
            self.fail_last_claim()
        self.assert_refused('REPAIR_LIMIT_REACHED', completion_test_failure=self.source())
        self.assertEqual(len(self.claims()), limit)
        self.assertEqual(len(self.calls), limit)

    def test_completion_ec2_and_ci_repairs_share_one_count(self):
        limit = review_repair._policy()['test_fail_max']
        ci = {'head': HEAD, 'check_name': 'check (Linux 3.14)', 'check_run_id': 7,
              'conclusion': 'failure', 'excerpt': 'FAIL: test_example'}
        for attempt in range(1, limit + 1):
            kind = attempt % 3
            if kind == 1:
                result = self.dispatch(completion_test_failure=self.source())
            elif kind == 2:
                result = self.dispatch(remote_test_receipt=_receipt())
            else:
                result = self.dispatch(ci_failure=dict(ci, check_run_id=100 + attempt))
            with self.subTest(attempt=attempt):
                self.assertEqual((result['claim']['family'], result['claim']['attempt']),
                                 (EC2_FAMILY, attempt))
            self.fail_last_claim()
        self.assert_refused('REPAIR_LIMIT_REACHED', completion_test_failure=self.source())
        self.assert_refused('REPAIR_LIMIT_REACHED', remote_test_receipt=_receipt())
        self.assert_refused('REPAIR_LIMIT_REACHED', ci_failure=ci)
        self.assertEqual(len(self.claims()), limit)

    def test_failed_status_with_exit_code_zero_is_repaired(self):
        self.replace_record(_task(_completion(tests=[_failing(exit_code=0), _passing()])))
        self.dispatch(completion_test_failure=self.source())
        claims = self.claims()
        self.assertEqual([(claim['family'], claim['attempt']) for claim in claims],
                         [(EC2_FAMILY, 1)])
        self.assertEqual(claims[0]['packet_sha256'], _identity(HEAD, [(FAIL_PATH, OUT1)]))
        self.assertIn(f'--- {FAIL_PATH} exit_code=0',
                      self.calls[0]['packet']['reviewer_text_excerpt_untrusted_data'])

    def test_start_failure_retry_binds_the_completion_packet_to_its_claim(self):
        self.dispatch(completion_test_failure=self.source())
        packet, claim, root = self.calls[0]['packet'], self.claims()[0], self.store.get(TASK)
        stored = start_failure.canonical(packet)
        self.assertEqual(start_failure.decode_repair_packet(stored), packet)
        with self.subTest('accept'):
            self.assertTrue(start_failure.repair_packet_matches(packet, claim, root,
                                                                self.store))
        # Without the completion branch the packet's own digest is not the claim's
        # identity hash, so the plain-digest reading would refuse it.
        self.assertNotEqual(hashlib.sha256(stored.encode('utf-8')).hexdigest(),
                            claim['packet_sha256'])

        changed_text = dict(packet, reviewer_text_excerpt_untrusted_data=(
            packet['reviewer_text_excerpt_untrusted_data'] + '\nextra line'))
        header, rest = packet['reviewer_text_excerpt_untrusted_data'].split('\n', 1)
        other_executor_header = dict(packet, reviewer_text_excerpt_untrusted_data=(
            header.replace(f'executor={EXECUTOR}', 'executor=other-d6') + '\n' + rest))
        other_task_header = dict(packet, reviewer_text_excerpt_untrusted_data=(
            header.replace(f'task={TASK}', 'task=' + '9' * 32) + '\n' + rest))
        changed_output = copy.deepcopy(root)
        changed_output['completion']['evidence']['tests'][0]['output_sha256'] = OUT2
        other_gates = copy.deepcopy(root)
        other_gates['completion']['missing_gates'] = ['REVIEW_NOT_POSTED', 'TEST_FAILED']
        cases = {
            'changed packet text': (changed_text, claim, root),
            'other executor in the header': (other_executor_header, claim, root),
            'other task in the header': (other_task_header, claim, root),
            'other failed head': (dict(packet, failed_head=OTHER_HEAD),
                                  dict(claim, head_sha=OTHER_HEAD), root),
            'other pr': (dict(packet, pr=PR + 1), dict(claim, pr=PR + 1), root),
            'claim identity differs': (packet, dict(claim, packet_sha256='0' * 64), root),
            'claim holds the plain digest': (
                packet, dict(claim, packet_sha256=hashlib.sha256(
                    stored.encode('utf-8')).hexdigest()), root),
            'stored output digest changed': (packet, claim, changed_output),
            'stored record no longer admitted': (packet, claim, other_gates),
            'review claim': (packet, dict(claim, comment_id=5), root),
        }
        for label, (bad_packet, bad_claim, bad_root) in cases.items():
            with self.subTest(f'refuse: {label}'):
                self.assertFalse(start_failure.repair_packet_matches(
                    bad_packet, bad_claim, bad_root, self.store))

    def test_repair_task_acceptance_names_the_local_completion_failure(self):
        task = self.store.get(TASK)
        packet, identity = review_repair._completion_test_failure(
            task, executor_task=EXECUTOR, pr_number=PR, source=self.source())
        self.assertEqual(identity, _identity(HEAD, [(FAIL_PATH, OUT1)]))
        captured = {}

        def record_pm(args, *, store, task_id, input_stream, return_record):
            captured['payload'] = json.loads(input_stream.read())
            return {'task_id': task_id}

        review_repair._record_repair_task(
            task=task, developer=task['developer'], packet=packet, attempt=1,
            store=self.store, repair_task_id='9' * 32, record_pm=record_pm)
        assignment = json.loads(captured['payload']['response'])['developer_assignment']
        self.assertIn('local completion test failure', assignment['acceptance'][-1])
        self.assertIn(HEAD, assignment['acceptance'][-1])


class _Store:
    """A Task store for advance: reads are copies, so the step's own record stays as it began."""

    def __init__(self, record):
        self.record = record

    def get(self, _task_id):
        return copy.deepcopy(self.record)

    def task_ids(self):
        return [self.record['task_id']]

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        return None


ADV_TASK, ADV_RUN, ADV_HEAD = drive3490.TASK, '2' * 32, drive3490.HEAD
ADV_PREV_HEAD = 'b' * 40
ADV_EXECUTOR = 'executor-1'
WRITE_OUTSIDE = ['tools/llmtool/llmtool/review_repair.py']
WRITE_INSIDE = ['tools/llmtool/llmtool/review_repair.py', FAIL_PATH]


def _adv_completion(*, tests=None, head=ADV_HEAD, **kwargs):
    if tests is None:
        tests = [_failing(head=head), _passing(head=head)]
    kwargs.setdefault('executor', ADV_EXECUTOR)
    return _completion(tests=tests, head=head, task=ADV_TASK, run=ADV_RUN, **kwargs)


def _adv_claim(head, answered, *, attempt=1, state='DISPATCHED'):
    return {
        'executor_task': ADV_EXECUTOR, 'pr': drive3490.PR_NUMBER, 'head_sha': head,
        'version': attempt, 'attempt': attempt, 'family': f'pr-{drive3490.PR_NUMBER}-ec2',
        'state': state, 'repair_task_id': f'{attempt:032x}', 'comment_id': None,
        'packet_sha256': answered, 'claimed_at': f'2026-12-03T0{attempt}:00:00Z',
    }


def _adv_identity(head, pairs):
    return _identity(head, pairs, task=ADV_TASK, pr=drive3490.PR_NUMBER,
                     executor=ADV_EXECUTOR)


class AdvanceRoutingTests(unittest.TestCase):
    """Design items 5, 6 and 7 through task advance and task drive."""

    def record(self, *, completion=None, write_paths=WRITE_OUTSIDE, claims=None,
               developer=None):
        record = drive3490._base_record()
        record['developer'] = {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'custom',
                               'write_paths': list(write_paths)}
        record['developer'].update(developer or {})
        if completion is not None:
            record['completion'] = completion
        if claims is not None:
            record['review_repair_claims'] = claims
        return record

    def complete_with(self, store, completion):
        calls = []

        def complete(_args, *, store):
            calls.append(1)
            store.record['completion'] = copy.deepcopy(completion)
            return 1

        return complete, calls

    def repair(self, **kwargs):
        kwargs.setdefault('return_value', {'repair_task_id': '3' * 32, 'state': 'DISPATCHED'})
        return Mock(**kwargs)

    def run_advance(self, store, complete, repair, *, entry=None):
        runner = lambda _root, _args: type('R', (), {'returncode': 0, 'stdout': b''})()
        invoke = task_advance.advance if entry is None else entry
        with patch.object(task_advance, '_d6_snapshot', return_value=drive3490._d6()), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance, '_pr_changed_test_modules',
                             return_value=((), None)):
            return invoke(
                task_id=ADV_TASK, store=store, pr_number=drive3490.PR_NUMBER,
                github_get=drive3490._github_get, run_task_complete_call=complete,
                repair_review_call=repair, publish_git_runner=runner,
                publish_gh_runner=runner, merge_gh_runner=runner,
                dispatch_review_call=lambda **_kwargs: {'state': 'DISPATCHED'})

    def expected_source(self):
        return {'task_id': ADV_TASK, 'run_id': ADV_RUN, 'executor_task': ADV_EXECUTOR,
                'head': ADV_HEAD,
                'failing_tests': [{'path': FAIL_PATH, 'exit_code': 1, 'output_sha256': OUT1,
                                   'command_sha256': CMD, 'excerpt': EXCERPT}]}

    def test_admitted_local_failure_routes_to_the_repair(self):
        store = _Store(self.record())
        complete, complete_calls = self.complete_with(store, _adv_completion())
        repair = self.repair()
        result = self.run_advance(store, complete, repair)
        self.assertEqual(result['step'], 'REPAIR_REVIEW')
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['result'], repair.return_value)
        self.assertEqual(len(complete_calls), 1)
        repair.assert_called_once()
        kwargs = repair.call_args.kwargs
        self.assertEqual(kwargs['completion_test_failure'], self.expected_source())
        self.assertIs(kwargs['auto'], True)
        self.assertEqual((kwargs['task_id'], kwargs['executor_task'],
                          kwargs['pr_number']), (ADV_TASK, ADV_EXECUTOR,
                                                 drive3490.PR_NUMBER))
        self.assertNotIn('ci_failure', kwargs)
        self.assertNotIn('remote_test_receipt', kwargs)

    def test_drive_goes_on_instead_of_stopping_for_the_pm(self):
        store = _Store(self.record())
        complete, complete_calls = self.complete_with(store, _adv_completion())
        repair = self.repair()
        calls = []

        def advance_call(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return task_advance.advance(**kwargs)
            return {'task_id': ADV_TASK, 'step': 'MERGED', 'codes': []}

        result = self.run_advance(
            store, complete, repair,
            entry=lambda **kwargs: task_drive.drive(
                advance_call=advance_call, max_steps=5, poll_seconds=0,
                quota_read=drive3490._quota_ok,
                sleep=lambda _seconds: self.fail('an admitted repair must not poll'),
                **kwargs))
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(result['steps'], 2)
        self.assertEqual(len(calls), 2)
        repair.assert_called_once()
        self.assertEqual(len(complete_calls), 1)

    def test_unadmitted_failures_keep_the_stop_for_the_pm(self):
        cases = {
            'remote receipt policy': (
                _adv_completion(), {'direct_result_callback': {
                    'evidence': {'test_policy': 'REMOTE_RECEIPT'}}}),
            'record for another head': (_adv_completion(head=OTHER_HEAD), None),
            'another gate set': (_adv_completion(gates=('REVIEW_NOT_POSTED', 'TEST_FAILED')),
                                 None),
            'no failing entry': (_adv_completion(tests=[_passing(head=ADV_HEAD)]), None),
            'absolute path': (_adv_completion(tests=[_failing('/tmp/outside_test.py',
                                                              head=ADV_HEAD)]), None),
        }
        for label, (completion, developer) in cases.items():
            with self.subTest(label):
                store = _Store(self.record(developer=developer))
                complete, _ = self.complete_with(store, completion)
                repair = self.repair()
                result = self.run_advance(store, complete, repair)
                self.assertEqual(result['step'], 'WAITING_EXECUTOR')
                expected = list(completion['missing_gates'])
                self.assertEqual(result['codes'], expected)
                repair.assert_not_called()
        with self.subTest('drive stops on the unadmitted TEST_FAILED'):
            store = _Store(self.record(
                developer={'direct_result_callback': {
                    'evidence': {'test_policy': 'REMOTE_RECEIPT'}}}))
            complete, complete_calls = self.complete_with(store, _adv_completion())
            repair = self.repair()
            driven = self.run_advance(
                store, complete, repair,
                entry=lambda **kwargs: task_drive.drive(
                    max_steps=5, poll_seconds=0, quota_read=drive3490._quota_ok,
                    sleep=lambda _seconds: self.fail('a permanent stop must not sleep'),
                    **kwargs))
            self.assertEqual((driven['step'], driven['codes'], driven['steps']),
                             ('WAITING_EXECUTOR', ['TEST_FAILED'], 1))
            self.assertEqual(len(complete_calls), 1)
            repair.assert_not_called()

    def test_other_permanent_stop_is_unchanged(self):
        store = _Store(self.record())
        complete, _ = self.complete_with(store, _adv_completion(
            gates=('DEVELOPER_ARTIFACT_CHAIN_INVALID',)))
        repair = self.repair()
        result = self.run_advance(store, complete, repair)
        self.assertEqual((result['step'], result['codes']),
                         ('WAITING_EXECUTOR', ['DEVELOPER_ARTIFACT_CHAIN_INVALID']))
        repair.assert_not_called()
        self.assertIn('DEVELOPER_ARTIFACT_CHAIN_INVALID', task_drive._PERMANENT_EXECUTOR_CODES)

    def test_a_refused_repair_leaves_the_stop_and_names_the_reason(self):
        store = _Store(self.record())
        complete, _ = self.complete_with(store, _adv_completion())
        repair = self.repair(side_effect=_error('REPAIR_HEAD_MOVED'))
        result = self.run_advance(store, complete, repair)
        self.assertEqual(result['step'], 'WAITING_EXECUTOR')
        self.assertEqual(result['codes'], ['TEST_FAILED', 'REPAIR_HEAD_MOVED'])
        driven = self.run_advance(
            store, complete, self.repair(side_effect=_error('REPAIR_HEAD_MOVED')),
            entry=lambda **kwargs: task_drive.drive(
                max_steps=5, poll_seconds=0, quota_read=drive3490._quota_ok,
                sleep=lambda _seconds: self.fail('a permanent stop must not sleep'),
                **kwargs))
        self.assertEqual(driven['step'], 'WAITING_EXECUTOR')
        self.assertEqual(driven['steps'], 1)

    def test_repair_limit_reached_stops_as_for_ec2_and_ci(self):
        store = _Store(self.record())
        complete, _ = self.complete_with(store, _adv_completion())
        repair = self.repair(side_effect=_error('REPAIR_LIMIT_REACHED'))
        result = self.run_advance(store, complete, repair)
        self.assertEqual((result['step'], result['codes']),
                         ('STOPPED', ['TEST_FAIL_LIMIT_REACHED']))

    def test_family_used_up_stops_before_a_repair_is_asked(self):
        store = _Store(self.record())
        complete, _ = self.complete_with(store, _adv_completion())
        repair = self.repair()
        with patch.object(task_advance, '_test_family_used_up', return_value=True):
            result = self.run_advance(store, complete, repair)
        self.assertEqual((result['step'], result['codes']),
                         ('STOPPED', ['TEST_FAIL_LIMIT_REACHED']))
        repair.assert_not_called()

    def test_open_repair_claim_holds_the_step_without_running_the_tests_again(self):
        claim = _adv_claim(ADV_HEAD, _adv_identity(ADV_HEAD, [(FAIL_PATH, OUT1)]))
        store = _Store(self.record(completion=_adv_completion(), claims=[claim]))
        complete, complete_calls = self.complete_with(store, _adv_completion())
        repair = self.repair()
        with patch.object(task_advance, 'derive_advance_repair_state',
                          return_value='RUNNING'):
            result = self.run_advance(store, complete, repair)
        self.assertEqual((result['step'], result['codes']),
                         ('WAITING_REPAIR', ['WAITING_REPAIR']))
        self.assertEqual(complete_calls, [])
        repair.assert_not_called()

    def test_no_change_answer_to_the_repair_is_not_retried(self):
        claim = _adv_claim(ADV_HEAD, _adv_identity(ADV_HEAD, [(FAIL_PATH, OUT1)]))
        store = _Store(self.record(completion=_adv_completion(), claims=[claim]))
        complete, _ = self.complete_with(store, _adv_completion())
        repair = self.repair()
        with patch.object(task_advance, 'derive_advance_repair_state',
                          return_value='BLOCKED'):
            result = self.run_advance(store, complete, repair)
        self.assertEqual((result['step'], result['codes']),
                         ('TEST_REPAIR_NO_CHANGE_STOP', ['TEST_REPAIR_NO_CHANGE_STOP']))
        repair.assert_not_called()

    def after_completion_repair(self, *, previous_path=FAIL_PATH, previous_output=OUT1,
                                current_path=FAIL_PATH, current_output=OUT2,
                                write_paths=WRITE_OUTSIDE):
        """A counted repair answered the stored failure on ADV_PREV_HEAD; the head moved."""
        previous = _adv_completion(
            head=ADV_PREV_HEAD,
            tests=[_failing(previous_path, head=ADV_PREV_HEAD, output=previous_output)])
        answered = _adv_identity(ADV_PREV_HEAD, [(previous_path, previous_output)])
        store = _Store(self.record(
            completion=previous, write_paths=write_paths,
            claims=[_adv_claim(ADV_PREV_HEAD, answered)]))
        current = _adv_completion(
            tests=[_failing(current_path, head=ADV_HEAD, output=current_output)])
        complete, complete_calls = self.complete_with(store, current)
        return store, complete, complete_calls

    def test_same_failing_set_outside_write_stops_after_a_counted_repair(self):
        store, complete, complete_calls = self.after_completion_repair()
        repair = self.repair()
        result = self.run_advance(store, complete, repair)
        self.assertEqual(result['step'], 'STOPPED')
        self.assertEqual(result['codes'], [task_advance.SAME_OUT_OF_WRITE_FAILURE])
        detail = result['result']
        self.assertEqual(detail['failing_modules'], ['test_alpha_3494'])
        self.assertEqual((detail['head'], detail['previous_head']), (ADV_HEAD, ADV_PREV_HEAD))
        self.assertEqual(result['next'], detail['next_step'])
        self.assertIn('PM_SPEC_CORRECTION', detail['next_step'])
        self.assertEqual(len(complete_calls), 1)
        repair.assert_not_called()

    def test_first_failure_a_module_in_write_or_a_changed_set_still_repairs(self):
        cases = {
            'module inside write': dict(write_paths=WRITE_INSIDE),
            'changed failing set': dict(current_path=OTHER_FAIL_PATH),
        }
        for label, options in cases.items():
            with self.subTest(label):
                store, complete, _ = self.after_completion_repair(**options)
                repair = self.repair()
                result = self.run_advance(store, complete, repair)
                self.assertEqual((result['step'], result['codes']), ('REPAIR_REVIEW', []))
                repair.assert_called_once()
        with self.subTest('first failure'):
            store = _Store(self.record())
            complete, _ = self.complete_with(store, _adv_completion())
            repair = self.repair()
            result = self.run_advance(store, complete, repair)
            self.assertEqual(result['step'], 'REPAIR_REVIEW')
            repair.assert_called_once()

    def test_previous_failure_is_read_only_from_the_stored_completion_of_that_head(self):
        record = self.record(completion=_adv_completion(head=ADV_PREV_HEAD, tests=[
            _failing(head=ADV_PREV_HEAD), _failing(OTHER_FAIL_PATH, head=ADV_PREV_HEAD,
                                                   output=OUT2)]))
        found = task_advance._previous_completion_failure(
            record, drive3490.PR_NUMBER, ADV_EXECUTOR, ADV_PREV_HEAD)
        self.assertEqual(found, (
            _adv_identity(ADV_PREV_HEAD, [(FAIL_PATH, OUT1), (OTHER_FAIL_PATH, OUT2)]),
            [FAIL_PATH, OTHER_FAIL_PATH]))
        self.assertIsNone(task_advance._previous_completion_failure(
            record, drive3490.PR_NUMBER, ADV_EXECUTOR, ADV_HEAD))
        with self.assertRaises(LLMToolError):
            task_advance._previous_completion_failure(
                self.record(), drive3490.PR_NUMBER, ADV_EXECUTOR, ADV_PREV_HEAD)
        yielded = list(task_advance._previous_failures(
            record, drive3490.PR_NUMBER, ADV_EXECUTOR, drive3490._d6(),
            ADV_PREV_HEAD, check_names=(), linux_check=None, github_get=None,
            job_log_fetch=None))
        self.assertEqual(yielded[-1][1], [FAIL_PATH, OTHER_FAIL_PATH])


if __name__ == '__main__':
    unittest.main()

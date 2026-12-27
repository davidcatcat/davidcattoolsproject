"""#5086: a finished Claude run stores how it came to its usage, as counts only.

The runs go through the real run_route, stream collector and ClaudeRoute parser,
the real run_task_claude_delegate and a real TaskStore, with the fake CLI
process and the temporary Git D6 of test_claude_failure_evidence.

Test data rule (Owner #763 A): no credential-shaped string is used here and no
screen function is touched.
"""

import json
import unittest
from unittest.mock import patch

from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool.developer_routes import claude as claude_module
from llmtool.errors import LLMToolError

try:
    import test_claude_failure_evidence as wiring
except ImportError:
    from tests import test_claude_failure_evidence as wiring


FIELD = 'run_counts'
HOST_DIR = '/srv/run/files'


def setUpModule():
    wiring.setUpModule()


def tearDownModule():
    wiring.tearDownModule()


def _call(name, **tool_input):
    return {'type': 'tool_use', 'name': name, 'input': tool_input}


def _stream(*calls, **result):
    """A stream-json: an init event, one assistant event per call, the result."""
    events = [{'type': 'system', 'subtype': 'init'}]
    events += [{'type': 'assistant', 'message': {'content': [call]}} for call in calls]
    lines = [json.dumps(event).encode('utf-8') for event in events]
    return b'\n'.join([*lines, wiring._cli(**result)]) + b'\n'


def _host_path(value):
    """The remote run's mapper: a host path to its D6-relative path, or None."""
    return value[len(HOST_DIR) + 1:] if value.startswith(HOST_DIR + '/') else None


def _remote_process(stdout):
    """A finished run whose stream had its host paths mapped to the worktree."""
    local = wiring._process(0, write='src.py')

    def run(argv, cwd, env, timeout):
        code, _stdout, stderr = local(argv, cwd, env, timeout)
        return code, claude_module.map_remote_stream(stdout, _host_path, cwd), stderr
    run.last_cleanup_status = 'CONFIRMED'
    return run


class _Case(unittest.TestCase):
    def finish(self, process, **options):
        """Run the delegate to DEVELOPER_RESPONDED; return (store, developer)."""
        harness = wiring.ClaudeFailureEvidenceTests()
        self.addCleanup(harness.doCleanups)
        status, store, _printed = harness._run(process, **options)
        developer = store.get(wiring._TASK_ID)['developer']
        self.assertEqual((status, developer['state'], developer['error_code']),
                         (0, 'DEVELOPER_RESPONDED', None))
        return store, developer

    def counts(self, stdout):
        return self.finish(wiring._process(0, stdout, write='src.py'))[1].get(FIELD)


class RunCountsTests(_Case):
    def test_turns_reads_and_searches_are_counted(self):
        self.assertEqual(self.counts(_stream(
            _call('Read', file_path='src.py'), _call('Read', file_path='other.py'),
            _call('Glob', pattern='*.py'), _call('Grep', pattern='x', path='src.py'),
            _call('Edit', file_path='src.py'), num_turns=7)),
            {'turns': 7, 'read_calls': 2, 'files_read': 2, 'search_calls': 2})

    def test_the_same_file_read_twice_is_one_file(self):
        self.assertEqual(self.counts(_stream(
            _call('Read', file_path='src.py'), _call('Read', file_path='./src.py'))),
            {'turns': 3, 'read_calls': 2, 'files_read': 1, 'search_calls': 0})

    def test_a_result_without_turns_leaves_them_out(self):
        for turns in (wiring._DROP, True, -1):
            with self.subTest(turns=turns):
                self.assertEqual(
                    self.counts(_stream(_call('Read', file_path='src.py'), num_turns=turns)),
                    {'read_calls': 1, 'files_read': 1, 'search_calls': 0})

    def test_a_stream_with_a_search_and_no_read_counts_zero_reads(self):
        self.assertEqual(self.counts(_stream(_call('Glob', pattern='*.py'))),
                         {'turns': 3, 'read_calls': 0, 'files_read': 0, 'search_calls': 1})

    def test_a_stream_with_only_other_calls_leaves_the_read_counts_out(self):
        # The collector drops the Edit event, so only the result object is left.
        stdout = _stream(_call('Edit', file_path='src.py'))
        route = claude_module.ClaudeRoute({})
        collector = route.stdout_collector()
        collector.feed(stdout)
        kept = collector.finish()
        self.assertEqual([json.loads(line)['type'] for line in kept.splitlines()], ['result'])
        route.parse_output(kept, b'', '')
        self.assertEqual(route.run_counts(), {'turns': 3})
        self.assertEqual(self.counts(stdout), {'turns': 3})

    def test_no_event_stream_leaves_the_read_counts_out(self):
        self.assertEqual(self.counts(wiring._cli()), {'turns': 3})
        self.assertIsNone(self.counts(wiring._cli(num_turns=wiring._DROP)))
        # An init event alone, not filtered, is no event with a tool call.
        route = claude_module.ClaudeRoute({})
        route.parse_output(_stream(), b'', '')
        self.assertEqual(route.run_counts(), {'turns': 3})

    def test_a_count_above_the_limit_is_left_out(self):
        with patch.object(claude_module, 'MAX_RUN_COUNT', 1):
            self.assertEqual(self.counts(_stream(
                _call('Read', file_path='src.py'), _call('Read', file_path='src.py'))),
                {'files_read': 1, 'search_calls': 0})
        self.assertEqual(claude_module.MAX_RUN_COUNT, task_store.MAX_RUN_COUNT)

    def test_a_remote_run_counts_its_mapped_paths(self):
        reads = [_call('Read', file_path=HOST_DIR + '/src.py'),
                 _call('Read', file_path='src.py'),
                 _call('Read', file_path='/opt/one.txt')]
        search = _call('Grep', pattern='x', path=HOST_DIR)
        _store, developer = self.finish(_remote_process(_stream(*reads, search)))
        self.assertEqual(developer[FIELD], {'turns': 3, 'read_calls': 3, 'files_read': 2,
                                            'search_calls': 1})
        # Two unnamed outside reads may be one file or two: not known, left out.
        reads.append(_call('Read', file_path='/opt/two.txt'))
        _store, developer = self.finish(_remote_process(_stream(*reads)))
        self.assertEqual(developer[FIELD], {'turns': 3, 'read_calls': 4, 'search_calls': 0})

    def test_a_carried_result_keeps_the_counts(self):
        real_carry = cli._claude_committed_carry
        harness = wiring.ClaudeFailureEvidenceTests()
        self.addCleanup(harness.doCleanups)
        base, registration, _snapshot = harness._d6()
        (base / 'd6' / 'src.py').write_text('committed\n')
        wiring._git(base / 'd6', 'commit', '-am', 'earlier result')
        snapshot = cli.task_completion.collect_git_snapshot(registration.root)
        registration.result_sha = snapshot.head
        with patch.object(harness, '_d6', return_value=(base, registration, snapshot)):
            status, store, _printed = harness._run(
                wiring._process(0, _stream(_call('Read', file_path='src.py'))),
                after_result=(patch.object(cli, '_claude_committed_carry', real_carry),))
        developer = store.get(wiring._TASK_ID)['developer']
        self.assertEqual((status, developer['state']), (0, 'DEVELOPER_RESPONDED'))
        self.assertIn('carried_result', developer['direct_result_callback']['evidence'])
        self.assertEqual(developer[FIELD], {'turns': 3, 'read_calls': 1, 'files_read': 1,
                                            'search_calls': 0})

    def test_a_failure_while_counting_keeps_the_result(self):
        for target, name in ((claude_module, '_collect_run_counts'),
                             (claude_module.ClaudeRoute, 'run_counts')):
            with self.subTest(name=name), patch.object(
                    target, name, side_effect=RuntimeError('injected')):
                self.assertIsNone(self.counts(_stream(_call('Read', file_path='src.py'))))

    def test_a_run_without_a_stored_result_has_no_counts(self):
        harness = wiring.ClaudeFailureEvidenceTests()
        self.addCleanup(harness.doCleanups)
        for process, options, state in (
                (wiring._process(0, _stream()), {}, 'BLOCKED'),
                (wiring._process(0, _stream(), write='src.py'), {'refuse_responded': True},
                 'DEVELOPER_OUTCOME_UNKNOWN')):
            with self.subTest(state=state):
                _status, store, _printed = harness._run(process, **options)
                developer = store.get(wiring._TASK_ID)['developer']
                self.assertEqual(developer['state'], state)
                self.assertNotIn(FIELD, developer)


class RunCountsRecordTests(_Case):
    def test_the_record_check(self):
        store, developer = self.finish(wiring._process(0, _stream(), write='src.py'))
        good = {'turns': 0, 'files_read': task_store.MAX_RUN_COUNT}
        store.update(wiring._TASK_ID, developer=dict(developer, **{FIELD: good}))
        self.assertEqual(store.get(wiring._TASK_ID)['developer'][FIELD], good)
        for bad in (None, {}, [], 3, 'src.py', {'turns': 'src.py'}, {'turns': None},
                    {'turns': True}, {'turns': 1.0}, {'turns': -1},
                    {'turns': task_store.MAX_RUN_COUNT + 1}, {'turns': [1]},
                    {'turns': 1, 'paths': 1}):
            with self.subTest(bad=bad):
                with self.assertRaises(LLMToolError) as refused:
                    store.update(wiring._TASK_ID, developer=dict(developer, **{FIELD: bad}))
                self.assertEqual(refused.exception.task_store_error_code,
                                 task_store.RUN_COUNTS_INVALID)
        # A record written before the field.
        old = {key: value for key, value in developer.items() if key != FIELD}
        store.update(wiring._TASK_ID, developer=old)
        self.assertEqual(store.get(wiring._TASK_ID)['developer'], old)

    def test_only_a_claude_route_record_may_have_it(self):
        record = {'provider_profile': 'claude', FIELD: {'turns': 1},
                  'backend_session_semantics': 'CLI_REPORTED_SESSION_ID'}
        task_store._check_developer_run_counts(record)
        for profile in ('codex', 'opencode', 'agy', 'gw-agent', 'company-gw'):
            with self.subTest(profile=profile), self.assertRaises(LLMToolError):
                task_store._check_developer_run_counts(dict(record, provider_profile=profile))

    def test_the_pm_result_packet_is_the_same_without_it(self):
        store, developer = self.finish(wiring._process(0, _stream(), write='src.py'))
        task = store.get(wiring._TASK_ID)
        evidence = {
            'result': {'source_sha': 'a' * 40, 'changed_paths': ['src.py'],
                       'diff_sha256': 'b' * 64},
            'executor_identity': 'claude-developer', 'executor_session_ref': 'session-ref',
            'executor_native_session': 'UNKNOWN', 'tests': [], 'review_pr_ci': {}}
        old = {key: value for key, value in developer.items() if key != FIELD}
        self.assertIn(FIELD, developer)
        self.assertEqual(cli._direct_result_packet(task, developer, 'c' * 32, evidence),
                         cli._direct_result_packet(task, old, 'c' * 32, evidence))


if __name__ == '__main__':
    unittest.main()

"""#4344 piece 2: the AGY and home LLM (gw-agent) routes carry a spec correction's result.

An established spec correction original (task_advance._is_carried_spec_correction_original)
on the AGY or gw-agent route whose run changes nothing, on a worktree whose
head holds the lineage's committed result, records that result as carried
(task_submission_cli._route_committed_carry, the same carried_result
NO_RUN_CHANGES record as the Claude route). The dispatch gate classifies and
validates that write (COMMITTED_RESULT_CARRY), and neither place that refuses
an empty continuation refuses it: the result goes on to tests and review.

What stays refused or unchanged is pinned too: an empty change; a repair Task
that changes nothing; a worktree with something uncommitted, a path outside the
write list or another Task's result; a second carry beyond the gate's limit;
and a run that is not a spec correction original, which records what it
records on main with no additional Git call.

Security review v91 F1: when the store refuses the carried result as sensitive
content, each route stops as it stops on main for its own refused result, with
no fallback write of its main record; any other refusal of the carry still
falls back to that record.
"""
import copy
import dataclasses
import hashlib
import inspect
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from llmtool import repair_policy, task_store, task_submission_cli as cli, worker_dispatch as wd
from llmtool.errors import LLMToolError

import test_agy_route_wiring as agy_wiring
import test_gw_agent_route_wiring as gw_wiring
import test_spec_correction_unchanged_head_4344 as piece1

ROUTES = ('agy', 'gw-agent')
HEAD = piece1.HEAD
BASE = '1' * 40
TASK_ID = piece1.TASK_ID
PREDECESSOR = piece1.PREDECESSOR
OTHER_ID = piece1.OTHER_ID
D6 = 'c' * 32
RUN_ID = 'run-4344'
DIGEST = 'd' * 64
ASSIGNMENT = 'f' * 32
SESSION = 'conversation_12345678'
DISPATCH_MODEL = 'dispatch-model'
SERVED_MODEL = 'served-model'
DIFF = 'diff --git a/allowed.txt b/allowed.txt\n'
WRITE_PATHS = ['allowed.txt']
REPLY = 'No change is needed; the code meets the corrected acceptance.'


@dataclasses.dataclass(frozen=True)
class _Registration:
    task_id: str = D6
    root: str = '/d6'
    common_dir: str = '/repo/.git'
    branch: str = 'task-branch'
    source_sha: str = BASE
    result_sha: str = HEAD
    native_session_id: object = None
    trusted_agent_id: str = 'agy-developer'
    session_ref: str = 'session-ref'


def _psc_response(route):
    return piece1._psc_response(developer_assignment={
        'route': route, 'risk': 'LOW', 'goal': 'Replace wrong spec on unchanged branch.',
        'acceptance': ['Acceptance item.']})


def _callback():
    return {
        'state': 'WAITING_EXECUTOR', 'executor_task_id': D6,
        'evidence': {'task_id': TASK_ID, 'run_id': RUN_ID, 'contract_digest': DIGEST,
                     'executor_task_id': D6, 'executor_native_session_id': None,
                     'executor_native_session': 'UNKNOWN', 'execution_mode': 'DIRECT_D6',
                     'source_sha': HEAD, 'result_head': None,
                     'verification_state': 'NOT_STARTED', 'test_policy': 'LOCAL'},
        'missing_gates': [], 'pm_dispatch': 'NOT_STARTED', 'pm_response': None,
        'pm_recommendation': None, 'pm_usage': None, 'pm_error_code': None,
    }


def _completion():
    return {'state': 'WAITING_EXECUTOR', 'executor_task_id': D6, 'reviewer_task_id': None,
            'evidence': {'task_id': TASK_ID, 'run_id': RUN_ID, 'contract_digest': DIGEST,
                         'executor_native_session_id': None, 'source_sha': HEAD,
                         'result_head': None}}


def _dispatching(route):
    """The stored record while the run is in flight (AGY has its launch record)."""
    developer = {
        'assignment_id': ASSIGNMENT, 'selection_source': 'PM', 'state': 'DEVELOPER_DISPATCHING',
        'provider_profile': route, 'provider_type': route + '-cli', 'model': DISPATCH_MODEL,
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID', 'session_id': 'dev-' + 'e' * 32,
        'source_sha': HEAD, 'source_sha_binding': 'D6_REGISTRY_OBSERVED',
        'read_paths': list(WRITE_PATHS), 'write_paths': list(WRITE_PATHS), 'acceptance': ['a'],
        'context_sha256': '1' * 64, 'egress_basis': 'Test.', 'input_bytes': 10,
        'artifact_format': 'unified_diff', 'artifact': None, 'artifact_sha256': None,
        'usage': None, 'error_code': None, 'execution': None,
        'created_at': '2026-12-17T00:00:00Z', 'direct_result_callback': _callback(),
    }
    if route == 'agy':
        developer['owner_assignment_ref'] = None
        developer['execution'] = {
            'status': 'RUNNING', 'native_session_id': None, 'process_exit_code': None,
            'stdout_sha256': None, 'elapsed_ms': None, 'cleanup_status': 'UNKNOWN',
            'usage_source': 'UNKNOWN', 'source_bytes': None, 'source_file_count': None,
            'source_manifest_sha256': None, 'child_pid': 4321,
            'child_start_time': 'start', 'child_pgid': 4321}
    return developer


def _responded(route):
    """The record the route writes on main for a run that changed nothing."""
    developer = dict(_dispatching(route), state='DEVELOPER_RESPONDED', artifact='',
        artifact_sha256=hashlib.sha256(b'').hexdigest(),
        execution={'status': 'DONE', 'native_session_id': SESSION, 'process_exit_code': 0,
                   'stdout_sha256': 'e' * 64, 'elapsed_ms': 1, 'cleanup_status': 'CONFIRMED',
                   'usage_source': 'CLI_REPORTED', 'source_bytes': None,
                   'source_file_count': None, 'source_manifest_sha256': None},
        usage={'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5},
        reported={'summary': REPLY})
    if route == 'gw-agent':
        developer.update(model=SERVED_MODEL, changed_files=[],
                         usage=dict(developer['usage'], served_model=SERVED_MODEL))
    return developer


def _task(route, **changes):
    record = {'task_id': TASK_ID, 'run_id': RUN_ID, 'continues': PREDECESSOR,
              'response': _psc_response(route), 'task_binding': {'contract_digest': DIGEST},
              'developer': _dispatching(route), 'completion': _completion(),
              'dispatch_audit': []}
    record.update(changes)
    return record


def _delivered(task_id, route, *, via):
    """A Task that delivered a result on this D6, named the way its route names it."""
    developer = {'state': 'DEVELOPER_RESPONDED', 'provider_profile': route}
    record = {'task_id': task_id, 'developer': developer}
    if via == 'completion':
        record['completion'] = {'executor_task_id': D6}
    elif via == 'callback':
        developer['direct_result_callback'] = {'executor_task_id': D6}
    else:
        developer['executor_task_id'] = D6
    return record


def _result():
    return NS(status='DONE', exit_code=0, session_id=SESSION, cleanup_status='CONFIRMED',
              stdout_sha256='e' * 64)


def _run_carry(route, *, task=None, extra_records=None, developer=None, reply=REPLY,
               run_diff=([], b''), committed=('allowed.txt',), base_paths=None):
    task = _task(route) if task is None else task
    store = piece1._AdvanceStore(task, extra_records=extra_records)
    registration = _Registration()
    git = Mock(return_value='')
    committed_paths = Mock(return_value=list(committed))
    bases = []

    def worktree_diff(_root, base):
        bases.append(base)
        if base == HEAD:
            return run_diff
        return (list(committed) if base_paths is None else list(base_paths)), DIFF.encode()

    with patch.object(cli.task_completion, '_git', git), \
         patch.object(cli.task_completion, '_committed_changed_paths', committed_paths), \
         patch.object(cli.task_completion, '_worktree_diff', side_effect=worktree_diff), \
         patch.object(cli.task_completion, 'read_d6_registration', return_value=registration):
        carry = cli._route_committed_carry(
            route, task, store, registration, NS(head=HEAD),
            _responded(route) if developer is None else developer, _completion(), _result(),
            list(WRITE_PATHS), reply,
            dispatch_model=DISPATCH_MODEL if route == 'gw-agent' else None)
    return carry, {'git': git.call_count, 'committed': committed_paths.call_count,
                   'bases': bases}


def _allowed(worker):
    return wd.PolicyDecision(worker, True, 'OWNER_POLICY_ALLOWED', None)


# A plain marker for the refused carried text (never credential-shaped): the
# store refusal is injected, so only its absence from the record is checked.
SENTINEL = 'CARRY-SCREEN-SENTINEL-4344'
SENTINEL_DIFF = 'diff --git a/src.py b/src.py\n+' + SENTINEL + '\n'


def _sensitive_refusal():
    """The error the store raises when its screen refuses an artifact."""
    try:
        task_store._fail('TASK_STORE_ARTIFACT_SENSITIVE')
    except LLMToolError as exc:
        return exc
    raise AssertionError('the store refusal was not raised')


def _is_carry_write(updates):
    developer = updates.get('developer')
    callback = developer.get('direct_result_callback') if type(developer) is dict else None
    evidence = callback.get('evidence') if type(callback) is dict else None
    return type(evidence) is dict and 'carried_result' in evidence


class RouteCarryTests(unittest.TestCase):
    def test_spec_correction_original_records_the_carried_result_the_gate_admits(self):
        for route in ROUTES:
            with self.subTest(route=route):
                # The predecessor delivered on this D6 too; it is the lineage.
                carry, calls = _run_carry(route, extra_records={
                    PREDECESSOR: _delivered(PREDECESSOR, route, via='completion')})
                self.assertIsNotNone(carry)
                developer, completion = carry
                evidence = developer['direct_result_callback']['evidence']
                self.assertEqual(
                    (developer['state'], developer['source_sha'], developer['artifact'],
                     developer['artifact_sha256']),
                    ('DEVELOPER_RESPONDED', BASE, DIFF,
                     hashlib.sha256(DIFF.encode()).hexdigest()))
                self.assertEqual(evidence['carried_result'], {
                    'mode': 'NO_RUN_CHANGES', 'assignment_id': ASSIGNMENT,
                    'd6_base': BASE, 'carried_head': HEAD})
                self.assertEqual((evidence['source_sha'], evidence['result_head'],
                                  evidence['test_policy']), (BASE, HEAD, 'LOCAL'))
                self.assertEqual((completion['evidence']['source_sha'],
                                  completion['evidence']['result_head']), (BASE, HEAD))
                # What the route records for the run is kept.
                responded = _responded(route)
                self.assertEqual((developer['execution'], developer['reported']),
                                 (responded['execution'], responded['reported']))
                if route == 'gw-agent':
                    self.assertEqual((developer['model'], developer['changed_files']),
                                     (DISPATCH_MODEL, []))
                    self.assertNotIn('served_model', developer['usage'])
                self.assertEqual(calls['bases'], [HEAD, BASE])

                # The gate classifies and admits the write once; a second
                # carry for the assignment is beyond what it allows.
                worker = wd.worker_key_for(route)
                current = _task(route)
                changes = {'developer': developer, 'completion': completion}
                expected = {'developer': _dispatching(route)}
                self.assertEqual(wd.task_store_attempts(current, changes),
                                 [(worker, 'COMMITTED_RESULT_CARRY')])
                with patch.object(wd, 'evaluate', return_value=_allowed(worker)), \
                     patch.object(repair_policy, 'committed_result_carries_max',
                                  return_value=1):
                    self.assertIsNone(wd.authorize_task_store_change(
                        current, changes, expected))
                    entry = current['dispatch_audit'][-1]
                    self.assertEqual((entry['worker_key'], entry['action'], entry['decision']),
                                     (worker, 'COMMITTED_RESULT_CARRY', 'ALLOWED'))
                    second = wd.authorize_task_store_change(current, changes, expected)
                self.assertEqual(second.dispatch_code, 'WORKER_COMMITTED_CARRY_LIMIT')

    def test_gate_refuses_a_carry_on_a_task_that_is_no_continuation_or_a_repair(self):
        for route in ROUTES:
            carry, _calls = _run_carry(route)
            changes = {'developer': carry[0], 'completion': carry[1]}
            plain = _task(route)
            del plain['continues']
            for current in (plain, _task(route, repair_packet='{}')):
                with self.subTest(route=route, keys=sorted(current)):
                    worker = wd.worker_key_for(route)
                    with patch.object(wd, 'evaluate', return_value=_allowed(worker)), \
                         patch.object(repair_policy, 'committed_result_carries_max',
                                      return_value=1):
                        denied = wd.authorize_task_store_change(
                            current, changes, {'developer': _dispatching(route)})
                    self.assertEqual(denied.dispatch_code,
                                     'WORKER_COMMITTED_CARRY_PRECONDITION')

    def test_worktree_that_is_not_exactly_the_committed_result_is_not_carried(self):
        cases = {
            'uncommitted edit': {'run_diff': (['allowed.txt'], b'diff --git a/a b/a\n')},
            'uncommitted path beside the commits': {
                'base_paths': ('allowed.txt', 'extra.txt')},
            'path outside the write list': {'committed': ('allowed.txt', 'other.txt')},
        }
        for route in ROUTES:
            for name, change in cases.items():
                with self.subTest(route=route, case=name):
                    carry, _calls = _run_carry(route, **change)
                    self.assertIsNone(carry)

    def test_another_tasks_result_on_the_d6_is_seen_for_every_route_shape(self):
        for route in ROUTES:
            for via in ('completion', 'callback', 'developer'):
                with self.subTest(route=route, via=via):
                    carry, _calls = _run_carry(route, extra_records={
                        OTHER_ID: _delivered(OTHER_ID, route, via=via)})
                    self.assertIsNone(carry)

    def test_marker_reply_or_a_run_that_did_not_end_properly_is_not_carried(self):
        for route in ROUTES:
            for reply in ('BLOCKED: needs a file.', 'SPEC_MISMATCH: wrong file.'):
                with self.subTest(route=route, reply=reply):
                    self.assertIsNone(_run_carry(route, reply=reply)[0])
            unfinished = _responded(route)
            unfinished['execution'] = dict(unfinished['execution'],
                                           cleanup_status='UNKNOWN')
            with self.subTest(route=route, case='cleanup unknown'):
                self.assertIsNone(_run_carry(route, developer=unfinished)[0])

    def test_run_that_is_not_a_spec_correction_original_makes_no_git_call(self):
        claimed = {OTHER_ID: {'task_id': OTHER_ID,
                              'review_repair_claims': [{'repair_task_id': TASK_ID}]}}
        for route in ROUTES:
            plain = _task(route)
            del plain['continues']
            cases = {
                'no continuation': ({'task': plain}),
                'repair packet': ({'task': _task(route, repair_packet='{}')}),
                'claimed review repair': ({'extra_records': claimed}),
                'not a PM assignment': ({'task': _task(route, response='not json')}),
            }
            for name, change in cases.items():
                with self.subTest(route=route, case=name):
                    carry, calls = _run_carry(route, **change)
                    self.assertIsNone(carry)
                    self.assertEqual(calls, {'git': 0, 'committed': 0, 'bases': []})
            with self.subTest(route=route, case='nonempty change'):
                changed = dict(_responded(route), artifact=DIFF)
                carry, calls = _run_carry(route, developer=changed)
                self.assertIsNone(carry)
                self.assertEqual(calls, {'git': 0, 'committed': 0, 'bases': []})

    def test_write_without_a_carry_leaves_the_route_its_main_write(self):
        store = Mock()
        self.assertFalse(cli._write_route_committed_carry(
            store, TASK_ID, _dispatching('agy'), None))
        store.compare_and_update.assert_not_called()


class BothPlacesTests(unittest.TestCase):
    """Where the result is taken and in advance (piece 1's harness)."""

    @classmethod
    def setUpClass(cls):
        piece1.setUpModule()

    @classmethod
    def tearDownClass(cls):
        piece1.tearDownModule()

    def test_carried_spec_correction_original_goes_on_at_both_places(self):
        for route in ROUTES:
            with self.subTest(route=route):
                response = _psc_response(route)
                status, printed, _calls, _store = piece1._run_event(piece1._event_record(
                    piece1._carried_developer(provider_profile=route), response=response))
                self.assertEqual((status, printed), ('GATE_REACHED', ''))
                record = piece1._advance_record(
                    piece1._carried_developer(provider_profile=route), response=response)
                result, publish, store = piece1._run_advance(record)
                publish.assert_called_once()
                self.assertEqual(store.writes, [(record['task_id'], 17, HEAD)])
                self.assertEqual(result['codes'], [])

    def test_empty_change_and_repair_carry_stay_refused_at_both_places(self):
        claimed = {OTHER_ID: {'task_id': OTHER_ID,
                              'review_repair_claims': [{'repair_task_id': TASK_ID}]}}
        for route in ROUTES:
            response = _psc_response(route)
            with self.subTest(route=route, case='empty change'):
                piece1._assert_refused_both(
                    self,
                    piece1._advance_record(piece1._empty_diff_developer(
                        provider_profile=route), response=response),
                    piece1._event_record(piece1._empty_diff_developer(
                        provider_profile=route), response=response))
            with self.subTest(route=route, case='claimed repair'):
                piece1._assert_refused_both(
                    self,
                    piece1._advance_record(piece1._carried_developer(
                        provider_profile=route), response=response),
                    piece1._event_record(piece1._carried_developer(
                        provider_profile=route), response=response),
                    extra_records=claimed)
            with self.subTest(route=route, case='repair packet'):
                piece1._assert_refused_both(
                    self,
                    piece1._advance_record(piece1._carried_developer(
                        provider_profile=route), response=response, repair_packet='{}'),
                    piece1._event_record(piece1._carried_developer(
                        provider_profile=route), response=response, repair_packet='{}'))

    def test_the_exception_covers_opencode_and_not_codex(self):
        # Piece 3 (#4344) widens it to the OpenCode route; Codex stays as on main.
        # Its carry going on at both places is pinned in
        # test_spec_correction_unchanged_head_opencode_4344.
        self.assertIn('opencode', piece1.task_advance.CARRIED_SPEC_CORRECTION_PROFILES)
        response = _psc_response('codex')
        piece1._assert_refused_both(
            self,
            piece1._advance_record(piece1._carried_developer(
                provider_profile='codex'), response=response),
            piece1._event_record(piece1._carried_developer(
                provider_profile='codex'), response=response))


class AgyDelegateCarryTests(unittest.TestCase):
    """The AGY delegate itself, through the AGY wiring test harness."""

    HEAD = 'd' * 40  # the harness's launch head
    DIFF = b'diff --git a/src.py b/src.py\n'

    @classmethod
    def setUpClass(cls):
        agy_wiring.setUpModule()

    @classmethod
    def tearDownClass(cls):
        agy_wiring.tearDownModule()

    def _run(self, task_fields=None, *, refuse_write=None, diff=None):
        harness = agy_wiring.AgyRouteWiringTests(
            'test_agy_success_records_response_and_emits_direct_result_event')
        bases = []
        diff = self.DIFF if diff is None else diff

        def worktree_diff(_root, base):
            bases.append(base)
            return ([], b'') if base == self.HEAD else (['src.py'], diff)

        git = Mock(return_value='')
        committed = Mock(return_value=['src.py'])
        with patch.object(cli, '_delegate_chain_gate',
                          side_effect=lambda _args, _store, _binding, claim: claim()), \
             patch.object(cli.task_completion, '_git', git), \
             patch.object(cli.task_completion, '_committed_changed_paths', committed):
            status, task, events, _prompts = harness._run_agy_delegate(
                summary=REPLY, worktree_diff=worktree_diff,
                record_fields={'source_sha': BASE}, task_fields=task_fields,
                refuse_write=refuse_write)
        # Each Git command by name: main's own call (the skill card delivery
        # checks its commit is present) is counted apart from the carry's.
        commands = [call.args[1][0] for call in git.call_args_list]
        return status, task, events, bases, commands, committed.call_count

    def test_spec_correction_original_records_the_carried_result(self):
        status, task, events, bases, git_commands, committed_calls = self._run(
            {'continues': PREDECESSOR, 'response': _psc_response('agy')})
        developer = task['developer']
        evidence = developer['direct_result_callback']['evidence']
        self.assertEqual(status, 0)
        self.assertEqual(len(events), 1)
        self.assertEqual((developer['state'], developer['source_sha'], developer['artifact']),
                         ('DEVELOPER_RESPONDED', BASE, self.DIFF.decode()))
        self.assertEqual(evidence['carried_result'], {
            'mode': 'NO_RUN_CHANGES', 'assignment_id': developer['assignment_id'],
            'd6_base': BASE, 'carried_head': self.HEAD})
        self.assertEqual((task['completion']['evidence']['source_sha'],
                          task['completion']['evidence']['result_head']), (BASE, self.HEAD))
        # The session binding, reply and test policy recorded on main are kept.
        self.assertEqual((evidence['executor_native_session'], evidence['test_policy']),
                         ('VERIFIED', 'LOCAL'))
        self.assertEqual(developer['reported'], {'summary': REPLY})
        self.assertEqual((bases, git_commands, committed_calls),
                         ([self.HEAD, self.HEAD, BASE], ['cat-file', 'merge-base'], 1))

    def test_other_run_records_the_main_answer_with_no_additional_git_call(self):
        status, task, events, bases, git_commands, committed_calls = self._run()
        developer = task['developer']
        self.assertEqual(status, 0)
        self.assertEqual(len(events), 1)
        self.assertEqual((developer['state'], developer['source_sha'], developer['artifact']),
                         ('DEVELOPER_RESPONDED', self.HEAD, ''))
        self.assertNotIn('carried_result', developer['direct_result_callback']['evidence'])
        # Only main's own Git call: the carry adds none.
        self.assertEqual((bases, git_commands, committed_calls), ([self.HEAD], ['cat-file'], 0))

    def _refusing(self, refusal):
        """A store write hook refusing the carry write with ``refusal()``."""
        attempts = []

        def refuse_write(updates):
            if _is_carry_write(updates):
                attempts.append('carry')
                return refusal()
            developer = updates.get('developer')
            attempts.append(developer.get('state') if type(developer) is dict else None)
            return None
        return attempts, refuse_write

    def test_sensitive_refusal_of_the_carry_stops_as_main_with_no_main_write(self):
        attempts, refuse_write = self._refusing(_sensitive_refusal)
        status, task, events, *_rest = self._run(
            {'continues': PREDECESSOR, 'response': _psc_response('agy')},
            refuse_write=refuse_write, diff=SENTINEL_DIFF.encode())
        developer = task['developer']
        self.assertEqual((status, events), (1, []))
        # Main's sensitive stop (#3839): the text-free refusal record only.
        self.assertEqual((developer['state'], developer['error_code'],
                          developer['artifact'], developer['artifact_sha256']),
                         ('DEVELOPER_OUTPUT_REJECTED', 'DEVELOPER_OUTPUT_SENSITIVE',
                          None, None))
        self.assertNotIn('reported', developer)
        self.assertEqual(attempts[attempts.index('carry'):],
                         ['carry', 'DEVELOPER_OUTPUT_REJECTED'])
        self.assertNotIn(SENTINEL, json.dumps(task))

    def test_other_refusal_of_the_carry_still_writes_the_main_record(self):
        attempts, refuse_write = self._refusing(task_store.TaskStoreConflict)
        status, task, events, *_rest = self._run(
            {'continues': PREDECESSOR, 'response': _psc_response('agy')},
            refuse_write=refuse_write)
        developer = task['developer']
        self.assertEqual((status, len(events)), (0, 1))
        self.assertEqual((developer['state'], developer['source_sha'], developer['artifact']),
                         ('DEVELOPER_RESPONDED', self.HEAD, ''))
        self.assertNotIn('carried_result', developer['direct_result_callback']['evidence'])
        self.assertEqual(attempts[attempts.index('carry'):],
                         ['carry', 'DEVELOPER_RESPONDED'])


class GwAgentDelegateCarryTests(unittest.TestCase):
    """The home LLM delegate writes the carry inside the result write step."""

    def test_carry_write_keeps_the_hook_armed_until_the_result_is_recorded(self):
        source = inspect.getsource(cli.run_task_gw_agent_delegate)
        armed = source.index('partial_restore=partial_hook)')
        carry = source.index("_route_committed_carry(\n                    'gw-agent'")
        main_write = source.index('developer=developer, completion=completion)')
        cleared = source.rindex('partial_hook = None')
        # Same try as the main write (so an interrupted carry write is handled
        # as one), the dispatch model replaces the served one, the route's
        # final reply decides a marker, and the hook is cleared only after.
        self.assertLess(armed, carry)
        self.assertLess(carry, main_write)
        self.assertLess(main_write, cleared)
        self.assertNotIn('partial_hook = None', source[armed:carry])
        self.assertNotIn('return ', source[carry:main_write])
        self.assertIn("dispatch_model=expected_developer.get('model')",
                      source[carry:main_write])
        self.assertIn("getattr(result, 'summary', None)", source[carry:main_write])
        self.assertEqual(source.count('return run_task_direct_result_event('), 1)


class GwAgentSensitiveCarryTests(unittest.TestCase):
    """The home LLM delegate (real store harness) when the carry is refused as sensitive.

    The carry is injected in place of _route_committed_carry and the store
    refusal by a store wrapper; the write step and its stop are the real ones."""

    @classmethod
    def setUpClass(cls):
        gw_wiring.setUpModule()

    @classmethod
    def tearDownClass(cls):
        gw_wiring.tearDownModule()

    def test_sensitive_refusal_of_the_carry_stops_as_main_with_no_main_write(self):
        harness = gw_wiring.GwAgentRealStoreTests(
            'test_sensitive_artifact_refusal_records_its_cause')
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        attempts = []

        def carry(_profile, _task, _store, _registration, _snapshot, developer,
                  completion, *_args, **_kwargs):
            return (dict(copy.deepcopy(developer), artifact=SENTINEL_DIFF,
                         artifact_sha256=hashlib.sha256(SENTINEL_DIFF.encode()).hexdigest()),
                    copy.deepcopy(completion))

        def wrap_store(base):
            class _Store:
                def __getattr__(self, name):
                    return getattr(base, name)

                def compare_and_update(self, task_id, *, expected, **updates):
                    developer = updates.get('developer')
                    if type(developer) is dict and developer.get('artifact') == SENTINEL_DIFF:
                        attempts.append('carry')
                        raise _sensitive_refusal()
                    attempts.append(developer.get('state') if type(developer) is dict
                                    else None)
                    return base.compare_and_update(task_id, expected=expected, **updates)
            return _Store()

        with patch.object(cli, '_route_committed_carry', side_effect=carry), \
             patch.object(cli, 'run_task_direct_result_event') as callback:
            code, task = harness._delegate('gw-agent-carry-sensitive.md',
                                           wrap_store=wrap_store)
        callback.assert_not_called()
        developer = task['developer']
        self.assertEqual(code, 1)
        # Main's stop for its own result refused as sensitive (#2532).
        self.assertEqual((developer['state'], developer['error_code'],
                          developer['error_cause'], developer['artifact']),
                         ('DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_RESULT_PERSISTENCE_REJECTED',
                          'TASK_STORE_ARTIFACT_SENSITIVE', None))
        self.assertIn('carry', attempts)
        self.assertNotIn('DEVELOPER_RESPONDED', attempts[attempts.index('carry'):])
        self.assertNotIn(SENTINEL, json.dumps(task))


if __name__ == '__main__':
    unittest.main()

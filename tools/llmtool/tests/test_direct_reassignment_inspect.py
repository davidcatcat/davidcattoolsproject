"""Direct tests for ``llmtool.direct_reassignment.inspect`` (issue #3381).

``inspect`` gates direct Developer reassignment; until now it was only reached
through ``task delegate``. These tests call it directly with a stub Task store,
a stub D6 registration and a stub snapshot, and pin every ``inspect`` refusal
branch plus the replay and success results. The repair-packet lookup is
stubbed: its own codes belong to ``test_direct_reassignment`` and are not
re-tested here.
"""
from dataclasses import dataclass
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llmtool.direct_reassignment as dr
from llmtool.errors import LLMToolError

SOURCE_PROFILE = 'opencode'
TARGET_PROFILE = 'agy'
SOURCE_AGENT = 'opencode-developer'
TARGET_AGENT = 'agy-developer'
OLD_ASSIGNMENT = 'a' * 32
NEW_ASSIGNMENT = 'd' * 32
SOURCE_SHA = 'c' * 40
EXECUTOR_TASK = 'd6task-3381'
ROOT_TASK = 'root-3381'
SESSION_REF = 'sess-3381'
NATIVE_SESSION = 'native-3381'
ROOT = '/synthetic/root-3381'
COMMON_DIR = '/synthetic/common-3381'
BRANCH = 'feature-3381'
READ_PATHS = ['read-3381']
WRITE_PATHS = ['write-3381']
ACCEPTANCE = ['accept-3381']

ASSIGNMENT_MISMATCH = 'DIRECT_REASSIGN_ASSIGNMENT_MISMATCH'
SCOPE_MISMATCH = 'DIRECT_REASSIGN_SCOPE_MISMATCH'
D6_BINDING_MISMATCH = 'DIRECT_REASSIGN_D6_BINDING_MISMATCH'
LAUNCH_UNVERIFIED = 'DIRECT_REASSIGN_LAUNCH_UNVERIFIED'
STATE_REFUSED = 'DIRECT_REASSIGN_STATE_REFUSED'
ALREADY_CLAIMED = 'DIRECT_REASSIGN_ALREADY_CLAIMED'

_MISSING = object()


@dataclass(frozen=True)
class StubRegistration:
    """The registration fields ``inspect`` reads; ``replace`` needs a dataclass."""

    task_id: str
    root: str
    common_dir: str
    branch: str
    trusted_agent_id: str
    session_ref: str
    native_session_id: object


class StubStore:
    """Minimal in-test Task store: plain dicts, no disk and no Git."""

    def __init__(self, tasks=None):
        self.tasks = {} if tasks is None else tasks

    def get(self, task_id):
        return self.tasks[task_id]

    def task_ids(self):
        return list(self.tasks)


def _error_codes(exc):
    values = {str(exc), str(getattr(exc, 'code', ''))}
    values.update(map(str, getattr(exc, 'args', ())))
    return values


class DirectReassignmentInspectTests(unittest.TestCase):
    def setUp(self):
        # The repair-packet search belongs to test_direct_reassignment. Stub it
        # so these tests isolate ``inspect``'s own branches and results.
        self._repair_packet = mock.Mock(return_value=None)
        self._patch = mock.patch.object(dr, '_repair_packet',
                                        self._repair_packet)
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def _registration(self, **overrides):
        values = dict(task_id=EXECUTOR_TASK, root=ROOT, common_dir=COMMON_DIR,
                      branch=BRANCH, trusted_agent_id=SOURCE_AGENT,
                      session_ref=SESSION_REF,
                      native_session_id=NATIVE_SESSION)
        values.update(overrides)
        return StubRegistration(**values)

    def _snapshot(self, **overrides):
        values = dict(head=SOURCE_SHA, clean=True)
        values.update(overrides)
        return SimpleNamespace(**values)

    def _evidence(self):
        return {
            'root': ROOT,
            'common_dir': COMMON_DIR,
            'branch': BRANCH,
            'executor_identity': SOURCE_AGENT,
            'executor_session_ref': SESSION_REF,
            'executor_native_session_id': NATIVE_SESSION,
            'executor_native_session': 'synthetic-native-3381',
        }

    def _developer(self, **overrides):
        values = {
            'provider_profile': SOURCE_PROFILE,
            'assignment_id': OLD_ASSIGNMENT,
            'source_sha': SOURCE_SHA,
            'state': 'DEVELOPER_PENDING',
            'dispatch_boundary': None,
            'execution': None,
            'artifact': None,
            'direct_handoffs': [],
            'read_paths': list(READ_PATHS),
            'write_paths': list(WRITE_PATHS),
            'acceptance': list(ACCEPTANCE),
            'egress_basis': 'eb-3381',
            'selection_source': 'ss-3381',
            'data_class': 'dc-3381',
        }
        values.update(overrides)
        return values

    def _task(self, developer=_MISSING):
        value = self._developer() if developer is _MISSING else developer
        return {
            'task_id': ROOT_TASK,
            'developer': value,
            'completion': {
                'executor_task_id': EXECUTOR_TASK,
                'evidence': self._evidence(),
            },
        }

    def _args(self, **overrides):
        values = dict(reassign_from=OLD_ASSIGNMENT,
                      executor_task=EXECUTOR_TASK,
                      acceptance=list(ACCEPTANCE),
                      egress_basis='eb-3381',
                      selection_source='ss-3381',
                      data_class='dc-3381')
        values.update(overrides)
        return SimpleNamespace(**values)

    def _run(self, *, args=None, task=None, registration=None, snapshot=None,
             profile=TARGET_PROFILE, read_paths=_MISSING,
             write_paths=_MISSING):
        registration = self._registration() if registration is None else registration
        task = self._task() if task is None else task
        snapshot = self._snapshot() if snapshot is None else snapshot
        developer = task.get('developer') if isinstance(task, dict) else None
        if read_paths is _MISSING:
            read_paths = (developer.get('read_paths')
                          if isinstance(developer, dict) else None)
        if write_paths is _MISSING:
            write_paths = (developer.get('write_paths')
                           if isinstance(developer, dict) else None)
        return dr.inspect(self._args() if args is None else args, StubStore(),
                          task, registration, snapshot, profile, read_paths,
                          write_paths)

    def _assert_refused(self, code, **kwargs):
        with self.assertRaises(LLMToolError) as ctx:
            self._run(**kwargs)
        self.assertIn(code, _error_codes(ctx.exception))

    # DIRECT_REASSIGN_ASSIGNMENT_MISMATCH

    def test_assignment_mismatch_malformed_old_assignment(self):
        for value in (None, 3381, 'Z' * 32, 'a' * 31, 'a' * 33, 'g' * 32):
            with self.subTest(value=value):
                self._assert_refused(
                    ASSIGNMENT_MISMATCH,
                    args=self._args(reassign_from=value))

    def test_assignment_mismatch_non_dict_developer(self):
        for developer in (None, [], 'developer-3381'):
            with self.subTest(developer=developer):
                self._assert_refused(
                    ASSIGNMENT_MISMATCH,
                    task=self._task(developer=developer))

    def test_assignment_mismatch_unknown_target_profile(self):
        self._assert_refused(ASSIGNMENT_MISMATCH, profile='github-copilot')

    def test_assignment_mismatch_old_assignment_differs_from_stored(self):
        self._assert_refused(
            ASSIGNMENT_MISMATCH,
            args=self._args(reassign_from='b' * 32))

    def test_assignment_mismatch_unknown_source_profile(self):
        self._assert_refused(
            ASSIGNMENT_MISMATCH,
            task=self._task(
                developer=self._developer(
                    provider_profile='github-copilot')))

    def test_assignment_mismatch_same_source_and_target_profile(self):
        self._assert_refused(ASSIGNMENT_MISMATCH, profile=SOURCE_PROFILE)

    # DIRECT_REASSIGN_SCOPE_MISMATCH

    def test_scope_mismatch_read_paths(self):
        self._assert_refused(SCOPE_MISMATCH, read_paths=['read-other'])

    def test_scope_mismatch_write_paths(self):
        self._assert_refused(SCOPE_MISMATCH, write_paths=['write-other'])

    # DIRECT_REASSIGN_D6_BINDING_MISMATCH: completion and evidence binding

    def test_d6_binding_mismatch_executor_task(self):
        task = self._task()
        task['completion']['executor_task_id'] = 'other-task'
        self._assert_refused(D6_BINDING_MISMATCH, task=task)

    def test_d6_binding_mismatch_root(self):
        task = self._task()
        task['completion']['evidence']['root'] = 'other-root'
        self._assert_refused(D6_BINDING_MISMATCH, task=task)

    def test_d6_binding_mismatch_common_dir(self):
        task = self._task()
        task['completion']['evidence']['common_dir'] = 'other-common'
        self._assert_refused(D6_BINDING_MISMATCH, task=task)

    def test_d6_binding_mismatch_branch(self):
        task = self._task()
        task['completion']['evidence']['branch'] = 'other-branch'
        self._assert_refused(D6_BINDING_MISMATCH, task=task)

    def test_d6_binding_mismatch_snapshot_head(self):
        self._assert_refused(D6_BINDING_MISMATCH,
                             snapshot=self._snapshot(head='f' * 40))

    def test_d6_binding_mismatch_snapshot_unclean(self):
        self._assert_refused(D6_BINDING_MISMATCH,
                             snapshot=self._snapshot(clean=False))

    # DIRECT_REASSIGN_D6_BINDING_MISMATCH: executor identity and session

    def test_d6_binding_mismatch_executor_identity(self):
        task = self._task()
        task['completion']['evidence']['executor_identity'] = TARGET_AGENT
        self._assert_refused(D6_BINDING_MISMATCH, task=task)

    def test_d6_binding_mismatch_registration_agent(self):
        self._assert_refused(
            D6_BINDING_MISMATCH,
            registration=self._registration(trusted_agent_id=TARGET_AGENT))

    def test_d6_binding_mismatch_executor_session_ref(self):
        task = self._task()
        task['completion']['evidence']['executor_session_ref'] = 'sess-other'
        self._assert_refused(D6_BINDING_MISMATCH, task=task)

    def test_d6_binding_mismatch_executor_native_session(self):
        task = self._task()
        task['completion']['evidence']['executor_native_session_id'] = (
            'native-other')
        self._assert_refused(D6_BINDING_MISMATCH, task=task)

    def test_d6_binding_mismatch_execution_without_stopped_boundary(self):
        self._assert_refused(
            D6_BINDING_MISMATCH,
            task=self._task(
                developer=self._developer(
                    state='DEVELOPER_PENDING',
                    dispatch_boundary=None,
                    execution={'status': 'DONE'})))

    def test_d6_binding_mismatch_artifact_present(self):
        self._assert_refused(
            D6_BINDING_MISMATCH,
            task=self._task(
                developer=self._developer(
                    artifact={'digest': 'e' * 40})))

    # DIRECT_REASSIGN_LAUNCH_UNVERIFIED

    def test_launch_unverified_dispatching_without_prepared_boundary(self):
        for boundary in (None, 'LAUNCHING'):
            with self.subTest(boundary=boundary):
                self._assert_refused(
                    LAUNCH_UNVERIFIED,
                    task=self._task(
                        developer=self._developer(
                            state='DEVELOPER_DISPATCHING',
                            dispatch_boundary=boundary)))

    # DIRECT_REASSIGN_STATE_REFUSED

    def test_state_refused_for_other_states(self):
        for state in ('DEVELOPER_RESPONDED', 'DEVELOPER_DONE', None):
            with self.subTest(state=state):
                self._assert_refused(
                    STATE_REFUSED,
                    task=self._task(
                        developer=self._developer(
                            state=state,
                            dispatch_boundary=None)))

    def test_state_refused_outcome_unknown_without_stopped_boundary(self):
        for boundary in (None, 'PREPARED', 'LAUNCHING'):
            with self.subTest(boundary=boundary):
                self._assert_refused(
                    STATE_REFUSED,
                    task=self._task(
                        developer=self._developer(
                            state='DEVELOPER_OUTCOME_UNKNOWN',
                            dispatch_boundary=boundary)))

    # Replay when the last handoff already names the requested old assignment

    def _replay_developer(self, *, state='DEVELOPER_PENDING',
                          new_profile=TARGET_PROFILE,
                          provider_profile=TARGET_PROFILE,
                          old_profile=SOURCE_PROFILE):
        return self._developer(
            assignment_id=NEW_ASSIGNMENT,
            provider_profile=provider_profile,
            state=state,
            dispatch_boundary=('STOPPED'
                               if state == 'DEVELOPER_OUTCOME_UNKNOWN' else None),
            direct_handoffs=[{
                'old_assignment': OLD_ASSIGNMENT,
                'new_assignment': NEW_ASSIGNMENT,
                'old_profile': old_profile,
                'new_profile': new_profile,
                'old_session_ref': SESSION_REF,
            }])

    def test_replay_already_claimed_when_state_differs(self):
        for state in ('DEVELOPER_DISPATCHING', 'DEVELOPER_RESPONDED'):
            with self.subTest(state=state):
                self._assert_refused(
                    ALREADY_CLAIMED,
                    task=self._task(
                        developer=self._replay_developer(state=state)))

    def test_replay_already_claimed_when_profile_differs(self):
        variants = (
            dict(new_profile=SOURCE_PROFILE, provider_profile=TARGET_PROFILE),
            dict(new_profile=TARGET_PROFILE, provider_profile=SOURCE_PROFILE),
        )
        for variant in variants:
            with self.subTest(variant=variant):
                self._assert_refused(
                    ALREADY_CLAIMED,
                    task=self._task(
                        developer=self._replay_developer(**variant)))

    def test_replay_returns_replayed_result(self):
        registration = self._registration(
            trusted_agent_id=TARGET_AGENT,
            session_ref='handoff-' + NEW_ASSIGNMENT,
            native_session_id=None)
        task = self._task(developer=self._replay_developer())
        result = self._run(task=task, registration=registration)
        self.assertTrue(result.resumed)
        self.assertIs(result.current, task)
        self.assertIs(result.original, registration)
        self.assertEqual(result.assignment, NEW_ASSIGNMENT)
        self.assertEqual(result.successor, registration)
        self.assertEqual(result.successor.trusted_agent_id, TARGET_AGENT)
        self.assertEqual(result.successor.session_ref,
                         'handoff-' + NEW_ASSIGNMENT)
        self.assertIsNone(result.successor.native_session_id)
        self.assertIsNone(result.repair_packet)
        self._repair_packet.assert_called_once()

    # Success path

    def test_success_assigns_new_handoff(self):
        states = (
            ('DEVELOPER_PENDING', None, None),
            ('DEVELOPER_DISPATCHING', 'PREPARED', None),
            ('DEVELOPER_OUTCOME_UNKNOWN', 'STOPPED', {'status': 'DONE'}),
        )
        for state, boundary, execution in states:
            with self.subTest(state=state):
                registration = self._registration()
                task = self._task(
                    developer=self._developer(
                        state=state,
                        dispatch_boundary=boundary,
                        execution=execution))
                snapshot = self._snapshot()
                result = self._run(task=task, registration=registration,
                                   snapshot=snapshot)
                self.assertFalse(result.resumed)
                self.assertIs(result.current, task)
                self.assertIs(result.original, registration)
                self.assertIs(result.snapshot, snapshot)
                self.assertRegex(result.assignment, r'\A[0-9a-f]{32}\Z')
                self.assertNotEqual(result.assignment, OLD_ASSIGNMENT)
                self.assertEqual(result.successor.trusted_agent_id,
                                 TARGET_AGENT)
                self.assertEqual(result.successor.session_ref,
                                 'handoff-' + result.assignment)
                self.assertIsNone(result.successor.native_session_id)
                self.assertIsNone(result.repair_packet)
                # The original registration stays the source writer.
                self.assertEqual(registration.trusted_agent_id, SOURCE_AGENT)
                self.assertEqual(registration.session_ref, SESSION_REF)
                self.assertEqual(registration.native_session_id,
                                 NATIVE_SESSION)
                self._repair_packet.assert_called_once()
                self._repair_packet.reset_mock()


if __name__ == '__main__':
    unittest.main()

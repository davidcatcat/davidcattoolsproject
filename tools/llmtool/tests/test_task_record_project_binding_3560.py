"""#3560: a Task record may carry the A13.1 project binding, given only at creation.

A real TaskStore in a temporary directory. The digests are plain repeated hex
digits, not trust data, and the project keys are fixed sample keys.
"""

import json
import tempfile
import unittest
from pathlib import Path

from llmtool.errors import LLMToolError
from llmtool.task_project_binding import BindingCode, resolve_task_project_binding
from llmtool.task_store import TaskStore, new_id

import review_trust_fixture
import worker_policy_fixture
# Reuse the store's record fixture without re-collecting its tests.
import test_task_store as store_fixture


BINDING_DIGEST = '3' * 64
AUDIT_DIGEST = '5' * 64
BINDING = {'project_id': 'alpha', 'trust_binding_sha256': BINDING_DIGEST,
           'trust_sha256': AUDIT_DIGEST}
INVALID = 'TASK_PROJECT_BINDING_INVALID'
IMMUTABLE = 'TASK_PROJECT_BINDING_IMMUTABLE'


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def binding_of(value):
    return {key: value[key] for key in BINDING if key in value}


def active_pm_record(**extra):
    """A schema 2 active-PM record (no Developer), as test_task_store builds it."""
    value = store_fixture.record()
    value.update(
        schema_version=2, pm_provider_profile='active-pm-runtime',
        pm_provider_type='active-pm-runtime', pm_model=None,
        pm_route_binding={'type': 'active-pm-runtime', 'model': None, 'base_url': None},
        backend_session_semantics='ACTIVE_PM_RUNTIME_NO_PROVIDER_CALL',
        state='PM_RESPONDED', error_code=None, developer=None, completion=None,
        response=json.dumps({
            'schema_version': 1, 'summary': 'Ready.',
            'developer_assignment': {'route': 'opencode', 'risk': 'LOW', 'goal': 'Do task.',
                                     'acceptance': ['A test passes.']}},
            separators=(',', ':')),
        pm_assignment={'schema_version': 1, 'route': 'opencode', 'risk': 'LOW',
                       'goal': 'Do task.', 'acceptance': ['A test passes.']},
        pm_provenance={'source': 'ACTIVE_PM_RUNTIME', 'provider_invoked': False,
                       'native_session_id_status': 'UNAVAILABLE', 'usage_status': 'UNKNOWN',
                       'session_restored': False, 'automatic_callback': False})
    value.update(extra)
    return value


class ProjectBindingCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        worker_policy_fixture.install(self)

    def assert_code(self, caught, code):
        self.assertEqual(caught.exception.task_store_error_code, code)


class CreateTests(ProjectBindingCase):
    def test_bound_record_is_stored_and_read_back_with_the_same_three_values(self):
        for value in (dict(store_fixture.record(), **BINDING), active_pm_record(**BINDING)):
            with self.subTest(schema_version=value['schema_version']):
                created = self.store.create(value)
                self.assertEqual(binding_of(created), BINDING)
                self.assertEqual(binding_of(self.store.get(value['task_id'])), BINDING)

    def test_record_without_the_binding_is_stored_as_before(self):
        value = store_fixture.record()
        created = self.store.create(value)
        self.assertEqual(set(created), set(value))
        self.assertEqual(self.store.get(value['task_id']), created)
        self.assertEqual(binding_of(created), {})

    def test_each_malformed_binding_is_refused_and_nothing_is_written(self):
        cases = {
            'project key refused by the key check': dict(BINDING, project_id='Bad_Key'),
            'empty project key': dict(BINDING, project_id=''),
            'binding digest not well formed': dict(BINDING, trust_binding_sha256='A' * 64),
            'audit digest too short': dict(BINDING, trust_sha256='5' * 63),
            'null project': dict(BINDING, project_id=None),
            'null digest': dict(BINDING, trust_binding_sha256=None),
            'project of the wrong type': dict(BINDING, project_id=7),
            'digest of the wrong type': dict(BINDING, trust_sha256=5),
            'binding digest without the project': {'trust_binding_sha256': BINDING_DIGEST},
            'audit digest without the project': {'trust_sha256': AUDIT_DIGEST},
            'project without both digests': {'project_id': 'alpha',
                                             'trust_sha256': AUDIT_DIGEST},
        }
        for label, fields in cases.items():
            with self.subTest(label=label):
                value = dict(store_fixture.record(), **fields)
                with self.assertRaises(LLMToolError) as caught:
                    self.store.create(value)
                self.assert_code(caught, INVALID)
                self.assertNotIn(value['task_id'], self.store.task_ids())


class ImmutableTests(ProjectBindingCase):
    def test_no_update_adds_changes_or_removes_the_binding(self):
        bound = self.store.create(dict(store_fixture.record(), **BINDING))
        unbound = self.store.create(store_fixture.record())
        attempts = (
            {'project_id': 'beta'},
            {'trust_binding_sha256': '4' * 64},
            {'trust_sha256': None},
            dict(BINDING),
            dict(BINDING, state='PM_UNAVAILABLE', error_code='PM_UNAVAILABLE'),
        )
        for task in (bound, unbound):
            for changes in attempts:
                for path in ('update', 'compare_and_update'):
                    with self.subTest(bound='project_id' in task, changes=changes, path=path):
                        before = self.store.get(task['task_id'])
                        with self.assertRaises(LLMToolError) as caught:
                            if path == 'update':
                                self.store.update(task['task_id'], **changes)
                            else:
                                self.store.compare_and_update(
                                    task['task_id'],
                                    expected={'record_sha256': before['record_sha256']},
                                    **changes)
                        self.assert_code(caught, IMMUTABLE)
                        self.assertEqual(self.store.get(task['task_id']), before)


class BindingRuleTests(ProjectBindingCase):
    def test_stored_bound_record_answers_bound_for_its_project_and_mismatch_for_another(self):
        created = self.store.create(dict(store_fixture.record(), **BINDING))
        stored = self.store.get(created['task_id'])
        self.assertIs(resolve_task_project_binding(stored, 'alpha'), BindingCode.BOUND)
        other = resolve_task_project_binding(stored, 'beta')
        self.assertIs(other, BindingCode.OTHER_PROJECT)
        self.assertEqual(other.code, 'PROJECT_CONTEXT_MISMATCH')


class TrustedWriteTests(ProjectBindingCase):
    def test_completion_event_adoption_and_abandonment_keep_the_binding(self):
        value = active_pm_record(**BINDING)
        self.store.create(value)
        task_id = value['task_id']
        self.store.record_completion_event(
            task_id, event_id=new_id(), run_id=value['run_id'], session_id='ses_Test123',
            source='DIRECT_D6_DEVELOPER', source_sha='a' * 40, sequence=0,
            payload_sha256='b' * 64)
        self.assertEqual(len(self.store.get(task_id)['completion_events']), 1)
        self.assertEqual(binding_of(self.store.get(task_id)), BINDING)

        current = self.store.get(task_id)
        new_session = 'pm-' + new_id()
        self.store.adopt_pm_session(
            task_id, old_session_key=current['pm_session_id'], new_session_key=new_session,
            at='2026-11-07T00:00:00Z', expected_record_sha256=current['record_sha256'],
            old_runtime='codex', new_runtime='codex', new_account=None,
            liveness=['PROCESS_CLEAN', 'LOCK_FREE'])
        adopted = self.store.get(task_id)
        self.assertEqual(adopted['pm_session_id'], new_session)
        self.assertEqual(binding_of(adopted), BINDING)

        self.store.abandon(task_id, pm_session_id=new_session,
                           reason='Superseded by a later Task.')
        abandoned = self.store.get(task_id)
        self.assertIsNotNone(abandoned.get('abandonment'))
        self.assertEqual(binding_of(abandoned), BINDING)


if __name__ == '__main__':
    unittest.main()

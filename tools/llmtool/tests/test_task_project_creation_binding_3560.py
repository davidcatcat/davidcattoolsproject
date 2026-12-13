"""#3560: the pure producer of the Task-record A13.1 creation binding.

All values are synthetic. The digests come from the synthetic bytes below;
no trust data and no credential-shaped string is used.
"""

import copy
import hashlib
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from llmtool import trust
from llmtool.project_key import ProjectKeyError
from llmtool.task_project_binding import BindingCode, resolve_task_project_binding
from llmtool.task_project_creation_binding import (
    PROJECT_BINDING_DOCUMENT_INVALID,
    TaskProjectCreationBinding,
    build_task_project_creation_binding,
)
from llmtool.task_store import TaskStore
from llmtool.trust import TrustError

import review_trust_fixture
import worker_policy_fixture
# Reuse the store's record fixture without re-collecting its tests.
import test_task_store as store_fixture


KEY = 'example-project'
OTHER_KEY = 'other-project'
TRUST_BYTES = b'synthetic project trust document bytes'
OTHER_BYTES = b'other synthetic project trust document bytes'
DIGEST = hashlib.sha256(TRUST_BYTES).hexdigest()
OTHER_DIGEST = hashlib.sha256(OTHER_BYTES).hexdigest()
REGISTRY = {KEY: DIGEST, OTHER_KEY: OTHER_DIGEST}
DOCUMENT = {
    'schema_version': 1,
    'project_id': KEY,
    'canonical_root': '/srv/example/canonical',
    'workspace_root': '/srv/example/workspace',
    'tasks_root': '/srv/example/workspace/tasks',
    'repository': {
        'slug': 'example-org/example-repo',
        'allowed_origins': ['https://example.invalid/example-org/example-repo.git'],
    },
}
PACKAGE = Path(__file__).resolve().parents[1] / 'llmtool'
MODULE = 'task_project_creation_binding'


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class CreationBindingCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        worker_policy_fixture.install(self)

    def build(self, selected_key=KEY, registry=None, trust_bytes=TRUST_BYTES,
              document=None):
        return build_task_project_creation_binding(
            selected_key,
            REGISTRY if registry is None else registry,
            trust_bytes,
            DOCUMENT if document is None else document,
        )

    def assert_refused(self, code, **changes):
        with self.assertRaises((ProjectKeyError, TrustError)) as caught:
            self.build(**changes)
        error = caught.exception
        self.assertEqual(error.code, code)
        self.assertEqual(str(error), code)
        self.assertEqual(error.args, (code,))
        self.assertEqual(vars(error), {'code': code})
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        for value in (KEY, OTHER_KEY, DIGEST, OTHER_DIGEST,
                      TRUST_BYTES.decode('ascii'), OTHER_BYTES.decode('ascii'),
                      DOCUMENT['canonical_root'], DOCUMENT['workspace_root'],
                      DOCUMENT['tasks_root'], DOCUMENT['repository']['slug']):
            self.assertNotIn(value, str(error))


class ProduceTests(CreationBindingCase):
    def test_registered_selection_returns_the_three_values_and_the_store_binds_them(self):
        result = self.build()
        self.assertIsInstance(result, TaskProjectCreationBinding)
        fields = asdict(result)
        self.assertEqual(
            set(fields),
            {'project_id', 'trust_binding_sha256', 'trust_sha256'})
        self.assertEqual(fields['project_id'], KEY)
        self.assertEqual(fields['trust_sha256'], DIGEST)
        created = self.store.create(dict(store_fixture.record(), **fields))
        self.assertEqual(
            {key: created[key] for key in fields},
            fields)
        self.assertIs(
            resolve_task_project_binding(created, KEY),
            BindingCode.BOUND)

    def test_binding_digest_is_the_trust_modules_binding_digest(self):
        self.assertEqual(
            self.build().trust_binding_sha256,
            trust._binding(DOCUMENT))


class RefusalTests(CreationBindingCase):
    def test_no_key_selected_refuses(self):
        self.assert_refused('PROJECT_SELECTION_REQUIRED', selected_key=None)

    def test_key_refused_by_the_strict_key_check_refuses(self):
        self.assert_refused('PROJECT_KEY_INVALID', selected_key='Bad_Key')

    def test_key_not_registered_refuses(self):
        self.assert_refused(
            'PROJECT_NOT_REGISTERED',
            selected_key=OTHER_KEY,
            registry={KEY: DIGEST})

    def test_bytes_whose_digest_differs_refuse(self):
        self.assert_refused(
            'PROJECT_TRUST_DIGEST_MISMATCH',
            registry={KEY: OTHER_DIGEST})

    def test_document_naming_another_project_refuses(self):
        self.assert_refused(
            'PROJECT_CONTEXT_MISMATCH',
            document=dict(DOCUMENT, project_id=OTHER_KEY))

    def test_document_without_usable_identity_fields_refuses(self):
        for document in ({}, {'project_id': KEY}):
            with self.subTest(document=sorted(document)):
                self.assert_refused(
                    PROJECT_BINDING_DOCUMENT_INVALID, document=document)


class BoundaryTests(CreationBindingCase):
    def test_inputs_are_not_changed_on_success_or_refusal(self):
        cases = (
            (KEY, dict(REGISTRY), DOCUMENT, None),
            (KEY, dict(REGISTRY), dict(DOCUMENT, project_id=OTHER_KEY),
             'PROJECT_CONTEXT_MISMATCH'),
        )
        for selected, registry, document, code in cases:
            with self.subTest(code=code):
                document_before = copy.deepcopy(document)
                registry_before = copy.deepcopy(registry)
                if code is None:
                    self.build(selected_key=selected, registry=registry,
                               document=document)
                else:
                    with self.assertRaises((ProjectKeyError, TrustError)) as caught:
                        self.build(selected_key=selected, registry=registry,
                                   document=document)
                    self.assertEqual(caught.exception.code, code)
                self.assertEqual(document, document_before)
                self.assertEqual(registry, registry_before)

    def test_only_active_selection_builds_creation_bindings(self):
        users = []
        for path in sorted(PACKAGE.rglob('*.py')):
            if path.name == MODULE + '.py':
                continue
            if MODULE in path.read_text(encoding='utf-8'):
                users.append(path.name)
        self.assertEqual(users, ['project_active_selection.py'])


if __name__ == '__main__':
    unittest.main()

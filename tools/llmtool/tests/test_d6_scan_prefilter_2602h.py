"""#2602h: D6 holder scan prefilters with lighter read before full validation."""

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import review_trust_fixture
import test_task_store
import worker_policy_fixture
from llmtool import task_store as task_store_module
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class D6ScanPrefilterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'tasks'
        self.store = TaskStore(self.root)
        self.policy_path = worker_policy_fixture.install(self)

    def _d6_task(self, executor_task_id=None, *, responded=False):
        task = test_task_store.TaskStoreTests._codex_dispatch_task(self)
        if executor_task_id is not None:
            developer = test_task_store.TaskStoreTests._developer_assignment(
                provider='codex', max_tokens=None)
            developer['executor_task_id'] = executor_task_id
            if responded:
                developer['state'] = 'DEVELOPER_RESPONDED'
                developer['provider_type'] = 'codex-cli'
                developer['artifact'] = '--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n+b\n'
                developer['artifact_sha256'] = hashlib.sha256(
                    developer['artifact'].encode('utf-8')
                ).hexdigest()
            task['developer'] = developer
            task['completion'] = test_task_store.TaskStoreTests._d6_completion(
                executor_task_id)
        return task

    def _write_raw_task(self, task_id, raw_bytes):
        self.store._ensure_root()
        path = self.root / f'{task_id}.json'
        path.write_bytes(raw_bytes)
        os.chmod(path, 0o600)

    def _write_invalid_validated_record(self, task):
        bad = dict(task)
        bad['record_sha256'] = '0' * 64
        self._write_raw_task(task['task_id'], task_store_module._json_bytes(bad))

    def test_conflicting_holder_is_still_refused(self):
        holder = self._d6_task('d6-scan-conflict')
        self.store.create(holder)
        claimant = self._d6_task('d6-scan-conflict')
        with self.assertRaises(LLMToolError) as caught:
            self.store.create(claimant)
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_D6_ALREADY_BOUND')
        self.assertNotIn(claimant['task_id'], self.store.task_ids())

    def test_unrelated_record_failing_full_validation_no_longer_blocks_claim(self):
        unrelated = self._d6_task('d6-other-unrelated')
        self._write_invalid_validated_record(unrelated)
        claimant = self._d6_task('d6-scan-allowed')
        saved = self.store.create(claimant)
        self.assertEqual(saved['task_id'], claimant['task_id'])

    def test_unrelated_unparseable_record_still_fails_closed(self):
        bad_id = new_id()
        self._write_raw_task(bad_id, b'{not valid json\n')
        claimant = self._d6_task('d6-scan-blocked')
        with self.assertRaises(LLMToolError) as caught:
            self.store.create(claimant)
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_D6_BINDING_SCAN_FAILED')
        self.assertNotIn(claimant['task_id'], self.store.task_ids())

    def test_candidate_holder_failing_full_validation_still_fails_closed(self):
        candidate = self._d6_task('d6-scan-candidate')
        self._write_invalid_validated_record(candidate)
        claimant = self._d6_task('d6-scan-candidate')
        with self.assertRaises(LLMToolError) as caught:
            self.store.create(claimant)
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_D6_BINDING_SCAN_FAILED')
        self.assertNotIn(claimant['task_id'], self.store.task_ids())

    def test_fully_validated_read_called_only_for_candidates(self):
        unrelated_ids = []
        for idx in range(15):
            unrelated = self._d6_task(f'd6-unrelated-{idx}')
            self.store.create(unrelated)
            unrelated_ids.append(unrelated['task_id'])
        candidate = self._d6_task('d6-scan-target', responded=True)
        self.store.create(candidate)

        claimant = self._d6_task('d6-scan-target')
        get_calls = []
        real_get = self.store.get

        def counting_get(task_id):
            get_calls.append(task_id)
            return real_get(task_id)

        with patch.object(self.store, 'get', side_effect=counting_get):
            saved = self.store.create(claimant)

        self.assertEqual(saved['task_id'], claimant['task_id'])
        self.assertEqual(get_calls, [candidate['task_id']])
        for uid in unrelated_ids:
            self.assertNotIn(uid, get_calls)

    def test_unicode_escaped_d6_holder_is_still_refused(self):
        d6_id = 'd6-scan-unicode'
        holder = self.store.create(self._d6_task(d6_id))
        holder_path = self.root / f"{holder['task_id']}.json"
        raw = holder_path.read_bytes()
        literal = f'"{d6_id}"'.encode('utf-8')
        escaped = ('"' + ''.join(f'\\u{ord(ch):04x}' for ch in d6_id) + '"').encode('utf-8')
        self.assertIn(literal, raw)
        escaped_raw = raw.replace(literal, escaped)
        self.assertNotIn(d6_id.encode('utf-8'), escaped_raw)
        self._write_raw_task(holder['task_id'], escaped_raw)

        claimant = self._d6_task(d6_id)
        with self.assertRaises(LLMToolError) as caught:
            self.store.create(claimant)
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_D6_ALREADY_BOUND')
        self.assertNotIn(claimant['task_id'], self.store.task_ids())

    def test_scan_fails_closed_when_directory_disappears_after_listing(self):
        holder = self._d6_task('d6-scan-disappearing-dir')
        self.store.create(holder)
        claimant = self._d6_task('d6-scan-disappearing-dir')
        real_dirfd = self.store._dirfd
        no_create_calls = 0

        def disappearing_dirfd(create=True):
            nonlocal no_create_calls
            if not create:
                no_create_calls += 1
                if no_create_calls == 2:
                    return None
            return real_dirfd(create=create)

        with patch.object(self.store, '_dirfd', side_effect=disappearing_dirfd):
            with self.assertRaises(LLMToolError) as caught:
                self.store.create(claimant)
        self.assertEqual(no_create_calls, 2)
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_D6_BINDING_SCAN_FAILED')
        self.assertNotIn(claimant['task_id'], self.store.task_ids())

    # -- holders of another project -----------------------------------------

    # (holder's project, claimant's project); None is a command store with no
    # project selected, whose records name no project.
    PROJECT_PAIRS = (('project-a', 'project-b'), ('project-a', None), (None, 'project-a'))

    def _project_store(self, root, project_id):
        selected = None if project_id is None else SimpleNamespace(
            project_id=project_id, binding_sha256='1' * 64, sha256='2' * 64)
        with patch.object(TaskStore, '_selected_trust', staticmethod(lambda: selected)):
            return TaskStore(root).for_command()

    def _each_project_pair(self, check):
        for index, (holder_project, claimant_project) in enumerate(self.PROJECT_PAIRS):
            with self.subTest(holder=holder_project, claimant=claimant_project):
                root = self.root.parent / f'pair-{index}'
                check(self._project_store(root, holder_project),
                      self._project_store(root, claimant_project))

    def _binder(self, store, d6_id):
        """Store a Task without a D6; return its ID and a call that binds ``d6_id``."""
        task_id = store.create(self._d6_task())['task_id']
        source = self._d6_task(d6_id)
        return task_id, lambda: store.d6_bind_compare_and_update(
            task_id, executor_task_id=d6_id,
            expected={'developer': None, 'completion': None},
            developer=source['developer'], completion=source['completion'])

    def _assert_bind_refused(self, store, task_id, bind, code):
        with self.assertRaises(LLMToolError) as caught:
            bind()
        self.assertEqual(caught.exception.task_store_error_code, code)
        self.assertIsNone(store.get(task_id)['developer'])
        return str(caught.exception)

    def _assert_get_refused(self, store, task_id):
        with self.assertRaises(LLMToolError) as caught:
            store.get(task_id)
        self.assertEqual(caught.exception.task_store_error_code, 'PROJECT_CONTEXT_MISMATCH')

    def test_live_holder_of_another_project_refuses_with_its_task_id(self):
        def check(holder_store, claimant_store):
            holder_id = holder_store.create(self._d6_task('d6-shared'))['task_id']
            path = holder_store.root / f'{holder_id}.json'
            before = path.read_bytes()
            task_id, bind = self._binder(claimant_store, 'd6-shared')
            message = self._assert_bind_refused(
                claimant_store, task_id, bind, 'TASK_D6_ALREADY_BOUND')
            self.assertIn(holder_id, message)
            self.assertEqual(path.read_bytes(), before)
            self._assert_get_refused(claimant_store, holder_id)

        self._each_project_pair(check)

    def test_ended_task_of_another_project_lets_the_bind_through(self):
        def check(holder_store, claimant_store):
            ended_id = holder_store.create(
                self._d6_task('d6-shared', responded=True))['task_id']
            path = holder_store.root / f'{ended_id}.json'
            before = path.read_bytes()
            _task_id, bind = self._binder(claimant_store, 'd6-shared')
            self.assertEqual(bind()['developer']['executor_task_id'], 'd6-shared')
            self.assertEqual(path.read_bytes(), before)
            self._assert_get_refused(claimant_store, ended_id)

        self._each_project_pair(check)

    def test_damaged_record_of_another_project_still_fails_closed(self):
        def check(holder_store, claimant_store):
            # Ended, so only the failed validation can refuse the bind.
            ended = holder_store.create(self._d6_task('d6-shared', responded=True))
            damaged = task_store_module._json_bytes(dict(ended, record_sha256='0' * 64))
            (holder_store.root / f"{ended['task_id']}.json").write_bytes(damaged)
            task_id, bind = self._binder(claimant_store, 'd6-shared')
            self._assert_bind_refused(
                claimant_store, task_id, bind, 'TASK_D6_BINDING_SCAN_FAILED')

        self._each_project_pair(check)

    def test_locked_second_look_judges_another_projects_claim(self):
        """The other project's Task claims the D6 after the scan, before the lock."""
        for outcome, code in (('live', 'TASK_D6_ALREADY_BOUND'), ('ended', None),
                              ('damaged', 'TASK_D6_BINDING_SCAN_FAILED')):
            with self.subTest(outcome=outcome):
                root = self.root.parent / f'second-look-{outcome}'
                holder_store = self._project_store(root, 'project-a')
                claimant_store = self._project_store(root, 'project-b')
                task_id, bind = self._binder(claimant_store, 'd6-shared')
                real_scan = claimant_store._d6_scan_holders

                def scan_then_claim(*args):
                    found = real_scan(*args)
                    self.assertEqual(found, set())
                    holder = holder_store.create(self._d6_task('d6-shared'))
                    if outcome == 'ended':
                        holder_store.abandon(
                            holder['task_id'], pm_session_id=holder['pm_session_id'],
                            reason='ended before the second look')
                    elif outcome == 'damaged':
                        (root / f"{holder['task_id']}.json").write_bytes(
                            task_store_module._json_bytes(
                                dict(holder, record_sha256='0' * 64)))
                    return found

                with patch.object(claimant_store, '_d6_scan_holders',
                                  side_effect=scan_then_claim):
                    if code is None:
                        self.assertEqual(
                            bind()['developer']['executor_task_id'], 'd6-shared')
                    else:
                        self._assert_bind_refused(claimant_store, task_id, bind, code)


if __name__ == '__main__':
    unittest.main()

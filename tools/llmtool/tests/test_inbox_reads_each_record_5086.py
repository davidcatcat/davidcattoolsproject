"""#5086: one TaskStore object reads an unchanged record file only once to find
out whether it belongs to the selected project.

Real TaskStore in a temporary directory with a project selected. Record reads
are counted at ``TaskStore._read_raw_at`` (each call opens, reads and parses one
record file); nothing is timed. The expected listing is always the one of a new
TaskStore object, which has nothing kept.

Synthetic data only; no password-, API-key-, token- or other
credential-shaped string is used.
"""

import collections
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import active_pm_inbox, trust
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id
from llmtool.task_verification import AcceptanceCriterion, CriterionKind, TaskContract
from llmtool.worker_dispatch import PolicyDecision


PROJECT = 'inbox-reads-project-a'
OTHER_PROJECT = 'inbox-reads-project-b'
MARKER = 'synthetic record content marker'


def _record(session):
    task_id, run_id = new_id(), new_id()
    request = 'Synthetic inbox read request'
    request_sha = hashlib.sha256(request.encode()).hexdigest()
    contract = TaskContract(
        schema_version=1, task_id=task_id, contract_version=1,
        previous_digest=None, goal='PM intake request sha256:' + request_sha,
        authorized_scope=('pm-planning',), forbidden_scope=(),
        criteria=(AcceptanceCriterion('pm_response', CriterionKind.ARTIFACT,
                                      'Record the PM reply or unavailable status.'),),
    )
    return {
        'schema_version': 1, 'task_id': task_id, 'run_id': run_id,
        'pm_session_id': session, 'pm_provider_profile': 'pm',
        'pm_provider_type': 'codex-cli', 'pm_model': 'gpt-6-luna',
        'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL', 'native_session_id': None,
        'state': 'PM_PENDING', 'created_at': '2026-10-21T00:00:00Z',
        'updated_at': '2026-10-21T00:00:00Z', 'task_contract': contract.to_dict(),
        'task_binding': contract.binding(run_id).to_dict(), 'request': request,
        'request_sha256': request_sha, 'response': None, 'usage': None,
        'error_code': None, 'record_sha256': None,
    }


def _trust(project_id):
    return SimpleNamespace(project_id=project_id, binding_sha256='1' * 64,
                           sha256='2' * 64)


class _Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / 'state' / 'tasks'
        self.root.mkdir(parents=True, mode=0o700)
        env = patch.dict(os.environ, {
            trust.PROJECT_ENV: PROJECT, 'HOME': str(self.base / 'home'),
            'XDG_CONFIG_HOME': str(self.base / 'home' / 'config'),
            'XDG_STATE_HOME': str(self.base / 'home' / 'state')})
        env.start()
        self.addCleanup(env.stop)
        self.selected = PROJECT
        selected = patch.object(
            TaskStore, '_selected_trust',
            staticmethod(lambda: None if self.selected is None else _trust(self.selected)))
        selected.start()
        self.addCleanup(selected.stop)

    def _reads(self, call):
        """(what ``call`` returns, record reads by Task ID)."""
        counts = collections.Counter()
        original = TaskStore._read_raw_at

        def counting(store, directory, task_id):
            counts[task_id] += 1
            return original(store, directory, task_id)

        with patch.object(TaskStore, '_read_raw_at', counting):
            result = call()
        return result, dict(counts)

    def _files(self):
        return {str(path.relative_to(self.base)): path.read_bytes()
                for path in self.base.rglob('*') if path.is_file()}


class ListingReadTests(_Case):
    def setUp(self):
        super().setUp()
        self.mine = [self._put(new_id(), PROJECT) for _ in range(3)]
        self.other = self._put(new_id(), OTHER_PROJECT)
        self.store = TaskStore(self.root)

    def _put(self, task_id, project=None, *, raw=None):
        """Replace one record file, as the store does: a new file, then a rename."""
        if raw is None:
            record = {'task_id': task_id, 'request': MARKER}
            if project is not None:
                record['project_id'] = project
            raw = json.dumps(record)
        temporary = self.root / 'synthetic-new-file'
        temporary.write_text(raw, encoding='utf-8')
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.root / (task_id + '.json'))
        return task_id

    def _look(self, *listed):
        """One listing: exactly ``listed``, as a new object lists. Gives its reads."""
        ids, reads = self._reads(self.store.task_ids)
        self.assertEqual(ids, sorted(listed))
        self.assertEqual(ids, TaskStore(self.root).task_ids())
        return reads

    def test_second_look_reads_nothing_and_nothing_is_written_or_copied(self):
        files = self._files()
        self.assertEqual(self._look(*self.mine),
                         {task_id: 1 for task_id in self.mine + [self.other]})
        self.assertEqual(self._look(*self.mine), {})
        self.assertEqual(self._files(), files)
        self.assertNotIn(MARKER, repr(vars(self.store)))

    def test_added_changed_moved_and_removed_records_are_seen(self):
        self._look(*self.mine)
        added = self._put(new_id(), PROJECT)
        self.assertEqual(self._look(added, *self.mine), {added: 1})
        self._put(added, PROJECT)
        self.assertEqual(self._look(added, *self.mine), {added: 1})
        # Moved out of and into the project; both files keep their size.
        self._put(added, OTHER_PROJECT)
        self._put(self.other, PROJECT)
        self.assertEqual(self._look(self.other, *self.mine), {added: 1, self.other: 1})
        (self.root / (self.other + '.json')).unlink()
        self.assertEqual(self._look(*self.mine), {})
        self._put(self.other, OTHER_PROJECT)
        self.assertEqual(self._look(*self.mine), {self.other: 1})

    def test_unreadable_record_is_listed_and_read_at_every_look(self):
        self._look(*self.mine)
        self._put(self.other, raw='{')
        for _ in range(2):
            self.assertEqual(self._look(self.other, *self.mine), {self.other: 1})
        self._put(self.other, OTHER_PROJECT)
        self.assertEqual(self._look(*self.mine), {self.other: 1})

    def test_failed_read_of_an_unchanged_record_is_not_kept(self):
        original = TaskStore._read_raw_at

        def failing(store, directory, task_id):
            if task_id == self.other:
                raise LLMToolError('synthetic read failure')
            return original(store, directory, task_id)

        with patch.object(TaskStore, '_read_raw_at', failing):
            self.assertEqual(self.store.task_ids(), sorted(self.mine + [self.other]))
        self.assertEqual(self._look(*self.mine), {self.other: 1})

    def test_record_replaced_during_its_read_is_read_again(self):
        original = TaskStore._read_raw_at

        def replaced_after_read(store, directory, task_id):
            result = original(store, directory, task_id)
            if task_id == self.other:
                self._put(task_id, PROJECT)
            return result

        with patch.object(TaskStore, '_read_raw_at', replaced_after_read):
            self.assertEqual(self.store.task_ids(), sorted(self.mine))
        self.assertEqual(self._look(self.other, *self.mine), {self.other: 1})

    def test_nothing_is_used_after_the_project_selection_changed(self):
        unbound = self._put(new_id())
        everything = {task_id: 1 for task_id in self.mine + [self.other, unbound]}
        listed = {PROJECT: self.mine, OTHER_PROJECT: [self.other], None: [unbound]}
        for self.selected in (PROJECT, OTHER_PROJECT, None, PROJECT):
            with self.subTest(selected=self.selected):
                self.store.for_command()
                self.assertEqual(self._look(*listed[self.selected]), everything)
                self.store.for_command()  # The same selection again.
                self.assertEqual(self._look(*listed[self.selected]), {})
        # Changed and changed back without a look in between.
        for self.selected in (OTHER_PROJECT, PROJECT):
            self.store.for_command()
        self.assertEqual(self._look(*self.mine), everything)


class InboxReadTests(_Case):
    def setUp(self):
        super().setUp()
        # Every route allowed: the answer does not depend on this machine's policy.
        gate = patch('llmtool.worker_dispatch.evaluate', side_effect=lambda route, *_args:
                     PolicyDecision(route, True, 'OWNER_POLICY_ALLOWED', 'a' * 64))
        gate.start()
        self.addCleanup(gate.stop)
        self.session = 'pm-' + new_id()
        writer = TaskStore(self.root)
        self.finished = []
        for session in (self.session, self.session, 'pm-' + new_id()):
            task_id = writer.create(_record(session))['task_id']
            writer.abandon(task_id, pm_session_id=session, reason='synthetic-abandonment')
            self.finished.append(task_id)
        # One read by another object: the status index is then up to date.
        self.answer = self._inbox(writer)
        self.assertEqual(self.answer['status'], 'OK')

    def _inbox(self, store):
        return active_pm_inbox.read_inbox(store, self.session)

    def test_inbox_reads_each_finished_record_at_most_three_times(self):
        store = TaskStore(self.root)
        files = self._files()
        answer, reads = self._reads(lambda: self._inbox(store))
        self.assertEqual(answer, self.answer)
        # The writer's read kept its answers in a file beside the store.
        self.assertEqual(reads, {})
        self.assertLessEqual(max(reads.values(), default=0), 3)
        # Every scan of the same object keeps its answers for the next read.
        self.assertEqual(self._reads(lambda: self._inbox(store)), (self.answer, {}))
        self.assertEqual(self._files(), files)

    def test_replaced_listing_is_the_one_the_inbox_uses(self):
        class Listing(TaskStore):
            def task_ids(self):
                calls.append(1)
                return super().task_ids()[:1]

        calls = []
        store = Listing(self.root)
        self._inbox(store)
        self.assertGreater(len(calls), 1)
        self.assertEqual(len(store.task_ids()), 1)


if __name__ == '__main__':
    unittest.main()

"""#5086: a new process reads no unchanged record of a finished Task again for the
listing and the two scans of the inbox read (finished_task_facts).

Real TaskStore in a temporary directory with a project selected. A new TaskStore
object stands for a new process. Record reads are counted at
``TaskStore._read_raw_at``, as test_inbox_reads_each_record_5086 does; nothing is
timed. The expected answer is always that of a read that neither uses nor keeps
the file.

Synthetic data only; no password-, API-key-, token- or other
credential-shaped string is used.
"""

import collections
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import active_pm_inbox, finished_task_facts, idle_route_reminder, trust
from llmtool.task_store import TaskStore
import test_idle_route_reminder as fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


PROJECT = 'finished-facts-project-a'
OTHER_PROJECT = 'finished-facts-project-b'


class FinishedTaskFactsTests(fixture._Case):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {trust.PROJECT_ENV: PROJECT})
        env.start()
        self.addCleanup(env.stop)
        self.selected = PROJECT
        selected = patch.object(TaskStore, '_selected_trust', staticmethod(
            lambda: SimpleNamespace(project_id=self.selected, binding_sha256='1' * 64,
                                    sha256='2' * 64)))
        selected.start()
        self.addCleanup(selected.stop)
        # A small stand-in for the package, so a test can change a program file.
        self.package = self.base / 'package'
        (self.package / 'part').mkdir(parents=True)
        self.program = self.package / 'part' / 'module.py'
        self.program.write_text('VALUE = 1\n', encoding='utf-8')
        package = patch.object(finished_task_facts, '_PACKAGE_ROOT', str(self.package))
        package.start()
        self.addCleanup(package.stop)

        self.store.for_command()
        self.path = self.store.root.parent / finished_task_facts.FILE_NAME
        self.finished = [self._ended('codex', abandon=True), self._ended('gw-agent', abandon=True)]
        self.unfinished = self._ended('codex')
        # Another project's running Task holds its route; its age is kept too.
        self.other = self._raw(OTHER_PROJECT, 'agy', 'DEVELOPER_PENDING')
        self.at_rest = self.finished + [self.other]
        # The first read records the event of the unfinished Task, so a second one
        # is needed until the store and the file are at rest.
        self._read_new()
        self.answer = self._read_new()[0]
        self.assertEqual(self.answer, self._plain())

    def _ended(self, profile, *, abandon=False):
        task_id, developer = self._pending_task(profile)
        self._end(task_id, self._dispatch(task_id, developer))
        if abandon:
            self.store.abandon(task_id, pm_session_id=self.key, reason='synthetic-abandonment')
        return task_id

    def _raw(self, project, profile, state, **extra):
        path = self._raw_record(dict(self._developer(profile), state=state, **extra))
        self._change(path.stem, project_id=project, trust_binding_sha256='1' * 64,
                     trust_sha256='2' * 64)
        return path.stem

    def _change(self, task_id, **fields):
        """Replace one record file; a field given as None is removed."""
        path = self.store.root / (task_id + '.json')
        record = dict(json.loads(path.read_text(encoding='utf-8')), **fields)
        temporary = self.store.root / 'synthetic-new-file'
        temporary.write_text(json.dumps(
            {key: value for key, value in record.items() if value is not None}),
            encoding='utf-8')
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)

    def _read_new(self):
        """(answer, record reads by Task ID) of the inbox read of a new process."""
        counts = collections.Counter()
        original = TaskStore._read_raw_at

        def counting(store, directory, task_id):
            counts[task_id] += 1
            return original(store, directory, task_id)

        with patch.object(TaskStore, '_read_raw_at', counting):
            answer = active_pm_inbox.read_inbox(TaskStore(self.store.root), self.key)
        return answer, counts

    def _plain(self):
        """The answer of a read without the file, which it leaves as it is."""
        with patch.object(finished_task_facts, 'fill'), \
                patch.object(finished_task_facts, 'keep'):
            return self._read_new()[0]

    def _files(self):
        return {str(path): (path.lstat().st_ino, path.lstat().st_mtime_ns)
                for path in self.store.root.parent.rglob('*')}

    def _entries(self):
        return json.loads(self.path.read_bytes().partition(b'\n')[2])['entries']

    def _signed(self, change):
        """Store the file with ``change`` made to its data and a right digest."""
        data = json.loads(self.path.read_bytes().partition(b'\n')[2])
        change(data)
        body = json.dumps(data).encode()
        self.path.write_bytes(hashlib.sha256(body).hexdigest().encode() + b'\n' + body)

    def assertReadsNothingFinished(self):
        files = self._files()
        answer, reads = self._read_new()
        self.assertEqual(answer, self._plain())
        self.assertEqual([task_id for task_id in self.at_rest if reads[task_id]], [])
        self.assertEqual(self._files(), files)
        return reads

    def assertReadsEverything(self):
        """The file is not used: the listing, and the scans of the finished Tasks, read."""
        answer, reads = self._read_new()
        self.assertEqual(answer, self._plain())
        self.assertEqual({task_id: reads[task_id] for task_id in self.at_rest},
                         {self.finished[0]: 3, self.finished[1]: 3, self.other: 2})

    def test_a_second_process_reads_no_finished_record_and_writes_nothing(self):
        # The answer has something of every kind the file must not lose.
        self.assertEqual([event['task_id'] for event in self.answer['events']],
                         [self.unfinished])
        self.assertEqual([entry['task_ids'] for entry in
                          self.answer['developer_routes']['busy']], [[self.other]])
        self.assertTrue(self.answer['developer_routes']['excused'])  # the gw-agent facts
        self.assertEqual(self.answer['pm_needed'],
                         [{'worker': 'codex-developer', 'task_ids': [self.unfinished]}])
        reads = self.assertReadsNothingFinished()
        # The unfinished Task: both scans, and the validated read of its event.
        self.assertGreaterEqual(reads[self.unfinished], 3)
        runs = [idle_route_reminder.observe_runs(TaskStore(self.store.root))[1]]
        filled = TaskStore(self.store.root)
        active_pm_inbox.read_inbox(filled, self.key)
        runs.append(idle_route_reminder.observe_runs(filled)[1])
        self.assertEqual(runs[0], runs[1])

    def test_the_file_is_private_and_holds_only_short_answers(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        entries = self._entries()
        self.assertEqual(set(entries), set(self.at_rest + [self.unfinished]))
        self.assertEqual(set(entries[self.unfinished]), {'key', 'listed'})
        self.assertEqual(set(entries[self.other]), {'key', 'listed', 'route'})
        self.assertNotIn(b'ynthetic', self.path.read_bytes())
        # A code that is free text is not kept; its record is read each time.
        text = self._raw(OTHER_PROJECT, 'gw-agent', 'BLOCKED', error_code='Synthetic free text')
        self._change(text, project_id=PROJECT, abandonment={'reason': 'synthetic'})
        self._read_new()
        self.assertNotIn('route', self._entries()[text])
        self.assertNotIn(b'ynthetic', self.path.read_bytes())
        self.assertEqual(self._read_new()[1][text], 1)

    def test_peek_and_observe_write_nothing(self):
        self.path.unlink()
        files = self._files()
        active_pm_inbox.peek_inbox(TaskStore(self.store.root), self.key)
        idle_route_reminder.observe(TaskStore(self.store.root))
        self.assertEqual(self._files(), files)

    def test_a_changed_an_added_and_a_removed_record_are_seen(self):
        changed, removed = self.finished
        self._change(changed, abandonment=None)
        self.at_rest = [removed, self.other]
        answer, reads = self._read_new()
        self.assertEqual(reads[removed] + reads[self.other], 0)
        self.assertGreaterEqual(reads[changed], 3)
        self.assertIn(changed, answer['pm_needed'][0]['task_ids'])
        self._read_new()
        self.assertReadsNothingFinished()

        added = self._ended('codex', abandon=True)
        answer, reads = self._read_new()
        self.assertEqual(answer, self._plain())
        self.assertGreaterEqual(reads[added], 3)
        self.at_rest.append(added)
        self.assertReadsNothingFinished()

        for task_id in (removed, self.other):
            (self.store.root / (task_id + '.json')).unlink()
            self.at_rest.remove(task_id)
        answer, _reads = self._read_new()
        self.assertEqual(answer, self._plain())
        self.assertNotIn('busy', answer['developer_routes'])
        self.assertEqual(set(self._entries()), {changed, self.unfinished, added})
        self.assertReadsNothingFinished()

    def test_an_unfinished_task_is_judged_new(self):
        # Its file is unchanged, but the next process sees other fields in it.
        successor = self._record_pm()
        self._read_new()
        original = TaskStore._read_at

        def read_at(store, directory, task_id, **options):
            record = original(store, directory, task_id, **options)
            return (dict(record, continues=self.unfinished)
                    if task_id == successor and options.get('validate') is False else record)

        with patch.object(TaskStore, '_read_at', read_at):
            answer = self._read_new()[0]
        self.assertEqual(answer['events'], [])  # answered by its successor
        self.assertNotIn('pm_needed', answer)

    def test_a_store_with_replaced_reads_neither_uses_nor_changes_the_file(self):
        store = TaskStore(self.store.root)
        files = self._files()
        with patch.object(store, '_read_at', side_effect=store._read_at) as reads:
            active_pm_inbox.read_inbox(store, self.key)
        self.assertTrue(set(self.finished) <= {call.args[1] for call in reads.call_args_list})
        self.assertEqual(self._files(), files)

    def test_a_changed_project_selection_uses_nothing(self):
        for self.selected in (OTHER_PROJECT, PROJECT):
            with self.subTest(selected=self.selected):
                answer, reads = self._read_new()
                self.assertEqual(answer, self._plain())
                self.assertEqual([task_id for task_id in self.at_rest if not reads[task_id]], [])
        self.assertReadsNothingFinished()
        # One object whose selection changes keeps nothing for the wrong project.
        store = TaskStore(self.store.root)
        active_pm_inbox.read_inbox(store, self.key)
        self.selected = OTHER_PROJECT
        store.for_command()
        active_pm_inbox.read_inbox(store, self.key)
        self.assertEqual(self._read_new()[0], self._plain())
        self.assertEqual({task_id for task_id, entry in self._entries().items()
                          if entry['listed']}, {self.other})

    def test_changed_program_files_use_nothing(self):
        self.program.write_text('VALUE = 2\n', encoding='utf-8')
        self.assertReadsEverything()
        self.assertReadsNothingFinished()
        # Replaced while a process runs: its answers are not those of the new files.
        self._ended('codex', abandon=True)
        before = self.path.read_bytes()
        original = active_pm_inbox._inbox

        def replaced(*args, **options):
            self.program.write_text('VALUE = 3\n', encoding='utf-8')
            return original(*args, **options)

        with patch.object(active_pm_inbox, '_inbox', replaced):
            self._read_new()
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_doubtful_file_is_ignored_and_replaced(self):
        good = self.path.read_bytes()
        elsewhere = self.base / 'elsewhere'

        def link():
            elsewhere.write_bytes(good)
            os.chmod(elsewhere, 0o600)
            self.path.unlink()
            self.path.symlink_to(elsewhere)

        def entry(**fields):
            return lambda: self._signed(
                lambda data: data['entries'][self.finished[0]].update(fields))

        cases = {
            'missing': self.path.unlink,
            'empty': lambda: self.path.write_bytes(b''),
            'cut off': lambda: self.path.write_bytes(good[:-9]),
            'one flag changed': lambda: self.path.write_bytes(
                good.replace(b'"listed":true', b'"listed":false')),
            'foreign': lambda: self.path.write_bytes(b'{"schema_version":1}'),
            'other format number': lambda: self._signed(
                lambda data: data.update(schema_version=2)),
            'wrong key': entry(key=[1, 2, 3]),
            'wrong flag': entry(listed=1),
            'wrong ended answer': entry(ended=[None, 'not an ID', []]),
            'wrong route answer': entry(route={'held': 'agy'}),
            'mode': lambda: os.chmod(self.path, 0o644),
            'symbolic link': link,
        }
        for name, damage in cases.items():
            with self.subTest(case=name):
                damage()
                self.assertReadsEverything()
                self.assertEqual(self.path.read_bytes(), good)
                self.assertFalse(self.path.is_symlink())
                self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(elsewhere.read_bytes(), good)
        info = self.path.stat()
        self.assertTrue(finished_task_facts._private(info))
        self.assertFalse(finished_task_facts._private(SimpleNamespace(
            st_mode=info.st_mode, st_uid=info.st_uid + 1, st_nlink=1, st_size=1)))

    def test_a_file_that_cannot_be_used_or_written_changes_no_answer(self):
        state = self.store.root.parent

        @contextlib.contextmanager
        def open_folder():
            os.chmod(state, 0o777)
            try:
                # The status index is not used in such a folder either.
                with patch.object(TaskStore, '_dirfd', lambda store, create=True: os.open(
                        store.root, os.O_RDONLY)):
                    yield
            finally:
                os.chmod(state, 0o700)

        cases = {
            'too large': patch.object(finished_task_facts, 'MAX_BYTES', 10),
            'open folder': open_folder(),
            'failed write': patch.object(finished_task_facts.os, 'replace',
                                         side_effect=OSError('synthetic')),
        }
        for name, state_of_doubt in cases.items():
            with self.subTest(case=name):
                if name == 'failed write':
                    self.path.unlink()
                with state_of_doubt:
                    before = self._files()
                    answer, reads = self._read_new()
                    self.assertEqual(answer, self._plain())
                    self.assertEqual([task_id for task_id in self.at_rest
                                      if not reads[task_id]], [])
                    self.assertEqual(self._files(), before)


if __name__ == '__main__':
    unittest.main()

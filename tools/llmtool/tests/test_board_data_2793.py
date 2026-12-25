"""#2793 board_data: read-only board document from a temporary Task store."""

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from llmtool import board_data, chat_tui_status, idle_route_reminder
from llmtool.task_store import TaskStore

QUEUED = 'a' * 32
DEVELOPING = 'b' * 32
TESTING = 'c' * 32
REVIEW = 'd' * 32
REPAIR = 'e' * 32
MERGE = 'f' * 32
ATTENTION = '0' * 32
DONE = '1' * 32
OLD = '2' * 32
PARENT = '3' * 32
REPAIR_TASK = '4' * 32
GOOD = '5' * 32
BROKEN = '6' * 32
CHAIN_OLD = '7' * 32
CHAIN_MID = '8' * 32
CHAIN_NEW = '9' * 32
MISSING_CREATED = 'a1' + '0' * 30
MISSING_DEVELOPER = 'b1' + '0' * 30
MISSING_PUBLISHED = 'c1' + '0' * 30


class BoardDataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        os.chmod(self.root, 0o700)
        self.store = TaskStore(root=self.root)

    def write_record(self, task_id, record, mtime=None):
        data = dict(record)
        data['task_id'] = task_id
        path = self.root / (task_id + '.json')
        path.write_text(json.dumps(data), encoding='utf-8')
        os.chmod(path, 0o600)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def write_broken(self, task_id):
        path = self.root / (task_id + '.json')
        path.write_text('{not json', encoding='utf-8')
        os.chmod(path, 0o600)
        return path

    def snapshot(self):
        return {path.name: path.read_bytes() for path in sorted(self.root.iterdir())}

    def test_columns_done_unknown_and_old_record(self):
        self.write_record(QUEUED, {
            'request': 'Queued\x00 task\nsecond line',
            'response': 'HIDDEN_REPLY_TEXT',
            'created_at': '2026-01-01T00:00:00Z',
            'updated_at': '2026-01-02T00:00:00Z',
        })
        self.write_record(DEVELOPING, {
            'request': 'Developing task',
            'developer': {'state': 'DEVELOPER_PENDING',
                          'provider_profile': 'claude-developer',
                          'model': 'model-one'},
            'project_id': 'project-one',
        })
        self.write_record(TESTING, {
            'request': 'Testing task',
            'developer': {'state': 'DEVELOPER_RESPONDED'},
        })
        self.write_record(REVIEW, {
            'request': 'Review task',
            'developer': {'state': 'DEVELOPER_RESPONDED'},
        })
        self.write_record(REPAIR, {
            'request': 'Repair task',
            'developer': {'state': 'DEVELOPER_RESPONDED'},
        })
        self.write_record(MERGE, {
            'request': 'Merge task',
            'developer': {'state': 'DEVELOPER_RESPONDED'},
        })
        self.write_record(ATTENTION, {
            'request': 'Attention task',
            'developer': {'state': 'DEVELOPER_RESPONDED'},
        })
        done_record = {
            'request': 'Merged task',
            'merge_attempt': {'state': 'MERGED'},
            'completion': {'state': 'WAITING_PM'},
            'developer': {'state': 'DEVELOPER_RESPONDED'},
        }
        self.assertEqual(chat_tui_status.stage(done_record)[0], 'WAITING_PM')
        self.write_record(DONE, done_record)
        self.write_record(OLD, {'request': 'Old task'}, mtime=0)

        original = idle_route_reminder.task_step
        overrides = {
            REVIEW: 'DISPATCH_REVIEW',
            REPAIR: 'WAITING_REPAIR',
            MERGE: 'RUN_TASK_COMPLETE',
            ATTENTION: 'FUTURE_STEP_2793',
        }

        def fake_task_step(record, read_child):
            return overrides.get(record['task_id'], original(record, read_child))

        with mock.patch.object(idle_route_reminder, 'task_step',
                               side_effect=fake_task_step):
            document = board_data.build_board(self.store)

        self.assertEqual(document['schema_version'], 1)
        self.assertIsInstance(document['generated_at'], str)
        self.assertIsNone(document['problem'])
        self.assertEqual([column['key'] for column in document['columns']],
                         ['queued', 'developing', 'testing', 'review',
                          'repair', 'merge', 'attention', 'done'])
        cards = {card['id']: card for card in document['cards']}
        self.assertNotIn(OLD, cards)
        expected = {
            QUEUED: ('queued', 'QUEUED'),
            DEVELOPING: ('developing', 'DEVELOPER_RUNNING'),
            TESTING: ('testing', 'PUBLISH'),
            REVIEW: ('review', 'DISPATCH_REVIEW'),
            REPAIR: ('repair', 'WAITING_REPAIR'),
            MERGE: ('merge', 'RUN_TASK_COMPLETE'),
            ATTENTION: ('attention', 'FUTURE_STEP_2793'),
            DONE: ('done', 'DONE'),
        }
        for task_id, (column, step) in expected.items():
            with self.subTest(task_id=task_id):
                card = cards[task_id]
                self.assertEqual((card['column'], card['step']), (column, step))
                self.assertEqual(card['repairs'], 0)
                self.assertTrue(card['note'] is None or isinstance(card['note'], str))
                self.assertIsInstance(card['id'], str)
                self.assertTrue(card['title'] is None or isinstance(card['title'], str))
                self.assertTrue(card['since'] is None or isinstance(card['since'], str))
                self.assertTrue(card['updated_at'] is None or
                                isinstance(card['updated_at'], str))
                self.assertTrue(card['developer'] is None or
                                isinstance(card['developer'], str))
                self.assertTrue(card['model'] is None or isinstance(card['model'], str))
                self.assertTrue(card['project'] is None or
                                isinstance(card['project'], str))
                self.assertTrue(card['pr'] is None or
                                (type(card['pr']) is int and not isinstance(card['pr'], bool)))
        self.assertEqual(cards[QUEUED]['title'], 'Queued task')
        self.assertEqual(cards[DEVELOPING]['developer'], 'claude-developer')
        self.assertEqual(cards[DEVELOPING]['model'], 'model-one')
        self.assertEqual(cards[DEVELOPING]['project'], 'project-one')
        self.assertEqual(cards[QUEUED]['note'], board_data.NOTES['QUEUED'])
        self.assertNotIn('HIDDEN_REPLY_TEXT', json.dumps(document))

    def test_unreadable_record_is_attention_and_other_cards_remain(self):
        self.write_record(GOOD, {'request': 'Good task'})
        self.write_broken(BROKEN)
        document = board_data.build_board(self.store)
        cards = {card['id']: card for card in document['cards']}
        self.assertIsNone(document['problem'])
        self.assertIn(GOOD, cards)
        self.assertEqual(cards[GOOD]['column'], 'queued')
        self.assertEqual(cards[BROKEN]['column'], 'attention')
        self.assertEqual(cards[BROKEN]['step'], 'RECORD_UNREADABLE')
        self.assertIsNone(cards[BROKEN]['title'])
        self.assertEqual(cards[BROKEN]['repairs'], 0)

    def test_repair_task_counted_in_parent_and_not_a_card(self):
        self.write_record(PARENT, {
            'request': 'Parent task',
            'review_repair_claims': [
                {'repair_task_id': REPAIR_TASK},
                {'repair_task_id': REPAIR_TASK},
            ],
        })
        self.write_record(REPAIR_TASK, {
            'request': 'Repair task',
            'developer': {'state': 'DEVELOPER_PENDING'},
        })
        document = board_data.build_board(self.store)
        cards = {card['id']: card for card in document['cards']}
        self.assertEqual(set(cards), {PARENT})
        self.assertEqual(cards[PARENT]['repairs'], 1)

    def test_second_reading_reads_no_record_and_writes_nothing(self):
        self.write_record(PARENT, {
            'request': 'Parent task',
            'review_repair_claims': [{'repair_task_id': REPAIR_TASK}],
        })
        self.write_record(REPAIR_TASK, {
            'request': 'Repair task',
            'developer': {'state': 'DEVELOPER_PENDING'},
        })
        self.write_record(GOOD, {'request': 'Good task'})
        before = self.snapshot()
        reads = {'at': 0, 'raw': 0}
        real_at = TaskStore._read_at
        real_raw = TaskStore._read_raw_at

        def count_at(store, *args, **kwargs):
            reads['at'] += 1
            return real_at(store, *args, **kwargs)

        def count_raw(store, *args, **kwargs):
            reads['raw'] += 1
            return real_raw(store, *args, **kwargs)

        with mock.patch.object(TaskStore, '_read_at', count_at), \
                mock.patch.object(TaskStore, '_read_raw_at', count_raw):
            first = board_data.build_board(self.store)
            first_reads = reads['at'] + reads['raw']
            reads['at'] = reads['raw'] = 0
            second = board_data.build_board(self.store)
            second_reads = reads['at'] + reads['raw']
            self.assertEqual(self.snapshot(), before)
            self.write_record(REPAIR_TASK, {
                'request': 'Changed repair task',
                'developer': {'state': 'DEVELOPER_PENDING'},
            })
            changed_before = self.snapshot()
            reads['at'] = reads['raw'] = 0
            board_data.build_board(self.store)
            changed_reads = reads['at'] + reads['raw']
            self.assertEqual(self.snapshot(), changed_before)
        self.assertGreater(first_reads, 0)
        self.assertEqual(second_reads, 0)
        self.assertEqual(first['cards'], second['cards'])
        self.assertGreater(changed_reads, 0)

    def test_unreadable_store_gives_empty_cards_and_problem_code(self):
        with mock.patch.object(TaskStore, '_all_task_ids',
                               side_effect=OSError('store unavailable')):
            document = board_data.build_board(self.store)
        self.assertEqual(document['cards'], [])
        self.assertEqual(document['problem'], board_data.PROBLEM_STORE_UNREADABLE)
        self.assertEqual(document['schema_version'], 1)

    def test_since_is_recorded_start_of_present_step(self):
        self.write_record(QUEUED, {
            'request': 'Queued task',
            'created_at': '2026-01-01T01:02:03Z',
            'updated_at': '2026-01-02T01:02:03Z',
        })
        self.write_record(DEVELOPING, {
            'request': 'Developing task',
            'created_at': '2026-01-01T01:02:03Z',
            'updated_at': '2026-01-02T01:02:03Z',
            'developer': {'state': 'DEVELOPER_PENDING',
                          'created_at': '2026-01-03T04:05:06Z'},
        })
        self.write_record(TESTING, {
            'request': 'Testing task',
            'created_at': '2026-01-01T01:02:03Z',
            'updated_at': '2026-01-02T01:02:03Z',
            'developer': {'state': 'DEVELOPER_RESPONDED',
                          'created_at': '2026-01-03T04:05:06Z'},
            'published_pr': {'pr': 7, 'head_sha': 'a' * 40,
                             'recorded_at': '2026-01-04T07:08:09Z'},
        })
        self.write_record(REVIEW, {
            'request': 'Review task',
            'created_at': '2026-01-01T01:02:03Z',
            'updated_at': '2026-01-02T01:02:03Z',
            'developer': {'state': 'DEVELOPER_RESPONDED',
                          'created_at': '2026-01-03T04:05:06Z'},
        })
        self.write_record(MISSING_CREATED, {'request': 'Queued without time'})
        self.write_record(MISSING_DEVELOPER, {
            'request': 'Developing without time',
            'developer': {'state': 'DEVELOPER_PENDING'},
        })
        self.write_record(MISSING_PUBLISHED, {
            'request': 'Testing without time',
            'developer': {'state': 'DEVELOPER_RESPONDED'},
            'published_pr': {'pr': 8, 'head_sha': 'b' * 40},
        })
        original = idle_route_reminder.task_step
        overrides = {
            TESTING: 'RUN_REMOTE_TEST',
            REVIEW: 'DISPATCH_REVIEW',
            MISSING_PUBLISHED: 'RUN_REMOTE_TEST',
        }

        def fake_task_step(record, read_child):
            return overrides.get(record['task_id'], original(record, read_child))

        with mock.patch.object(idle_route_reminder, 'task_step',
                               side_effect=fake_task_step):
            document = board_data.build_board(self.store)
        cards = {card['id']: card for card in document['cards']}
        self.assertEqual(cards[QUEUED]['since'], '2026-01-01T01:02:03Z')
        self.assertEqual(cards[DEVELOPING]['since'], '2026-01-03T04:05:06Z')
        self.assertEqual(cards[TESTING]['since'], '2026-01-04T07:08:09Z')
        self.assertIsNone(cards[REVIEW]['since'])
        self.assertIsNone(cards[MISSING_CREATED]['since'])
        self.assertIsNone(cards[MISSING_DEVELOPER]['since'])
        self.assertIsNone(cards[MISSING_PUBLISHED]['since'])

    def test_continued_task_is_hidden_in_chain_and_at_cached_reading(self):
        self.write_record(CHAIN_OLD, {'request': 'Oldest task'})
        self.write_record(CHAIN_MID, {
            'request': 'Middle task',
            'continues': CHAIN_OLD,
        })
        self.write_record(CHAIN_NEW, {
            'request': 'Newest task',
            'continues': CHAIN_MID,
        })
        first = board_data.build_board(self.store)
        self.assertEqual([card['id'] for card in first['cards']], [CHAIN_NEW])

        def no_read(*args, **kwargs):
            raise AssertionError('cached reading read a record')

        with mock.patch.object(TaskStore, '_read_at', no_read), \
                mock.patch.object(TaskStore, '_read_raw_at', no_read):
            second = board_data.build_board(self.store)
        self.assertEqual(second['cards'], first['cards'])

    def test_two_threads_each_get_complete_document(self):
        self.write_record(PARENT, {
            'request': 'Parent task',
            'review_repair_claims': [{'repair_task_id': REPAIR_TASK}],
        })
        self.write_record(REPAIR_TASK, {
            'request': 'Repair task',
            'developer': {'state': 'DEVELOPER_PENDING'},
        })
        self.write_record(GOOD, {'request': 'Good task'})
        entered = threading.Event()
        release = threading.Event()
        second_started = threading.Event()
        real_at = TaskStore._read_at
        documents = {}
        errors = []

        def blocking_at(store, *args, **kwargs):
            if threading.current_thread().name == 'second-board-reader':
                raise AssertionError('second reader read a record')
            entered.set()
            if not release.wait(5):
                raise AssertionError('first reader was not released')
            return real_at(store, *args, **kwargs)

        def first():
            try:
                documents['first'] = board_data.build_board(self.store)
            except BaseException as exc:
                errors.append(exc)

        def second():
            second_started.set()
            try:
                documents['second'] = board_data.build_board(self.store)
            except BaseException as exc:
                errors.append(exc)

        with mock.patch.object(TaskStore, '_read_at', blocking_at):
            first_thread = threading.Thread(target=first, name='first-board-reader')
            first_thread.start()
            self.assertTrue(entered.wait(5))
            second_thread = threading.Thread(target=second, name='second-board-reader')
            second_thread.start()
            self.assertTrue(second_started.wait(5))
            release.set()
            first_thread.join(5)
            second_thread.join(5)
        self.assertFalse(first_thread.is_alive())
        self.assertFalse(second_thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(set(documents), {'first', 'second'})
        for name in ('first', 'second'):
            with self.subTest(thread=name):
                document = documents[name]
                self.assertEqual(document['schema_version'], 1)
                self.assertIsInstance(document['generated_at'], str)
                self.assertIsNone(document['problem'])
                cards = {card['id']: card for card in document['cards']}
                self.assertEqual(set(cards), {PARENT, GOOD})
                self.assertEqual(cards[PARENT]['repairs'], 1)
                self.assertEqual(cards[GOOD]['column'], 'queued')


if __name__ == '__main__':
    unittest.main()

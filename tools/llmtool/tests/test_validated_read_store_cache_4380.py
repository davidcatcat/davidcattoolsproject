"""#4380 piece 4b: the Task store uses the persistent validated-read cache.

Each test uses a real temporary TaskStore and a temporary home folder. The
setting is the real user settings file inside that home; the validator digest
is supplied by the test; the record validator is replaced by a counting
stand-in that gives one deterministic refusal code, so no test text is
credential-shaped (Owner #763 A). There are no timing assertions.
"""

import fcntl
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import task_store, test_place_selection, validated_read_cache
from llmtool import validated_read_digest
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore

IDS = ('0123456789abcdef0123456789abcdef', '1123456789abcdef0123456789abcdef',
       '2123456789abcdef0123456789abcdef')
DIGEST_ONE = 'a' * 64
DIGEST_TWO = 'b' * 64
CACHE = task_store.VALIDATED_READ_CACHE_NAME
LOCK = task_store.VALIDATED_READ_CACHE_LOCK_NAME


@unittest.skipUnless(os.name == 'posix', 'POSIX ownership and O_NOFOLLOW required')
class StoreValidatedReadCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        (self.home / '.config' / 'llmtool').mkdir(parents=True, mode=0o700)
        environment = patch.dict(os.environ, {'HOME': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        # #4629: a hosted runner may set these; keep user folders under self.home.
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        os.environ.pop(task_store.trust.PROJECT_ENV, None)
        self.root = self.base / 'state' / 'tasks'
        self.root.mkdir(parents=True, mode=0o700)
        self.digest = DIGEST_ONE
        digest = patch.object(validated_read_digest, 'validator_digest',
                              side_effect=lambda **kwargs: self.digest)
        self.digest_calls = digest.start()
        self.addCleanup(digest.stop)
        self.calls = []

        def validate(record, *, strict=True, repository_pattern=None):
            self.calls.append(record['task_id'])
            if record.get('invalid') is True:
                task_store._fail('TASK_STORE_INVALID')
            return record

        validator = patch.object(task_store, '_validate', side_effect=validate)
        validator.start()
        self.addCleanup(validator.stop)

    # Helpers -------------------------------------------------------------

    def setting(self, on):
        path = validated_read_cache.setting_path()
        value = validated_read_cache.VALUE_ON if on else 'off'
        path.write_text(json.dumps({validated_read_cache.SETTING_KEY: value}),
                        encoding='utf-8')

    def write_record(self, task_id, **fields):
        record = {'task_id': task_id, 'payload': 'one', **fields}
        path = self.root / (task_id + '.json')
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(json.dumps(record, sort_keys=True).encode('utf-8'))

    def write_all(self):
        for task_id in IDS:
            self.write_record(task_id)

    def history(self, content):
        path = test_place_selection.place_history_path()
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(content)

    def scan(self):
        """A full scan by a new store instance; returns (result, validations)."""
        before = len(self.calls)
        result = TaskStore(self.root).scan_records()
        return result, len(self.calls) - before

    def listing(self):
        return sorted(os.listdir(self.root))

    def stored_entries(self):
        raw = (self.root / CACHE).read_bytes()
        return validated_read_cache.decode_document(raw, self.digest)

    # Setting off -----------------------------------------------------------

    def test_off_every_instance_validates_and_nothing_is_created(self):
        self.write_all()
        for on_disk in (False, True):
            with self.subTest(setting_file=on_disk):
                if on_disk:
                    self.setting(False)
                before = self.listing()
                first, count_one = self.scan()
                second, count_two = self.scan()
                self.assertEqual((count_one, count_two), (3, 3))
                self.assertEqual(first, second)
                self.assertEqual(self.listing(), before)
                self.digest_calls.assert_not_called()

    def test_no_validator_digest_is_cache_off(self):
        self.setting(True)
        self.write_all()
        self.digest = validated_read_digest.NO_DIGEST
        before = self.listing()
        self.assertEqual(self.scan()[1], 3)
        self.assertEqual(self.scan()[1], 3)
        self.assertEqual(self.listing(), before)

    def test_setting_is_asked_once_and_only_at_the_first_read(self):
        self.setting(True)
        self.write_all()
        with patch.object(validated_read_cache, 'enabled',
                          wraps=validated_read_cache.enabled) as asked:
            store = TaskStore(self.root)
            self.assertEqual(store.task_ids(), list(IDS))
            self.assertEqual(asked.call_count, 0)
            store.scan_records()
            store.get(IDS[0])
            store.scan_records()
        self.assertEqual(asked.call_count, 1)

    # Setting on ------------------------------------------------------------

    def test_on_a_new_instance_reuses_passed_reads(self):
        self.setting(True)
        self.write_all()
        first, count_one = self.scan()
        second, count_two = self.scan()
        self.assertEqual((count_one, count_two), (3, 0))
        self.assertEqual(first, second)
        self.assertEqual([entry[1]['payload'] for entry in second], ['one'] * 3)
        self.assertEqual(len(self.stored_entries()), 3)
        self.assertEqual(self.digest_calls.call_args.kwargs['rule_values'],
                         {'REPAIR_CLAIMS_PER_FAMILY_MAX':
                          str(task_store.REPAIR_CLAIMS_PER_FAMILY_MAX)})
        # A get by a new instance is served from the cache as well.
        before = len(self.calls)
        self.assertEqual(TaskStore(self.root).get(IDS[0])['payload'], 'one')
        self.assertEqual(len(self.calls), before)

    def test_cache_files_are_not_listed_as_tasks(self):
        self.setting(True)
        self.write_all()
        result, _ = self.scan()
        self.assertIn(CACHE, self.listing())
        self.assertIn(LOCK, self.listing())
        self.assertEqual(TaskStore(self.root).task_ids(), list(IDS))
        self.assertEqual([entry[0] for entry in result], list(IDS))
        self.assertEqual([entry[0] for entry in self.scan()[0]], list(IDS))

    def test_one_changed_byte_validates_that_record_again(self):
        self.setting(True)
        self.write_all()
        self.scan()
        self.write_record(IDS[1], payload='two')
        before = len(self.calls)
        result, count = self.scan()
        self.assertEqual(count, 1)
        self.assertEqual(self.calls[before:], [IDS[1]])
        self.assertEqual(result[1][1]['payload'], 'two')

    def test_another_validator_digest_validates_every_record(self):
        self.setting(True)
        self.write_all()
        self.scan()
        self.digest = DIGEST_TWO
        self.assertEqual(self.scan()[1], 3)
        self.assertEqual(self.scan()[1], 0)

    def test_another_repository_pattern_validates_the_referencing_record(self):
        self.setting(True)
        self.write_all()
        self.write_record(IDS[0], developer={'provider_profile': 'claude',
                                             'owner_assignment_ref': 'ref-one'})
        first = SimpleNamespace(pattern='pattern-one')
        second = SimpleNamespace(pattern='pattern-two')
        with patch('llmtool.worker_dispatch.owner_comment_ref', return_value=first):
            self.assertEqual(self.scan()[1], 3)
            self.assertEqual(self.scan()[1], 0)
        with patch('llmtool.worker_dispatch.owner_comment_ref', return_value=second):
            before = len(self.calls)
            self.assertEqual(self.scan()[1], 1)
            self.assertEqual(self.calls[before:], [IDS[0]])

    def test_unreadable_repository_config_is_never_looked_up_or_added(self):
        self.setting(True)
        self.write_record(IDS[0], developer={'provider_profile': 'claude',
                                             'owner_assignment_ref': 'ref-one'})
        refusal = LLMToolError('REPOSITORY_CONFIG_UNREADABLE')
        with patch('llmtool.worker_dispatch.owner_comment_ref', side_effect=refusal):
            self.assertEqual(self.scan()[1], 1)
            self.assertEqual(self.scan()[1], 1)
        self.assertNotIn(CACHE, self.listing())

    def test_changed_place_history_validates_every_record(self):
        self.setting(True)
        self.write_all()
        self.history(b'{"format":1,"places":{}}')
        self.scan()
        self.assertEqual(self.scan()[1], 0)
        self.history(b'{"format":1,"places":{} }')
        self.assertEqual(self.scan()[1], 3)
        self.assertEqual(self.scan()[1], 0)
        # Removing the file is another place history input again.
        test_place_selection.place_history_path().unlink()
        self.assertEqual(self.scan()[1], 3)

    def test_unreadable_place_history_reuses_and_adds_nothing(self):
        self.setting(True)
        self.write_all()
        self.scan()
        test_place_selection.place_history_path().mkdir()
        self.assertEqual(self.scan()[1], 3)
        self.assertEqual(self.scan()[1], 3)
        self.assertEqual(len(self.stored_entries()), 3)

    def test_place_history_follows_an_injected_run_folder(self):
        injected = self.base / 'injected'
        injected.mkdir(mode=0o700)
        seen = test_place_selection.with_directory(
            lambda **kwargs: test_place_selection.place_history_path())
        self.assertEqual(seen(config_path=str(injected / 'settings.json')).parent, injected)
        self.assertEqual(test_place_selection.place_history_path().parent,
                         self.home / '.config' / 'llmtool')

    def test_refused_record_is_not_added_and_keeps_its_code(self):
        self.setting(True)
        self.write_all()
        self.write_record(IDS[2], invalid=True)
        first, _ = self.scan()
        self.assertEqual(first[2][2].task_store_error_code, 'TASK_STORE_INVALID')
        self.assertEqual(len(self.stored_entries()), 2)
        second, count = self.scan()
        self.assertEqual(count, 1)
        self.assertEqual(second[2][2].task_store_error_code, 'TASK_STORE_INVALID')
        with self.assertRaises(LLMToolError) as caught:
            TaskStore(self.root).get(IDS[2])
        self.assertEqual(caught.exception.task_store_error_code, 'TASK_STORE_INVALID')

    def test_doubtful_cache_file_is_ignored(self):
        def wrong_mode(path):
            os.chmod(path, 0o644)

        def second_link(path):
            os.link(path, self.base / 'other-link')

        def too_many_bytes(path):
            path.write_bytes(b' ' * (validated_read_cache.MAX_DOCUMENT_BYTES + 1))

        def malformed(path):
            path.write_bytes(b'{"format": 1, "entries": [')

        def other_digest(path):
            raw = validated_read_cache.encode_document(DIGEST_TWO, self.stored_entries())
            path.write_bytes(raw)

        self.setting(True)
        self.write_all()
        for damage in (wrong_mode, second_link, too_many_bytes, malformed, other_digest):
            with self.subTest(damage=damage.__name__):
                for task_id in IDS:
                    self.write_record(task_id, payload=damage.__name__)
                expected, _ = self.scan()
                self.assertEqual(self.scan()[1], 0)
                damage(self.root / CACHE)
                result, count = self.scan()
                self.assertEqual(count, 3)
                self.assertEqual(result, expected)
                self.assertTrue(all(entry[2] is None for entry in result))
                (self.base / 'other-link').unlink(missing_ok=True)

    def test_held_lock_leaves_scan_unchanged_and_writes_nothing(self):
        self.setting(True)
        self.write_all()
        descriptor = os.open(self.root / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        result, count = self.scan()
        self.assertEqual(count, 3)
        self.assertEqual([entry[1]['payload'] for entry in result], ['one'] * 3)
        self.assertNotIn(CACHE, self.listing())
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        self.assertEqual(self.scan()[1], 3)
        self.assertEqual(self.scan()[1], 0)

    @unittest.skipIf(os.geteuid() == 0, 'root ignores folder permissions')
    def test_unwritable_store_folder_leaves_scan_unchanged(self):
        self.setting(True)
        self.write_all()
        self.addCleanup(os.chmod, self.root, 0o700)
        original = task_store._validate.side_effect

        def validate_then_lock_folder(record, **kwargs):
            # The scan has opened the folder; from here on it cannot be written.
            os.chmod(self.root, 0o500)
            return original(record, **kwargs)

        with patch.object(task_store, '_validate', side_effect=validate_then_lock_folder):
            result, count = self.scan()
        os.chmod(self.root, 0o700)
        self.assertEqual(count, 3)
        self.assertEqual([entry[0] for entry in result], list(IDS))
        self.assertTrue(all(entry[2] is None for entry in result))
        self.assertNotIn(CACHE, self.listing())

    def test_entry_count_stays_within_the_bound(self):
        self.setting(True)
        self.write_all()
        with patch.object(validated_read_cache, 'MAX_ENTRIES', 2):
            result, count = self.scan()
            self.assertEqual(count, 3)
            self.assertLessEqual(len(self.stored_entries()), 2)
            self.assertTrue(all(entry[2] is None for entry in result))

    def test_scan_of_an_absent_store_folder_creates_nothing(self):
        self.setting(True)
        absent = self.base / 'absent' / 'tasks'
        self.assertEqual(TaskStore(absent).scan_records(), [])
        self.assertFalse((self.base / 'absent').exists())


if __name__ == '__main__':
    unittest.main()

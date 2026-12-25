"""#5086: the status index keeps the derived module list across processes.

The tests count parsed modules like test_task_index_fingerprint_once_4286.py,
clear the in-process answer to stand for a new process, and measure no time.
All records and package sources are synthetic; no credential-shaped strings.
"""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llmtool import task_index, task_index_fingerprint


def _record(task_id, **fields):
    """A synthetic index-shaped record (no real Task data, no credential values)."""
    base = {'task_id': task_id, 'created_at': '2026-11-14T00:00:00Z',
            'pm_session_id': None}
    base.update(fields)
    return base


class _Store:
    def __init__(self, root, records):
        self.root = root
        self.records = records

    def get(self, task_id):
        return dict(self.records[task_id])

    def task_ids(self):
        return sorted(self.records)


def _write_synthetic_package(root):
    """Create a minimal package tree for deterministic AST derivation tests."""
    pkg = Path(root) / 'sample_pkg'
    pkg.mkdir(parents=True)
    (pkg / '__init__.py').write_text('', encoding='utf-8')
    (pkg / 'task_index.py').write_text(
        'def index_entry():\n'
        '    return 1\n',
        encoding='utf-8',
    )
    (pkg / 'task_index_fingerprint.py').write_text(
        'def marker():\n'
        '    return 1\n',
        encoding='utf-8',
    )
    (pkg / 'task_store.py').write_text(
        'from . import helper_mod\n'
        '\n'
        'class TaskStore:\n'
        '    def get(self, task_id):\n'
        '        return helper_mod.read(task_id)\n',
        encoding='utf-8',
    )
    (pkg / 'helper_mod.py').write_text(
        'def read(task_id):\n'
        '    return {"task_id": task_id}\n',
        encoding='utf-8',
    )
    (pkg / 'unused_mod.py').write_text('VALUE = 1\n', encoding='utf-8')
    return pkg


class FingerprintKeptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.pkg = _write_synthetic_package(base / 'pkg_root')
        self.state = base / 'state'
        self.root = self.state / 'tasks'
        self.root.mkdir(parents=True)
        os.chmod(self.state, 0o700)
        os.chmod(self.root, 0o700)
        self.ids = ['1' * 32, '2' * 32]
        self.records = {
            task_id: _record(task_id,
                             created_at='2026-11-%02dT00:00:00Z' % (index + 1),
                             pm_session_id='pm-one' if index % 2 else None)
            for index, task_id in enumerate(self.ids)}
        for task_id in self.ids:
            (self.root / (task_id + '.json')).write_text('{}', encoding='utf-8')
        self.store = _Store(self.root, self.records)
        self.index_path = self.state / 'task-status-index.json'
        task_index_fingerprint._FINGERPRINT_CACHE.clear()
        self.addCleanup(task_index_fingerprint._FINGERPRINT_CACHE.clear)

    def expected_rows(self):
        return [(task_id, self.records[task_id]['created_at'],
                 self.records[task_id]['pm_session_id'])
                for task_id in self.store.task_ids()]

    def _forget_process_cache(self):
        """Stand for a fresh process by clearing the kept in-process answer."""
        task_index_fingerprint._FINGERPRINT_CACHE.clear()

    def _full_derivation(self):
        modules = task_index_fingerprint.covered_modules(self.pkg)
        return task_index_fingerprint._hash_sources(
            self.pkg, (self.pkg / rel for rel in modules))

    def _counting_parse_module(self, calls):
        real_parse = task_index_fingerprint._parse_module

        def count(package, package_name, rel_path, cache):
            calls.append(rel_path)
            return real_parse(package, package_name, rel_path, cache)

        return count

    def _build_index(self):
        index = task_index.TaskStatusIndex(self.store)
        rows, unreadable = index.scan(self.ids)
        index.flush()
        return index.fingerprint, rows, unreadable

    def _counted_build(self):
        calls = []
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg), \
                patch.object(task_index_fingerprint, '_parse_module',
                             side_effect=self._counting_parse_module(calls)):
            result = self._build_index()
        return result, calls

    def _read_index(self):
        return json.loads(self.index_path.read_text(encoding='utf-8'))

    def _write_index(self, data):
        self.index_path.write_text(json.dumps(data), encoding='utf-8')

    def _index_stat(self):
        info = self.index_path.stat()
        return (info.st_ino, info.st_size, info.st_mtime_ns)

    def test_second_process_at_rest_parses_nothing_and_writes_nothing(self):
        self._forget_process_cache()
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg):
            first_fp, first_rows, first_unreadable = self._build_index()
        stored = self._read_index()
        self.assertIn(task_index.EXTRA_KEY, stored)
        before = self._index_stat()

        self._forget_process_cache()
        (second_fp, second_rows, second_unreadable), calls = self._counted_build()
        self.assertEqual(calls, [])
        self.assertEqual(second_fp, first_fp)
        self.assertEqual(second_fp, self._full_derivation())
        self.assertEqual(second_rows, self.expected_rows())
        self.assertEqual(first_rows, self.expected_rows())
        self.assertEqual((first_unreadable, second_unreadable), (0, 0))
        self.assertEqual(self._index_stat(), before)

        self._forget_process_cache()
        calls = []
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg), \
                patch.object(task_index_fingerprint, '_parse_module',
                             side_effect=self._counting_parse_module(calls)):
            entries, reason = task_index.display_entries(self.store)
        self.assertEqual(reason, None)
        self.assertEqual(entries, self._read_index()['entries'])
        self.assertEqual(calls, [])
        self.assertEqual(self._index_stat(), before)

    def test_file_changes_after_seed_match_full_derivation(self):
        self._forget_process_cache()
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg):
            self._build_index()

        def append(relative, suffix):
            target = self.pkg / relative
            target.write_text(
                target.read_text(encoding='utf-8') + suffix, encoding='utf-8')

        def create(relative, text):
            target = self.pkg / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding='utf-8')

        changes = (
            ('changed covered file', lambda: append(
                'helper_mod.py', '\n# changed covered file\n')),
            ('changed uncovered file', lambda: append(
                'unused_mod.py', '\n# changed uncovered file\n')),
            ('new file', lambda: create(
                'new_mod.py', 'def fresh():\n    return 1\n')),
            ('file in subfolder', lambda: create(
                'sub/extra_mod.py', 'def nested():\n    return 2\n')),
        )
        for label, change in changes:
            with self.subTest(change=label):
                change()
                self._forget_process_cache()
                result, calls = self._counted_build()
                fingerprint, rows, unreadable = result
                self.assertGreater(len(calls), 0)
                self.assertEqual(fingerprint, self._full_derivation())
                self.assertEqual(fingerprint, self._read_index()['fingerprint'])
                self.assertEqual(rows, self.expected_rows())
                self.assertEqual(unreadable, 0)
                self.assertIn(task_index.EXTRA_KEY, self._read_index())

    def test_index_without_extra_part_works_and_extra_is_added_once(self):
        self._forget_process_cache()
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg):
            self._build_index()
        stored = self._read_index()
        stored.pop(task_index.EXTRA_KEY)
        self._write_index(stored)

        self._forget_process_cache()
        result, calls = self._counted_build()
        fingerprint, rows, unreadable = result
        self.assertGreater(len(calls), 0)
        self.assertEqual(fingerprint, self._full_derivation())
        self.assertEqual(rows, self.expected_rows())
        self.assertEqual(unreadable, 0)
        self.assertIn(task_index.EXTRA_KEY, self._read_index())
        before = self._index_stat()

        self._forget_process_cache()
        result, calls = self._counted_build()
        self.assertEqual(calls, [])
        self.assertEqual(result[0], fingerprint)
        self.assertEqual(self._index_stat(), before)

    def test_damaged_extra_part_is_ignored_and_falls_back_to_derivation(self):
        self._forget_process_cache()
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg):
            first_fp, _rows, _unreadable = self._build_index()
        original = self._read_index()
        valid_extra = original[task_index.EXTRA_KEY]

        damaged_values = (
            'damaged',
            {'hash': valid_extra['hash']},
            {'hash': valid_extra['hash'], 'modules': 'not-a-list'},
            {'hash': '0' * 64, 'modules': valid_extra['modules']},
            {'hash': valid_extra['hash'],
             'modules': valid_extra['modules'] + ['../outside.py']},
        )
        for damaged in damaged_values:
            with self.subTest(damaged=damaged):
                data = copy.deepcopy(original)
                data[task_index.EXTRA_KEY] = damaged
                self._write_index(data)
                before = self._index_stat()
                self._forget_process_cache()
                with patch.object(task_index_fingerprint, '_package_dir',
                                  return_value=self.pkg):
                    entries, reason = task_index.display_entries(self.store)
                self.assertEqual(reason, None)
                self.assertEqual(sorted(entries), self.ids)
                self.assertEqual(self._index_stat(), before)

                self._forget_process_cache()
                result, calls = self._counted_build()
                fingerprint, rows, unreadable = result
                self.assertGreater(len(calls), 0)
                self.assertEqual(fingerprint, first_fp)
                self.assertEqual(fingerprint, self._full_derivation())
                self.assertEqual(rows, self.expected_rows())
                self.assertEqual(unreadable, 0)


    def test_file_change_during_derivation_keeps_no_extra_part(self):
        old_modules = task_index_fingerprint.covered_modules(self.pkg)

        def derive_and_change(package):
            target = self.pkg / 'helper_mod.py'
            target.write_text(
                target.read_text(encoding='utf-8') + '\n# changed during derivation\n',
                encoding='utf-8')
            return old_modules

        self._forget_process_cache()
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg), \
                patch.object(task_index_fingerprint, 'covered_modules',
                             side_effect=derive_and_change):
            fingerprint, rows, unreadable = self._build_index()
        self.assertEqual(rows, self.expected_rows())
        self.assertEqual(unreadable, 0)
        self.assertNotIn(task_index.EXTRA_KEY, self._read_index())

        self._forget_process_cache()
        expected = self._full_derivation()
        self.assertEqual(fingerprint, expected)
        result, calls = self._counted_build()
        self.assertGreater(len(calls), 0)
        self.assertEqual(result[0], expected)
        self.assertEqual(result[0], self._full_derivation())

    def test_all_sources_hash_failure_derives_without_keeping_extra(self):
        self._forget_process_cache()
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg):
            full_fp, _rows, _unreadable = self._build_index()
        seeded = self._read_index()
        self.assertIn(task_index.EXTRA_KEY, seeded)
        real_hash = task_index_fingerprint._all_sources_hash

        for label, with_kept, failure in (
                ('without kept list', False, 'always'),
                ('with kept list', True, 'always'),
                ('without kept list after derivation', False, 'second')):
            with self.subTest(case=label):
                data = copy.deepcopy(seeded)
                data['entries'] = {}
                if not with_kept:
                    data.pop(task_index.EXTRA_KEY)
                self._write_index(data)
                self._forget_process_cache()
                calls = []
                if failure == 'second':
                    def fail_second(package):
                        calls.append(package)
                        if len(calls) == 2:
                            raise OSError('synthetic all-sources hash failure')
                        return real_hash(package)
                    side_effect = fail_second
                else:
                    side_effect = OSError('synthetic all-sources hash failure')
                with patch.object(task_index_fingerprint, '_package_dir',
                                  return_value=self.pkg), \
                        patch.object(task_index_fingerprint, '_all_sources_hash',
                                     side_effect=side_effect):
                    fingerprint, rows, unreadable = self._build_index()
                if failure == 'second':
                    self.assertEqual(len(calls), 2)
                self.assertEqual(fingerprint, self._full_derivation())
                self.assertEqual(fingerprint, full_fp)
                self.assertEqual(rows, self.expected_rows())
                self.assertEqual(unreadable, 0)
                written = self._read_index()
                self.assertNotIn(task_index.EXTRA_KEY, written)
                self.assertEqual(written['fingerprint'], full_fp)

    def test_size_limit_without_extra_part_keeps_tui_projection(self):
        self._forget_process_cache()
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg):
            self._build_index()
        full_data = self._read_index()
        self.assertIn(task_index.EXTRA_KEY, full_data)
        self.assertIn('tui', full_data['entries'][self.ids[0]])
        without_extra = {key: value for key, value in full_data.items()
                         if key != task_index.EXTRA_KEY}
        full_size = len(json.dumps(full_data, sort_keys=True,
                                   separators=(',', ':')).encode('utf-8'))
        without_extra_size = len(json.dumps(without_extra, sort_keys=True,
                                            separators=(',', ':')).encode('utf-8'))
        self.assertLess(without_extra_size, full_size)

        os.unlink(self.index_path)
        self._forget_process_cache()
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg), \
                patch.object(task_index, '_MAX_INDEX_BYTES', without_extra_size):
            self._build_index()
        written = self._read_index()
        self.assertNotIn(task_index.EXTRA_KEY, written)
        self.assertEqual(written['entries'], full_data['entries'])
        self.assertIn('tui', written['entries'][self.ids[0]])


if __name__ == '__main__':
    unittest.main()

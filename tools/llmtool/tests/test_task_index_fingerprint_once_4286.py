"""#4286: one process computes the status index fingerprint once per unchanged source set."""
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


class FingerprintOnceTests(unittest.TestCase):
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
        task_index_fingerprint._FINGERPRINT_CACHE.clear()
        self.addCleanup(task_index_fingerprint._FINGERPRINT_CACHE.clear)

    def expected_rows(self):
        return [(task_id, self.records[task_id]['created_at'],
                 self.records[task_id]['pm_session_id'])
                for task_id in self.store.task_ids()]

    def _build_index(self):
        index = task_index.TaskStatusIndex(self.store)
        rows, unreadable = index.scan(self.ids)
        index.flush()
        return index.fingerprint, rows, unreadable

    def _counting_parse_module(self, calls):
        real_parse = task_index_fingerprint._parse_module

        def count(package, package_name, rel_path, cache):
            calls.append(rel_path)
            return real_parse(package, package_name, rel_path, cache)

        return count

    def test_repeated_index_builds_parse_sources_only_on_first_build(self):
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg):
            calls = []
            with patch.object(task_index_fingerprint, '_parse_module',
                              side_effect=self._counting_parse_module(calls)):
                first_fp, first_rows, first_unreadable = self._build_index()
                first_parses = len(calls)
                calls.clear()
                second_fp, second_rows, second_unreadable = self._build_index()
                second_parses = len(calls)
                calls.clear()
                third_fp, third_rows, third_unreadable = self._build_index()
                third_parses = len(calls)

        self.assertGreater(first_parses, 0)
        self.assertEqual(second_parses, 0)
        self.assertEqual(third_parses, 0)
        self.assertEqual(second_fp, first_fp)
        self.assertEqual(third_fp, first_fp)
        self.assertEqual(second_rows, first_rows)
        self.assertEqual(third_rows, first_rows)
        self.assertEqual(first_rows, self.expected_rows())
        self.assertEqual(first_unreadable, 0)
        self.assertEqual(second_unreadable, 0)
        self.assertEqual(third_unreadable, 0)

    def test_covered_source_change_after_first_build_gives_new_value(self):
        with patch.object(task_index_fingerprint, '_package_dir',
                          return_value=self.pkg):
            first_fp, first_rows, first_unreadable = self._build_index()
            target = self.pkg / 'helper_mod.py'
            target.write_text(
                target.read_text(encoding='utf-8') + '\n# changed after build\n',
                encoding='utf-8',
            )
            calls = []
            with patch.object(task_index_fingerprint, '_parse_module',
                              side_effect=self._counting_parse_module(calls)):
                second_fp, second_rows, second_unreadable = self._build_index()

        self.assertNotEqual(second_fp, first_fp)
        self.assertGreater(len(calls), 0)
        self.assertEqual(second_rows, self.expected_rows())
        self.assertEqual(first_rows, self.expected_rows())
        self.assertEqual(first_unreadable, 0)
        self.assertEqual(second_unreadable, 0)


if __name__ == '__main__':
    unittest.main()

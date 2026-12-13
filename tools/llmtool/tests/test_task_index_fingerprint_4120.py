"""#4120: Task status index fingerprint covers only code used to read, validate and index."""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llmtool import task_index, task_index_fingerprint


def _main_whole_package_fingerprint(package):
    """Main's original whole-package fingerprint formula over top-level *.py."""
    digest = hashlib.sha256()
    for source in sorted(Path(package).glob('*.py'), key=lambda item: item.name):
        name = source.name.encode('utf-8')
        contents = source.read_bytes()
        digest.update(len(name).to_bytes(4, 'big'))
        digest.update(name)
        digest.update(len(contents).to_bytes(8, 'big'))
        digest.update(contents)
    return digest.hexdigest()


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
        self.gets = []

    def get(self, task_id):
        self.gets.append(task_id)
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


class TaskIndexFingerprintTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.state = base / 'state'
        self.root = self.state / 'tasks'
        self.root.mkdir(parents=True)
        os.chmod(self.state, 0o700)
        os.chmod(self.root, 0o700)
        self.ids = ['1' * 32, '2' * 32, '3' * 32]
        self.records = {
            task_id: _record(task_id,
                             created_at='2026-11-%02dT00:00:00Z' % (index + 1),
                             pm_session_id='pm-one' if index % 2 else None)
            for index, task_id in enumerate(self.ids)}
        for task_id in self.ids:
            (self.root / (task_id + '.json')).write_text('{}', encoding='utf-8')
        self.store = _Store(self.root, self.records)
        self.pkg = _write_synthetic_package(base / 'pkg_root')

    def expected_rows(self):
        return [(task_id, self.records[task_id]['created_at'],
                 self.records[task_id]['pm_session_id'])
                for task_id in self.store.task_ids()]

    def test_unused_module_change_keeps_fingerprint_and_avoids_rebuild(self):
        fp_before = task_index_fingerprint.validator_fingerprint(self.pkg)
        with patch.object(task_index, 'validator_fingerprint', return_value=fp_before):
            seed = task_index.TaskStatusIndex(self.store)
            seed.scan(self.ids)
            seed.flush()
        self.store.gets.clear()

        (self.pkg / 'unused_mod.py').write_text('VALUE = 2\n', encoding='utf-8')
        fp_after = task_index_fingerprint.validator_fingerprint(self.pkg)
        self.assertEqual(fp_after, fp_before)

        with patch.object(task_index, 'validator_fingerprint', return_value=fp_after):
            warm = task_index.TaskStatusIndex(self.store)
            rows, unreadable = warm.scan(self.ids)
            warm.flush()
        self.assertEqual(self.store.gets, [])
        self.assertEqual(unreadable, 0)
        self.assertEqual(rows, self.expected_rows())

    def test_covered_module_changes_change_fingerprint_and_trigger_rebuild(self):
        for rel_name in ('task_index.py', 'task_store.py', 'helper_mod.py'):
            with self.subTest(module=rel_name):
                with tempfile.TemporaryDirectory() as pkg_tmp:
                    pkg = _write_synthetic_package(pkg_tmp)
                    fp_before = task_index_fingerprint.validator_fingerprint(pkg)
                    with patch.object(task_index, 'validator_fingerprint',
                                      return_value=fp_before):
                        seed = task_index.TaskStatusIndex(self.store)
                        seed.scan(self.ids)
                        seed.flush()
                    self.store.gets.clear()

                    target = pkg / rel_name
                    target.write_text(
                        target.read_text(encoding='utf-8') + '\n# changed\n',
                        encoding='utf-8',
                    )
                    fp_after = task_index_fingerprint.validator_fingerprint(pkg)
                    self.assertNotEqual(fp_after, fp_before)

                    with patch.object(task_index, 'validator_fingerprint',
                                      return_value=fp_after):
                        rebuilt = task_index.TaskStatusIndex(self.store)
                        rows, unreadable = rebuilt.scan(self.ids)
                        rebuilt.flush()
                    self.assertEqual(sorted(self.store.gets), self.ids)
                    self.assertEqual(unreadable, 0)
                    self.assertEqual(rows, self.expected_rows())

    def test_covered_set_is_derived_from_package_ast(self):
        covered = task_index_fingerprint.covered_modules(self.pkg)
        self.assertIn('task_index.py', covered)
        self.assertIn('task_index_fingerprint.py', covered)
        self.assertIn('task_store.py', covered)
        self.assertIn('helper_mod.py', covered)
        self.assertNotIn('unused_mod.py', covered)

        # Adding a new lazy import inside TaskStore.get must automatically bring
        # that module into the covered set without editing any list.
        (self.pkg / 'late_dep.py').write_text(
            'def tag():\n'
            '    return "v1"\n',
            encoding='utf-8',
        )
        (self.pkg / 'task_store.py').write_text(
            'from . import helper_mod\n'
            '\n'
            'class TaskStore:\n'
            '    def get(self, task_id):\n'
            '        from .late_dep import tag\n'
            '        return helper_mod.read(task_id), tag()\n',
            encoding='utf-8',
        )
        updated = task_index_fingerprint.covered_modules(self.pkg)
        self.assertIn('late_dep.py', updated)
        self.assertNotIn('unused_mod.py', updated)

    def test_real_package_covers_all_modules_used_by_index_and_store(self):
        real_pkg = Path(task_index.__file__).resolve().parent
        covered = task_index_fingerprint.covered_modules(real_pkg)
        all_top_level = {item.name for item in real_pkg.glob('*.py')}

        required = {
            'task_index.py',
            'task_index_fingerprint.py',
            'task_store.py',
            'chat_tui_status.py',
            'chat_tui_events.py',
            'active_pm_inbox.py',
            'task_submission_cli.py',
            'errors.py',
            'review_classify.py',
            'task_status.py',
        }
        self.assertTrue(required.issubset(covered), sorted(required - covered))
        self.assertLess(len(covered & all_top_level), len(all_top_level))
        self.assertEqual(
            task_index.validator_fingerprint(),
            task_index_fingerprint.validator_fingerprint(real_pkg),
        )

    def test_derivation_failure_falls_back_to_whole_package_fingerprint(self):
        # 1. Explicit error during derivation.
        with patch.object(task_index_fingerprint, 'covered_modules',
                          side_effect=RuntimeError('cannot derive')):
            self.assertEqual(
                task_index_fingerprint.validator_fingerprint(self.pkg),
                _main_whole_package_fingerprint(self.pkg),
            )

        # 2. Syntax error in a visited module.
        (self.pkg / 'task_store.py').write_text('def broken(:\n', encoding='utf-8')
        fallback_before = task_index_fingerprint.validator_fingerprint(self.pkg)
        self.assertEqual(fallback_before, _main_whole_package_fingerprint(self.pkg))
        (self.pkg / 'unused_mod.py').write_text('VALUE = 99\n', encoding='utf-8')
        fallback_after = task_index_fingerprint.validator_fingerprint(self.pkg)
        self.assertEqual(fallback_after, _main_whole_package_fingerprint(self.pkg))
        self.assertNotEqual(fallback_after, fallback_before)

        # 3. Missing root module.
        (self.pkg / 'task_store.py').unlink()
        self.assertEqual(
            task_index_fingerprint.validator_fingerprint(self.pkg),
            _main_whole_package_fingerprint(self.pkg),
        )

    def test_missing_root_symbol_falls_back_to_whole_package_fingerprint(self):
        (self.pkg / 'task_store.py').write_text(
            'class TaskStore:\n'
            '    pass\n',
            encoding='utf-8',
        )
        with self.assertRaises(RuntimeError):
            task_index_fingerprint.covered_modules(self.pkg)
        self.assertEqual(
            task_index_fingerprint.validator_fingerprint(self.pkg),
            _main_whole_package_fingerprint(self.pkg),
        )


if __name__ == '__main__':
    unittest.main()

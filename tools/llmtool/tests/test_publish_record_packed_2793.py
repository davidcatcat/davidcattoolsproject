"""#2793: publish finds the recording script in a checkout and in an installed copy.

A small made-up ``d6_worktree_lifecycle.py`` lies in a temporary folder, in the
place of a checkout (``scripts`` beside the package), of an installed copy
(``scripts`` inside the package), or both. ``task advance`` runs on the throwaway
project repository of test_project_publish_advance_2793, whose stand-ins fail the
test on any push or other network use.
"""

import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

from llmtool import task_advance
import test_project_publish_advance_2793 as project_fixture

SCRIPT = 'd6_worktree_lifecycle.py'
# Notes its arguments beside itself and returns the task branch's new head.
MADE_UP_SCRIPT = '''\
import json
from pathlib import Path


def record_result(**kwargs):
    Path(__file__).with_name('recorded.json').write_text(json.dumps(kwargs))
    ref = Path(kwargs['canonical_root']) / '.git' / 'refs' / 'heads' / 'task'
    return ref.read_text().strip()
'''


class PublishRecordScriptTests(project_fixture._Base):
    def layout(self, *, source=None, package=None):
        """Place task_advance in a made-up layout; return its two script folders."""
        package_root = self.fx.base / 'layout' / 'llmtool'
        package_root.mkdir(parents=True)
        folders = (package_root.parent / 'scripts', package_root / 'scripts')
        for folder, text in zip(folders, (source, package)):
            if text is not None:
                folder.mkdir()
                (folder / SCRIPT).write_text(text, encoding='utf-8')
        patcher = mock.patch.object(
            task_advance, '__file__', str(package_root / 'task_advance.py'))
        patcher.start()
        self.addCleanup(patcher.stop)
        return folders

    def publish(self):
        """Advance a project Task with task_advance's own recording step."""
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        record = self.task()
        with self.stand_ins():
            return task_advance.advance(
                task_id=project_fixture.TASK_ID, store=self.store(record),
                github_get=self.fail_if_called('github_get'))

    def assert_recorded_with(self, folder):
        result = self.publish()
        # Recording succeeded: publish went on to the missing push permission.
        self.assertEqual(result['codes'], ['PROJECT_PERMISSION_DENIED'])
        self.assertEqual(result['head'], self.fx.read('rev-parse', 'HEAD'))
        self.assertNotEqual(result['head'], self.fx.start)
        self.assertEqual(
            json.loads((folder / 'recorded.json').read_text(encoding='utf-8')),
            {'task_id': project_fixture.EXECUTOR, 'canonical_root': str(self.fx.repo),
             'root': self.fx.root, 'write_paths': ['notes.txt'],
             'project': project_fixture.KEY})
        self.assert_nothing_unprotected()

    def assert_refused_before_push(self):
        # Push is permitted here, so a missing permission is not what stops it.
        self.project.permissions['branch_push'] = True
        result = self.publish()
        self.assertEqual(result['codes'], ['PUBLISH_RESULT_RECORD_FAILED'])
        self.assertNotEqual(self.fx.read('rev-parse', 'HEAD'), self.fx.start)
        self.assert_nothing_unprotected()

    def test_records_with_the_script_of_a_checkout(self):
        source, _ = self.layout(source=MADE_UP_SCRIPT)
        self.assert_recorded_with(source)

    def test_records_with_the_script_of_an_installed_copy(self):
        _, package = self.layout(package=MADE_UP_SCRIPT)
        self.assert_recorded_with(package)

    def test_missing_script_refuses_before_any_push(self):
        self.layout()
        self.assert_refused_before_push()

    def test_two_different_scripts_refuse_before_any_push(self):
        folders = self.layout(source=MADE_UP_SCRIPT,
                              package=MADE_UP_SCRIPT + '# different\n')
        self.assert_refused_before_push()
        for folder in folders:
            self.assertFalse((folder / 'recorded.json').exists())

    def test_this_checkout_loads_the_same_file_as_before(self):
        expected = Path(task_advance.__file__).resolve().parents[1] / 'scripts' / SCRIPT
        with mock.patch.object(importlib.util, 'spec_from_file_location',
                               return_value=None) as load:
            with self.assertRaises(task_advance._PublishRefusal):
                task_advance._record_d6_result(
                    task_id=project_fixture.EXECUTOR, canonical_root=str(self.fx.repo),
                    root=self.fx.root)
        load.assert_called_once_with('_llmtool_d6_worktree_lifecycle', expected)


if __name__ == '__main__':
    unittest.main()

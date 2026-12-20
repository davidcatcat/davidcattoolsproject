"""#3548: input-format advice for a spec whose write adds a test file."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import read_scope_advice as advice
from llmtool import task_store

MODULE = 'tools/llmtool/llmtool/widget.py'
INPUT_FORMAT = 'tools/llmtool/llmtool/input_format.py'
OTHER_MODULE = 'tools/llmtool/llmtool/other.py'
EXISTING_TEST = 'tools/llmtool/tests/test_widget.py'
NEW_TEST = 'tools/llmtool/tests/test_widget_format.py'
DOC = 'docs/widget-design.md'
OTHER_DOC = 'docs/other-design.md'
RULE_JSON = 'tools/llmtool/policy.json'


def _env(root):
    """Git environment with no access to the real home directory."""
    return dict(os.environ, HOME=root, GIT_CONFIG_NOSYSTEM='1',
                GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')


def _git(root, *args):
    subprocess.run(['git', '-C', root, '-c', 'commit.gpgsign=false', *args],
                   check=True, capture_output=True, env=_env(root))


class InputFormatAdviceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        home = mock.patch.dict(os.environ, {'HOME': self.root,
                                            'GIT_CONFIG_NOSYSTEM': '1'})
        home.start()
        self.addCleanup(home.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        files = {
            MODULE: 'def build(value):\n    return value\n',
            INPUT_FORMAT: 'def parse(text):\n    return text\n',
            OTHER_MODULE: 'def unrelated():\n    return None\n',
            EXISTING_TEST: ('from llmtool import widget, input_format, other\n\n\n'
                            'def test_build():\n'
                            '    assert widget.build(input_format.parse("x")) == "x"\n'),
            DOC: '# Widget design\n\n`widget.py` and `llmtool.widget` share the input format.\n',
            OTHER_DOC: '# Other design\n\nit names no module here.\n',
            RULE_JSON: '{}\n',
        }
        subprocess.run(['git', 'init', '-q', self.root], check=True, env=_env(self.root))
        for name, text in files.items():
            Path(self.root, name).parent.mkdir(parents=True, exist_ok=True)
            Path(self.root, name).write_text(text)
        _git(self.root, 'add', '-A')
        _git(self.root, 'commit', '-qm', 'base')

    def spec(self, read=(), write=(NEW_TEST,), texts=None):
        if texts is None:
            texts = ['Add tests for tools/llmtool/llmtool/widget.py.']
        return advice.spec_advice_items(
            root=self.root, read_paths=list(read), write_paths=list(write), texts=texts)

    @staticmethod
    def by_kind(items, kind):
        return [item for item in items if item['kind'] == kind]

    def test_new_test_file_lists_each_imported_llmtool_module(self):
        items = self.by_kind(self.spec(read=[MODULE]), advice.INPUT_FORMAT_MODULE)
        self.assertEqual([item['path'] for item in items], [INPUT_FORMAT, OTHER_MODULE])
        for item in items:
            self.assertEqual(item['note'], advice.INPUT_FORMAT_MODULE_NOTE)

    def test_new_test_file_lists_design_docs_naming_the_module(self):
        items = self.by_kind(self.spec(read=[MODULE]), advice.INPUT_FORMAT_DOC)
        self.assertEqual([item['path'] for item in items], [DOC])
        self.assertEqual(items[0]['note'], advice.INPUT_FORMAT_DOC_NOTE)
        self.assertNotIn(OTHER_DOC, [item['path'] for item in items])

    def test_items_carry_no_file_content(self):
        for item in self.spec(read=[MODULE]):
            self.assertEqual(sorted(item), ['kind', 'note', 'path'])
            self.assertNotIn('def build', item['note'] or '')
            self.assertNotIn('def build', item['path'] or '')

    def test_read_or_write_files_are_not_repeated(self):
        read = [MODULE, INPUT_FORMAT, OTHER_MODULE, DOC]
        self.assertEqual(self.by_kind(self.spec(read=read), advice.INPUT_FORMAT_MODULE), [])
        self.assertEqual(self.by_kind(self.spec(read=read), advice.INPUT_FORMAT_DOC), [])
        self.assertEqual(
            [item['path'] for item in
             self.by_kind(self.spec(read=[MODULE], write=[NEW_TEST, INPUT_FORMAT]),
                          advice.INPUT_FORMAT_MODULE)],
            [OTHER_MODULE])

    def test_spec_without_a_new_test_file_is_unchanged(self):
        before = self.spec(read=[MODULE, EXISTING_TEST], write=[MODULE])
        with mock.patch.object(advice, 'input_format_items', return_value=[]):
            expected = self.spec(read=[MODULE, EXISTING_TEST], write=[MODULE])
        self.assertEqual(before, expected)
        self.assertEqual(self.by_kind(before, advice.INPUT_FORMAT_MODULE), [])
        self.assertEqual(self.by_kind(before, advice.INPUT_FORMAT_DOC), [])

    def test_existing_test_file_in_write_is_not_new(self):
        items = self.spec(read=[MODULE], write=[EXISTING_TEST])
        self.assertEqual(self.by_kind(items, advice.INPUT_FORMAT_MODULE), [])
        self.assertEqual(self.by_kind(items, advice.INPUT_FORMAT_DOC), [])

    def test_spec_whose_read_holds_every_file_is_unchanged(self):
        read = [MODULE, INPUT_FORMAT, OTHER_MODULE, DOC, EXISTING_TEST]
        before = self.spec(read=read)
        with mock.patch.object(advice, 'input_format_items', return_value=[]):
            expected = self.spec(read=read)
        self.assertEqual(before, expected)
        self.assertEqual(self.by_kind(before, advice.INPUT_FORMAT_MODULE), [])
        self.assertEqual(self.by_kind(before, advice.INPUT_FORMAT_DOC), [])

    def test_new_items_are_advice_and_leave_companion_items_unchanged(self):
        base = advice.companion_items(read_paths=[], write_paths=[RULE_JSON])
        with_new_test = advice.companion_items(
            read_paths=[], write_paths=[RULE_JSON, NEW_TEST])
        self.assertEqual(with_new_test, base)
        items = self.spec(read=[MODULE])
        self.assertIsInstance(items, list)
        self.assertNotIn(advice.COMPANION_READ, [item['kind'] for item in items])
        self.assertTrue(self.by_kind(items, advice.INPUT_FORMAT_MODULE))

    def test_lookup_failure_keeps_the_other_items(self):
        with mock.patch.object(advice, 'input_format_items',
                               side_effect=RuntimeError('boom')):
            items = advice.spec_advice_items(
                root=self.root, read_paths=[], write_paths=['CLAUDE.md', NEW_TEST],
                texts=['No module is named.'])
        self.assertIn(('COMPANION_WRITE', 'tools/llmtool/guidance-drift.json'),
                      [(item['kind'], item['path']) for item in items])

    def test_failed_lookup_returns_no_items_and_never_raises(self):
        self.assertEqual(
            advice.input_format_items(
                root=str(Path(self.root) / 'missing'), read_paths=[MODULE],
                write_paths=[NEW_TEST], texts=[]), [])

    def test_new_items_count_toward_the_item_limit(self):
        original = advice.MAX_ITEMS
        advice.MAX_ITEMS = 1
        self.addCleanup(setattr, advice, 'MAX_ITEMS', original)
        items = self.spec(read=[MODULE])
        self.assertEqual(len(items), 1)
        self.assertIn(items[0]['kind'], (advice.INPUT_FORMAT_MODULE, advice.INPUT_FORMAT_DOC))

    def test_items_are_valid_store_entries(self):
        task_store._validate_read_scope_advice([advice.entry(self.spec(read=[MODULE]),
                                                             None, None)])

    def test_module_named_in_the_spec_text_is_used_when_the_name_differs(self):
        # A feature-named test file need not contain the module's whole name:
        # the goal names the module under test.
        name = 'tools/llmtool/tests/test_precise_feature.py'
        items = self.by_kind(
            self.spec(read=[MODULE], write=[name],
                      texts=['Add tests for tools/llmtool/llmtool/widget.py.']),
            advice.INPUT_FORMAT_MODULE)
        self.assertEqual([item['path'] for item in items], [INPUT_FORMAT, OTHER_MODULE])


if __name__ == '__main__':
    unittest.main()

"""#2793: the four advance module-to-path places take their folders from the layout."""

import base64
import os
import tempfile
import unittest

from llmtool import task_advance
from llmtool.test_layout import TestLayout, default_layout


HEAD = 'a' * 40
OTHER = TestLayout(
    search_dirs=('tools/other/tests', 'scripts'),
    unittest_dirs=('tools/other/tests',),
    unittest_discovery_root='tools/other/tests',
)


class _Get:
    def __init__(self):
        self.asked = []

    def __call__(self, url):
        self.asked.append(url)
        raw = b'import llmtool.task_store\n'
        return {'encoding': 'base64', 'size': len(raw),
                'content': base64.b64encode(raw).decode('ascii')}


class AdvanceTestFoldersLayoutTests(unittest.TestCase):

    def test_search_constant_is_layout_value(self):
        self.assertEqual(task_advance._TEST_MODULE_SEARCH_DIRS,
                         default_layout().search_dirs)
        self.assertEqual(task_advance._TEST_MODULE_SEARCH_DIRS,
                         ('tools/llmtool/tests', 'scripts'))

    def test_failing_test_dependencies_reads_unittest_folder(self):
        get = _Get()
        found = task_advance._failing_test_dependencies(['test_x'], HEAD, get)
        self.assertEqual(found, {'test_x': ['llmtool.task_store']})
        self.assertEqual(get.asked,
                         [f'contents/tools/llmtool/tests/test_x.py?ref={HEAD}'])
        other = _Get()
        task_advance._failing_test_dependencies(['test_x'], HEAD, other, layout=OTHER)
        self.assertEqual(other.asked,
                         [f'contents/tools/other/tests/test_x.py?ref={HEAD}'])

    def test_resolve_admissible_test_modules(self):
        with tempfile.TemporaryDirectory() as root:
            for folder in ('tools/llmtool/tests', 'scripts', 'tools/other/tests'):
                os.makedirs(os.path.join(root, folder))
            for rel in ('tools/llmtool/tests/test_a.py', 'scripts/test_b.py',
                        'tools/other/tests/test_c.py'):
                with open(os.path.join(root, rel), 'w', encoding='utf-8') as fh:
                    fh.write('\n')
            resolve = task_advance._resolve_admissible_test_modules
            self.assertEqual(
                resolve(['test_a', 'test_b', 'test_c', 'tests/test_a.py'], root),
                ['tools/llmtool/tests/test_a.py', 'scripts/test_b.py'])
            self.assertEqual(
                resolve(['test_a', 'test_b', 'test_c', 'tests/test_c.py'], root,
                        layout=OTHER),
                ['scripts/test_b.py', 'tools/other/tests/test_c.py'])

    def test_module_candidate_paths(self):
        paths = task_advance._module_candidate_paths
        self.assertEqual(paths('test_x'),
                         ['tools/llmtool/tests/test_x.py', 'scripts/test_x.py'])
        self.assertEqual(paths('./tests/test_x.py'),
                         ['tools/llmtool/tests/test_x.py'])
        self.assertEqual(paths('scripts/test_x.py'), ['scripts/test_x.py'])
        self.assertEqual(paths('test_x', layout=OTHER),
                         ['tools/other/tests/test_x.py', 'scripts/test_x.py'])
        self.assertEqual(paths('tests/test_x.py', layout=OTHER),
                         ['tools/other/tests/test_x.py'])

    def test_test_module_path(self):
        path = task_advance._test_module_path
        self.assertEqual(path('test_x'), 'tools/llmtool/tests/test_x.py')
        self.assertEqual(path('tools/llmtool/tests/test_x.py'),
                         'tools/llmtool/tests/test_x.py')
        self.assertIsNone(path('scripts/test_x.py'))
        self.assertEqual(path('test_x', layout=OTHER), 'tools/other/tests/test_x.py')


if __name__ == '__main__':
    unittest.main()

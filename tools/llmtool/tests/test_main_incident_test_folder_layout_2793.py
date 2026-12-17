"""#2793: main_incident_store.failing_test_module uses TestLayout unittest_dirs."""

from __future__ import annotations

import sys
from pathlib import Path
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import main_incident_store as store  # noqa: E402
from llmtool import test_layout  # noqa: E402
from llmtool.test_layout import TestLayout, default_layout  # noqa: E402


class FailingTestModuleLayoutTests(unittest.TestCase):
    def test_default_layout_matches_main_path_behaviour(self):
        max_stem = 'test_' + 'a' * 80
        self.assertEqual(
            store.failing_test_module('tools/llmtool/tests/test_alpha.py'),
            'test_alpha',
        )
        self.assertEqual(
            store.failing_test_module('tools/llmtool/tests/test_a1_2.py'),
            'test_a1_2',
        )
        self.assertEqual(
            store.failing_test_module(f'tools/llmtool/tests/{max_stem}.py'),
            max_stem,
        )
        for rejected in (
            'scripts/test_alpha.py',
            'tests/test_alpha.py',
            'tools/llmtool/tests/sub/test_alpha.py',
            'tools/llmtool/tests/helper.py',
            'tools/llmtool/tests/test_.py',
            'tools/llmtool/tests/test_alpha.py.bak',
            'tools/llmtool/tests/test_alpha.py\n',
        ):
            with self.subTest(rejected=rejected):
                self.assertIsNone(store.failing_test_module(rejected))

    def test_store_keeps_narrower_module_name_rule_than_layout(self):
        layout = default_layout()
        upper_path = 'tools/llmtool/tests/test_Upper.py'
        overlong_stem = 'test_' + 'a' * 81
        overlong_path = f'tools/llmtool/tests/{overlong_stem}.py'

        self.assertEqual(
            layout.module_name_for(upper_path, kind='unittest'),
            'test_Upper',
        )
        self.assertIsNone(store.failing_test_module(upper_path))

        self.assertEqual(
            layout.module_name_for(overlong_path, kind='unittest'),
            overlong_stem,
        )
        self.assertIsNone(store.failing_test_module(overlong_path))

    def test_other_layout_folder_changes_recognised_path(self):
        other = TestLayout(
            search_dirs=('pkg/unit_tests', 'scripts'),
            unittest_dirs=('pkg/unit_tests',),
            unittest_discovery_root='pkg/unit_tests',
            unittest_discovery_cwd='.',
        )
        self.assertEqual(
            store.failing_test_module('pkg/unit_tests/test_beta.py', layout=other),
            'test_beta',
        )
        self.assertIsNone(
            store.failing_test_module('tools/llmtool/tests/test_alpha.py', layout=other)
        )
        self.assertIsNone(
            store.failing_test_module('pkg/unit_tests/test_Upper.py', layout=other)
        )
        with mock.patch.object(test_layout, 'default_layout', return_value=other):
            self.assertEqual(
                store.failing_test_module('pkg/unit_tests/test_beta.py'),
                'test_beta',
            )
            self.assertIsNone(
                store.failing_test_module('tools/llmtool/tests/test_alpha.py')
            )

    def test_dotted_test_id_unchanged(self):
        self.assertEqual(
            store.failing_test_module('tests.test_mod.Case.test_x'),
            'test_mod',
        )
        self.assertEqual(store.failing_test_module('test_mod'), 'test_mod')
        self.assertIsNone(store.failing_test_module('__main__.Case.test_y'))
        self.assertIsNone(store.failing_test_module('test_Upper.Case.test_x'))


if __name__ == '__main__':
    unittest.main()

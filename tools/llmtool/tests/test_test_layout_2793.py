"""#2793 piece 1: project test layout pin (llmtool.test_layout)."""
import re
import unittest

from llmtool.test_layout import TestLayout, TestLayoutError, default_layout
from llmtool.test_profile import TestProfile, default_profile


class DefaultLayoutTests(unittest.TestCase):
    def setUp(self):
        self.layout = default_layout()

    def test_default_folders_match_repository_literals(self):
        self.assertEqual(
            self.layout.search_dirs, ('tools/llmtool/tests', 'scripts')
        )
        self.assertEqual(self.layout.unittest_dirs, ('tools/llmtool/tests',))

    def test_default_discovery_start_matches_repository_literals(self):
        self.assertEqual(
            self.layout.unittest_discovery_root, 'tools/llmtool/tests'
        )
        self.assertEqual(self.layout.unittest_discovery_cwd, '.')
        self.assertEqual(
            self.layout.unittest_discovery(), ('tools/llmtool/tests', '.')
        )

    def test_candidate_paths_in_order(self):
        self.assertEqual(
            self.layout.candidate_paths('test_alpha'),
            ('tools/llmtool/tests/test_alpha.py', 'scripts/test_alpha.py'),
        )
        self.assertEqual(
            self.layout.candidate_paths('test_alpha', kind='unittest'),
            ('tools/llmtool/tests/test_alpha.py',),
        )
        self.assertEqual(
            self.layout.candidate_paths('test_alpha', kind='script'),
            ('scripts/test_alpha.py',),
        )

    def test_candidate_paths_rejects_invalid_module_names(self):
        for bad in ('', 'alpha', 'test_alpha.py', '../test_alpha', 'a/test_b'):
            with self.subTest(bad=bad):
                self.assertEqual(self.layout.candidate_paths(bad), ())

    def test_module_name_for_paths_in_and_out_of_layout(self):
        self.assertEqual(
            self.layout.module_name_for('tools/llmtool/tests/test_alpha.py'),
            'test_alpha',
        )
        self.assertEqual(
            self.layout.module_name_for(
                'tools/llmtool/tests/test_alpha.py', kind='unittest'
            ),
            'test_alpha',
        )
        self.assertIsNone(
            self.layout.module_name_for(
                'tools/llmtool/tests/test_alpha.py', kind='script'
            )
        )
        self.assertEqual(
            self.layout.module_name_for('scripts/test_beta.py'), 'test_beta'
        )
        self.assertEqual(
            self.layout.module_name_for('scripts/test_beta.py', kind='script'),
            'test_beta',
        )
        self.assertIsNone(
            self.layout.module_name_for(
                'scripts/test_beta.py', kind='unittest'
            )
        )
        for outside in (
            'tests/test_alpha.py',
            'tools/llmtool/tests/tui_pty_driver.py',
            'tools/llmtool/tests/sub/test_alpha.py',
            'tools/llmtool/tests/test_alpha.py.bak',
            'other/test_alpha.py',
        ):
            with self.subTest(outside=outside):
                self.assertIsNone(self.layout.module_name_for(outside))

    def test_default_layout_passes_check_against_default_profile(self):
        self.layout.validate_profile(default_profile())


class ImmutabilityAndEqualityTests(unittest.TestCase):
    def setUp(self):
        self.layout = default_layout()

    def test_post_construction_change_is_refused(self):
        for attr in (
            'search_dirs',
            'unittest_dirs',
            'unittest_discovery_root',
            'unittest_discovery_cwd',
            '_search_dirs',
            '_key',
        ):
            with self.subTest(attr=attr):
                with self.assertRaises(AttributeError):
                    setattr(self.layout, attr, ())
                with self.assertRaises(AttributeError):
                    delattr(self.layout, attr)

    def test_equality_and_hash(self):
        copy = TestLayout(
            search_dirs=('tools/llmtool/tests', 'scripts'),
            unittest_dirs=('tools/llmtool/tests',),
            unittest_discovery_root='tools/llmtool/tests',
            unittest_discovery_cwd='.',
        )
        self.assertEqual(self.layout, copy)
        self.assertEqual(hash(self.layout), hash(copy))
        swapped = TestLayout(
            search_dirs=('scripts', 'tools/llmtool/tests'),
            unittest_dirs=('tools/llmtool/tests',),
            unittest_discovery_root='tools/llmtool/tests',
            unittest_discovery_cwd='.',
        )
        self.assertNotEqual(self.layout, swapped)


class BadFolderRefusalTests(unittest.TestCase):
    def _assert_refused(self, fn, sample=None):
        with self.assertRaises(TestLayoutError) as caught:
            fn()
        error = caught.exception
        self.assertEqual(error.CODE, 'TEST_LAYOUT_INVALID')
        self.assertEqual(str(error), 'TEST_LAYOUT_INVALID')
        if sample is not None:
            self.assertNotIn(sample, str(error))

    def test_bad_folders_are_refused_without_echoing_input(self):
        bad_folders = (
            '',
            '/',
            '/tools/tests',
            'tools/tests/',
            'tools//tests',
            '.',
            './tests',
            'tools/./tests',
            '..',
            '../tests',
            'tools/../tests',
            'tools\\tests',
        )
        for bad in bad_folders:
            with self.subTest(bad=bad):
                self._assert_refused(
                    lambda b=bad: TestLayout((b,), (b,), b),
                    sample=bad if bad else None,
                )
        self._assert_refused(lambda: TestLayout((None,), ('a',), 'a'))
        self._assert_refused(
            lambda: TestLayout(('tools/tests',), ('tools/tests',), 'tools/tests', '..'),
            sample='..',
        )
        self._assert_refused(
            lambda: TestLayout(('tools/tests',), ('tools/tests',), 'tools/tests', '/tmp'),
            sample='/tmp',
        )

    def test_inconsistent_folder_sets_are_refused(self):
        self._assert_refused(lambda: TestLayout((), ('a',), 'a'))
        self._assert_refused(lambda: TestLayout(('a',), (), 'a'))
        self._assert_refused(lambda: TestLayout(('a', 'a'), ('a',), 'a'))
        self._assert_refused(lambda: TestLayout(('a',), ('b',), 'b'))
        self._assert_refused(lambda: TestLayout(('a', 'b'), ('a',), 'b'))


class ProfileAgreementTests(unittest.TestCase):
    def _assert_disagrees(self, layout, profile):
        with self.assertRaises(TestLayoutError) as caught:
            layout.validate_profile(profile)
        error = caught.exception
        self.assertEqual(error.CODE, 'TEST_LAYOUT_INVALID')
        self.assertEqual(str(error), 'TEST_LAYOUT_INVALID')

    def test_layout_disagreeing_with_profile_is_refused(self):
        layout = default_layout()
        # Unittest folder mapped to script in profile.
        wrong_unittest = TestProfile((
            (re.compile(r'tools/llmtool/tests/test_[A-Za-z0-9_]+\.py\Z'), 'script'),
            (re.compile(r'scripts/test_[A-Za-z0-9_]+\.py\Z'), 'script'),
        ))
        self._assert_disagrees(layout, wrong_unittest)

        # Script folder mapped to unittest in profile.
        wrong_script = TestProfile((
            (re.compile(r'tools/llmtool/tests/test_[A-Za-z0-9_]+\.py\Z'), 'unittest'),
            (re.compile(r'scripts/test_[A-Za-z0-9_]+\.py\Z'), 'unittest'),
        ))
        self._assert_disagrees(layout, wrong_script)

        # Folder in layout missing from profile.
        missing_dir = TestProfile((
            (re.compile(r'tools/llmtool/tests/test_[A-Za-z0-9_]+\.py\Z'), 'unittest'),
        ))
        self._assert_disagrees(layout, missing_dir)

        # Non-TestProfile input.
        self._assert_disagrees(layout, 'not-a-profile')


if __name__ == '__main__':
    unittest.main()

"""Unit tests for llmtool.resource_locator using synthetic directories and files."""

import os
from pathlib import Path
import tempfile
import unittest

from llmtool import resource_locator
from llmtool.errors import LLMToolError


class ResourceLocatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.first_dir = self.root / 'source_scripts'
        self.second_dir = self.root / 'package_scripts'
        self.first_dir.mkdir()
        self.second_dir.mkdir()

    def test_returns_first_regular_file_when_present_in_first_dir(self):
        target = self.first_dir / 'helper.py'
        target.write_text('print("synthetic")\n', encoding='utf-8')

        resolved = resource_locator.locate_resource(
            'helper.py',
            [self.first_dir, self.second_dir],
            'SYNTHETIC_MISSING',
        )
        self.assertEqual(resolved, target)

    def test_falls_back_to_later_candidate_dir_when_earlier_is_absent_or_empty(self):
        missing_dir = self.root / 'absent_dir'
        target = self.second_dir / 'helper.py'
        target.write_text('print("fallback")\n', encoding='utf-8')

        resolved = resource_locator.locate_resource(
            'helper.py',
            [missing_dir, self.first_dir, self.second_dir],
            'SYNTHETIC_MISSING',
        )
        self.assertEqual(resolved, target)

    def test_identical_copies_in_multiple_dirs_return_first(self):
        first = self.first_dir / 'helper.py'
        second = self.second_dir / 'helper.py'
        content = 'VALUE = 1\n'
        first.write_text(content, encoding='utf-8')
        second.write_text(content, encoding='utf-8')

        resolved = resource_locator.locate_resource(
            'helper.py',
            [self.first_dir, self.second_dir],
            'SYNTHETIC_MISSING',
        )
        self.assertEqual(resolved, first)

    def test_duplicate_candidate_dirs_do_not_trigger_ambiguity(self):
        target = self.first_dir / 'helper.py'
        target.write_text('VALUE = 1\n', encoding='utf-8')

        resolved = resource_locator.locate_resource(
            'helper.py',
            [self.first_dir, str(self.first_dir)],
            'SYNTHETIC_MISSING',
        )
        self.assertEqual(resolved, target)

    def test_differing_copies_refuse_with_ambiguity_code(self):
        (self.first_dir / 'helper.py').write_text('VALUE = 1\n', encoding='utf-8')
        (self.second_dir / 'helper.py').write_text('VALUE = 2\n', encoding='utf-8')

        with self.assertRaises(resource_locator.ResourceLocatorError) as ctx:
            resource_locator.locate_resource(
                'helper.py',
                [self.first_dir, self.second_dir],
                'SYNTHETIC_MISSING',
            )
        self.assertIsInstance(ctx.exception, LLMToolError)
        self.assertEqual(ctx.exception.code, resource_locator.AMBIGUOUS_RESOURCE_CODE)

    def test_missing_file_refuses_with_caller_supplied_code(self):
        with self.assertRaises(resource_locator.ResourceLocatorError) as ctx:
            resource_locator.locate_resource(
                'absent.py',
                [self.first_dir, self.second_dir],
                'CALLER_SPECIFIC_MISSING',
            )
        self.assertIsInstance(ctx.exception, LLMToolError)
        self.assertEqual(ctx.exception.code, 'CALLER_SPECIFIC_MISSING')

    def test_symlink_candidate_file_is_refused(self):
        real_file = self.root / 'outside.py'
        real_file.write_text('VALUE = 1\n', encoding='utf-8')
        symlink_file = self.first_dir / 'helper.py'
        symlink_file.symlink_to(real_file)

        with self.assertRaises(resource_locator.ResourceLocatorError) as ctx:
            resource_locator.locate_resource(
                'helper.py',
                [self.first_dir, self.second_dir],
                'CALLER_MISSING',
            )
        self.assertEqual(ctx.exception.code, 'CALLER_MISSING')

    def test_symlink_candidate_directory_is_refused(self):
        real_target = self.second_dir / 'helper.py'
        real_target.write_text('VALUE = 1\n', encoding='utf-8')
        link_dir = self.root / 'linked_scripts'
        link_dir.symlink_to(self.second_dir)

        with self.assertRaises(resource_locator.ResourceLocatorError) as ctx:
            resource_locator.locate_resource(
                'helper.py',
                [link_dir],
                'CALLER_MISSING',
            )
        self.assertEqual(ctx.exception.code, 'CALLER_MISSING')

    def test_directory_with_resource_name_is_refused(self):
        (self.first_dir / 'helper.py').mkdir()

        with self.assertRaises(resource_locator.ResourceLocatorError) as ctx:
            resource_locator.locate_resource(
                'helper.py',
                [self.first_dir],
                'CALLER_MISSING',
            )
        self.assertEqual(ctx.exception.code, 'CALLER_MISSING')

    def test_hard_linked_regular_file_is_accepted(self):
        original = self.root / 'original.py'
        original.write_text('VALUE = 1\n', encoding='utf-8')
        hardlink = self.first_dir / 'helper.py'
        os.link(original, hardlink)

        resolved = resource_locator.locate_resource(
            'helper.py',
            [self.first_dir],
            'CALLER_MISSING',
        )
        self.assertEqual(resolved, hardlink)

    def test_oversize_file_is_refused(self):
        oversize = self.first_dir / 'helper.py'
        oversize.write_text('x' * 64, encoding='utf-8')

        with self.assertRaises(resource_locator.ResourceLocatorError) as ctx:
            resource_locator.locate_resource(
                'helper.py',
                [self.first_dir],
                'CALLER_MISSING',
                max_bytes=32,
            )
        self.assertEqual(ctx.exception.code, 'CALLER_MISSING')

    def test_invalid_resource_names_are_refused(self):
        for bad_name in ('', '.', '..', 'a/b.py', 'a\\b.py', 'bad\x00.py'):
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(resource_locator.ResourceLocatorError) as ctx:
                    resource_locator.locate_resource(
                        bad_name,
                        [self.first_dir],
                        'CALLER_MISSING',
                    )
                self.assertEqual(ctx.exception.code, 'CALLER_MISSING')

    def test_script_candidate_dirs_orders_source_layout_before_package_data(self):
        module_file = self.root / 'pkg_root' / 'pkg' / 'module.py'
        dirs = resource_locator.script_candidate_dirs(module_file)
        self.assertEqual(
            dirs,
            (
                self.root / 'pkg_root' / 'scripts',
                self.root / 'pkg_root' / 'pkg' / 'scripts',
            ),
        )

    def test_empty_candidate_dirs_refuses_with_missing_code(self):
        with self.assertRaises(resource_locator.ResourceLocatorError) as ctx:
            resource_locator.locate_resource('helper.py', (), 'CALLER_EMPTY')
        self.assertEqual(ctx.exception.code, 'CALLER_EMPTY')

    def test_custom_ambiguous_code_is_used_when_copies_differ(self):
        (self.first_dir / 'helper.py').write_text('VALUE = 1\n', encoding='utf-8')
        (self.second_dir / 'helper.py').write_text('VALUE = 2\n', encoding='utf-8')

        with self.assertRaises(resource_locator.ResourceLocatorError) as ctx:
            resource_locator.locate_resource(
                'helper.py',
                [self.first_dir, self.second_dir],
                'SYNTHETIC_MISSING',
                ambiguous_code='CUSTOM_AMBIGUOUS',
            )
        self.assertEqual(ctx.exception.code, 'CUSTOM_AMBIGUOUS')

    def test_string_candidate_dirs_raises_value_error(self):
        with self.assertRaises(ValueError):
            resource_locator.locate_resource('helper.py', str(self.first_dir), 'CALLER_MISSING')

    def test_symlink_in_later_candidate_dir_after_valid_first_is_refused(self):
        (self.first_dir / 'helper.py').write_text('VALUE = 1\n', encoding='utf-8')
        outside = self.root / 'outside.py'
        outside.write_text('VALUE = 1\n', encoding='utf-8')
        (self.second_dir / 'helper.py').symlink_to(outside)

        with self.assertRaises(resource_locator.ResourceLocatorError) as ctx:
            resource_locator.locate_resource(
                'helper.py',
                [self.first_dir, self.second_dir],
                'CALLER_MISSING',
            )
        self.assertEqual(ctx.exception.code, 'CALLER_MISSING')

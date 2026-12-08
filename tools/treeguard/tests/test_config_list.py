"""Tests for ``treeguard.config_list`` (issue #2787 G1).

Found by standard unittest discovery of this directory.  The tests
start no process and write nothing.
"""

import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PACKAGE_PARENT = os.path.dirname(_HERE)  # the directory holding treeguard/
if _PACKAGE_PARENT not in sys.path:
    sys.path.insert(0, _PACKAGE_PARENT)

from treeguard import config_list


class ParseConfigListTests(unittest.TestCase):
    """``parse_config_list`` turns ``git config --list -z`` text into
    the ``(key, value)`` pair list ``repo_support`` consumes."""

    def test_well_formed_text_gives_pairs_in_input_order(self):
        text = ('core.bare\nfalse\0'
                'remote.origin.promisor\ntrue\0'
                'filter.lfs.process\ntrue\0')
        self.assertEqual(
            config_list.parse_config_list(text),
            [('core.bare', 'false'),
             ('remote.origin.promisor', 'true'),
             ('filter.lfs.process', 'true')])

    def test_value_containing_newlines_is_kept_whole(self):
        text = 'filter.lfs.smudge\nsmudge one\nsmudge two\0'
        self.assertEqual(
            config_list.parse_config_list(text),
            [('filter.lfs.smudge', 'smudge one\nsmudge two')])

    def test_key_without_value_gives_empty_string(self):
        text = 'extensions.partialclone\norigin\0core.bare\0'
        self.assertEqual(
            config_list.parse_config_list(text),
            [('extensions.partialclone', 'origin'), ('core.bare', '')])

    def test_empty_text_gives_empty_list(self):
        self.assertEqual(config_list.parse_config_list(''), [])

    def test_non_string_input_gives_none(self):
        for bad in (None, 0, 'core.bare'.encode('utf-8'), ['core.bare'],
                    {'core.bare': ''}, ()):
            with self.subTest(bad=bad):
                self.assertIsNone(config_list.parse_config_list(bad))

    def test_entry_with_empty_key_gives_none(self):
        for bad in ('\nvalue\0',  # key before the first newline is empty
                    '\0',         # a single empty entry
                    '\n\0',       # an entry of a lone newline
                    'a\n1\0\0b\n2\0'):  # empty entry between two NULs
            with self.subTest(bad=bad):
                self.assertIsNone(config_list.parse_config_list(bad))

    def test_text_without_final_nul_gives_none(self):
        for bad in ('core.bare', 'core.bare\n1', 'a\n1\0b'):
            with self.subTest(bad=bad):
                self.assertIsNone(config_list.parse_config_list(bad))

    def test_never_raises(self):
        # Every documented input shape runs without raising.
        for bad in (None, 0, b'x\0', ['core.bare'], object(), '',
                    '\nvalue\0', 'core.bare', 'core.bare\n1'):
            config_list.parse_config_list(bad)

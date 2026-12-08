"""#3833: a sensitive keyword assigned a call, name or attribute is not refused.

These are screen-tool tests (Owner #763 A point 3). Every value here is
synthetic, assembled from fragments or plain identifiers, and labelled; no
value is or resembles a real credential. The shared capture parser keeps its
own source gate; these tests pin the emitted-output screen the Task store and
the Developer diff route both use.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool.developer_diff_screen import developer_diff_sensitive
from llmtool.test_output_excerpts import _emitted_sensitive

# synthetic-fixture: screen-tool test
_SYNTHETIC = 'SYN' + 'THETIC_' + 'VALUE'


def _line(keyword, value):
    return keyword + ' = ' + value


def _diff(added):
    return (
        'diff --git a/sample.py b/sample.py\n'
        '--- a/sample.py\n'
        '+++ b/sample.py\n'
        '@@ -1 +1 @@\n'
        '-old\n'
        '+' + added + '\n'
    )


def _patch_paths(_value):
    return {'sample.py': 'modified'}


class KeywordAssignCallValueTests(unittest.TestCase):
    def test_call_name_and_attribute_values_are_not_refused(self):
        # synthetic-fixture: screen-tool test
        cases = (
            ('token', 'compute_value()'),
            ('password', 'stored_value'),
            ('api_key', 'settings.value'),
        )
        for keyword, value in cases:
            with self.subTest(keyword=keyword):
                line = _line(keyword, value)
                self.assertFalse(_emitted_sensitive(line), line)

    def test_literal_values_are_still_refused(self):
        # synthetic-fixture: screen-tool test
        cases = (
            ('token', '"' + _SYNTHETIC + '"'),
            ('password', '0'),
            ('api_key', '[1, 2]'),
            ('secret', 'compute_value("' + _SYNTHETIC + '")'),
        )
        for keyword, value in cases:
            with self.subTest(keyword=keyword):
                line = _line(keyword, value)
                self.assertTrue(_emitted_sensitive(line), line)

    def test_developer_route_screen_agrees_on_the_same_values(self):
        # synthetic-fixture: screen-tool test
        cases = (
            ('token', 'compute_value()', False),
            ('password', 'stored_value', False),
            ('api_key', 'settings.value', False),
            ('token', '"' + _SYNTHETIC + '"', True),
            ('password', '0', True),
        )
        for keyword, value, sensitive in cases:
            with self.subTest(keyword=keyword, sensitive=sensitive):
                added = _line(keyword, value)
                self.assertIs(_emitted_sensitive(added), sensitive)
                self.assertIs(
                    developer_diff_sensitive(_diff(added), added, _patch_paths),
                    sensitive)


if __name__ == '__main__':
    unittest.main()

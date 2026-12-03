"""#3210: check_import_names reports names taken from a module that renamed them.

Synthetic source texts only: no repository file is read, no Git, file
system, subprocess or network access. Covers the rename case in both
reference forms (``from m import n`` and ``m.n``), a relative import, every
conservative case (submodule in the map, target outside the map, target
does not parse, star import in the target, module-level ``getattr`` hook)
and the empty map, plus deterministic output order and read-only inputs.
"""

import unittest

from llmtool.import_name_check import check_import_names


def _rename_case_files():
    """A module renamed ``old_name`` to ``new_name``; importers use the old name."""
    target = (
        '"""Module that renamed old_name to new_name."""\n'
        '\n'
        '\n'
        'def new_name():\n'
        '    return 1\n'
    )
    from_importer = (
        '"""Uses the from-module-import-name form."""\n'
        'from llmtool.target import old_name\n'
        '\n'
        'x = old_name()\n'
    )
    attr_importer = (
        '"""Uses the module-attribute form."""\n'
        'import llmtool.target\n'
        '\n'
        'y = llmtool.target.old_name()\n'
    )
    return {
        'tools/llmtool/llmtool/target.py': target,
        'tools/llmtool/llmtool/from_importer.py': from_importer,
        'tools/llmtool/llmtool/attr_importer.py': attr_importer,
    }


class RenameCaseTest(unittest.TestCase):
    def test_from_module_import_name_form_is_reported(self):
        files = _rename_case_files()
        result = check_import_names(files)
        self.assertIn(
            ('tools/llmtool/llmtool/from_importer.py', 'llmtool.target',
             'old_name'),
            result['findings'])

    def test_module_attribute_form_is_reported(self):
        files = _rename_case_files()
        result = check_import_names(files)
        self.assertIn(
            ('tools/llmtool/llmtool/attr_importer.py', 'llmtool.target',
             'old_name'),
            result['findings'])

    def test_rename_case_reports_exactly_the_two_findings(self):
        result = check_import_names(_rename_case_files())
        self.assertEqual(result['unparsable'], [])
        self.assertEqual(result['findings'], [
            ('tools/llmtool/llmtool/attr_importer.py', 'llmtool.target',
             'old_name'),
            ('tools/llmtool/llmtool/from_importer.py', 'llmtool.target',
             'old_name'),
        ])

    def test_a_name_the_module_still_defines_is_not_reported(self):
        files = _rename_case_files()
        files['tools/llmtool/llmtool/good_importer.py'] = (
            'from llmtool.target import new_name\n\ny = new_name()\n')
        result = check_import_names(files)
        self.assertFalse(any(
            ref[0].endswith('good_importer.py') for ref in result['findings']))


class RelativeImportTest(unittest.TestCase):
    def test_relative_import_uses_the_resolving_module(self):
        # ``target`` renamed ``helper`` to ``helper_renamed``; the importer
        # still takes the old name through a level-1 relative import, which
        # resolves against the importer's package (``llmtool.pkg``).
        files = {
            'tools/llmtool/llmtool/pkg/__init__.py': '',
            'tools/llmtool/llmtool/pkg/target.py':
                'def helper_renamed():\n    return 2\n',
            'tools/llmtool/llmtool/pkg/uses_old.py':
                'from .target import helper\n\nx = helper()\n',
        }
        result = check_import_names(files)
        self.assertEqual(result['unparsable'], [])
        self.assertEqual(result['findings'], [
            ('tools/llmtool/llmtool/pkg/uses_old.py',
             'llmtool.pkg.target', 'helper')])


class ConservativeCasesTest(unittest.TestCase):
    def _target(self, extra=''):
        return 'def kept():\n    return 1\n\n' + extra

    def _importer(self):
        return 'from llmtool.target import gone\n\nx = gone()\n'

    def test_name_that_is_a_submodule_present_in_the_map_is_not_reported(self):
        files = {
            'tools/llmtool/llmtool/target.py': self._target(),
            'tools/llmtool/llmtool/target/gone.py': 'VALUE = 1\n',
            'tools/llmtool/llmtool/uses_submodule.py': self._importer(),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_target_outside_the_map_is_not_reported(self):
        files = {
            # llmtool/foreign.py is intentionally not in the map.
            'tools/llmtool/llmtool/uses_foreign.py':
                'from llmtool.foreign import missing\n\nx = missing()\n',
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_target_that_does_not_parse_is_not_reported(self):
        files = {
            'tools/llmtool/llmtool/target.py':
                'def broken(:\n    return 1\n',
            'tools/llmtool/llmtool/uses_broken.py': self._importer(),
        }
        result = check_import_names(files)
        self.assertEqual(result['findings'], [])
        self.assertEqual(result['unparsable'],
                         ['tools/llmtool/llmtool/target.py'])

    def test_target_with_a_star_import_is_not_reported(self):
        files = {
            'tools/llmtool/llmtool/star_source.py': 'anything = 1\n',
            'tools/llmtool/llmtool/target.py':
                'from llmtool.star_source import *\n',
            'tools/llmtool/llmtool/uses_star_target.py': self._importer(),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_target_with_a_module_level_getattr_hook_is_not_reported(self):
        files = {
            'tools/llmtool/llmtool/target.py':
                ('def _lookup(name):\n'
                 '    return None\n\n'
                 'def __getattr__(name):\n'
                 '    return _lookup(name)\n'),
            'tools/llmtool/llmtool/uses_hook_target.py': self._importer(),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_getattr_hook_only_inside_a_function_is_not_a_hook(self):
        files = {
            'tools/llmtool/llmtool/target.py':
                ('def wrapper():\n'
                 '    return getattr(obj, "gone")\n'),
            'tools/llmtool/llmtool/uses_non_hook_target.py': self._importer(),
        }
        result = check_import_names(files)
        self.assertEqual(result['findings'], [
            ('tools/llmtool/llmtool/uses_non_hook_target.py',
             'llmtool.target', 'gone')])

    def test_module_level_getattr_call_suppresses(self):
        files = {
            'tools/llmtool/llmtool/target.py':
                ('fallback = {}\n'
                 'resolved = getattr(fallback, "gone")\n'),
            'tools/llmtool/llmtool/uses_call_target.py': self._importer(),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_imported_module_level_getattr_hook_suppresses(self):
        files = {
            'tools/llmtool/llmtool/hook_provider.py':
                'def __getattr__(name):\n    return name\n',
            'tools/llmtool/llmtool/target.py':
                'from llmtool.hook_provider import __getattr__\n',
            'tools/llmtool/llmtool/uses_imported_hook.py': self._importer(),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_aliased_imported_getattr_hook_suppresses(self):
        files = {
            'tools/llmtool/llmtool/hook_provider.py':
                'def lookup(name):\n    return name\n',
            'tools/llmtool/llmtool/target.py':
                'from llmtool.hook_provider import lookup as __getattr__\n',
            'tools/llmtool/llmtool/uses_aliased_hook.py': self._importer(),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_named_expr_getattr_hook_suppresses(self):
        files = {
            'tools/llmtool/llmtool/target.py':
                '(__getattr__ := lambda name: name)\n',
            'tools/llmtool/llmtool/uses_walrus_hook.py': self._importer(),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_named_expr_getattr_only_inside_function_is_not_a_hook(self):
        files = {
            'tools/llmtool/llmtool/target.py':
                ('def wrapper():\n'
                 '    return (__getattr__ := lambda name: name)\n'),
            'tools/llmtool/llmtool/uses_non_hook_walrus.py': self._importer(),
        }
        self.assertEqual(check_import_names(files)['findings'], [
            ('tools/llmtool/llmtool/uses_non_hook_walrus.py',
             'llmtool.target', 'gone'),
        ])


class ShadowedAliasTest(unittest.TestCase):
    def test_rebound_module_alias_attribute_read_is_not_reported(self):
        files = {
            'tools/llmtool/llmtool/target.py': 'def kept():\n    return 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n\n'
                'class LocalObj:\n'
                '    local_only = 1\n\n'
                't = LocalObj()\n'
                'x = t.local_only\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_shadowed_parameter_does_not_suppress_unshadowed_read(self):
        files = {
            'tools/llmtool/llmtool/target.py': 'def kept():\n    return 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n\n'
                'def f(t):\n'
                '    return t.local_only\n\n'
                'def g():\n'
                '    return t.gone\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [
            ('tools/llmtool/llmtool/importer.py', 'llmtool.target', 'gone'),
        ])

    def test_rebound_alias_still_reports_direct_from_import(self):
        files = {
            'tools/llmtool/llmtool/target.py': 'def kept():\n    return 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'from llmtool.target import gone\n'
                'import llmtool.target as t\n\n'
                't = object()\n'
                'x = t.local_only\n'
                'y = gone\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [
            ('tools/llmtool/llmtool/importer.py', 'llmtool.target', 'gone'),
        ])

    def test_unshadowed_read_on_other_alias_does_not_unfilter_shadowed_read(
            self):
        files = {
            'tools/llmtool/llmtool/target.py': 'def kept():\n    return 1\n',
            'tools/llmtool/llmtool/other.py': 'local_only = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n'
                'import llmtool.other as u\n\n'
                'def f(t):\n'
                '    return t.local_only\n\n'
                'x = u.local_only\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_unshadowed_read_on_other_alias_still_reports_its_own_missing(
            self):
        files = {
            'tools/llmtool/llmtool/target.py': 'def kept():\n    return 1\n',
            'tools/llmtool/llmtool/other.py': 'def other_kept():\n    return 2\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n'
                'import llmtool.other as u\n\n'
                'def f(t):\n'
                '    return t.local_only\n\n'
                'x = u.local_only\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [
            ('tools/llmtool/llmtool/importer.py', 'llmtool.other',
             'local_only'),
        ])

    def test_import_rebind_suppresses_read_on_original_module(self):
        files = {
            'tools/llmtool/llmtool/target.py': 'def kept():\n    return 1\n',
            'tools/llmtool/llmtool/replacement.py': 'local_only = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n'
                'import llmtool.replacement as t\n'
                'x = t.local_only\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_from_import_rebind_suppresses_read_on_original_module(self):
        files = {
            'tools/llmtool/llmtool/target.py': 'def kept():\n    return 1\n',
            'tools/llmtool/llmtool/replacement.py': 'local_only = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n'
                'from llmtool import replacement as t\n'
                'x = t.local_only\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_conditional_import_rebind_suppresses_ambiguous_read(self):
        files = {
            'tools/llmtool/llmtool/target.py': 'def kept():\n    return 1\n',
            'tools/llmtool/llmtool/replacement.py': 'local_only = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n'
                'if True:\n'
                '    import llmtool.replacement as t\n'
                'x = t.local_only\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [])

    def test_function_scoped_import_rebind_does_not_suppress_module_read(
            self):
        files = {
            'tools/llmtool/llmtool/target.py': 'def kept():\n    return 1\n',
            'tools/llmtool/llmtool/replacement.py': 'local_only = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n\n'
                'def f():\n'
                '    import llmtool.replacement as t\n'
                '    return t.local_only\n\n'
                'def g():\n'
                '    return t.gone\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [
            ('tools/llmtool/llmtool/importer.py', 'llmtool.target', 'gone'),
        ])

    def test_same_top_level_package_imports_still_report_missing(self):
        files = {
            'tools/llmtool/llmtool/target.py': 'def kept():\n    return 1\n',
            'tools/llmtool/llmtool/replacement.py': 'local_only = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target\n'
                'import llmtool.replacement\n'
                'x = llmtool.target.gone\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [
            ('tools/llmtool/llmtool/importer.py', 'llmtool.target', 'gone'),
        ])

    def test_read_before_later_assignment_is_reported(self):
        files = {
            'tools/llmtool/llmtool/target.py': 'kept = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n'
                'x = t.gone\n'
                't = object()\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [
            ('tools/llmtool/llmtool/importer.py', 'llmtool.target', 'gone'),
        ])

    def test_read_on_reassignment_rhs_is_reported(self):
        files = {
            'tools/llmtool/llmtool/target.py': 'kept = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n'
                't = t.gone\n'
                'y = t.local_only\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [
            ('tools/llmtool/llmtool/importer.py', 'llmtool.target', 'gone'),
        ])

    def test_reimport_after_reassignment_restores_attribution(self):
        files = {
            'tools/llmtool/llmtool/target.py': 'kept = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n'
                't = object()\n'
                'x = t.local_only\n'
                'import llmtool.target as t\n'
                'y = t.also_gone\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [
            ('tools/llmtool/llmtool/importer.py', 'llmtool.target',
             'also_gone'),
        ])

    def test_conditional_reassignment_preserves_earlier_read_and_suppresses_after(
            self):
        files = {
            'tools/llmtool/llmtool/target.py': 'kept = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n'
                'x = t.gone\n'
                'if True:\n'
                '    t = object()\n'
                'y = t.local_only\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [
            ('tools/llmtool/llmtool/importer.py', 'llmtool.target', 'gone'),
        ])

    def test_deferred_function_read_suppressed_when_module_alias_reassigned_later(
            self):
        files = {
            'tools/llmtool/llmtool/target.py': 'kept = 1\n',
            'tools/llmtool/llmtool/importer.py': (
                'import llmtool.target as t\n\n'
                'def f():\n'
                '    return t.local_only\n\n'
                'class LocalObj:\n'
                '    local_only = 1\n\n'
                't = LocalObj()\n'
            ),
        }
        self.assertEqual(check_import_names(files)['findings'], [])


class UnparsableImporterTest(unittest.TestCase):
    def test_unparsable_importer_is_listed_not_reported(self):
        target = 'def helper():\n    return 1\n'
        files = {
            'tools/llmtool/llmtool/target.py': target,
            'tools/llmtool/llmtool/broken_importer.py':
                'from llmtool.target import helper (oops\n',
        }
        result = check_import_names(files)
        self.assertEqual(result['unparsable'],
                         ['tools/llmtool/llmtool/broken_importer.py'])
        self.assertEqual(result['findings'], [])


class EmptyAndOrderingTest(unittest.TestCase):
    def test_empty_map_reports_nothing(self):
        self.assertEqual(check_import_names({}),
                         {'findings': [], 'unparsable': []})

    def test_non_dict_input_is_treated_as_empty(self):
        self.assertEqual(check_import_names(None),
                         {'findings': [], 'unparsable': []})

    def test_findings_order_is_deterministic(self):
        target = ('def a():\n    pass\n'
                  'def b():\n    pass\n')
        importer = (
            'import llmtool.target\n'
            'from llmtool.target import zz_missing, aa_missing\n'
            '\n'
            'llmtool.target.mm_missing\n'
        )
        files = {
            'tools/llmtool/llmtool/b_importer.py': importer,
            'tools/llmtool/llmtool/target.py': target,
            'tools/llmtool/llmtool/a_importer.py': importer,
        }
        first = check_import_names(files)['findings']
        second = check_import_names(files)['findings']
        self.assertEqual(first, second)
        self.assertEqual(first, [
            ('tools/llmtool/llmtool/a_importer.py', 'llmtool.target',
             'aa_missing'),
            ('tools/llmtool/llmtool/a_importer.py', 'llmtool.target',
             'mm_missing'),
            ('tools/llmtool/llmtool/a_importer.py', 'llmtool.target',
             'zz_missing'),
            ('tools/llmtool/llmtool/b_importer.py', 'llmtool.target',
             'aa_missing'),
            ('tools/llmtool/llmtool/b_importer.py', 'llmtool.target',
             'mm_missing'),
            ('tools/llmtool/llmtool/b_importer.py', 'llmtool.target',
             'zz_missing'),
        ])


class ReadOnlyTest(unittest.TestCase):
    def test_inputs_are_not_mutated_and_output_is_fresh(self):
        files = _rename_case_files()
        original = {path: text for path, text in files.items()}
        result = check_import_names(files)
        self.assertEqual(files, original)
        result['findings'].append(('not', 'a', 'finding'))
        result['unparsable'].append('junk')
        self.assertEqual(files, original)
        again = check_import_names(files)
        self.assertNotIn(('not', 'a', 'finding'), again['findings'])


if __name__ == '__main__':
    unittest.main()

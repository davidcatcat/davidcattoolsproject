"""#3210: renamed-helper check over supplied source texts (synthetic texts only, no I/O)."""

from __future__ import annotations

import copy
import unittest

from llmtool import import_name_check as check

P = 'tools/llmtool/'
USER = P + 'llmtool/user.py'
GAMMA = 'llmtool.gamma'
GAMMA_NEW = 'def helper_v2():\n    return 1\n'


def run(user, gamma=GAMMA_NEW, **more):
    """Check a small map; ``user`` is the importer text, ``gamma`` the target module text."""
    files = {P + 'llmtool/__init__.py': '', USER: user}
    if gamma is not None:
        files[P + 'llmtool/gamma.py'] = gamma
    files.update({P + path: text for path, text in more.items()})
    return check.missing_imported_names(files)


def found(user, gamma=GAMMA_NEW, **more):
    return run(user, gamma, **more)['findings']


class RenameCase(unittest.TestCase):
    def test_from_import_of_renamed_name_is_reported(self):
        self.assertEqual(found('from llmtool.gamma import helper\n'),
                         [(USER, GAMMA, 'helper')])

    def test_relative_from_import_is_reported(self):
        self.assertEqual(found('from .gamma import helper\n'), [(USER, GAMMA, 'helper')])

    def test_from_package_import_is_reported(self):
        self.assertEqual(found('from . import helper\n', gamma=None, **{'llmtool/other.py': ''}),
                         [(USER, 'llmtool', 'helper')])

    def test_alias_attribute_form_is_reported(self):
        self.assertEqual(found('import llmtool.gamma as g\nprint(g.helper())\n'),
                         [(USER, GAMMA, 'helper')])

    def test_dotted_attribute_form_is_reported(self):
        self.assertEqual(found('import llmtool.gamma\nllmtool.gamma.helper()\n'),
                         [(USER, GAMMA, 'helper')])

    def test_submodule_alias_attribute_form_is_reported(self):
        self.assertEqual(found('from . import gamma\ngamma.helper()\n'),
                         [(USER, GAMMA, 'helper')])

    def test_read_inside_a_function_is_reported(self):
        self.assertEqual(found('import llmtool.gamma as g\n\ndef run():\n    return g.helper\n'),
                         [(USER, GAMMA, 'helper')])

    def test_defined_name_is_not_reported(self):
        self.assertEqual(found('from llmtool.gamma import helper_v2\n'), [])
        self.assertEqual(found('import llmtool.gamma as g\ng.helper_v2()\n'), [])

    def test_name_defined_by_assignment_or_import_is_not_reported(self):
        gamma = 'import json\nVALUE = 1\nfrom os import path as where\n'
        for name in ('json', 'VALUE', 'where'):
            self.assertEqual(found('from llmtool.gamma import %s\n' % name, gamma), [], name)

    def test_relative_import_from_a_package_module(self):
        files = {P + 'llmtool/pkg/__init__.py': '',
                 P + 'llmtool/pkg/user.py': 'from .gamma import helper\nfrom . import gamma\n',
                 P + 'llmtool/pkg/gamma.py': GAMMA_NEW}
        self.assertEqual(check.missing_imported_names(files)['findings'],
                         [(P + 'llmtool/pkg/user.py', 'llmtool.pkg.gamma', 'helper')])


class RelativeResolution(unittest.TestCase):
    def test_sibling_is_not_matched_to_top_level_module_by_suffix(self):
        # llmtool.pkg.other is outside the map; llmtool.other (which lacks the name) must not match.
        files = {P + 'llmtool/pkg/user.py': 'from .other import helper\n',
                 P + 'llmtool/other.py': 'def helper_v2():\n    pass\n'}
        self.assertEqual(check.missing_imported_names(files)['findings'], [])

    def test_sibling_is_resolved_to_its_own_package(self):
        files = {P + 'llmtool/pkg/user.py': 'from .other import helper\n',
                 P + 'llmtool/other.py': 'def helper():\n    pass\n',
                 P + 'llmtool/pkg/other.py': 'def helper_v2():\n    pass\n'}
        self.assertEqual(check.missing_imported_names(files)['findings'],
                         [(P + 'llmtool/pkg/user.py', 'llmtool.pkg.other', 'helper')])

    def test_sibling_with_name_present_is_clean(self):
        files = {P + 'llmtool/pkg/user.py': 'from .other import helper\n',
                 P + 'llmtool/other.py': 'def helper_v2():\n    pass\n',
                 P + 'llmtool/pkg/other.py': 'def helper():\n    pass\n'}
        self.assertEqual(check.missing_imported_names(files)['findings'], [])

    def test_relative_import_beyond_the_top_is_ignored(self):
        self.assertEqual(found('from ... import helper\n'), [])


class Conservative(unittest.TestCase):
    def test_submodule_name_is_not_reported(self):
        files = {P + 'llmtool/__init__.py': '', USER: 'from llmtool import gamma\nfrom . import gamma as g\n',
                 P + 'llmtool/gamma.py': ''}
        self.assertEqual(check.missing_imported_names(files)['findings'], [])
        self.assertEqual(found('import llmtool\nllmtool.gamma.helper_v2()\n'), [])

    def test_target_outside_the_map_is_not_reported(self):
        self.assertEqual(found('from llmtool.gamma import helper\n', gamma=None), [])
        self.assertEqual(found('from os.path import nothing\nimport json\njson.nothing\n'), [])

    def test_unparsable_target_is_not_reported(self):
        self.assertEqual(found('from llmtool.gamma import helper\n', gamma='def broken(:\n'), [])

    def test_target_with_star_import_is_not_reported(self):
        self.assertEqual(found('from llmtool.gamma import helper\n',
                               gamma='from llmtool.base import *\n', **{'llmtool/base.py': ''}), [])

    def test_target_with_defined_getattr_hook_is_not_reported(self):
        gamma = 'def __getattr__(name):\n    return name\n'
        self.assertEqual(found('from llmtool.gamma import helper\n', gamma), [])
        self.assertEqual(found('import llmtool.gamma as g\ng.helper\n', gamma), [])

    def test_target_with_assigned_getattr_hook_is_not_reported(self):
        gamma = 'def _lazy(name):\n    return name\n\n__getattr__ = _lazy\n'
        self.assertEqual(found('from llmtool.gamma import helper\n', gamma), [])

    def test_target_with_imported_getattr_hook_is_not_reported(self):
        # F1 (review v2): the hook arrives by name from another llmtool module.
        other = 'def __getattr__(name):\n    return name\n'
        for gamma in ('from .lazy import __getattr__\n',
                      'from .lazy import make as __getattr__\n',
                      'import json as __getattr__\n'):
            self.assertEqual(found('from llmtool.gamma import helper\n', gamma,
                                   **{'llmtool/lazy.py': other}), [], gamma)
            self.assertEqual(found('import llmtool.gamma as g\ng.helper\n', gamma,
                                   **{'llmtool/lazy.py': other}), [], gamma)

    def test_hook_inside_a_conditional_is_not_reported(self):
        gamma = 'import sys\nif sys.version_info >= (3, 7):\n    def __getattr__(name):\n        return name\n'
        self.assertEqual(found('from llmtool.gamma import helper\n', gamma), [])

    def test_module_dunder_attribute_is_not_reported(self):
        self.assertEqual(found('import llmtool.gamma as g\nprint(g.__name__, g.__file__)\n'), [])

    def test_guarded_import_is_not_reported(self):
        user = ('try:\n    from llmtool.gamma import helper\nexcept ImportError:\n    helper = None\n')
        self.assertEqual(found(user), [])
        user = ('import llmtool.gamma as g\ntry:\n    g.helper()\nexcept AttributeError:\n    pass\n')
        self.assertEqual(found(user), [])

    def test_try_that_does_not_catch_a_missing_name_still_reports(self):
        user = 'try:\n    from llmtool.gamma import helper\nexcept ValueError:\n    pass\n'
        self.assertEqual(found(user), [(USER, GAMMA, 'helper')])

    def test_name_bound_by_walrus_or_global_is_not_reported(self):
        gamma = 'def setup():\n    global helper\n    helper = 1\n'
        self.assertEqual(found('from llmtool.gamma import helper\n', gamma), [])
        self.assertEqual(found('from llmtool.gamma import helper\n', '(helper := 1)\n'), [])

    def test_empty_map(self):
        self.assertEqual(check.missing_imported_names({}), {'findings': [], 'unparsable': []})
        self.assertEqual(check.missing_imported_names(None), {'findings': [], 'unparsable': []})

    def test_non_python_paths_are_ignored(self):
        files = {P + 'README.md': 'from llmtool.gamma import helper\n',
                 P + 'llmtool/gamma.py': GAMMA_NEW}
        self.assertEqual(check.missing_imported_names(files), {'findings': [], 'unparsable': []})


class AliasShadowing(unittest.TestCase):
    def test_alias_rebound_to_a_local_object_is_not_reported(self):
        # F2 (review v2): the alias is reassigned to an object that defines the attribute.
        user = ('import llmtool.gamma as g\n\nclass Local:\n    helper = 1\n\ng = Local()\nprint(g.helper)\n')
        self.assertEqual(found(user), [])

    def test_alias_shadowed_by_parameter_is_not_reported(self):
        user = 'import llmtool.gamma as g\n\ndef run(g):\n    return g.helper\n'
        self.assertEqual(found(user), [])

    def test_alias_shadowed_by_loop_target_or_with_is_not_reported(self):
        self.assertEqual(found('import llmtool.gamma as g\nfor g in []:\n    g.helper\n'), [])
        self.assertEqual(found('import llmtool.gamma as g\nwith open("x") as g:\n    g.helper\n'), [])

    def test_alias_bound_to_two_different_modules_is_not_reported(self):
        user = 'import llmtool.gamma as g\nimport llmtool.other as g\ng.helper\n'
        self.assertEqual(found(user, **{'llmtool/other.py': 'def helper():\n    pass\n'}), [])

    def test_alias_rebound_by_from_import_of_a_function_is_not_reported(self):
        user = 'import llmtool.gamma as g\nfrom llmtool.other import g\ng.helper\n'
        self.assertEqual(found(user, **{'llmtool/other.py': 'def g():\n    pass\n'}), [])

    def test_unshadowed_alias_is_still_reported(self):
        user = 'import llmtool.gamma as g\n\ndef run(x):\n    return g.helper(x)\n'
        self.assertEqual(found(user), [(USER, GAMMA, 'helper')])


class StoreAndDelete(unittest.TestCase):
    def test_attribute_store_is_not_a_read(self):
        self.assertEqual(found('import llmtool.gamma as g\ng.helper = 1\n'), [])
        self.assertEqual(found('import llmtool.gamma as g\ng.helper, g.other = 1, 2\n'), [])

    def test_attribute_delete_is_not_a_read(self):
        self.assertEqual(found('import llmtool.gamma as g\ndel g.helper\n'), [])

    def test_store_through_a_missing_attribute_is_still_a_read_of_it(self):
        self.assertEqual(found('import llmtool.gamma as g\ng.helper.value = 1\n'),
                         [(USER, GAMMA, 'helper')])


class Unparsable(unittest.TestCase):
    def test_unparsable_importer_is_listed_not_reported(self):
        result = run('from llmtool.gamma import helper(\n')
        self.assertEqual(result, {'findings': [], 'unparsable': [USER]})

    def test_other_files_are_still_checked(self):
        result = run('def broken(:\n', **{'llmtool/other.py': 'from llmtool.gamma import helper\n'})
        self.assertEqual(result['unparsable'], [USER])
        self.assertEqual(result['findings'], [(P + 'llmtool/other.py', GAMMA, 'helper')])

    def test_non_text_source_is_listed_as_unparsable(self):
        files = {P + 'llmtool/a.py': None, P + 'llmtool/b.py': b'x = 1'}
        self.assertEqual(check.missing_imported_names(files),
                         {'findings': [], 'unparsable': [P + 'llmtool/a.py', P + 'llmtool/b.py']})


class PureAndDeterministic(unittest.TestCase):
    FILES = {
        P + 'llmtool/__init__.py': '',
        P + 'llmtool/gamma.py': GAMMA_NEW,
        P + 'llmtool/b_user.py': 'from llmtool.gamma import zeta, alpha\nimport llmtool.gamma as g\ng.mid\n',
        P + 'llmtool/a_user.py': 'from .gamma import helper\n',
        P + 'llmtool/broken.py': 'def (:\n',
    }

    def test_inputs_are_not_mutated(self):
        before = copy.deepcopy(self.FILES)
        check.missing_imported_names(self.FILES)
        self.assertEqual(self.FILES, before)

    def test_output_is_sorted_and_independent_of_input_order(self):
        result = check.missing_imported_names(self.FILES)
        reversed_files = dict(reversed(list(self.FILES.items())))
        self.assertEqual(check.missing_imported_names(reversed_files), result)
        self.assertEqual(result['findings'], [
            (P + 'llmtool/a_user.py', GAMMA, 'helper'),
            (P + 'llmtool/b_user.py', GAMMA, 'alpha'),
            (P + 'llmtool/b_user.py', GAMMA, 'mid'),
            (P + 'llmtool/b_user.py', GAMMA, 'zeta')])
        self.assertEqual(result['unparsable'], [P + 'llmtool/broken.py'])

    def test_result_is_a_new_value(self):
        first = check.missing_imported_names(self.FILES)
        first['findings'].clear()
        self.assertEqual(len(check.missing_imported_names(self.FILES)['findings']), 4)


if __name__ == '__main__':
    unittest.main()

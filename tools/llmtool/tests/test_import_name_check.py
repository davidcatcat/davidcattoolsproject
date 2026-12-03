"""Tests for import_name_check (#3210). Synthetic source texts only."""

import copy
import tempfile
import unittest
from pathlib import Path

from llmtool import import_name_check as check

P = 'tools/llmtool/llmtool/'
GATE = P + 'gate.py'
USER = P + 'user.py'
GATE_TEXT = 'def decide():\n    return 1\n'


def run(files):
    return check.renamed_name_references(files)


def found(files):
    return run(files)['findings']


class RenameCaseTests(unittest.TestCase):
    def test_from_import_of_renamed_name_is_reported(self):
        files = {GATE: GATE_TEXT, USER: 'from llmtool.gate import old_decide\n'}
        self.assertEqual(found(files), [(USER, 'llmtool.gate', 'old_decide')])

    def test_defined_name_is_not_reported(self):
        files = {GATE: GATE_TEXT, USER: 'from llmtool.gate import decide\n'}
        self.assertEqual(found(files), [])

    def test_alias_attribute_read_is_reported(self):
        files = {GATE: GATE_TEXT,
                 USER: 'import llmtool.gate as gate\n\ngate.old_decide()\n'}
        self.assertEqual(found(files), [(USER, 'llmtool.gate', 'old_decide')])

    def test_from_package_module_attribute_read_is_reported(self):
        files = {P + '__init__.py': '', GATE: GATE_TEXT,
                 USER: 'from llmtool import gate\n\nvalue = gate.old_decide\n'}
        self.assertEqual(found(files), [(USER, 'llmtool.gate', 'old_decide')])

    def test_dotted_attribute_chain_is_reported(self):
        files = {GATE: GATE_TEXT, USER: 'import llmtool.gate\n\nllmtool.gate.old_decide()\n'}
        self.assertEqual(found(files), [(USER, 'llmtool.gate', 'old_decide')])

    def test_defined_attribute_read_is_not_reported(self):
        files = {GATE: GATE_TEXT,
                 USER: 'import llmtool.gate as gate\n\ngate.decide()\ngate.__name__\n'}
        self.assertEqual(found(files), [])

    def test_relative_from_import_is_reported(self):
        files = {GATE: GATE_TEXT, USER: 'from .gate import old_decide\n'}
        self.assertEqual(found(files), [(USER, 'llmtool.gate', 'old_decide')])

    def test_relative_package_import_attribute_read_is_reported(self):
        files = {GATE: GATE_TEXT, USER: 'from . import gate\n\ngate.old_decide()\n'}
        self.assertEqual(found(files), [(USER, 'llmtool.gate', 'old_decide')])

    def test_names_bound_by_other_module_level_forms_count_as_defined(self):
        target = ('import json as js\nfrom os import path as p\n'
                  'try:\n    import a_dep\nexcept ImportError:\n    a_dep = None\n'
                  'value: int = 1\nclass Thing:\n    pass\n')
        user = 'from llmtool.gate import js, p, a_dep, value, Thing\n'
        self.assertEqual(found({GATE: target, USER: user}), [])


class RelativeResolutionTests(unittest.TestCase):
    def test_sibling_resolves_inside_importer_package_not_by_suffix(self):
        files = {
            P + 'other.py': 'def gone():\n    pass\n',
            P + 'pkg/__init__.py': '',
            P + 'pkg/other.py': 'def present():\n    pass\n',
            P + 'pkg/user.py': 'from .other import gone\n',
        }
        self.assertEqual(found(files), [(P + 'pkg/user.py', 'llmtool.pkg.other', 'gone')])

    def test_sibling_defined_in_importer_package_is_not_reported(self):
        files = {
            P + 'other.py': 'def present():\n    pass\n',
            P + 'pkg/__init__.py': '',
            P + 'pkg/other.py': 'def gone():\n    pass\n',
            P + 'pkg/user.py': 'from .other import gone\nfrom . import other\nother.gone()\n',
        }
        self.assertEqual(found(files), [])

    def test_parent_level_relative_import(self):
        files = {GATE: GATE_TEXT, P + 'pkg/__init__.py': '',
                 P + 'pkg/user.py': 'from ..gate import old_decide\n'}
        self.assertEqual(found(files), [(P + 'pkg/user.py', 'llmtool.gate', 'old_decide')])

    def test_relative_import_beyond_top_is_ignored(self):
        files = {GATE: GATE_TEXT, 'tools/llmtool/top.py': 'from ..gate import old_decide\n'}
        self.assertEqual(found(files), [])


class ConservativeTests(unittest.TestCase):
    def test_submodule_present_in_map_is_not_reported(self):
        files = {P + '__init__.py': '', P + 'sub.py': 'x = 1\n',
                 USER: 'from llmtool import sub\nimport llmtool\nllmtool.sub\n'}
        self.assertEqual(found(files), [])

    def test_submodule_imported_by_the_importer_is_not_reported(self):
        files = {P + '__init__.py': '', USER: 'import llmtool.sub\n\nllmtool.sub\n'}
        self.assertEqual(found(files), [])

    def test_module_outside_map_is_not_reported(self):
        files = {USER: 'from llmtool.absent import x\nfrom os import path\nimport os\nos.nope\n'}
        self.assertEqual(found(files), [])

    def test_target_that_does_not_parse_is_not_reported(self):
        files = {GATE: 'def broken(:\n', USER: 'from llmtool.gate import old_decide\n'}
        result = run(files)
        self.assertEqual(result['findings'], [])
        self.assertEqual(result['unparsable'], [GATE])

    def test_target_with_star_import_is_not_reported(self):
        files = {P + 'base.py': 'def helper():\n    pass\n',
                 GATE: 'from llmtool.base import *\n',
                 USER: 'from llmtool.gate import helper, other\n'}
        self.assertEqual(found(files), [])

    def test_target_with_module_getattr_definition_is_not_reported(self):
        hook = 'def __getattr__(name):\n    return name\n'
        files = {GATE: hook, USER: 'from llmtool.gate import anything\n'}
        self.assertEqual(found(files), [])

    def test_target_with_module_getattr_assignment_is_not_reported(self):
        files = {GATE: '__getattr__ = lambda name: name\n',
                 USER: 'import llmtool.gate as gate\ngate.anything\n'}
        self.assertEqual(found(files), [])

    def test_target_that_imports_a_getattr_hook_by_name_is_not_reported(self):
        files = {P + 'hooks.py': 'def __getattr__(name):\n    return name\n',
                 GATE: 'from llmtool.hooks import __getattr__\n',
                 USER: 'from llmtool.gate import anything\n'}
        self.assertEqual(found(files), [])

    def test_target_that_imports_a_getattr_hook_under_alias_is_not_reported(self):
        files = {P + 'hooks.py': 'def lookup(name):\n    return name\n',
                 GATE: 'from llmtool.hooks import lookup as __getattr__\n',
                 USER: 'from llmtool.gate import anything\n'}
        self.assertEqual(found(files), [])

    def test_class_level_getattr_is_not_a_module_hook(self):
        files = {GATE: 'class Box:\n    def __getattr__(self, name):\n        return name\n',
                 USER: 'from llmtool.gate import anything\n'}
        self.assertEqual(found(files), [(USER, 'llmtool.gate', 'anything')])

    def test_target_using_globals_is_not_reported(self):
        files = {GATE: "globals()['made'] = 1\n", USER: 'from llmtool.gate import made\n'}
        self.assertEqual(found(files), [])

    def test_non_py_and_non_str_entries_are_ignored(self):
        files = {P + 'notes.txt': 'from llmtool.gate import old\n', GATE: GATE_TEXT,
                 USER: None, 7: 'x = 1\n'}
        result = run(files)
        self.assertEqual(result, {'findings': [], 'unparsable': [USER]})


class UnparsableImporterTests(unittest.TestCase):
    def test_importer_that_does_not_parse_is_listed_not_reported(self):
        files = {GATE: GATE_TEXT, USER: 'from llmtool.gate import old_decide\n',
                 P + 'bad.py': 'from llmtool.gate import (\n'}
        result = run(files)
        self.assertEqual(result['unparsable'], [P + 'bad.py'])
        self.assertEqual(result['findings'], [(USER, 'llmtool.gate', 'old_decide')])


class ShadowedAliasTests(unittest.TestCase):
    def test_alias_rebound_to_local_object_is_not_reported(self):
        user = ('import llmtool.gate as gate\n\n\nclass Local:\n    def old_decide(self):\n'
                '        return 1\n\n\ngate = Local()\ngate.old_decide()\n')
        self.assertEqual(found({GATE: GATE_TEXT, USER: user}), [])

    def test_alias_shadowed_by_parameter_is_not_reported(self):
        user = ('import llmtool.gate as gate\n\n\ndef run(gate):\n    return gate.old_decide()\n')
        self.assertEqual(found({GATE: GATE_TEXT, USER: user}), [])

    def test_alias_bound_to_two_modules_is_not_reported(self):
        files = {GATE: GATE_TEXT, P + 'other.py': 'def old_decide():\n    pass\n',
                 USER: ('import llmtool.gate as mod\nimport llmtool.other as mod\n'
                        'mod.old_decide()\n')}
        self.assertEqual(found(files), [])

    def test_alias_in_file_with_star_import_is_not_followed(self):
        files = {GATE: GATE_TEXT, P + 'many.py': 'x = 1\n',
                 USER: 'import llmtool.gate as gate\nfrom llmtool.many import *\ngate.old_decide()\n'}
        self.assertEqual(found(files), [])

    def test_unshadowed_alias_is_still_reported(self):
        user = 'import llmtool.gate as gate\n\n\ndef run(other):\n    return gate.old_decide()\n'
        self.assertEqual(found({GATE: GATE_TEXT, USER: user}), [(USER, 'llmtool.gate', 'old_decide')])


class StoreAndDelTests(unittest.TestCase):
    def test_attribute_store_and_del_are_not_reads(self):
        user = ('import llmtool.gate as gate\n\ngate.old_decide = 1\ngate.other += 1\n'
                'del gate.third\n')
        self.assertEqual(found({GATE: GATE_TEXT, USER: user}), [])

    def test_read_next_to_a_store_is_still_reported(self):
        user = 'import llmtool.gate as gate\n\ngate.new_name = 1\ngate.old_decide()\n'
        self.assertEqual(found({GATE: GATE_TEXT, USER: user}), [(USER, 'llmtool.gate', 'old_decide')])


class PackageInitTests(unittest.TestCase):
    def _map(self, tree):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, text in tree.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding='utf-8')
            return {path.relative_to(root).as_posix(): path.read_text(encoding='utf-8')
                    for path in sorted(root.rglob('*.py'))}

    def test_name_defined_by_package_init_is_checked_against_it(self):
        files = self._map({
            'llmtool/__init__.py': '',
            'llmtool/pkg/__init__.py': 'def helper():\n    return 1\n',
            'llmtool/pkg/helper.py': 'def run():\n    pass\n',
            'llmtool/user.py': 'from llmtool.pkg import helper\n\nhelper.missing_name()\n',
        })
        self.assertEqual(found(files), [])

    def test_init_defined_name_is_not_bound_to_same_named_submodule(self):
        files = self._map({
            'llmtool/pkg/__init__.py': 'from .impl import helper\n',
            'llmtool/pkg/impl.py': 'def helper():\n    pass\n',
            'llmtool/pkg/helper.py': 'def run():\n    pass\n',
            'llmtool/user.py': 'from llmtool.pkg import helper\n\nhelper.missing_name()\n',
        })
        self.assertEqual(found(files), [])

    def test_package_without_definition_binds_the_submodule(self):
        files = self._map({
            'llmtool/pkg/__init__.py': 'VALUE = 1\n',
            'llmtool/pkg/helper.py': 'def run():\n    pass\n',
            'llmtool/user.py': 'from llmtool.pkg import helper\n\nhelper.missing_name()\n',
        })
        self.assertEqual(found(files), [('llmtool/user.py', 'llmtool.pkg.helper', 'missing_name')])

    def test_missing_name_on_package_init_is_reported(self):
        files = self._map({
            'llmtool/pkg/__init__.py': 'VALUE = 1\n',
            'llmtool/user.py': 'from llmtool.pkg import renamed\n',
        })
        self.assertEqual(found(files), [('llmtool/user.py', 'llmtool.pkg', 'renamed')])


class PurityTests(unittest.TestCase):
    def test_empty_map_and_bad_inputs(self):
        empty = {'findings': [], 'unparsable': []}
        self.assertEqual(run({}), empty)
        self.assertEqual(run(None), empty)
        self.assertEqual(run([]), empty)

    def test_input_is_not_mutated(self):
        files = {GATE: GATE_TEXT, USER: 'from llmtool.gate import old_decide\n',
                 P + 'bad.py': 'def (:\n'}
        before = copy.deepcopy(files)
        run(files)
        self.assertEqual(files, before)

    def test_result_is_a_new_value_and_order_is_deterministic(self):
        items = [(GATE, GATE_TEXT),
                 (P + 'b.py', 'from llmtool.gate import two, one\n'),
                 (P + 'a.py', 'from llmtool.gate import three\nimport llmtool.gate as g\ng.four\n'),
                 (P + 'z_bad.py', 'def (:\n'), (P + 'a_bad.py', 'def (:\n')]
        forward = run(dict(items))
        backward = run(dict(reversed(items)))
        self.assertEqual(forward, backward)
        self.assertEqual(forward['findings'], sorted(forward['findings']))
        self.assertEqual(forward['unparsable'], [P + 'a_bad.py', P + 'z_bad.py'])
        self.assertEqual([entry[1:] for entry in forward['findings']],
                         [('llmtool.gate', 'four'), ('llmtool.gate', 'three'),
                          ('llmtool.gate', 'one'), ('llmtool.gate', 'two')])
        forward['findings'].append('x')
        self.assertEqual(len(run(dict(items))['findings']), 4)


class MergeGateFalseRefusalTests(unittest.TestCase):
    """#3210 live false refusal (PR #3317 merge, main b3b6d39b)."""

    def test_dunder_attribute_reads_are_not_reported(self):
        files = {GATE: GATE_TEXT,
                 USER: ('from llmtool import gate\n'
                        'gate.__dict__\ngate.__class__\ngate.__annotations__\n'
                        'from llmtool.gate import __version__\n')}
        self.assertEqual(found(files), [])

    def test_renamed_non_dunder_name_beside_dunders_is_still_reported(self):
        files = {GATE: GATE_TEXT,
                 USER: 'from llmtool import gate\ngate.__dict__\ngate.old_decide\n'}
        self.assertEqual(found(files), [(USER, 'llmtool.gate', 'old_decide')])

    def test_package_wins_over_same_named_launcher_module(self):
        files = {'tools/llmtool/llmtool.py': 'def main():\n    pass\n',
                 P + '__init__.py': 'helper = 1\n',
                 USER: 'from . import helper\nfrom llmtool import helper as again\n'}
        self.assertEqual(found(files), [])

    def test_package_name_missing_from_init_is_reported_not_judged_by_launcher(self):
        files = {'tools/llmtool/llmtool.py': 'def old_helper():\n    pass\n',
                 P + '__init__.py': 'helper = 1\n',
                 USER: 'from . import old_helper\n'}
        self.assertEqual(found(files), [(USER, 'llmtool', 'old_helper')])

    def test_launcher_module_alone_is_still_checked(self):
        files = {'tools/llmtool/llmtool.py': 'def main():\n    pass\n',
                 'tools/llmtool/other.py': 'from llmtool import old_main\n'}
        self.assertEqual(found(files), [('tools/llmtool/other.py', 'llmtool', 'old_main')])


if __name__ == '__main__':
    unittest.main()

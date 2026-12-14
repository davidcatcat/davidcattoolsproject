"""A pinning test must mention the changed module or a module handing the name on.

Matching by name alone pinned 76 test modules for one new module whose
definitions had common names; the exact-head test run could not hold them.
"""

import unittest

from llmtool import pinned_tests

BASE = 'a' * 40
HEAD = 'b' * 40
SRC = 'tools/llmtool/llmtool/'
TESTS = 'tools/llmtool/tests/'
MODULE = SRC + 'alpha_carrier.py'
OLD = 'def remove():\n    return 1\n\n\ndef stable():\n    return 0\n'
NEW = 'def remove():\n    return 2\n\n\ndef stable():\n    return 0\n'


def test_module(path):
    if not path.startswith(TESTS) or not path.endswith('.py'):
        return None
    stem = path.rsplit('/', 1)[-1][:-3]
    return stem if stem.startswith('test_') else None


def search(extra, *, changed=(MODULE,), base_extra=None):
    base = {MODULE: OLD}
    base.update(base_extra or {})
    head = {MODULE: NEW}
    head.update(extra)
    files = {BASE: base, HEAD: head}
    return pinned_tests.pinned_test_modules(
        base=BASE, head=HEAD,
        list_files=lambda revision: list(files[revision]),
        read=lambda revision, path: files[revision].get(path),
        test_module=test_module,
        is_test_path=lambda path: path.startswith(TESTS),
        changed_paths=list(changed))


class MainReferenceTests(unittest.TestCase):
    def search_main(self, body):
        return search({
            MODULE: 'def main(): return 2\n',
            TESTS + 'test_entry.py': 'from llmtool import alpha_carrier\n' + body,
        }, base_extra={MODULE: 'def main(): return 1\n'})

    def test_unittest_entry_point_alone_does_not_pin(self):
        self.assertEqual(self.search_main('import unittest\nunittest.main()\n'),
                         ((), None))

    def test_project_main_still_pins(self):
        for call in ('from llmtool.alpha_carrier import main\nmain()',
                     'alpha_carrier.main()',
                     'def run(main): main()\nrun(getattr(alpha_carrier, "main"))'):
            with self.subTest(call=call):
                result = self.search_main('import unittest\nunittest.main()\n' + call)
                self.assertEqual(result, (('test_entry',), None))

    def test_competing_bindings_keep_the_pin(self):
        for binding in ('unittest = alpha_carrier',
                        'def run(unittest): pass',
                        'from llmtool import alpha_carrier as unittest',
                        'import unittest'):
            with self.subTest(binding=binding):
                result = self.search_main('import unittest\n' + binding + '\nunittest.main()')
                self.assertEqual(result, (('test_entry',), None))

    def test_unparsable_test_keeps_search_incomplete(self):
        result = self.search_main('import unittest\nunittest.main(\n')
        self.assertEqual(result, (None, pinned_tests.INCOMPLETE))


class CarrierTests(unittest.TestCase):
    def test_same_name_without_the_module_does_not_pin(self):
        modules, code = search({
            TESTS + 'test_carrier_direct.py':
                'from llmtool.alpha_carrier import remove\nremove()\n',
            TESTS + 'test_carrier_unrelated.py':
                'import os\nos.remove("x")\n',
            TESTS + 'test_carrier_other_module.py':
                'from llmtool.beta_carrier import remove\nremove()\n',
        })
        self.assertEqual((modules, code), (('test_carrier_direct',), None))

    def test_module_mentioned_in_a_string_counts(self):
        modules, code = search({
            TESTS + 'test_carrier_patch.py':
                'from unittest import mock\n'
                'with mock.patch("llmtool.alpha_carrier.remove") as remove:\n'
                '    remove()\n',
        })
        self.assertEqual((modules, code), (('test_carrier_patch',), None))

    def test_module_that_imports_the_name_hands_it_on(self):
        modules, code = search({
            SRC + 'facade_carrier.py': 'from .alpha_carrier import remove\n',
            SRC + 'second_carrier.py':
                'def late():\n    from llmtool.facade_carrier import (\n'
                '        remove)\n    return remove\n',
            TESTS + 'test_carrier_facade.py':
                'from llmtool import facade_carrier\nfacade_carrier.remove()\n',
            TESTS + 'test_carrier_second.py':
                'from llmtool import second_carrier\nsecond_carrier.remove()\n',
        })
        self.assertEqual(
            (modules, code), (('test_carrier_facade', 'test_carrier_second'), None))

    def test_star_import_hands_every_name_on(self):
        modules, code = search({
            SRC + 'star_carrier.py': 'from .alpha_carrier import *\n',
            TESTS + 'test_carrier_star.py':
                'from llmtool import star_carrier\nstar_carrier.remove()\n',
        })
        self.assertEqual((modules, code), (('test_carrier_star',), None))

    def test_module_loading_the_file_by_name_hands_every_name_on(self):
        modules, code = search({
            SRC + 'parts_carrier.py': "PARTS = ('alpha_carrier.py',)\n",
            TESTS + 'test_carrier_parts.py':
                'from llmtool import parts_carrier\nparts_carrier.remove()\n',
        })
        self.assertEqual((modules, code), (('test_carrier_parts',), None))

    def test_module_importing_another_name_does_not_hand_it_on(self):
        modules, code = search({
            SRC + 'user_carrier.py':
                'from .alpha_carrier import stable\n'
                'from . import alpha_carrier\n\n\n'
                'def remove():\n    return alpha_carrier.remove()\n',
            TESTS + 'test_carrier_user.py':
                'from llmtool import user_carrier\nuser_carrier.remove()\n',
        })
        self.assertEqual((modules, code), ((), None))

    def test_unparseable_module_mentioning_it_hands_every_name_on(self):
        modules, code = search({
            SRC + 'broken_carrier.py': 'import alpha_carrier\ndef bad(:\n',
            SRC + 'broken_elsewhere.py': 'def bad(:\n',
            TESTS + 'test_carrier_broken.py':
                'from llmtool import broken_carrier\nbroken_carrier.remove()\n',
            TESTS + 'test_carrier_elsewhere.py':
                'from llmtool import broken_elsewhere\nbroken_elsewhere.remove()\n',
        })
        self.assertEqual((modules, code), (('test_carrier_broken',), None))

    def test_unreadable_module_falls_back_to_the_name_alone(self):
        files = {
            MODULE: NEW,
            SRC + 'unreadable_carrier.py': None,
            TESTS + 'test_carrier_unrelated.py': 'import os\nos.remove("x")\n',
        }

        def read(revision, path):
            if path == SRC + 'unreadable_carrier.py':
                raise OSError('unreadable')
            return files.get(path) if revision == HEAD else (
                OLD if path == MODULE else None)

        modules, code = pinned_tests.pinned_test_modules(
            base=BASE, head=HEAD, list_files=lambda revision: list(files),
            read=read, test_module=test_module,
            is_test_path=lambda path: path.startswith(TESTS),
            changed_paths=[MODULE])
        self.assertEqual((modules, code), (('test_carrier_unrelated',), None))

    def test_each_changed_module_carries_its_own_names(self):
        other = SRC + 'beta_carrier.py'
        modules, code = search({
            other: 'def collect():\n    return 2\n',
            TESTS + 'test_carrier_alpha.py':
                'from llmtool import alpha_carrier\nalpha_carrier.remove()\n'
                'alpha_carrier.collect()\n',
            TESTS + 'test_carrier_cross.py':
                'from llmtool import beta_carrier\nbeta_carrier.remove()\n',
            TESTS + 'test_carrier_beta.py':
                'from llmtool import beta_carrier\nbeta_carrier.collect()\n',
        }, changed=(MODULE, other), base_extra={other: 'def collect():\n    return 1\n'})
        self.assertEqual(
            (modules, code), (('test_carrier_alpha', 'test_carrier_beta'), None))

    def test_package_init_is_named_by_its_directory(self):
        self.assertEqual(pinned_tests._stem('tools/llmtool/llmtool/__init__.py'), 'llmtool')
        self.assertEqual(pinned_tests._stem(MODULE), 'alpha_carrier')
        self.assertIsNone(pinned_tests._stem('__init__.py'))
        self.assertIsNone(pinned_tests._stem('scripts/not-a-module.py'))


if __name__ == '__main__':
    unittest.main()

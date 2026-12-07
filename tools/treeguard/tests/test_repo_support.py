"""Tests for the issue #2787 G1 repository support check.

Pins the pure, plain-data behaviour of
:mod:`treeguard.treeguard.repo_support`: the ``supported`` answer when
none of the four conditions apply, each refusal reason alone and all
together in the documented order, the non-reasons for unset or
unspecified filter attributes, and the single fixed ``invalid-input``
reason for wrong-typed inputs that never raises.

The tests use only plain data, import only the module under test (plus
the standard library), never raise, and write nothing at all (in
particular nothing outside a temporary directory).  They contain no
credential-shaped strings.
"""

import sys
import unittest
from pathlib import Path

# Make the package root importable from plain ``unittest`` discovery,
# whatever the working directory is.
_PACKAGE_ROOT = Path(__file__).resolve().parent.parent
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from treeguard import repo_support
from treeguard.repo_support import (
    REASON_FILTER_ATTRIBUTE,
    REASON_FILTER_DRIVER,
    REASON_INVALID_INPUT,
    REASON_PARTIAL_CLONE,
    REASON_SUBMODULES,
    REASONS_IN_ORDER,
    evaluate,
)


def _supported():
    """The fixed supported answer."""
    return []


class ReasonOrderTest(unittest.TestCase):
    def test_reason_codes_are_documented_in_fixed_order(self):
        self.assertEqual(REASONS_IN_ORDER,
                         ('partial-clone', 'filter-driver',
                          'filter-attribute', 'submodules'))

    def test_reasons_are_stable_codes_and_never_carry_input_values(self):
        config = [('remote.origin.promisor', 'zzz-value-77'),
                  ('filter.zz.process', 'zzz-driver-99')]
        attributes = [('zzz-path', 'filter', 'zzz-attr-value')]
        reasons = evaluate(config, attributes, True)
        self.assertEqual(
            reasons,
            [REASON_PARTIAL_CLONE, REASON_FILTER_DRIVER,
             REASON_FILTER_ATTRIBUTE, REASON_SUBMODULES])
        for reason in reasons:
            self.assertIn(reason, REASONS_IN_ORDER)
        for value in ('zzz-value-77', 'zzz-driver-99', 'zzz-attr-value',
                      'zzz-path'):
            for reason in reasons:
                self.assertNotIn(value, reason)


class SupportedTest(unittest.TestCase):
    def test_facts_with_none_of_the_conditions_are_supported(self):
        self.assertEqual(evaluate([], [], False), _supported())

    def test_innocuous_facts_are_supported(self):
        config = [('user.name', 'dev'), ('core.repositoryformatversion', '1')]
        attributes = [('src/main.py', 'binary', 'true'),
                      ('docs/readme.md', 'export-ignore', '')]
        self.assertEqual(evaluate(config, attributes, False), _supported())


class PartialCloneReasonTest(unittest.TestCase):
    def test_promisor_remote_key_gives_the_reason(self):
        self.assertEqual(
            evaluate([('remote.origin.promisor', 'true')], [], False),
            [REASON_PARTIAL_CLONE])

    def test_promisor_key_is_a_reason_regardless_of_value(self):
        for value in ('false', '', 'maybe'):
            self.assertEqual(
                evaluate([('remote.origin.promisor', value)], [], False),
                [REASON_PARTIAL_CLONE], value)

    def test_partial_clone_filter_key_gives_the_reason(self):
        self.assertEqual(
            evaluate([('remote.upstream.partialclonefilter', 'blob:none')],
                     [], False),
            [REASON_PARTIAL_CLONE])

    def test_extensions_partialclone_key_gives_the_reason(self):
        self.assertEqual(
            evaluate([('extensions.partialclone', 'origin')], [], False),
            [REASON_PARTIAL_CLONE])

    def test_dotted_remote_name_promisor_key_gives_the_reason(self):
        # The remote name itself may contain dots (the section is
        # ``remote.team.origin``), so the check must look at the final
        # variable, not at a fixed number of parts.
        self.assertEqual(
            evaluate([('remote.team.origin.promisor', 'true')], [], False),
            [REASON_PARTIAL_CLONE])

    def test_dotted_remote_name_partialclone_key_gives_the_reason(self):
        self.assertEqual(
            evaluate([('remote.team.origin.partialclone', 'true')], [], False),
            [REASON_PARTIAL_CLONE])

    def test_dotted_remote_name_plain_key_is_not_a_reason(self):
        self.assertEqual(
            evaluate([('remote.team.origin.url', 'https://example.invalid/a')],
                     [], False),
            _supported())

    def test_extensions_partialclone_is_a_reason_regardless_of_value(self):
        for value in ('origin', 'upstream', ''):
            self.assertEqual(
                evaluate([('extensions.partialclone', value)], [], False),
                [REASON_PARTIAL_CLONE], value)

    def test_other_extensions_key_is_not_a_reason(self):
        self.assertEqual(
            evaluate([('extensions.worktreeconfig', 'true')], [], False),
            _supported())

    def test_plain_remote_key_is_not_a_reason(self):
        self.assertEqual(
            evaluate([('remote.origin.url', 'https://example.invalid/a/b')],
                     [], False),
            _supported())


class FilterDriverReasonTest(unittest.TestCase):
    def test_filter_driver_key_gives_the_reason(self):
        self.assertEqual(
            evaluate([('filter.lfs.process', 'git-lfs-filter')], [], False),
            [REASON_FILTER_DRIVER])

    def test_any_filter_section_key_gives_the_reason(self):
        self.assertEqual(
            evaluate([('filter.clean.process', 'some-clean')], [], False),
            [REASON_FILTER_DRIVER])

    def test_bare_filter_key_without_section_suffix_is_not_a_reason(self):
        self.assertEqual(evaluate([('filter', 'lfs')], [], False),
                         _supported())


class FilterAttributeReasonTest(unittest.TestCase):
    def test_set_filter_attribute_on_a_path_gives_the_reason(self):
        self.assertEqual(
            evaluate([], [('src/lib/core.rs', 'filter', 'lfs')], False),
            [REASON_FILTER_ATTRIBUTE])

    def test_unset_or_unspecified_filter_attribute_is_not_a_reason(self):
        for value in ('', 'unset', 'UNSET', ' Unset ', 'unspecified',
                      'UNSPECIFIED', ' unspecified '):
            self.assertEqual(
                evaluate([], [('src/lib/core.rs', 'filter', value)], False),
                _supported(), value)

    def test_unspecified_filter_attribute_answer_is_not_a_reason(self):
        # The exact filter-attribute answer the reviewer probed: a
        # value of 'unspecified' for the 'filter' attribute is not a
        # reason.
        self.assertEqual(
            evaluate([], [('p', 'filter', 'unspecified')], False),
            _supported())

    def test_unspecified_attribute_is_not_a_reason(self):
        # The attribute answer is about some other attribute at all.
        self.assertEqual(
            evaluate([], [('src/lib/core.rs', 'binary', 'true')], False),
            _supported())

    def test_other_attribute_with_set_value_is_not_a_reason(self):
        self.assertEqual(
            evaluate([], [('src/lib/core.rs', 'diff', 'git')], False),
            _supported())


class SubmoduleReasonTest(unittest.TestCase):
    def test_present_submodule_file_gives_the_reason(self):
        self.assertEqual(evaluate([], [], True), [REASON_SUBMODULES])


class AllReasonsTogetherTest(unittest.TestCase):
    def test_all_conditions_give_all_reasons_in_documented_order(self):
        config = [('remote.origin.promisor', 'true'),
                  ('filter.lfs.process', 'git-lfs-filter'),
                  ('user.name', 'dev')]
        attributes = [('src/lib/core.rs', 'filter', 'lfs'),
                      ('docs/readme.md', 'binary', 'true')]
        self.assertEqual(evaluate(config, attributes, True),
                         list(REASONS_IN_ORDER))

    def test_partial_clone_and_submodule_order_without_the_others(self):
        self.assertEqual(
            evaluate([('remote.origin.promisor', 'true')], [], True),
            [REASON_PARTIAL_CLONE, REASON_SUBMODULES])

    def test_filter_attribute_before_submodules(self):
        self.assertEqual(
            evaluate([], [('src/lib/core.rs', 'filter', 'lfs')], True),
            [REASON_FILTER_ATTRIBUTE, REASON_SUBMODULES])

    def test_each_reason_is_reported_at_most_once(self):
        config = [('remote.a.promisor', 'true'),
                  ('remote.b.partialclone', 'true'),
                  ('extensions.partialclone', 'a'),
                  ('filter.lfs.process', 'some-driver'),
                  ('filter.smudge.clean', 'other-driver')]
        attributes = [('p1', 'filter', 'x'), ('p2', 'filter', 'y')]
        self.assertEqual(evaluate(config, attributes, True),
                         list(REASONS_IN_ORDER))


class InvalidInputTest(unittest.TestCase):
    def _assert_invalid(self, config, attributes, submodule_present):
        try:
            result = evaluate(config, attributes, submodule_present)
        except Exception as error:  # pragma: no cover - must never happen
            self.fail(f'evaluate raised {type(error).__name__}')
        self.assertEqual(result, [REASON_INVALID_INPUT])

    def test_non_sequence_config_gives_the_fixed_reason(self):
        self._assert_invalid('nope', [], False)
        self._assert_invalid(None, [], False)
        self._assert_invalid({'remote.origin.promisor': 'true'}, [], False)
        self._assert_invalid(frozenset(), [], False)

    def test_bad_config_items_give_the_fixed_reason(self):
        self._assert_invalid([['remote.origin.promisor']], [], False)
        self._assert_invalid([('remote.origin.promisor', 'true', 'x')],
                             [], False)
        self._assert_invalid([('remote.origin.promisor', 1)], [], False)
        self._assert_invalid([(None, 'true')], [], False)
        self._assert_invalid([object()], [], False)

    def test_non_sequence_attributes_give_the_fixed_reason(self):
        self._assert_invalid([], None, False)
        self._assert_invalid([], 'nope', False)
        self._assert_invalid([], {}, False)

    def test_bad_attribute_triples_give_the_fixed_reason(self):
        self._assert_invalid([], [(['src'], 'filter', 'x')], False)
        self._assert_invalid([], [('src', 'filter')], False)
        self._assert_invalid([], [('src', 'filter', 'x', 'y')], False)
        self._assert_invalid([], [('src', 'filter', 0)], False)
        self._assert_invalid([], [(None, 'filter', 'x')], False)

    def test_non_bool_submodule_present_gives_the_fixed_reason(self):
        self._assert_invalid([], [], None)
        self._assert_invalid([], [], 0)
        self._assert_invalid([], [], 1)
        self._assert_invalid([], [], 'true')
        self._assert_invalid([], [], object())

    def test_only_one_invalid_input_reason_even_with_several_bad_inputs(self):
        self._assert_invalid('bad', 42, object())

    def test_invalid_input_is_the_single_fixed_reason_code(self):
        self.assertEqual(REASON_INVALID_INPUT, 'invalid-input')
        self.assertNotIn(REASON_INVALID_INPUT, REASONS_IN_ORDER)


if __name__ == '__main__':
    unittest.main()

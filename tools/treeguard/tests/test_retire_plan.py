"""Tests for the TreeGuard R6 "Retire" pure plan evaluator (issue #2787).

The module under test (``treeguard/retire_plan.py``) is imported through a
``sys.path`` bootstrap so that plain ``unittest`` discovery of this
directory finds these tests without any package marker file (there is no
``__init__.py`` in this directory or in the ``treeguard`` package
directory).  Only the Python standard library is used.

All facts are synthetic: plain booleans, the two lease-state words, the
"unknown" sentinel and generic process-holder names.  No credential-shaped
strings appear anywhere in this file.  No test creates files or
directories outside a temporary directory that the test itself creates
and removes.
"""

import ast
import gc
import hashlib
import collections
import inspect
import os
import sys
import tempfile
import unittest
import weakref
from collections import UserDict
from pathlib import Path
from unittest import mock

_TESTS_DIR = Path(__file__).resolve().parent
_PACKAGE_DIR = _TESTS_DIR.parent
if str(_PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_DIR))

try:
    from treeguard import retire_plan
except ImportError:
    # A different ``treeguard`` name already occupies sys.path: load the
    # module under test straight from its file location instead.
    from importlib.machinery import SourceFileLoader
    from importlib.util import module_from_spec

    _FILE = _PACKAGE_DIR / 'treeguard' / 'retire_plan.py'
    _loader = SourceFileLoader('treeguard.retire_plan', str(_FILE))
    retire_plan = module_from_spec(_loader.spec_from_file_location(
        'treeguard.retire_plan', str(_FILE)))
    _loader.exec_module(retire_plan)

from treeguard.retire_plan import (  # noqa: E402
    ALL_REASONS,
    FACT_NAMES,
    LEASE_STATES,
    MISSING_FACT_REASONS,
    NON_STRING_KEY_REASONS,
    RetirePlanResult,
    UNKNOWN,
    VALUE_REASONS,
    WRONG_TYPE_REASONS,
    canonical_facts,
    evaluate_retire_plan,
)

_HEX64 = '^[0-9a-f]{64}$'

# The forbidden interpreter switch (bytecode writing toggle) is built from
# two halves so this file's own source cannot contain the contiguous token.
_BYTECODE_SWITCH = 'dont_write' + '_bytecode'


def clean_facts():
    """A fully clean synthetic facts mapping: retirement may proceed."""
    return {
        'identity_match': True,
        'head_matches_record': True,
        'lease_state': 'none',
        'lease_holder_is_self': False,
        'worktree_clean': True,
        'commits_published': True,
        'commits_integrated': False,
        'process_holder_result': [],
    }


def everything_wrong():
    """A synthetic facts mapping that triggers every *possible* value-based
    refusal reason (six: the two process-holder reasons are mutually
    exclusive, so no facts mapping can trigger all seven)."""
    return {
        'identity_match': False,
        'head_matches_record': False,
        'lease_state': 'held',
        'lease_holder_is_self': False,
        'worktree_clean': False,
        'commits_published': False,
        'commits_integrated': False,
        'process_holder_result': ['retire-harness-worker'],
    }


def one_wrong_type(name, value):
    """Clean facts with a single fact replaced by a wrong-typed ``value``."""
    facts = clean_facts()
    facts[name] = value
    return facts


def mutate(name, value):
    """Return a different (but well-typed) value for a well-typed fact."""
    if isinstance(value, bool):
        return not value
    if name == 'lease_state':
        return 'held' if value == 'none' else 'none'
    if name == 'process_holder_result':
        return ['extra-holder'] if value == [] else UNKNOWN
    raise AssertionError('no known mutation for fact ' + name)


# Every method call on a "tripwire" value is recorded here (and raises), so
# a test can prove that the evaluator never called a method of a
# wrong-typed value.
_TRIPWIRE_CALLS = []

_TRIPWIRE_METHODS = (
    '__eq__', '__ne__', '__lt__', '__le__', '__gt__', '__ge__', '__hash__',
    '__repr__', '__str__', '__format__', '__bool__', '__len__', '__iter__',
    '__contains__', '__getitem__', '__index__', '__int__', '__float__',
    '__reduce__', '__reduce_ex__', '__getattribute__', '__getattr__',
    '__setattr__', '__delattr__', '__dir__', '__sizeof__', '__copy__',
    '__deepcopy__', '__round__', '__bytes__', '__fspath__',
)


def _tripwire_method(name):
    def method(self, *args, **kwargs):
        _TRIPWIRE_CALLS.append(name)
        raise AssertionError('method called on a wrong-typed fact: ' + name)
    method.__name__ = name
    return method


def _tripwire_class(name, bases):
    """A class whose instances record and refuse every listed method."""
    return type(name, bases,
                {method: _tripwire_method(method)
                 for method in _TRIPWIRE_METHODS})


Tripwire = _tripwire_class('Tripwire', ())
TripwireStr = _tripwire_class('TripwireStr', (str,))
TripwireList = _tripwire_class('TripwireList', (list,))


class SameText:
    """Synthetic object whose text form is identical for every instance."""

    def __repr__(self):
        return 'synthetic-same-text'

    __str__ = __repr__


class PlainStr(str):
    """A str subclass with no overrides: same text, different type."""


class ShapeAndCatalogTests(unittest.TestCase):
    """One function, a result with the reasons list and the digest."""

    def test_one_function_of_one_facts_argument(self):
        params = list(inspect.signature(evaluate_retire_plan).parameters)
        self.assertEqual(params, ['facts'])

    def test_result_carries_reasons_list_and_digest(self):
        result = evaluate_retire_plan(clean_facts())
        self.assertIsInstance(result, RetirePlanResult)
        self.assertIsInstance(result.refusal_reasons, list)
        self.assertIsInstance(result.digest, str)
        self.assertEqual(result.refusal_reasons, [])
        self.assertTrue(result.may_proceed)

    def test_reasons_are_stable_upper_case_strings_from_this_module(self):
        self.assertEqual(len(set(ALL_REASONS)), len(ALL_REASONS))
        for reason in ALL_REASONS:
            self.assertIsInstance(reason, str)
            self.assertEqual(reason, reason.upper())
        result = evaluate_retire_plan(everything_wrong())
        for reason in result.refusal_reasons:
            self.assertIn(reason, ALL_REASONS)

    def test_fixed_documented_order_of_the_reason_catalog(self):
        self.assertEqual(
            list(MISSING_FACT_REASONS),
            ['FACT_MISSING_' + name.upper() for name in FACT_NAMES])
        self.assertEqual(
            list(WRONG_TYPE_REASONS),
            ['FACT_WRONG_TYPE_' + name.upper() for name in FACT_NAMES])
        self.assertEqual(
            list(ALL_REASONS),
            list(MISSING_FACT_REASONS) + list(WRONG_TYPE_REASONS)
            + list(NON_STRING_KEY_REASONS) + list(VALUE_REASONS))

    def test_any_mapping_input_is_accepted(self):
        # A1 says the function takes a *mapping*: any
        # collections.abc.Mapping (a plain dict or, for example, a
        # collections.UserDict) must work, read into a plain dict
        # before evaluation.
        user_dict = UserDict(clean_facts())
        self.assertNotIsInstance(user_dict, dict)
        result = evaluate_retire_plan(user_dict)
        dict_result = evaluate_retire_plan(dict(user_dict))
        self.assertEqual(result.refusal_reasons, dict_result.refusal_reasons)
        self.assertEqual(result.digest, dict_result.digest)
        # A UserDict input must behave exactly like the same facts as a
        # plain dict, including refusal behaviour.
        bad = UserDict(everything_wrong())
        self.assertEqual(evaluate_retire_plan(bad).refusal_reasons,
                         evaluate_retire_plan(everything_wrong()).refusal_reasons)
        self.assertEqual(evaluate_retire_plan(bad).digest,
                         evaluate_retire_plan(everything_wrong()).digest)


class ValueReasonTests(unittest.TestCase):
    """Each value condition has its own reason; all apply together."""

    def test_each_condition_refuses_with_its_own_reason(self):
        cases = {
            'identity_match': (False, 'IDENTITY_MISMATCH'),
            'head_matches_record': (False, 'HEAD_MISMATCH'),
            'lease_state': ('held', 'LEASE_CONFLICT'),
            'worktree_clean': (False, 'DIRTY_WORKTREE'),
            'process_holder_result': (
                ['retire-harness-worker'], 'PROCESS_HOLDERS_PRESENT'),
            'process_holder_result_unknown': (
                UNKNOWN, 'PROCESS_HOLDERS_UNKNOWN'),
        }
        for label, (value, reason) in cases.items():
            with self.subTest(condition=label):
                facts = clean_facts()
                if label == 'lease_state':
                    facts['lease_state'] = value
                    facts['lease_holder_is_self'] = False
                elif label == 'process_holder_result_unknown':
                    facts['process_holder_result'] = UNKNOWN
                elif label in ('identity_match', 'head_matches_record',
                               'worktree_clean'):
                    facts[label] = value
                else:
                    facts['process_holder_result'] = value
                self.assertEqual(
                    evaluate_retire_plan(facts).refusal_reasons, [reason])
        # Commits are covered by their own reason only when neither flag
        # is set; a single flag is enough to pass.  (Both values below are
        # well-typed booleans, so no fact-level refusal stands.)
        facts = clean_facts()
        facts['commits_published'] = False
        facts['commits_integrated'] = False
        self.assertEqual(evaluate_retire_plan(facts).refusal_reasons,
                         ['COMMITS_NOT_PUBLISHED'])
        for flag in ('commits_published', 'commits_integrated'):
            facts = clean_facts()
            facts['commits_published'] = False
            facts['commits_integrated'] = False
            facts[flag] = True
            self.assertEqual(evaluate_retire_plan(facts).refusal_reasons,
                             [])

    def test_lease_held_by_self_is_not_a_conflict(self):
        facts = clean_facts()
        facts['lease_state'] = 'held'
        facts['lease_holder_is_self'] = True
        self.assertEqual(evaluate_retire_plan(facts).refusal_reasons, [])

    def test_lease_none_is_not_a_conflict_even_holder_unknown(self):
        facts = clean_facts()
        facts['lease_state'] = 'none'
        facts['lease_holder_is_self'] = False
        self.assertEqual(evaluate_retire_plan(facts).refusal_reasons, [])

    def test_all_applying_reasons_returned_together_in_order(self):
        result = evaluate_retire_plan(everything_wrong())
        # All six value conditions that can apply at the same time apply
        # together, in the documented order; the holder result lists
        # holders, so the unknown-holder reason cannot also apply.
        self.assertEqual(
            result.refusal_reasons,
            [reason for reason in VALUE_REASONS
             if reason != 'PROCESS_HOLDERS_UNKNOWN'])
        self.assertEqual(len(result.refusal_reasons), 6)
        self.assertFalse(result.may_proceed)
        # The alternative holder state: unknown instead of present.
        facts = everything_wrong()
        facts['process_holder_result'] = UNKNOWN
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            [reason for reason in VALUE_REASONS
             if reason != 'PROCESS_HOLDERS_PRESENT'])
        self.assertFalse(evaluate_retire_plan(facts).may_proceed)

    def test_partial_combo_keeps_documented_order(self):
        facts = clean_facts()
        facts['identity_match'] = False
        facts['process_holder_result'] = UNKNOWN
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['IDENTITY_MISMATCH', 'PROCESS_HOLDERS_UNKNOWN'])
        facts = clean_facts()
        facts['process_holder_result'] = ['retire-harness-worker']
        facts['head_matches_record'] = False
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['HEAD_MISMATCH', 'PROCESS_HOLDERS_PRESENT'])


class MissingAndWrongTypeTests(unittest.TestCase):
    """A missing or wrong-typed fact refuses with its own reason, never passes."""

    def test_each_missing_fact_refuses_with_its_own_reason(self):
        for name in FACT_NAMES:
            with self.subTest(fact=name):
                facts = clean_facts()
                del facts[name]
                result = evaluate_retire_plan(facts)
                self.assertEqual(
                    result.refusal_reasons, ['FACT_MISSING_' + name.upper()])
                self.assertFalse(result.may_proceed)

    def test_empty_mapping_refuses_every_missing_fact_in_order(self):
        result = evaluate_retire_plan({})
        self.assertEqual(
            result.refusal_reasons, list(MISSING_FACT_REASONS))

    def test_each_wrong_type_refuses_with_its_own_reason(self):
        wrong_values = {
            'identity_match': 1,
            'head_matches_record': 0,
            'lease_state': 'expired',
            'lease_holder_is_self': 'yes',
            'worktree_clean': 'yes',
            'commits_published': 0,
            'commits_integrated': 1,
            'process_holder_result': ('retire-harness-worker',),
        }
        for name, value in wrong_values.items():
            with self.subTest(fact=name):
                result = evaluate_retire_plan(one_wrong_type(name, value))
                self.assertEqual(
                    result.refusal_reasons,
                    ['FACT_WRONG_TYPE_' + name.upper()])
                self.assertFalse(result.may_proceed)
        # Only the unknown sentinel and a list of holder strings are
        # valid for this fact: any other value -- including any other
        # string, a case-differing near-miss of the sentinel, or an
        # empty string -- is a wrong-type refusal, never a pass and
        # never a value reason.  ('unknown' itself is the sentinel and
        # is well-typed, so it is not part of this loop; see the
        # subTest below for how it is evaluated.)
        for value in ('', 'none', 'no holders', 'UNKNOWN', ' unknown ', 3,
                      None, True, [1], [None], [1.0], {}, {1: 2},
                      ('retire-harness-worker',)):
            with self.subTest(fact='process_holder_result', value=repr(value)):
                result = evaluate_retire_plan(
                    one_wrong_type('process_holder_result', value))
                self.assertEqual(result.refusal_reasons,
                                 ['FACT_WRONG_TYPE_PROCESS_HOLDER_RESULT'])
                self.assertFalse(result.may_proceed)
        # The sentinel itself is well-typed: it is evaluated as the
        # value-based unknown-holder reason, never as a wrong-type
        # refusal, and its spelling is exact (the near-miss above proves
        # that a case-differing string is a wrong-type refusal).
        sentinel = clean_facts()
        sentinel['process_holder_result'] = UNKNOWN
        self.assertEqual(
            evaluate_retire_plan(sentinel).refusal_reasons,
            ['PROCESS_HOLDERS_UNKNOWN'])
        self.assertFalse(UNKNOWN == 'UNKNOWN')

    def test_wrong_type_is_never_a_pass_and_never_a_value_reason(self):
        # A falsy wrong-typed value must not masquerade as a value-based
        # refusal, and an out-of-range lease state must not pass as clean.
        self.assertEqual(
            evaluate_retire_plan(
                one_wrong_type('identity_match', 0)).refusal_reasons,
            ['FACT_WRONG_TYPE_IDENTITY_MATCH'])
        self.assertEqual(
            evaluate_retire_plan(
                one_wrong_type('lease_state', 'expired')).refusal_reasons,
            ['FACT_WRONG_TYPE_LEASE_STATE'])
        self.assertEqual(
            evaluate_retire_plan(
                one_wrong_type('worktree_clean', '')).refusal_reasons,
            ['FACT_WRONG_TYPE_WORKTREE_CLEAN'])

    def test_missing_and_wrong_type_together_in_documented_order(self):
        facts = clean_facts()
        del facts['identity_match']
        facts['worktree_clean'] = 0
        facts['commits_integrated'] = 'maybe'
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['FACT_MISSING_IDENTITY_MATCH',
             'FACT_WRONG_TYPE_WORKTREE_CLEAN',
             'FACT_WRONG_TYPE_COMMITS_INTEGRATED'])

    def test_fact_level_refusal_never_hides_value_reasons(self):
        # A2: every reason that applies is returned together, never only
        # the first; a missing or wrong-typed fact must not suppress the
        # value-based refusals of the well-formed facts.
        facts = clean_facts()
        facts['identity_match'] = False
        del facts['head_matches_record']
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['FACT_MISSING_HEAD_MATCHES_RECORD', 'IDENTITY_MISMATCH'])

        facts = clean_facts()
        facts['identity_match'] = False
        facts['worktree_clean'] = 'yes'
        facts['process_holder_result'] = UNKNOWN
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['FACT_WRONG_TYPE_WORKTREE_CLEAN', 'IDENTITY_MISMATCH',
             'PROCESS_HOLDERS_UNKNOWN'])

        # A missing lease fact hides only the lease value reason.
        facts = clean_facts()
        facts['worktree_clean'] = False
        del facts['lease_state']
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['FACT_MISSING_LEASE_STATE', 'DIRTY_WORKTREE'])

        # A wrong-type commits fact hides only the commits value reason.
        facts = clean_facts()
        facts['identity_match'] = False
        facts['commits_published'] = 'yes'
        facts['commits_integrated'] = False
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['FACT_WRONG_TYPE_COMMITS_PUBLISHED', 'IDENTITY_MISMATCH'])

        # Even the fully-wrong-typed identity value keeps the other
        # value refusals visible.
        facts = clean_facts()
        facts['identity_match'] = 0
        facts['worktree_clean'] = False
        facts['process_holder_result'] = ['retire-harness-worker']
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['FACT_WRONG_TYPE_IDENTITY_MATCH', 'DIRTY_WORKTREE',
             'PROCESS_HOLDERS_PRESENT'])

    def test_non_mapping_facts_raises_type_error(self):
        for bad in (None, [], 'facts', 7):
            with self.subTest(value=repr(bad)):
                with self.assertRaises(TypeError):
                    evaluate_retire_plan(bad)


class DigestTests(unittest.TestCase):
    """The plan digest: hex SHA-256 over the canonical encoding."""

    def test_digest_is_hex_sha256_of_the_canonical_encoding(self):
        facts = clean_facts()
        result = evaluate_retire_plan(facts)
        self.assertRegex(result.digest, _HEX64)
        expected = hashlib.sha256(
            canonical_facts(facts).encode('utf-8')).hexdigest()
        self.assertEqual(result.digest, expected)

    def test_digest_equal_for_equal_facts_regardless_of_mapping_order(self):
        facts = clean_facts()
        reordered = {}
        for name in reversed(FACT_NAMES):
            reordered[name] = facts[name]
        self.assertEqual(evaluate_retire_plan(facts).digest,
                         evaluate_retire_plan(reordered).digest)
        self.assertEqual(canonical_facts(facts), canonical_facts(reordered))

    def test_digest_changes_when_any_fact_differs(self):
        facts = clean_facts()
        base = evaluate_retire_plan(facts).digest
        for name in FACT_NAMES:
            with self.subTest(fact=name, kind='value'):
                mutated = dict(facts)
                mutated[name] = mutate(name, facts[name])
                self.assertNotEqual(evaluate_retire_plan(mutated).digest,
                                    base)
            with self.subTest(fact=name, kind='missing'):
                mutated = dict(facts)
                del mutated[name]
                self.assertNotEqual(evaluate_retire_plan(mutated).digest,
                                    base)
            with self.subTest(fact=name, kind='wrong_type'):
                mutated = dict(facts)
                mutated[name] = 1 if isinstance(facts[name], (bool, int)) \
                    else 'nope'
                self.assertNotEqual(evaluate_retire_plan(mutated).digest,
                                    base)

    def test_digest_covers_extra_and_unrelated_keys(self):
        base = evaluate_retire_plan(clean_facts()).digest
        extra = clean_facts()
        extra['note'] = 'synthetic'
        self.assertNotEqual(evaluate_retire_plan(extra).digest, base)
        odd = clean_facts()
        odd[('identity_match', 'backup')] = True
        self.assertNotEqual(evaluate_retire_plan(odd).digest, base)

    def test_non_string_key_is_refused_with_its_own_reason(self):
        # Extra fact keys must be strings; a non-string key is a refusal
        # of its own (reported once), and a tuple key is pinned here.
        facts = clean_facts()
        facts[('x',)] = True
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['FACT_KEY_NOT_A_STRING'])
        facts = clean_facts()
        facts[1] = True
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['FACT_KEY_NOT_A_STRING'])
        # Several non-string keys still report the reason once.
        facts = clean_facts()
        facts[('x',)] = True
        facts[('y',)] = False
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['FACT_KEY_NOT_A_STRING'])
        # A non-string key never hides value reasons of other facts.
        facts = clean_facts()
        facts[('x',)] = True
        facts['worktree_clean'] = False
        self.assertEqual(
            evaluate_retire_plan(facts).refusal_reasons,
            ['FACT_KEY_NOT_A_STRING', 'DIRTY_WORKTREE'])

    def test_distinct_keys_can_never_encode_alike(self):
        # A literal string key that *looks like* the canonical marker of
        # the tuple key ('x',) must still digest differently, and any
        # two distinct extra keys must digest differently: no two
        # distinct keys can ever encode alike.
        tuple_key = clean_facts()
        tuple_key[('x',)] = True
        marker = clean_facts()
        marker['<non-str-key:' + repr(('x',)) + '>'] = True
        self.assertNotEqual(evaluate_retire_plan(tuple_key).digest,
                            evaluate_retire_plan(marker).digest)
        a = clean_facts()
        a['x'] = True
        b = clean_facts()
        b['y'] = True
        self.assertNotEqual(evaluate_retire_plan(a).digest,
                            evaluate_retire_plan(b).digest)

    def test_digest_differs_between_refusal_and_clean_facts(self):
        self.assertNotEqual(evaluate_retire_plan(clean_facts()).digest,
                            evaluate_retire_plan(everything_wrong()).digest)


class WrongTypedDigestTests(unittest.TestCase):
    """Digests of distinct wrong-typed facts never collide (A8)."""

    def _refused_digest(self, name, value):
        result = evaluate_retire_plan(one_wrong_type(name, value))
        self.assertEqual(result.refusal_reasons,
                         ['FACT_WRONG_TYPE_' + name.upper()])
        self.assertRegex(result.digest, _HEX64)
        return result.digest

    def test_distinct_objects_with_the_same_text_form_never_collide(self):
        first, second = SameText(), SameText()
        self.assertIsNot(first, second)
        self.assertEqual(repr(first), repr(second))
        self.assertEqual(str(first), str(second))
        for name in FACT_NAMES:
            with self.subTest(fact=name):
                self.assertNotEqual(self._refused_digest(name, first),
                                    self._refused_digest(name, second))
        # Inside a container as well.
        self.assertNotEqual(
            self._refused_digest('process_holder_result', [first]),
            self._refused_digest('process_holder_result', [second]))

    def test_the_same_object_always_gives_the_same_digest(self):
        value = SameText()
        self.assertEqual(self._refused_digest('identity_match', value),
                         self._refused_digest('identity_match', value))
        facts = one_wrong_type('worktree_clean', value)
        reordered = dict(reversed(list(facts.items())))
        self.assertEqual(evaluate_retire_plan(facts).digest,
                         evaluate_retire_plan(reordered).digest)

    def test_equal_built_in_wrong_values_give_equal_digests(self):
        # Two distinct but equal built-in values are equal facts.
        self.assertEqual(
            self._refused_digest('identity_match', [1, 'a', (2.5, None)]),
            self._refused_digest('identity_match', [1, 'a', (2.5, None)]))
        self.assertEqual(
            self._refused_digest('lease_state', {'b': 1, 'a': 2}),
            self._refused_digest('lease_state', {'a': 2, 'b': 1}))

    def test_wrong_values_alike_in_text_or_json_never_collide(self):
        cyclic = []
        cyclic.append(cyclic)
        values = [
            1, 1.0, '1', b'1', bytearray(b'1'), [1], (1,), {1}, frozenset({1}),
            {1: 2}, {'1': 2}, 'x', PlainStr('x'), ['a'], ('a',),
            [('a',)], [['a']], [PlainStr('a')], None, 'None', 0, -0.0, 0.0,
            '', [], (), {}, cyclic, [[]], [cyclic],
            SameText(), SameText(), Tripwire(), Tripwire(),
            float('nan'), float('nan'), [float('nan')], [float('nan')],
            float('inf'), float('-inf'), 'nan', '\ud800', '\ud801',
            PlainStr('x'), 1 + 0j, object(), object(),
        ]
        # An exact list of exact strings is a well-typed holder result, so
        # those values are wrong-typed only for the boolean fact.
        holder_values = [
            value for value in values
            if not (type(value) is list
                    and all(type(item) is str for item in value))]
        self.assertEqual(len(holder_values), len(values) - 2)
        self.assertEqual(len({id(value) for value in values}), len(values))
        for name, candidates in (('identity_match', values),
                                 ('process_holder_result', holder_values)):
            with self.subTest(fact=name):
                digests = [self._refused_digest(name, value)
                           for value in candidates]
                self.assertEqual(len(set(digests)), len(candidates))

    @staticmethod
    def _nested(leaf, depth):
        value = leaf
        for _ in range(depth):
            value = [value]
        return value

    def test_deep_values_are_encoded_by_content_at_any_depth(self):
        # Two separately built but equal deep values are equal facts, and
        # a deep value with a different leaf is a different fact; nesting
        # far beyond the interpreter recursion limit is still encoded.
        for depth in (500, sys.getrecursionlimit() * 20):
            with self.subTest(depth=depth):
                deep = self._nested('leaf', depth)
                same = self._nested('leaf', depth)
                other = self._nested('leaf-2', depth)
                self.assertEqual(self._refused_digest('identity_match', deep),
                                 self._refused_digest('identity_match', same))
                self.assertNotEqual(
                    self._refused_digest('identity_match', deep),
                    self._refused_digest('identity_match', other))
                self.assertNotEqual(
                    self._refused_digest('identity_match', deep),
                    self._refused_digest('identity_match',
                                         self._nested('leaf', depth + 1)))

    def test_shared_subtrees_are_encoded_once(self):
        # A value whose tree form has 2**200 leaves but only 200 distinct
        # nodes finishes, and equals a separately built equal value.
        def doubled(leaf):
            value = [leaf]
            for _ in range(200):
                value = [value, value]
            return value
        self.assertEqual(
            self._refused_digest('identity_match', doubled('leaf')),
            self._refused_digest('identity_match', doubled('leaf')))
        self.assertNotEqual(
            self._refused_digest('identity_match', doubled('leaf')),
            self._refused_digest('identity_match', doubled('leaf-2')))

    def test_self_containing_values_are_refused_with_a_digest(self):
        cyclic = {}
        cyclic['self'] = cyclic
        self.assertEqual(self._refused_digest('worktree_clean', cyclic),
                         self._refused_digest('worktree_clean', cyclic))
        twin = {}
        twin['self'] = twin
        self.assertEqual(self._refused_digest('worktree_clean', cyclic),
                         self._refused_digest('worktree_clean', twin))
        other = {}
        other['other'] = other
        self.assertNotEqual(self._refused_digest('worktree_clean', cyclic),
                            self._refused_digest('worktree_clean', other))


class NanDigestTests(unittest.TestCase):
    """NaN facts follow Python mapping equality: by identity (F1)."""

    def _digest(self, value):
        result = evaluate_retire_plan(one_wrong_type('identity_match', value))
        self.assertEqual(result.refusal_reasons,
                         ['FACT_WRONG_TYPE_IDENTITY_MATCH'])
        return result.digest

    def test_distinct_nan_objects_never_collide(self):
        first, second = float('nan'), float('nan')
        self.assertIsNot(first, second)
        self.assertEqual(first.hex(), second.hex())
        # Python itself treats these as different mapping values.
        self.assertNotEqual({'k': first}, {'k': second})
        self.assertNotEqual(self._digest(first), self._digest(second))
        self.assertNotEqual(self._digest([first]), self._digest([second]))
        self.assertNotEqual(self._digest({'k': first}),
                            self._digest({'k': second}))

    def test_the_same_nan_object_always_gives_the_same_digest(self):
        value = float('nan')
        self.assertEqual({'k': value}, {'k': value})
        self.assertEqual(self._digest(value), self._digest(value))
        self.assertEqual(self._digest([value, 1]), self._digest([value, 1]))

    def test_nan_never_collides_with_other_floats(self):
        digests = {self._digest(value) for value in (
            float('nan'), float('inf'), float('-inf'), 0.0, -0.0, 'nan')}
        self.assertEqual(len(digests), 6)


_OPAQUE_ENTRIES = evaluate_retire_plan.__globals__['_OPAQUE_ENTRIES']


def _fresh_nan():
    """A new NaN float object on every call."""
    return float('nan')


class OpaqueRegistryBoundTests(unittest.TestCase):
    """Opaque values are not retained after release (F2), the same live
    object keeps its digest, and a released object's digest is never
    handed to a later object (A8)."""

    FACTORIES = (
        ('weakly referenceable', SameText),
        ('str subclass', lambda: PlainStr('x')),
        ('nan float', _fresh_nan),
        ('plain object', object),
    )

    def _settled_size(self):
        gc.collect()
        evaluate_retire_plan(clean_facts())
        return len(_OPAQUE_ENTRIES)

    def test_released_opaque_values_are_not_retained(self):
        for label, factory in self.FACTORIES:
            with self.subTest(kind=label):
                before = self._settled_size()
                for _ in range(300):
                    evaluate_retire_plan(
                        one_wrong_type('identity_match', factory()))
                    evaluate_retire_plan(one_wrong_type(
                        'process_holder_result', ['worker', factory()]))
                self.assertEqual(self._settled_size(), before)

    def test_registry_does_not_keep_weakly_referenceable_values_alive(self):
        value = SameText()
        probe = weakref.ref(value)
        evaluate_retire_plan(one_wrong_type('identity_match', value))
        del value
        gc.collect()
        self.assertIsNone(probe())

    def test_live_value_keeps_its_digest_across_other_evaluations(self):
        for label, factory in self.FACTORIES:
            with self.subTest(kind=label):
                held = factory()
                first = evaluate_retire_plan(
                    one_wrong_type('identity_match', held)).digest
                for _ in range(50):
                    evaluate_retire_plan(
                        one_wrong_type('identity_match', factory()))
                gc.collect()
                self.assertEqual(
                    evaluate_retire_plan(
                        one_wrong_type('identity_match', held)).digest,
                    first)

    def test_released_values_never_share_a_digest_with_later_values(self):
        # Each object is released before the next is made, so later
        # objects commonly reuse an earlier address; every digest must
        # still be distinct.
        for label, factory in self.FACTORIES:
            with self.subTest(kind=label):
                digests = []
                for _ in range(200):
                    digests.append(evaluate_retire_plan(
                        one_wrong_type('identity_match', factory())).digest)
                self.assertEqual(len(set(digests)), len(digests))


class NoMethodCallTests(unittest.TestCase):
    """A wrong-typed fact is refused without calling its methods (A9)."""

    def setUp(self):
        del _TRIPWIRE_CALLS[:]
        self.addCleanup(_TRIPWIRE_CALLS.clear)

    def _assert_refused_without_calls(self, name, value):
        facts = one_wrong_type(name, value)
        del _TRIPWIRE_CALLS[:]
        result = evaluate_retire_plan(facts)
        self.assertEqual(_TRIPWIRE_CALLS, [])
        self.assertEqual(result.refusal_reasons,
                         ['FACT_WRONG_TYPE_' + name.upper()])
        self.assertRegex(result.digest, _HEX64)
        self.assertEqual(
            result.digest,
            hashlib.sha256(canonical_facts(facts).encode('utf-8')).hexdigest())
        self.assertEqual(_TRIPWIRE_CALLS, [])

    def test_tripwire_really_trips(self):
        # Guard against a tripwire that records nothing.
        with self.assertRaises(AssertionError):
            bool(Tripwire())
        self.assertEqual(_TRIPWIRE_CALLS, ['__bool__'])

    def test_opaque_value_methods_are_never_called(self):
        for name in FACT_NAMES:
            with self.subTest(fact=name):
                self._assert_refused_without_calls(name, Tripwire())

    def test_str_subclass_is_wrong_type_without_comparison(self):
        for word in ('none', 'held', UNKNOWN, 'synthetic'):
            for name in ('lease_state', 'process_holder_result'):
                with self.subTest(fact=name, word=word):
                    self._assert_refused_without_calls(
                        name, TripwireStr(word))

    def test_list_subclass_is_wrong_type_without_iteration(self):
        for items in ([], ['retire-harness-worker']):
            with self.subTest(items=len(items)):
                self._assert_refused_without_calls(
                    'process_holder_result', TripwireList(items))

    def test_methods_of_nested_values_are_never_called(self):
        self._assert_refused_without_calls(
            'process_holder_result', ['retire-harness-worker', Tripwire()])
        self._assert_refused_without_calls(
            'identity_match', {'nested': (Tripwire(), [TripwireStr('a')])})


class PurityTests(unittest.TestCase):
    """No processes, no file access, no environment, no writes anywhere."""

    def _blocked_io(self):
        def boom(*args, **kwargs):
            raise AssertionError(
                'evaluator attempted I/O, process or environment access: '
                + repr(args))

        env = mock.MagicMock(name='os.environ')
        env.get.side_effect = boom
        env.__getitem__.side_effect = boom
        env.__contains__.side_effect = boom

        return (
            mock.patch('subprocess.Popen', side_effect=boom),
            mock.patch('subprocess.run', side_effect=boom),
            mock.patch('subprocess.call', side_effect=boom),
            mock.patch('subprocess.check_call', side_effect=boom),
            mock.patch('subprocess.check_output', side_effect=boom),
            mock.patch('subprocess.getoutput', side_effect=boom),
            mock.patch('subprocess.getstatusoutput', side_effect=boom),
            mock.patch('os.system', side_effect=boom),
            mock.patch('os.open', side_effect=boom),
            mock.patch('os.mkdir', side_effect=boom),
            mock.patch('os.makedirs', side_effect=boom),
            mock.patch('os.remove', side_effect=boom),
            mock.patch('os.unlink', side_effect=boom),
            mock.patch('os.rename', side_effect=boom),
            mock.patch('os.rmdir', side_effect=boom),
            mock.patch('builtins.open', side_effect=boom),
            mock.patch('os.getenv', side_effect=boom),
            mock.patch('os.environ', env),
        )

    def test_refusal_evaluation_touches_no_process_file_or_env(self):
        import contextlib
        with contextlib.ExitStack() as stack:
            for ctx in self._blocked_io():
                stack.enter_context(ctx)
            self.assertEqual(
                evaluate_retire_plan(clean_facts()).refusal_reasons, [])
            self.assertEqual(
                evaluate_retire_plan(everything_wrong()).refusal_reasons,
                [reason for reason in VALUE_REASONS
                 if reason != 'PROCESS_HOLDERS_UNKNOWN'])
            self.assertEqual(
                evaluate_retire_plan({}).refusal_reasons,
                list(MISSING_FACT_REASONS))

    def test_cwd_independence(self):
        original = os.getcwd()
        expected = evaluate_retire_plan(clean_facts()).digest
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                digest = evaluate_retire_plan(clean_facts()).digest
            finally:
                os.chdir(original)
            self.assertEqual(digest, expected)
        self.assertFalse(Path(tmp).exists())

    def test_sources_contain_no_bytecode_write_switch(self):
        self.assertNotIn(
            _BYTECODE_SWITCH, inspect.getsource(retire_plan))
        self.assertNotIn(
            _BYTECODE_SWITCH, inspect.getsource(sys.modules[__name__]))

    def test_extra_keys_never_pass_or_error(self):
        facts = clean_facts()
        facts['note'] = 'synthetic'
        result = evaluate_retire_plan(facts)
        self.assertEqual(result.refusal_reasons, [])
        self.assertTrue(result.may_proceed)


class DependencyTests(unittest.TestCase):
    """Standard library only; no other TreeGuard module is imported."""

    @staticmethod
    def _imported_top_levels(source):
        names = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names.update(alias.name.partition('.')[0]
                             for alias in node.names)
            elif (isinstance(node, ast.ImportFrom) and node.module
                  and node.level == 0):
                names.add(node.module.partition('.')[0])
        return names

    @staticmethod
    def _stdlib_names():
        if hasattr(sys, 'stdlib_module_names'):
            return set(sys.stdlib_module_names)
        # Fallback for interpreters before 3.10: builtins plus the
        # standard-library modules these two files import.
        return set(sys.builtin_module_names) | {
            'ast', 'collections', 'contextlib', 'dataclasses', 'gc',
            'hashlib', 'importlib', 'inspect', 'itertools', 'os', 'pathlib',
            'subprocess', 'sys', 'tempfile', 'threading', 'unittest',
            'weakref',
        }

    def test_module_imports_only_the_standard_library(self):
        imported = self._imported_top_levels(inspect.getsource(retire_plan))
        stdlib = self._stdlib_names()
        self.assertTrue(imported <= stdlib, imported - stdlib)
        self.assertNotIn('treeguard', imported)

    def test_this_test_uses_only_stdlib_and_the_module_under_test(self):
        imported = self._imported_top_levels(
            inspect.getsource(sys.modules[__name__]))
        allowed = self._stdlib_names() | {'treeguard'}
        self.assertTrue(imported <= allowed, imported - allowed)


class DiscoveryLayoutTests(unittest.TestCase):
    """Discovered by stdlib unittest without a package marker file."""

    def test_no_package_marker_file_in_discovered_directories(self):
        self.assertFalse((_TESTS_DIR / '__init__.py').is_file())
        self.assertFalse((_PACKAGE_DIR / '__init__.py').is_file())

    def test_module_loaded_from_the_source_tree(self):
        self.assertIn('treeguard', sys.modules)
        self.assertTrue(retire_plan.__file__.startswith(
            str(_PACKAGE_DIR) + os.sep))


if __name__ == '__main__':
    unittest.main()

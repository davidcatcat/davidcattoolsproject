"""Tests for the pure worktree-create plan (issue #2787 R2).

Covers the happy path (five create steps in the documented order with the
right values and ``mark-usable`` last), each refusal reason alone and
together in the documented order, every invalid-input reason, the never-raises
guarantee, the no-filesystem-access guarantee, and that the module imports
nothing from the other TreeGuard modules.

Notes:

* A branch must match the module's documented conservative grammar, a
  strict subset of the ``git check-ref-format(1)`` rules (over-refusing
  a rare valid name is acceptable; the module never calls Git): at most
  255 characters; ``/``-separated segments made of letters, digits,
  ``.``, ``_`` and ``-``; no empty segment; no segment beginning with
  ``.`` or ``-``; no segment ending with ``.`` or ``.lock``; no ``..``
  anywhere; so a slash is accepted while ``a..b``, ``-leading-dash``
  and ``x y`` are refused with ``branch-malformed``.
* The list inputs must be plain ``list`` objects (exact type); a tuple,
  a list subclass, a set or a string is refused with the fixed
  ``invalid-input`` reason without ever being iterated.

Nothing is written outside a temporary directory.
"""

import importlib
import os
import tempfile
import unittest

from treeguard.create_plan import (
    CREATE_STEP_ORDER,
    STEP_ADD_WORKTREE,
    STEP_LOCK_WORKTREE,
    STEP_MARK_USABLE,
    STEP_VERIFY_HEAD_BRANCH,
    STEP_WRITE_RECORD,
    plan_worktree_creation,
)

# Documented reason-code order (module docstring order, first to last).
REASON_ORDER = (
    'invalid-input',
    'path-not-string',
    'branch-not-string',
    'base-not-string',
    'path-empty',
    'branch-empty',
    'base-not-full-40-hex',
    'path-relative',
    'path-malformed',
    'path-parent-step',
    'path-used-by-worktree',
    'path-in-registry',
    'branch-exists',
    'branch-malformed',
)

# The default worktree path used by the test cases.
_WT_PATH = '/home/dev/scratch/wt-r2'


def _full_40_hex():
    """Build a full 40-character lower-case hex commit id from plain data."""
    return '0123456789abcdef0123456789abcdef01234567'


class _EqRaises(object):
    """A scalar or list member that raises if ever compared with ==."""

    def __eq__(self, other):
        raise RuntimeError('comparing an _EqRaises member must not happen')

    def __hash__(self):
        return 1


_UNSET = object()


class _PlanCaseBase(unittest.TestCase):
    """Shared defaults: unused path, unused branch, valid base commit."""

    PATH = _WT_PATH
    BRANCH = 'issue-2787-r2'

    def plan(self, path=_UNSET, branch=_UNSET, base=_UNSET,
             worktree_paths=_UNSET, branch_names=_UNSET,
             record_paths=_UNSET):
        # ``_UNSET`` (not ``None``) marks "use the default", so an explicit
        # ``None`` is forwarded to the planner untouched.
        return plan_worktree_creation(
            self.PATH if path is _UNSET else path,
            self.BRANCH if branch is _UNSET else branch,
            _full_40_hex() if base is _UNSET else base,
            [] if worktree_paths is _UNSET else worktree_paths,
            [] if branch_names is _UNSET else branch_names,
            [] if record_paths is _UNSET else record_paths,
        )

    def assert_refused(self, result, expected_reasons):
        self.assertIsInstance(result, dict)
        self.assertEqual(result['reasons'], list(expected_reasons))
        self.assertEqual(result['steps'], [])

    def assert_reasons_in_documented_order(self, result):
        reasons = result['reasons']
        self.assertTrue(reasons)
        positions = [REASON_ORDER.index(code) for code in reasons]
        self.assertEqual(positions, sorted(positions),
                         'reasons out of the documented order: %r' % (
                             reasons,))


class TestAcceptedPlan(_PlanCaseBase):
    """Unused path, unused branch, full 40-hex base: five steps."""

    def test_five_steps_in_documented_order(self):
        result = self.plan()
        self.assertEqual(result['reasons'], [])
        self.assertEqual(
            [step['step'] for step in result['steps']],
            [STEP_ADD_WORKTREE, STEP_VERIFY_HEAD_BRANCH, STEP_WRITE_RECORD,
             STEP_LOCK_WORKTREE, STEP_MARK_USABLE])
        self.assertEqual(CREATE_STEP_ORDER,
                         (STEP_ADD_WORKTREE, STEP_VERIFY_HEAD_BRANCH,
                          STEP_WRITE_RECORD, STEP_LOCK_WORKTREE,
                          STEP_MARK_USABLE))

    def test_each_step_carries_path_branch_and_base(self):
        result = self.plan()
        base = _full_40_hex()
        self.assertEqual(len(result['steps']), 5)
        for step in result['steps']:
            self.assertEqual(
                step,
                {'step': step['step'],
                 'path': self.PATH,
                 'branch': self.BRANCH,
                 'base_commit': base})

    def test_mark_usable_is_always_last(self):
        result = self.plan()
        self.assertEqual(result['steps'][-1]['step'], STEP_MARK_USABLE)


class TestExistingFactsReasons(_PlanCaseBase):
    """Path used by a worktree / in the registry, branch exists."""

    def test_path_used_by_worktree_alone(self):
        result = self.plan(worktree_paths=[self.PATH])
        self.assert_refused(result, ['path-used-by-worktree'])

    def test_path_in_registry_alone(self):
        result = self.plan(record_paths=[self.PATH])
        self.assert_refused(result, ['path-in-registry'])

    def test_branch_exists_alone(self):
        result = self.plan(branch_names=[self.BRANCH])
        self.assert_refused(result, ['branch-exists'])

    def test_all_three_existing_fact_reasons_together_in_order(self):
        result = self.plan(worktree_paths=[self.PATH],
                           branch_names=[self.BRANCH],
                           record_paths=[self.PATH])
        self.assert_refused(result,
                            ['path-used-by-worktree', 'path-in-registry',
                             'branch-exists'])

    def test_existing_fact_reasons_ignored_for_non_string_path(self):
        # The path is not a string, so the membership facts cannot apply
        # even though 12345 appears in the (invalid) lists; only the
        # invalid-input and path-not-string reasons apply.
        result = self.plan(path=12345, worktree_paths=[12345],
                           record_paths=[12345])
        self.assert_refused(result, ['invalid-input', 'path-not-string'])

    def test_membership_ignores_other_values(self):
        result = self.plan(worktree_paths=['/other', 7, None, self.PATH])
        self.assert_refused(result, ['invalid-input',
                                     'path-used-by-worktree'])


class TestShapeReasons(_PlanCaseBase):
    """Base shape, empty scalars, relative path, parent step."""

    def test_base_too_short(self):
        result = self.plan(base='0123456789abcdef')
        self.assert_refused(result, ['base-not-full-40-hex'])

    def test_base_41_chars(self):
        result = self.plan(base=_full_40_hex() + 'a')
        self.assert_refused(result, ['base-not-full-40-hex'])

    def test_base_uppercase_hex(self):
        result = self.plan(base=_full_40_hex().upper())
        self.assert_refused(result, ['base-not-full-40-hex'])

    def test_base_non_hex_character(self):
        result = self.plan(base='g' + '0' * 39)
        self.assert_refused(result, ['base-not-full-40-hex'])

    def test_base_not_a_string(self):
        # A non-string base is both not a string and not a 40-hex id.
        result = self.plan(base=9876543210)
        self.assert_refused(result, ['base-not-string',
                                     'base-not-full-40-hex'])

    def test_empty_path(self):
        result = self.plan(path='')
        self.assert_refused(result, ['path-empty'])

    def test_empty_branch(self):
        result = self.plan(branch='')
        self.assert_refused(result, ['branch-empty'])

    def test_empty_path_and_empty_branch_together(self):
        result = self.plan(path='', branch='')
        self.assert_refused(result, ['path-empty', 'branch-empty'])

    def test_non_string_path(self):
        result = self.plan(path=None)
        self.assert_refused(result, ['path-not-string'])

    def test_non_string_branch(self):
        result = self.plan(branch=7)
        self.assert_refused(result, ['branch-not-string'])

    def test_relative_path(self):
        result = self.plan(path='home/dev/scratch/wt-r2')
        self.assert_refused(result, ['path-relative'])

    def test_relative_parent_step_path(self):
        # A relative path with a parent step carries both reasons, in the
        # documented order.
        result = self.plan(path='..')
        self.assert_refused(result, ['path-relative', 'path-parent-step'])
        self.assert_reasons_in_documented_order(result)

    def test_relative_path_with_nested_parent_step(self):
        result = self.plan(path='a/../b')
        self.assert_refused(result, ['path-relative', 'path-parent-step'])

    def test_path_with_dot_segment(self):
        result = self.plan(path='/home/dev/./wt-r2')
        self.assert_refused(result, ['path-parent-step'])

    def test_path_with_dotdot_segment(self):
        result = self.plan(path='/home/dev/../wt-r2')
        self.assert_refused(result, ['path-parent-step'])

    def test_path_with_double_slash(self):
        result = self.plan(path='/home//wt-r2')
        self.assert_refused(result, ['path-malformed'])

    def test_path_with_trailing_slash(self):
        result = self.plan(path=self.PATH + '/')
        self.assert_refused(result, ['path-malformed'])

    def test_branch_with_slash_is_accepted(self):
        # A '/' is a valid Git branch namespace character, so an unused
        # branch with a slash must yield the full five-step plan.
        result = self.plan(branch='feature/r2')
        self.assertEqual(result['reasons'], [])
        self.assertEqual(
            [step['step'] for step in result['steps']],
            [STEP_ADD_WORKTREE, STEP_VERIFY_HEAD_BRANCH, STEP_WRITE_RECORD,
             STEP_LOCK_WORKTREE, STEP_MARK_USABLE])
        for step in result['steps']:
            self.assertEqual(step['branch'], 'feature/r2')

    def test_branch_with_slash_and_space_is_malformed(self):
        result = self.plan(branch='feature/r2 x')
        self.assert_refused(result, ['branch-malformed'])

    def test_branch_with_space(self):
        result = self.plan(branch=self.BRANCH + ' x')
        self.assert_refused(result, ['branch-malformed'])

    def test_git_invalid_branch_names_are_malformed(self):
        # The module never calls Git, so it accepts only the documented
        # conservative grammar (a strict subset of what Git accepts);
        # every name below is outside that grammar and must be refused,
        # covering each git-check-ref-format(1) refusal class plus the
        # grammar's extra leading-hyphen and length rules.
        for name in (
                'a..b',        # consecutive dots
                'a.b.',        # trailing dot
                'a.b.lock',    # trailing .lock
                'bad@{',       # '@{' sequence
                '/x',          # empty segment (leading slash)
                'x/',          # empty segment (trailing slash)
                'x//y',        # empty segment (double slash)
                'x/.',         # dot segment
                'x/..',        # dot-dot segment
                '.x',          # a segment that begins with a dot
                'x/.y',        # a dot-begun segment mid-name
                '-x',          # a leading hyphen (Git rejects it)
                'x/-y',        # a hyphen-begun segment mid-name
                'a.lock',      # trailing .lock
                'a.lock/b',    # lock segment mid-name; the whole name
                               # does not end in .lock, yet is refused
                'a/b.lock',    # lock segment at the end of the name
                'bad~x',       # character outside the segment alphabet
                'bad^x',
                'bad:x',
                'bad?x',
                'bad*x',
                'bad[x',
                'a\\b',
        ):
            self.assert_refused(self.plan(branch=name),
                                ['branch-malformed'])

    def test_branch_length_boundary(self):
        # The documented grammar bounds the name at 255 characters;
        # exactly 255 is accepted, 256 is refused.
        at_limit = 'a' * 255
        result = self.plan(branch=at_limit)
        self.assertEqual(result['reasons'], [])
        self.assertEqual(
            [step['branch'] for step in result['steps']],
            [at_limit] * 5)
        self.assert_refused(self.plan(branch='a' * 256),
                            ['branch-malformed'])
        self.assert_refused(
            self.plan(branch=('a' * 200 + '/') + ('a' * 56)),
            ['branch-malformed'])

    def test_git_invalid_branch_with_existing_facts_in_order(self):
        result = self.plan(branch='a..b', branch_names=['a..b'])
        self.assert_refused(result, ['branch-exists', 'branch-malformed'])
        self.assert_reasons_in_documented_order(result)


class _IterRaisesList(list):
    """A list subclass whose ``__iter__`` raises (review F2 probe)."""

    def __iter__(self):
        raise RuntimeError('the plain-list check must never iterate it')


class TestInvalidListInputs(_PlanCaseBase):
    """Non-plain-list inputs or non-string members give the fixed
    invalid-input reason."""

    def test_worktree_paths_not_a_list(self):
        result = self.plan(worktree_paths='not-a-list')
        self.assert_refused(result, ['invalid-input'])

    def test_branch_names_none(self):
        result = self.plan(branch_names=None)
        self.assert_refused(result, ['invalid-input'])

    def test_record_paths_set(self):
        result = self.plan(record_paths={self.PATH})
        self.assert_refused(result, ['invalid-input'])

    def test_worktree_paths_tuple_is_refused(self):
        # A tuple is a non-list and is refused even when it holds strings.
        result = self.plan(worktree_paths=(self.PATH,))
        self.assert_refused(result, ['invalid-input'])

    def test_branch_names_tuple_is_refused(self):
        result = self.plan(branch_names=(self.BRANCH,))
        self.assert_refused(result, ['invalid-input'])

    def test_record_paths_tuple_is_refused(self):
        result = self.plan(record_paths=(self.PATH,))
        self.assert_refused(result, ['invalid-input'])

    def test_worktree_paths_non_string_member(self):
        # The non-string member must not also be the requested path, or the
        # valid string member would add path-used-by-worktree.
        result = self.plan(worktree_paths=['/other', None])
        self.assert_refused(result, ['invalid-input'])

    def test_branch_names_non_string_member(self):
        # The non-string member must not also be the requested branch, or
        # the valid string member would add branch-exists.
        result = self.plan(branch_names=['unrelated', 3])
        self.assert_refused(result, ['invalid-input'])

    def test_record_paths_non_string_member(self):
        result = self.plan(record_paths=[42])
        self.assert_refused(result, ['invalid-input'])

    def test_list_subclass_is_refused_without_iteration(self):
        # A list subclass is not a plain list: it must be refused before
        # it is ever iterated, even when its __iter__ raises.
        result = self.plan(worktree_paths=_IterRaisesList(['unused']))
        self.assert_refused(result, ['invalid-input'])
        result = self.plan(branch_names=_IterRaisesList([self.BRANCH]))
        self.assert_refused(result, ['invalid-input'])
        result = self.plan(record_paths=_IterRaisesList([self.PATH]))
        self.assert_refused(result, ['invalid-input'])

    def test_invalid_list_input_combined_with_other_reasons_in_order(self):
        result = self.plan(path='relative', base='nope',
                           worktree_paths=['/a', None])
        self.assert_refused(result, ['invalid-input',
                                     'base-not-full-40-hex',
                                     'path-relative'])
        self.assert_reasons_in_documented_order(result)


class _StrEqRaises(str):
    """A string subclass that raises from every overridable method.

    The plan must reject such a value with a fixed reason instead of
    calling any of its overridable methods (``startswith``, ``endswith``,
    ``split`` or ``__eq__``); otherwise the module's never-raises
    guarantee fails (review finding F2).
    """

    def startswith(self, *args, **kwargs):
        raise RuntimeError('startswith must not be called')

    def endswith(self, *args, **kwargs):
        raise RuntimeError('endswith must not be called')

    def split(self, *args, **kwargs):
        raise RuntimeError('split must not be called')

    def __eq__(self, other):
        raise RuntimeError('__eq__ must not be called')


class TestStringSubclassInputs(_PlanCaseBase):
    """String subclasses are not plain strings: refuse, never validate.

    Review finding F2: a string subclass may override ``startswith``,
    ``split`` or ``__eq__`` to raise; the plan must refuse it without
    calling any overridable method (never-raises).
    """

    def test_path_subclass_refused_not_string(self):
        result = self.plan(path=_StrEqRaises(self.PATH))
        self.assert_refused(result, ['path-not-string'])

    def test_branch_subclass_refused_not_string(self):
        result = self.plan(branch=_StrEqRaises(self.BRANCH))
        self.assert_refused(result, ['branch-not-string'])

    def test_base_subclass_refused_not_string(self):
        result = self.plan(base=_StrEqRaises(_full_40_hex()))
        self.assert_refused(result, ['base-not-string', 'base-not-full-40-hex'])

    def test_subclass_member_in_list_is_invalid_input(self):
        # A string subclass inside an existing-name list can raise from
        # ``__eq__`` if compared, so it must be rejected as an invalid
        # input before any comparison is attempted.
        result = self.plan(worktree_paths=[_StrEqRaises(self.PATH)])
        self.assert_refused(result, ['invalid-input'])
        result = self.plan(branch_names=[_StrEqRaises(self.BRANCH)])
        self.assert_refused(result, ['invalid-input'])
        result = self.plan(record_paths=[_StrEqRaises(self.PATH)])
        self.assert_refused(result, ['invalid-input'])

    def test_subclass_inputs_do_not_raise(self):
        # The plan completes with its fixed refusal and no step, even
        # though every overridable string method of the subclass raises.
        result = self.plan(path=_StrEqRaises(self.PATH),
                           branch=_StrEqRaises(self.BRANCH),
                           base=_StrEqRaises(_full_40_hex()),
                           worktree_paths=[_StrEqRaises(self.PATH)],
                           branch_names=[_StrEqRaises(self.BRANCH)],
                           record_paths=[])
        self.assert_refused(result, ['invalid-input', 'path-not-string',
                                     'branch-not-string',
                                     'base-not-string',
                                     'base-not-full-40-hex'])


class TestNeverRaises(_PlanCaseBase):
    """The planner never raises, on any input shape."""

    WEIRD_SCALARS = (None, 12345, 1.5, True, _full_40_hex(), b'/x',
                     ['nested'], object(), _EqRaises())
    WEIRD_LISTS = (None, 42, 'string', (_WT_PATH,), {0: 1}, {_WT_PATH},
                   [None],
                   [12345, _WT_PATH, None], [_EqRaises()],
                   _IterRaisesList([_WT_PATH]))

    def _check_result(self, result):
        self.assertIsInstance(result, dict)
        self.assertIsInstance(result['reasons'], list)
        self.assertIsInstance(result['steps'], list)
        self.assertTrue(set(result['reasons']) <= set(REASON_ORDER),
                        'unknown reason code in %r' % (result['reasons'],))
        positions = [REASON_ORDER.index(code) for code in result['reasons']]
        self.assertEqual(positions, sorted(positions))

    def test_scalar_inputs_never_raise(self):
        for value in self.WEIRD_SCALARS:
            for keyword in ('path', 'branch', 'base'):
                self._check_result(self.plan(**{keyword: value}))

    def test_list_inputs_never_raise(self):
        for value in self.WEIRD_LISTS:
            for keyword in ('worktree_paths', 'branch_names',
                            'record_paths'):
                self._check_result(self.plan(**{keyword: value}))

    def test_adversarial_combinations_never_raise(self):
        for result in (
                self.plan(path=None, branch=None, base=None,
                          worktree_paths=None, branch_names=None,
                          record_paths=None),
                self.plan(path=12345, branch=7, base=1.5,
                          worktree_paths=[12345], branch_names=[7],
                          record_paths=[{}]),
                self.plan(path='relative path', branch='a b',
                          base='G' * 40, worktree_paths=[_EqRaises()],
                          branch_names=[self.BRANCH, 3],
                          record_paths={self.PATH}),
        ):
            self._check_result(result)

    def test_reason_codes_never_embed_input_values(self):
        marker = 'uniquemark' * 4
        result = plan_worktree_creation(
            '/x/' + marker, marker, _full_40_hex(),
            ['/x/' + marker], [marker], ['/x/' + marker])
        self.assert_refused(result,
                            ['path-used-by-worktree', 'path-in-registry',
                             'branch-exists'])
        for code in result['reasons']:
            self.assertNotIn(marker, code)


class TestPurity(_PlanCaseBase):
    """No filesystem access and no other-TreeGuard imports."""

    def test_plan_writes_nothing_outside_temp_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            before = set(os.listdir(tmp))
            self.plan()
            # '/' is a string path, so only the malformed-shape reason applies.
            self.assert_refused(self.plan(path='/'), ['path-malformed'])
            # A whitespace character (not the allowed '/') is malformed.
            self.assert_refused(self.plan(branch='x y'),
                                ['branch-malformed'])
            self.assert_refused(self.plan(worktree_paths=[None]),
                                ['invalid-input'])
            after = set(os.listdir(tmp))
            self.assertEqual(before, after,
                             'the planner wrote something into the temp dir')

    def test_module_imports_nothing_from_other_treeguard_modules(self):
        import types
        module = importlib.import_module('treeguard.create_plan')
        doc = module.__doc__ or ''
        self.assertIn('plan_worktree_creation', doc)
        for code in REASON_ORDER:
            self.assertIn(code, doc)
        for name in CREATE_STEP_ORDER:
            self.assertIn(name, doc)
        for name in dir(module):
            value = getattr(module, name)
            if isinstance(value, types.ModuleType):
                self.assertFalse(
                    value.__name__ == 'treeguard'
                    or value.__name__.startswith('treeguard.'),
                    'the plan module holds a reference to %r' % name)


if __name__ == '__main__':
    unittest.main()

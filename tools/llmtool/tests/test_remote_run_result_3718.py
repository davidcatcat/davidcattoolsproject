"""#3718 screen of a Developer run's returned file set.

Every path, size and bound here is made up for these tests.  The tests
exercise a pure function and use no network, Git, process or credential
access, apart from reading this package's own sources to pin the module's
imports and that no other module imports it.
"""

import ast
import copy
from pathlib import Path
import unittest

from llmtool import remote_run_result as r

ADDED = 'docs/example-added.md'
CHANGED = 'src/pkg/example_module.py'
REMOVED = 'src/pkg/old_example.py'
WRITE_PATHS = (CHANGED, ADDED, REMOVED)
MAX_FILE = 100
MAX_TOTAL = 150
MAX_ENTRIES = 4
ANSWER_CODES = r.REFUSAL_CODES | {r.REMOTE_RESULT_ACCEPTED}


def _file(path, size=10):
    return {'path': path, 'kind': 'file', 'size': size}


def _removal(path):
    return {'path': path, 'kind': 'removal'}


def _other(path, kind):
    return {'path': path, 'kind': kind}


_DEFAULT = object()


def _check(entries=_DEFAULT, write_paths=WRITE_PATHS, max_file_bytes=MAX_FILE,
           max_total_bytes=MAX_TOTAL, max_entries=MAX_ENTRIES):
    # A sentinel, not None, so that a test can pass None as a malformed value.
    if entries is _DEFAULT:
        entries = [_file(ADDED), _file(CHANGED), _removal(REMOVED)]
    return r.check_returned_set(entries, write_paths, max_file_bytes,
                                max_total_bytes, max_entries)


def _code(*entries, write_paths=WRITE_PATHS, **bounds):
    return _check(list(entries), write_paths=write_paths, **bounds)[0]


class AcceptedTest(unittest.TestCase):
    def test_added_changed_and_removed_entries_are_accepted_in_sorted_order(self):
        self.assertEqual(
            _check([_file(CHANGED, 40), _removal(REMOVED), _file(ADDED, 0)]),
            (r.REMOTE_RESULT_ACCEPTED, (ADDED, CHANGED, REMOVED)))

    def test_an_added_file_alone(self):
        self.assertEqual(_check([_file(ADDED, 5)]),
                         (r.REMOTE_RESULT_ACCEPTED, (ADDED,)))

    def test_a_changed_file_alone(self):
        self.assertEqual(_check([_file(CHANGED, 5)]),
                         (r.REMOTE_RESULT_ACCEPTED, (CHANGED,)))

    def test_a_removed_file_alone(self):
        self.assertEqual(_check([_removal(REMOVED)]),
                         (r.REMOTE_RESULT_ACCEPTED, (REMOVED,)))

    def test_an_empty_set_is_accepted_with_no_paths(self):
        self.assertEqual(_check([]), (r.REMOTE_RESULT_ACCEPTED, ()))
        self.assertEqual(_check(()), (r.REMOTE_RESULT_ACCEPTED, ()))
        self.assertEqual(_check([], write_paths=()), (r.REMOTE_RESULT_ACCEPTED, ()))

    def test_order_is_stable_for_any_input_order(self):
        entries = [_file(ADDED), _file(CHANGED), _removal(REMOVED)]
        expected = _check(entries)
        for order in ((2, 1, 0), (1, 0, 2), (0, 2, 1)):
            with self.subTest(order=order):
                self.assertEqual(_check([entries[i] for i in order]), expected)
        self.assertEqual(expected[1], tuple(sorted(expected[1])))

    def test_sizes_exactly_at_the_bounds_are_accepted(self):
        entries = [_file(ADDED, MAX_FILE), _file(CHANGED, MAX_TOTAL - MAX_FILE)]
        self.assertEqual(_check(entries)[0], r.REMOTE_RESULT_ACCEPTED)
        four = [_file(ADDED, 1), _file(CHANGED, 1), _removal(REMOVED),
                _file('docs/example-fourth.md', 1)]
        paths = WRITE_PATHS + ('docs/example-fourth.md',)
        self.assertEqual(_check(four, write_paths=paths)[0], r.REMOTE_RESULT_ACCEPTED)

    def test_removals_do_not_count_towards_the_total(self):
        entries = [_file(ADDED, MAX_FILE), _removal(REMOVED)]
        self.assertEqual(_check(entries, max_total_bytes=MAX_FILE)[0],
                         r.REMOTE_RESULT_ACCEPTED)

    def test_inputs_are_not_mutated(self):
        entries = [_file(CHANGED), _file(ADDED), _removal(REMOVED)]
        write_paths = list(WRITE_PATHS)
        before = (copy.deepcopy(entries), list(write_paths))
        _check(entries, write_paths=write_paths)
        self.assertEqual((entries, write_paths), before)

    def test_accepted_paths_are_plain_strings(self):
        code, paths = _check()
        self.assertEqual(code, r.REMOTE_RESULT_ACCEPTED)
        self.assertIs(type(paths), tuple)
        for path in paths:
            self.assertIs(type(path), str)


class RefusalTableTest(unittest.TestCase):
    """One row per refusal; every other condition holds."""

    CASE_UPPER = 'docs/Example-Case.md'
    CASE_LOWER = 'docs/example-case.md'

    ROWS = (
        ('path outside the write paths',
         dict(entries=[_file('docs/not-listed.md')]),
         r.REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS),
        ('absolute path',
         dict(entries=[_file('/' + ADDED)]),
         r.REMOTE_RESULT_PATH_ABSOLUTE),
        ('parent-directory step',
         dict(entries=[_file('docs/../' + ADDED)]),
         r.REMOTE_RESULT_PATH_PARENT_STEP),
        ('empty step',
         dict(entries=[_file('docs//example-added.md')]),
         r.REMOTE_RESULT_PATH_MALFORMED),
        ('Git metadata directory',
         dict(entries=[_file('.git/config')], write_paths=WRITE_PATHS + ('.git/config',)),
         r.REMOTE_RESULT_PATH_GIT_METADATA),
        ('link entry',
         dict(entries=[_other(ADDED, 'link')]),
         r.REMOTE_RESULT_KIND_REFUSED),
        ('one file over the per-file bound',
         dict(entries=[_file(ADDED, MAX_FILE + 1)]),
         r.REMOTE_RESULT_FILE_TOO_LARGE),
        ('total over the total bound',
         dict(entries=[_file(ADDED, 80), _file(CHANGED, 80)]),
         r.REMOTE_RESULT_TOTAL_TOO_LARGE),
        ('more entries than the count bound',
         dict(entries=[_file(ADDED), _file(CHANGED), _removal(REMOVED),
                       _file('docs/example-fourth.md'), _file('docs/example-fifth.md')],
              write_paths=WRITE_PATHS + ('docs/example-fourth.md',
                                         'docs/example-fifth.md')),
         r.REMOTE_RESULT_TOO_MANY_ENTRIES),
        ('same path twice',
         dict(entries=[_file(ADDED), _removal(ADDED)]),
         r.REMOTE_RESULT_DUPLICATE_PATH),
        ('malformed input',
         dict(entries=[{'path': ADDED, 'kind': 'file'}]),
         r.REMOTE_RESULT_INVALID),
    )

    def test_each_row_has_its_refusal_and_no_paths(self):
        for label, arguments, code in self.ROWS:
            with self.subTest(condition=label):
                self.assertEqual(_check(**arguments), (code, ()))

    def test_every_refusal_code_has_a_row(self):
        self.assertEqual({code for _, _, code in self.ROWS}, set(r.REFUSAL_CODES))

    def test_codes_are_fixed_distinct_upper_case_constants(self):
        for code in ANSWER_CODES:
            with self.subTest(code=code):
                self.assertEqual(code, code.upper())
                self.assertTrue(code.startswith('REMOTE_RESULT_'))
        self.assertNotIn(r.REMOTE_RESULT_ACCEPTED, r.REFUSAL_CODES)
        self.assertEqual(len(r.REFUSAL_CODES), 11)

    def test_absolute_paths(self):
        for path in ('/' + ADDED, '//' + ADDED, '/'):
            with self.subTest(path=path):
                self.assertEqual(_code(_file(path)), r.REMOTE_RESULT_PATH_ABSOLUTE)

    def test_parent_directory_steps(self):
        for path in ('../' + ADDED, 'docs/../' + ADDED, 'docs/..', '..'):
            with self.subTest(path=path):
                self.assertEqual(_code(_file(path)), r.REMOTE_RESULT_PATH_PARENT_STEP)

    def test_empty_step_backslash_control_character_and_invalid_unicode(self):
        paths = (
            '',                          # empty path
            'docs//example-added.md',    # empty step
            'docs/example-added.md/',    # empty trailing step
            './docs/example-added.md',   # '.' step
            'docs\\example-added.md',    # backslash
            'docs\\..\\example.md',      # backslash wins over the dot steps
            'docs/exa\x00mple.md',       # NUL
            'docs/exa\nmple.md',         # newline
            'docs/exa\tmple.md',         # tab
            'docs/exa\x7fmple.md',       # DEL
            'docs/exa\x85mple.md',       # C1 control
            'docs/exa\udcffmple.md',     # lone surrogate: not valid Unicode
        )
        for path in paths:
            with self.subTest(path=repr(path)):
                # Path syntax is checked before write scope; a malformed path
                # is itself refused as a write path (see MalformedInputTest).
                self.assertEqual(_code(_file(path)), r.REMOTE_RESULT_PATH_MALFORMED)
                self.assertEqual(_code(_removal(path)), r.REMOTE_RESULT_PATH_MALFORMED)

    def test_git_metadata_directory_at_any_depth_and_letter_case(self):
        paths = ('.git/config', '.git/hooks/example-hook', 'sub/.git/HEAD',
                 'a/b/.git/objects/example', '.GIT/config', 'sub/.Git/HEAD',
                 '.git')
        for path in paths:
            with self.subTest(path=path):
                # In the write paths, so only the metadata rule can refuse it.
                self.assertEqual(_code(_file(path), write_paths=WRITE_PATHS + (path,)),
                                 r.REMOTE_RESULT_PATH_GIT_METADATA)
                self.assertEqual(_code(_removal(path), write_paths=WRITE_PATHS + (path,)),
                                 r.REMOTE_RESULT_PATH_GIT_METADATA)

    def test_names_that_only_resemble_git_metadata_are_ordinary_paths(self):
        for path in ('docs/.gitignore', '.github/example.md', 'docs/example.git'):
            with self.subTest(path=path):
                self.assertEqual(_code(_file(path), write_paths=(path,)),
                                 r.REMOTE_RESULT_ACCEPTED)

    def test_every_kind_but_file_and_removal_is_refused(self):
        kinds = ('link', 'symlink', 'directory', 'device', 'fifo', 'socket',
                 'submodule', 'File', 'REMOVAL', 'file ', '')
        for kind in kinds:
            with self.subTest(kind=kind):
                self.assertEqual(_code(_other(ADDED, kind)), r.REMOTE_RESULT_KIND_REFUSED)
                entry = dict(_other(ADDED, kind), size=4)
                self.assertEqual(_code(entry), r.REMOTE_RESULT_KIND_REFUSED)

    def test_same_path_twice(self):
        rows = (
            (_file(ADDED), _file(ADDED)),
            (_removal(ADDED), _removal(ADDED)),
            (_file(ADDED), _removal(ADDED)),
        )
        for entries in rows:
            with self.subTest(kinds=[entry['kind'] for entry in entries]):
                self.assertEqual(_code(*entries), r.REMOTE_RESULT_DUPLICATE_PATH)

    def test_paths_that_differ_only_by_letter_case_are_the_same_path(self):
        paths = WRITE_PATHS + (self.CASE_UPPER, self.CASE_LOWER)
        self.assertEqual(
            _code(_file(self.CASE_UPPER), _file(self.CASE_LOWER), write_paths=paths),
            r.REMOTE_RESULT_DUPLICATE_PATH)
        self.assertEqual(
            _code(_file(self.CASE_LOWER), _removal(self.CASE_UPPER), write_paths=paths),
            r.REMOTE_RESULT_DUPLICATE_PATH)

    def test_paths_that_differ_only_by_unicode_normalization_are_the_same_path(self):
        composed = 'docs/café.md'
        decomposed = 'docs/café.md'
        self.assertEqual(
            _code(_file(composed), _file(decomposed),
                  write_paths=(composed, decomposed)),
            r.REMOTE_RESULT_DUPLICATE_PATH)

    def test_one_large_file_among_small_ones(self):
        self.assertEqual(
            _code(_file(ADDED, 1), _file(CHANGED, MAX_FILE + 1), max_total_bytes=10 ** 6),
            r.REMOTE_RESULT_FILE_TOO_LARGE)

    def test_count_bound_is_checked_before_entry_content(self):
        entries = [_file('/' + ADDED)] * (MAX_ENTRIES + 1)
        self.assertEqual(_code(*entries), r.REMOTE_RESULT_TOO_MANY_ENTRIES)

    def test_a_malformed_entry_refuses_as_invalid_even_when_another_entry_fails(self):
        self.assertEqual(_code(_file('/' + ADDED), {'path': CHANGED}),
                         r.REMOTE_RESULT_INVALID)


class WriteScopeTest(unittest.TestCase):
    """A path is in scope only when it equals one of the Task's write paths."""

    def test_a_file_beside_a_write_path_is_refused(self):
        for path in ('docs/example-added.md.bak', 'docs/example-added.mdx',
                     'docs/example-added', 'docs/other-example.md',
                     'docs/Example-Added.md', 'docs/example-added.md '):
            with self.subTest(path=path):
                self.assertEqual(_code(_file(path)),
                                 r.REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS)

    def test_a_file_under_a_directory_named_like_a_write_path_is_refused(self):
        for path in (ADDED + '/inner.md', CHANGED + '/inner.py',
                     REMOVED + '/a/b.py'):
            with self.subTest(path=path):
                self.assertEqual(_code(_file(path)),
                                 r.REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS)
                self.assertEqual(_code(_removal(path)),
                                 r.REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS)

    def test_a_write_path_that_names_a_directory_does_not_cover_its_files(self):
        self.assertEqual(_code(_file('docs/inner.md'), write_paths=('docs',)),
                         r.REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS)

    def test_the_parent_directory_of_a_write_path_is_refused(self):
        self.assertEqual(_code(_removal('docs')),
                         r.REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS)

    def test_no_write_paths_refuse_every_entry(self):
        self.assertEqual(_code(_file(ADDED), write_paths=()),
                         r.REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS)


class MalformedInputTest(unittest.TestCase):
    """Malformed input of any type or shape refuses as INVALID."""

    BAD_BOUND = (None, 0, -1, True, False, 1.0, '100', [100], float('nan'))

    def assertInvalid(self, **arguments):
        self.assertEqual(_check(**arguments), (r.REMOTE_RESULT_INVALID, ()))

    def test_malformed_bounds(self):
        for name in ('max_file_bytes', 'max_total_bytes', 'max_entries'):
            for value in self.BAD_BOUND:
                with self.subTest(bound=name, value=repr(value)):
                    self.assertInvalid(**{name: value})
                    self.assertInvalid(entries=[], **{name: value})

    def test_malformed_write_paths(self):
        values = (
            None, ADDED, b'docs', 1, {ADDED: True}, {ADDED}, frozenset((ADDED,)),
            [None], [1], [b'docs/example-added.md'], [''], ['/docs/example.md'],
            ['docs/../example.md'], ['docs//example.md'], ['./docs'], ['docs/'],
            ['docs\\example.md'], ['docs/exa\x00mple.md'], ['docs/exa\udcffmple.md'],
            [ADDED, None],
        )
        for value in values:
            with self.subTest(write_paths=repr(value)):
                self.assertInvalid(write_paths=value)
                self.assertInvalid(entries=[], write_paths=value)

    def test_malformed_entries_container(self):
        for value in (None, {}, {'path': ADDED}, 'entries', b'', 1, set(),
                      frozenset(), iter(())):
            with self.subTest(entries=repr(value)):
                self.assertInvalid(entries=value)

    def test_malformed_entries(self):
        rows = (
            None, 1, 'docs/example-added.md', [ADDED, 'file', 1], (ADDED,),
            {}, {'path': ADDED}, {'kind': 'file', 'size': 1},
            {'path': ADDED, 'kind': 'file'},
            {'path': ADDED, 'kind': 'file', 'size': None},
            {'path': ADDED, 'kind': 'file', 'size': -1},
            {'path': ADDED, 'kind': 'file', 'size': True},
            {'path': ADDED, 'kind': 'file', 'size': 1.0},
            {'path': ADDED, 'kind': 'file', 'size': '1'},
            {'path': ADDED, 'kind': 'file', 'size': 1, 'mode': 0o644},
            {'path': ADDED, 'kind': 'removal', 'size': 0},
            {'path': ADDED, 'kind': 'removal', 'extra': 1},
            {'path': ADDED, 'kind': 'link', 'target': 'elsewhere'},
            {'path': ADDED.encode(), 'kind': 'file', 'size': 1},
            {'path': None, 'kind': 'removal'},
            {'path': [ADDED], 'kind': 'removal'},
            {'path': ADDED, 'kind': None},
            {'path': ADDED, 'kind': b'file', 'size': 1},
            {'path': ADDED, 'kind': ['file'], 'size': 1},
        )
        for entry in rows:
            with self.subTest(entry=repr(entry)):
                self.assertInvalid(entries=[entry])
                self.assertInvalid(entries=[_file(CHANGED), entry])

    def test_mapping_and_string_subclasses_are_refused(self):
        class Lookalike(dict):
            pass

        class Text(str):
            pass

        self.assertInvalid(entries=[Lookalike(_file(ADDED))])
        self.assertInvalid(entries=[_file(Text(ADDED))])
        self.assertInvalid(write_paths=[Text(ADDED)])


class NoExceptionTest(unittest.TestCase):
    """For any input of any type or content the entry returns an answer."""

    VALUES = (
        None, True, 0, -1, 1.5, float('nan'), '', 'x', b'bytes', [], (), {},
        set(), frozenset(), object(), type, Exception('synthetic'),
        [None], [{}], [[]], ({'path': None},), [_file(ADDED)],
    )

    def test_every_argument_accepts_any_value(self):
        names = ('entries', 'write_paths', 'max_file_bytes', 'max_total_bytes',
                 'max_entries')
        for name in names:
            for value in self.VALUES:
                with self.subTest(argument=name, value=repr(value)):
                    code, paths = _check(**{name: value})
                    self.assertIn(code, ANSWER_CODES)
                    self.assertIs(type(paths), tuple)

    def test_all_arguments_of_odd_types_at_once(self):
        for value in self.VALUES:
            with self.subTest(value=repr(value)):
                self.assertEqual(r.check_returned_set(value, value, value, value, value),
                                 (r.REMOTE_RESULT_INVALID, ()))

    def test_a_key_that_raises_on_comparison_does_not_escape(self):
        class Hostile:
            def __init__(self, twin):
                self.twin = twin

            def __hash__(self):
                return hash(self.twin)

            def __eq__(self, other):
                raise RuntimeError('synthetic comparison failure')

        self.assertEqual(_check(entries=[{Hostile('path'): ADDED, 'kind': 'removal'}]),
                         (r.REMOTE_RESULT_INVALID, ()))

    def test_a_list_that_raises_on_iteration_does_not_escape(self):
        class Exploding(list):
            def __iter__(self):
                raise RuntimeError('synthetic iteration failure')

        # A list subclass is not a list, so it is refused before iteration.
        self.assertEqual(_check(entries=Exploding([_file(ADDED)])),
                         (r.REMOTE_RESULT_INVALID, ()))
        self.assertEqual(_check(write_paths=Exploding(WRITE_PATHS)),
                         (r.REMOTE_RESULT_INVALID, ()))


class NoInputValueTest(unittest.TestCase):
    MARKER = 'marker-value-not-shown'

    def test_refusals_never_carry_an_input_value(self):
        marked = 'docs/' + self.MARKER
        rows = (
            dict(entries=[_file(marked)]),
            dict(entries=[_file('/' + marked)]),
            dict(entries=[_file(marked + '/../x')]),
            dict(entries=[_file(marked + '//x')]),
            dict(entries=[_other(ADDED, self.MARKER)]),
            dict(entries=[{'path': ADDED, 'kind': 'file', 'size': self.MARKER}]),
            dict(entries=[{'path': ADDED, 'kind': 'file', 'size': 1,
                           self.MARKER: 1}]),
            dict(entries=[_file(ADDED, MAX_FILE + 1)]),
            dict(write_paths=[self.MARKER + '/../x']),
            dict(max_entries=self.MARKER),
            dict(entries=[_file(marked), _file(marked)], write_paths=(marked,)),
        )
        for arguments in rows:
            with self.subTest(arguments=sorted(arguments)):
                code, paths = _check(**arguments)
                self.assertIn(code, r.REFUSAL_CODES)
                self.assertEqual(paths, ())
                self.assertNotIn(self.MARKER, code)
                self.assertNotIn(self.MARKER, repr((code, paths)))

    def test_accepted_answer_holds_only_the_accepted_paths(self):
        code, paths = _check([_file(ADDED)], write_paths=WRITE_PATHS)
        self.assertEqual((code, paths), (r.REMOTE_RESULT_ACCEPTED, (ADDED,)))
        self.assertNotIn(CHANGED, paths)

    def test_answer_codes_are_the_module_constants(self):
        names = [name for name in r.__all__ if name.startswith('REMOTE_RESULT_')]
        self.assertEqual({getattr(r, name) for name in names}, set(ANSWER_CODES))
        for name in names:
            self.assertEqual(getattr(r, name), name)


class PurityTest(unittest.TestCase):
    def _tree(self):
        return ast.parse(Path(r.__file__).read_text(encoding='utf-8'))

    def test_module_imports_only_the_standard_unicodedata_module(self):
        imported = set()
        for node in ast.walk(self._tree()):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add('.' * node.level + (node.module or ''))
        self.assertEqual(imported, {'unicodedata'})

    def test_module_names_no_io_process_or_environment_access(self):
        tree = self._tree()
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        attributes = {node.attr for node in ast.walk(tree)
                      if isinstance(node, ast.Attribute)}
        for forbidden in ('open', 'exec', 'eval', '__import__', 'os', 'sys',
                          'subprocess', 'socket', 'environ', 'getenv', 'pathlib',
                          'Path', 'shutil'):
            with self.subTest(name=forbidden):
                self.assertNotIn(forbidden, names | attributes)

    def test_public_surface_is_one_entry(self):
        callables = [name for name in r.__all__ if callable(getattr(r, name))]
        self.assertEqual(callables, ['check_returned_set'])

    def test_no_other_module_imports_it(self):
        package = Path(r.__file__).resolve().parent
        own = Path(r.__file__).resolve()
        importers = []
        for source in sorted(package.rglob('*.py')):
            if source.resolve() == own:
                continue
            tree = ast.parse(source.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ''] + [alias.name for alias in node.names]
                else:
                    continue
                if any(name.split('.')[-1] == 'remote_run_result' for name in names):
                    importers.append(source.relative_to(package).as_posix())
        self.assertEqual(importers, ['remote_developer_run.py'])


if __name__ == '__main__':
    unittest.main()

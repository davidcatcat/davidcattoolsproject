"""#3560 binding of a GitHub check run to its push workflow run.

Every repository, commit, workflow path and id here is made up for these
tests.  The tests exercise a pure function and use no network, file, Git,
``gh`` or credential access, apart from reading the module's own source to pin
its imports.
"""

import ast
import copy
from pathlib import Path
import unittest

from llmtool import github_run_binding as g

REPO = 'example-owner/example-repo'
OTHER_REPO = 'example-owner/other-repo'
FORK_REPO = 'example-fork/example-repo'
HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
WORKFLOW = '.github/workflows/synthetic-ci.yml'
OTHER_WORKFLOW = '.github/workflows/synthetic-other.yml'
APP = 4242
OTHER_APP = 2424
SUITE = 9001
OTHER_SUITE = 9002

MISMATCH_CODES = frozenset((
    g.GITHUB_RUN_BINDING_CHECK_HEAD_MISMATCH,
    g.GITHUB_RUN_BINDING_APP_MISMATCH,
    g.GITHUB_RUN_BINDING_SUITE_MISMATCH,
    g.GITHUB_RUN_BINDING_RUN_HEAD_MISMATCH,
    g.GITHUB_RUN_BINDING_WORKFLOW_MISMATCH,
    g.GITHUB_RUN_BINDING_REPOSITORY_MISMATCH,
    g.GITHUB_RUN_BINDING_HEAD_REPOSITORY_MISMATCH,
))
ANSWERS = g.REFUSAL_CODES | {g.GITHUB_RUN_BOUND}


def _check_run(head_sha=HEAD, app_id=APP, suite_id=SUITE):
    return {
        'id': 77,
        'name': 'synthetic unit tests',
        'head_sha': head_sha,
        'status': 'completed',
        'conclusion': 'success',
        'app': {'id': app_id},
        'check_suite': {'id': suite_id},
    }


def _workflow_run(**changes):
    values = {
        'check_suite_id': SUITE,
        'head_sha': HEAD,
        'event': 'push',
        'path': WORKFLOW,
        'repository': REPO,
        'head_repository': REPO,
    }
    values.update(changes)
    return {
        'id': 501,
        'check_suite_id': values['check_suite_id'],
        'head_sha': values['head_sha'],
        'event': values['event'],
        'path': values['path'],
        'repository': {'full_name': values['repository']},
        'head_repository': {'full_name': values['head_repository']},
    }


def _listing(*runs, total=None):
    items = list(runs)
    return {
        'total_count': len(items) if total is None else total,
        'workflow_runs': items,
    }


_DEFAULT = object()


def _bind(check_run=_DEFAULT, listing=_DEFAULT, repository=REPO, head_sha=HEAD,
          workflow_path=WORKFLOW, app_id=APP):
    # A sentinel, not None, so that a test can pass None as a malformed value.
    if check_run is _DEFAULT:
        check_run = _check_run()
    if listing is _DEFAULT:
        listing = _listing(_workflow_run())
    return g.run_binding(check_run, listing, repository, head_sha,
                         workflow_path, app_id)


def _with(value, path, replacement):
    """Return a deep copy of ``value`` with the item at ``path`` replaced.

    ``replacement`` ``_DROP`` removes the item instead.
    """
    result = copy.deepcopy(value)
    target = result
    for key in path[:-1]:
        target = target[key]
    if replacement is _DROP:
        del target[path[-1]]
    else:
        target[path[-1]] = replacement
    return result


_DROP = object()


class BoundTest(unittest.TestCase):
    def test_push_run_of_the_expected_commit_repository_and_workflow_is_bound(self):
        self.assertEqual(_bind(), g.GITHUB_RUN_BOUND)

    def test_yaml_extension_workflow_path_is_bound(self):
        path = '.github/workflows/synthetic-ci.yaml'
        listing = _listing(_workflow_run(path=path))
        self.assertEqual(_bind(listing=listing, workflow_path=path), g.GITHUB_RUN_BOUND)

    def test_extra_fields_do_not_change_the_answer(self):
        run = dict(_workflow_run(), status='completed', conclusion='success',
                   name='synthetic workflow')
        self.assertEqual(_bind(listing=_listing(run)), g.GITHUB_RUN_BOUND)

    def test_inputs_are_not_mutated(self):
        check_run = _check_run()
        listing = _listing(_workflow_run())
        before = (copy.deepcopy(check_run), copy.deepcopy(listing))
        _bind(check_run=check_run, listing=listing)
        self.assertEqual((check_run, listing), before)


class ConditionTableTest(unittest.TestCase):
    """One row per failed condition; every other condition holds."""

    ROWS = (
        ('other commit on the check run',
         dict(check_run=_check_run(head_sha=OTHER_HEAD)),
         g.GITHUB_RUN_BINDING_CHECK_HEAD_MISMATCH),
        ('other app',
         dict(check_run=_check_run(app_id=OTHER_APP)),
         g.GITHUB_RUN_BINDING_APP_MISMATCH),
        ('incomplete listing, more counted than listed',
         dict(listing=_listing(_workflow_run(), total=2)),
         g.GITHUB_RUN_BINDING_INCOMPLETE),
        ('incomplete listing, fewer counted than listed',
         dict(listing=_listing(_workflow_run(), total=0)),
         g.GITHUB_RUN_BINDING_INCOMPLETE),
        ('no run',
         dict(listing=_listing()),
         g.GITHUB_RUN_BINDING_NO_RUN),
        ('more than one run',
         dict(listing=_listing(_workflow_run(), _workflow_run())),
         g.GITHUB_RUN_BINDING_AMBIGUOUS),
        ('run of another check suite',
         dict(listing=_listing(_workflow_run(check_suite_id=OTHER_SUITE))),
         g.GITHUB_RUN_BINDING_SUITE_MISMATCH),
        ('other commit on the run',
         dict(listing=_listing(_workflow_run(head_sha=OTHER_HEAD))),
         g.GITHUB_RUN_BINDING_RUN_HEAD_MISMATCH),
        ('non-push event',
         dict(listing=_listing(_workflow_run(event='pull_request'))),
         g.GITHUB_RUN_BINDING_EVENT_NOT_PUSH),
        ('other workflow path',
         dict(listing=_listing(_workflow_run(path=OTHER_WORKFLOW))),
         g.GITHUB_RUN_BINDING_WORKFLOW_MISMATCH),
        ('other repository',
         dict(listing=_listing(_workflow_run(repository=OTHER_REPO))),
         g.GITHUB_RUN_BINDING_REPOSITORY_MISMATCH),
        ('other head repository',
         dict(listing=_listing(_workflow_run(head_repository=FORK_REPO))),
         g.GITHUB_RUN_BINDING_HEAD_REPOSITORY_MISMATCH),
    )

    def test_each_failed_condition_has_its_refusal(self):
        for label, arguments, code in self.ROWS:
            with self.subTest(condition=label):
                self.assertEqual(_bind(**arguments), code)

    def test_every_refusal_code_but_invalid_has_a_row(self):
        pinned = {code for _, _, code in self.ROWS}
        self.assertEqual(pinned | {g.GITHUB_RUN_BINDING_INVALID}, set(g.REFUSAL_CODES))

    def test_refusal_codes_are_fixed_upper_case_and_distinct_from_bound(self):
        for code in ANSWERS:
            with self.subTest(code=code):
                self.assertEqual(code, code.upper())
                self.assertTrue(code.startswith('GITHUB_RUN_'))
        self.assertNotIn(g.GITHUB_RUN_BOUND, g.REFUSAL_CODES)
        self.assertEqual(len(g.REFUSAL_CODES), 12)

    def test_near_miss_values_are_mismatches_not_matches(self):
        rows = (
            (_listing(_workflow_run(path=WORKFLOW + '.bak')),
             g.GITHUB_RUN_BINDING_WORKFLOW_MISMATCH),
            (_listing(_workflow_run(path='./' + WORKFLOW)),
             g.GITHUB_RUN_BINDING_WORKFLOW_MISMATCH),
            (_listing(_workflow_run(repository=REPO.upper())),
             g.GITHUB_RUN_BINDING_REPOSITORY_MISMATCH),
            (_listing(_workflow_run(repository=REPO + '-fork')),
             g.GITHUB_RUN_BINDING_REPOSITORY_MISMATCH),
            (_listing(_workflow_run(head_repository=REPO + ' ')),
             g.GITHUB_RUN_BINDING_HEAD_REPOSITORY_MISMATCH),
            (_listing(_workflow_run(event='Push')),
             g.GITHUB_RUN_BINDING_EVENT_NOT_PUSH),
        )
        for listing, code in rows:
            with self.subTest(code=code):
                self.assertEqual(_bind(listing=listing), code)


class NonPushEventTest(unittest.TestCase):
    EVENTS = (
        'pull_request', 'pull_request_target', 'merge_group',
        'workflow_dispatch', 'schedule', 'workflow_run', 'repository_dispatch',
        'release', 'push ', 'pushed',
    )

    def test_any_non_push_event_is_never_bound(self):
        for event in self.EVENTS:
            with self.subTest(event=event):
                answer = _bind(listing=_listing(_workflow_run(event=event)))
                self.assertEqual(answer, g.GITHUB_RUN_BINDING_EVENT_NOT_PUSH)

    def test_non_push_code_differs_from_every_mismatch_code(self):
        self.assertNotIn(g.GITHUB_RUN_BINDING_EVENT_NOT_PUSH, MISMATCH_CODES)
        self.assertNotEqual(g.GITHUB_RUN_BINDING_EVENT_NOT_PUSH,
                            g.GITHUB_RUN_BINDING_INVALID)

    def test_a_pull_request_run_is_not_bound_even_when_all_else_matches(self):
        # A pull request run tests a merge of the branch with its base, even
        # though its head_sha names the branch commit.
        answer = _bind(listing=_listing(_workflow_run(event='pull_request')))
        self.assertNotEqual(answer, g.GITHUB_RUN_BOUND)


class MalformedFieldTest(unittest.TestCase):
    """A malformed value for each field the entry reads refuses as INVALID."""

    BAD_ID = (None, 0, -1, True, '9001', 9001.0, [9001], {'id': 9001})
    BAD_SHA = (None, '', 'a' * 39, 'a' * 41, 'A' * 40, 'g' * 40, ['a' * 40], 1)
    BAD_TEXT = (None, '', 1, True, ['push'], {'event': 'push'})
    BAD_OBJECT = (None, [], 'object', 1, ('id', 1))

    def assertInvalid(self, **arguments):
        self.assertEqual(_bind(**arguments), g.GITHUB_RUN_BINDING_INVALID)

    def test_check_run_fields(self):
        good = _check_run()
        rows = [((), value) for value in self.BAD_OBJECT]
        rows += [(('head_sha',), value) for value in self.BAD_SHA + (_DROP,)]
        rows += [(('app',), value) for value in self.BAD_OBJECT + (_DROP,)]
        rows += [(('app', 'id'), value) for value in self.BAD_ID + (_DROP,)]
        rows += [(('check_suite',), value) for value in self.BAD_OBJECT + (_DROP,)]
        rows += [(('check_suite', 'id'), value) for value in self.BAD_ID + (_DROP,)]
        for path, value in rows:
            with self.subTest(field=path, value=value):
                check_run = value if not path else _with(good, path, value)
                self.assertInvalid(check_run=check_run)

    def test_listing_fields(self):
        good = _listing(_workflow_run())
        rows = [((), value) for value in self.BAD_OBJECT]
        rows += [(('total_count',), value)
                 for value in (None, -1, True, '1', 1.0, [1], _DROP)]
        rows += [(('workflow_runs',), value)
                 for value in (None, {}, (_workflow_run(),), 'runs', _DROP)]
        rows += [(('workflow_runs', 0), value) for value in self.BAD_OBJECT]
        for path, value in rows:
            with self.subTest(field=path, value=value):
                listing = value if not path else _with(good, path, value)
                self.assertInvalid(listing=listing)

    def test_workflow_run_fields(self):
        good = _listing(_workflow_run())
        run = ('workflow_runs', 0)
        rows = [(run + ('check_suite_id',), value) for value in self.BAD_ID + (_DROP,)]
        rows += [(run + ('head_sha',), value) for value in self.BAD_SHA + (_DROP,)]
        rows += [(run + ('event',), value) for value in self.BAD_TEXT + (_DROP,)]
        rows += [(run + ('path',), value) for value in self.BAD_TEXT + (_DROP,)]
        rows += [(run + ('repository',), value) for value in self.BAD_OBJECT + (_DROP,)]
        rows += [(run + ('repository', 'full_name'), value)
                 for value in self.BAD_TEXT + (_DROP,)]
        rows += [(run + ('head_repository',), value)
                 for value in self.BAD_OBJECT + (_DROP,)]
        rows += [(run + ('head_repository', 'full_name'), value)
                 for value in self.BAD_TEXT + (_DROP,)]
        for path, value in rows:
            with self.subTest(field=path, value=value):
                self.assertInvalid(listing=_with(good, path, value))

    def test_expected_values(self):
        rows = [dict(repository=value) for value in (
            None, '', 'example-repo', 'example-owner/', '/example-repo',
            'a/b/c', 'example owner/example-repo', '../example-repo',
            'example-owner/..', ['example-owner', 'example-repo'], 1,
        )]
        rows += [dict(head_sha=value) for value in self.BAD_SHA]
        rows += [dict(workflow_path=value) for value in (
            None, '', 'synthetic-ci.yml', '.github/workflows/', '.github/workflows/.yml',
            '.github/workflows/sub/synthetic-ci.yml', '.github/workflows/synthetic-ci.txt',
            '/.github/workflows/synthetic-ci.yml', WORKFLOW + '\n', [WORKFLOW], 1,
        )]
        rows += [dict(app_id=value) for value in self.BAD_ID]
        for arguments in rows:
            with self.subTest(arguments=arguments):
                self.assertInvalid(**arguments)

    def test_a_malformed_field_refuses_even_when_another_condition_fails(self):
        check_run = _with(_check_run(head_sha=OTHER_HEAD), ('app',), None)
        self.assertInvalid(check_run=check_run)
        run = _workflow_run(event='pull_request')
        listing = _listing(_with(run, ('repository',), None))
        self.assertInvalid(listing=listing)

    def test_mapping_subclasses_are_not_github_objects(self):
        class Lookalike(dict):
            pass

        self.assertInvalid(check_run=Lookalike(_check_run()))
        listing = _listing(_workflow_run())
        self.assertInvalid(listing=Lookalike(listing))
        self.assertInvalid(listing=_listing(Lookalike(_workflow_run())))


class NoExceptionTest(unittest.TestCase):
    """For any input of any type or content the entry returns an answer."""

    VALUES = (
        None, True, 0, -1, 1.5, float('nan'), '', 'x', b'bytes', [], (), {},
        set(), frozenset(), object(), type, Exception('synthetic'),
        {'total_count': 1}, {'workflow_runs': [None]}, [_check_run()],
    )

    def test_every_argument_accepts_any_value(self):
        names = ('check_run', 'listing', 'repository', 'head_sha',
                 'workflow_path', 'app_id')
        for name in names:
            for value in self.VALUES:
                with self.subTest(argument=name, value=repr(value)):
                    answer = _bind(**{name: value})
                    self.assertIn(answer, ANSWERS)
                    self.assertNotEqual(answer, g.GITHUB_RUN_BOUND)

    def test_all_arguments_of_odd_types_at_once(self):
        for value in self.VALUES:
            with self.subTest(value=repr(value)):
                answer = g.run_binding(value, value, value, value, value, value)
                self.assertEqual(answer, g.GITHUB_RUN_BINDING_INVALID)

    def test_a_key_that_raises_on_comparison_does_not_escape(self):
        class Hostile:
            def __init__(self, twin):
                self.twin = twin

            def __hash__(self):
                return hash(self.twin)

            def __eq__(self, other):
                raise RuntimeError('synthetic comparison failure')

        self.assertEqual(_bind(check_run={Hostile('head_sha'): 1}),
                         g.GITHUB_RUN_BINDING_INVALID)
        self.assertEqual(_bind(listing={Hostile('total_count'): 1}),
                         g.GITHUB_RUN_BINDING_INVALID)


class NoInputValueTest(unittest.TestCase):
    MARKER = 'marker-value-not-shown'

    def test_answers_never_carry_an_input_value(self):
        marked_repo = 'marker-owner/' + self.MARKER
        rows = (
            dict(check_run=_with(_check_run(), ('head_sha',), self.MARKER)),
            dict(check_run=_with(_check_run(), ('app', 'id'), self.MARKER)),
            dict(listing=_listing(_workflow_run(event=self.MARKER))),
            dict(listing=_listing(_workflow_run(path=self.MARKER))),
            dict(listing=_listing(_workflow_run(repository=marked_repo))),
            dict(listing=_listing(_workflow_run(head_repository=marked_repo))),
            dict(listing={'total_count': self.MARKER, 'workflow_runs': []}),
            dict(repository=marked_repo),
            dict(workflow_path=self.MARKER),
        )
        for arguments in rows:
            with self.subTest(arguments=sorted(arguments)):
                answer = _bind(**arguments)
                self.assertIs(type(answer), str)
                self.assertIn(answer, ANSWERS)
                self.assertNotIn(self.MARKER, answer)
                self.assertNotIn('marker-owner', answer)

    def test_answers_are_the_module_constants(self):
        names = [name for name in g.__all__ if name.startswith('GITHUB_RUN_')]
        values = {getattr(g, name) for name in names}
        self.assertEqual(values, set(ANSWERS))
        for name in names:
            self.assertEqual(getattr(g, name), name)


class PurityTest(unittest.TestCase):
    def test_module_imports_only_the_standard_regex_module(self):
        source = Path(g.__file__).read_text(encoding='utf-8')
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add('.' * node.level + (node.module or ''))
        self.assertEqual(imported, {'re'})

    def test_module_names_no_io_or_environment_access(self):
        source = Path(g.__file__).read_text(encoding='utf-8')
        tree = ast.parse(source)
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        attributes = {node.attr for node in ast.walk(tree)
                      if isinstance(node, ast.Attribute)}
        for forbidden in ('open', 'exec', 'eval', '__import__', 'os',
                          'subprocess', 'socket', 'environ', 'getenv'):
            with self.subTest(name=forbidden):
                self.assertNotIn(forbidden, names | attributes)

    def test_public_surface_is_one_entry(self):
        callables = [name for name in g.__all__ if callable(getattr(g, name))]
        self.assertEqual(callables, ['run_binding'])


if __name__ == '__main__':
    unittest.main()

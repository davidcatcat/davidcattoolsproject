"""#3251: a failing test module that imports a changed llmtool module overlaps the PR.

All sources here are synthetic module texts; no real repository content is read.
"""

import base64
import unittest

from llmtool import ci_failure_overlap as ov
from llmtool import task_advance

HEAD = 'b' * 40
CHANGED = ['tools/llmtool/llmtool/review_dispatch.py']
FAILING = ['test_task_advance']
SOURCE = 'from llmtool import review_dispatch, task_store\n\n\ndef test_x():\n    pass\n'


def _payload(text, *, size=None, encoding='base64'):
    raw = text.encode('utf-8')
    return {'encoding': encoding, 'size': len(raw) if size is None else size,
            'content': base64.b64encode(raw).decode('ascii')}


class PureOverlapTests(unittest.TestCase):
    def test_shape_3249_imported_changed_module_is_overlap(self):
        deps = {'test_task_advance': ['llmtool.review_dispatch', 'llmtool.task_store']}
        self.assertEqual(ov.overlap(FAILING, CHANGED, (), deps), ov.OVERLAP)

    def test_unrelated_dependency_is_no_overlap(self):
        deps = {'test_task_advance': ['llmtool.task_store']}
        self.assertEqual(ov.overlap(FAILING, CHANGED, (), deps), ov.NO_OVERLAP)

    def test_third_party_and_stdlib_never_count(self):
        deps = {'test_task_advance': ['os', 'json', 'unittest', 'requests']}
        changed = ['tools/llmtool/llmtool/os.py', 'tools/llmtool/llmtool/json.py']
        self.assertEqual(ov.overlap(FAILING, changed, (), deps), ov.NO_OVERLAP)

    def test_changed_file_outside_the_llmtool_package_does_not_count(self):
        deps = {'test_task_advance': ['llmtool.review_dispatch']}
        changed = ['scripts/review_dispatch.py', 'docs/llmtool/review_dispatch.py']
        self.assertEqual(ov.overlap(FAILING, changed, (), deps), ov.NO_OVERLAP)

    def test_package_init_alone_does_not_count(self):
        deps = {'test_task_advance': ['llmtool', 'llmtool.task_store']}
        changed = ['tools/llmtool/llmtool/__init__.py']
        self.assertEqual(ov.overlap(FAILING, changed, (), deps), ov.NO_OVERLAP)

    def test_dependencies_of_another_module_do_not_count(self):
        deps = {'test_other': ['llmtool.review_dispatch']}
        self.assertEqual(ov.overlap(FAILING, CHANGED, (), deps), ov.NO_OVERLAP)

    def test_without_or_with_empty_or_malformed_map_result_is_unchanged(self):
        base = ov.overlap(FAILING, CHANGED, ())
        self.assertEqual(base, ov.NO_OVERLAP)
        for deps in (None, {}, [], 'x', {'test_task_advance': None},
                     {'test_task_advance': 'llmtool.review_dispatch'},
                     {'test_task_advance': [3, None]}, {7: ['llmtool.review_dispatch']}):
            with self.subTest(deps=deps):
                self.assertEqual(ov.overlap(FAILING, CHANGED, (), deps), base)

    def test_unknown_stays_unknown_with_dependencies(self):
        deps = {'test_task_advance': ['llmtool.review_dispatch']}
        self.assertEqual(ov.overlap([], CHANGED, (), deps), ov.UNKNOWN)
        self.assertEqual(ov.overlap(FAILING, ['dir/'], (), deps), ov.UNKNOWN)

    def test_existing_rules_unchanged(self):
        self.assertEqual(ov.overlap(['test_x'], ['a/x.py']), ov.OVERLAP)
        self.assertEqual(ov.overlap(['test_y'], ['a/x.py']), ov.NO_OVERLAP)


class AdvanceCallerTests(unittest.TestCase):
    RUN = {'output': {'summary': 'failing modules: test_task_advance'}, 'head_sha': HEAD}

    def make_get(self, files, contents):
        calls = []

        def get(path):
            calls.append(path)
            if path.startswith('pulls/17/files'):
                return [{'filename': name} for name in files]
            if path.startswith('contents/'):
                if isinstance(contents, Exception):
                    raise contents
                return contents
            return []

        get.calls = calls
        return get

    def status(self, get, *, head=HEAD):
        record = {'task_id': '1' * 32}
        return task_advance._ci_failure_overlap_status(
            self.RUN, record, 17, get, head=head)

    def run_status(self, get, **kwargs):
        from unittest.mock import patch
        with patch.object(task_advance, '_declared_test_modules', return_value=()):
            return self.status(get, **kwargs)

    def test_shape_3249_reads_source_at_head_and_overlaps(self):
        get = self.make_get(CHANGED, _payload(SOURCE))
        self.assertEqual(self.run_status(get), (ov.OVERLAP, FAILING))
        self.assertIn(
            f'contents/tools/llmtool/tests/test_task_advance.py?ref={HEAD}', get.calls)

    def test_unrelated_dependency_is_no_overlap(self):
        get = self.make_get(CHANGED, _payload('from llmtool import task_store\n'))
        self.assertEqual(self.run_status(get), (ov.NO_OVERLAP, FAILING))

    def test_unreadable_source_keeps_existing_result(self):
        for label, contents in (
                ('raises', RuntimeError('read failed')),
                ('not a dict', []),
                ('syntax error', _payload('def broken(:\n')),
                ('bad encoding', _payload(SOURCE, encoding='none')),
                ('not base64 text', {'encoding': 'base64', 'size': 5, 'content': 5}),
                ('bad size', _payload(SOURCE, size='big'))):
            with self.subTest(label):
                get = self.make_get(CHANGED, contents)
                self.assertEqual(self.run_status(get), (ov.NO_OVERLAP, FAILING))

    def test_oversize_source_keeps_existing_result(self):
        too_big = task_advance._OVERLAP_SOURCE_MAX_BYTES + 1
        get = self.make_get(CHANGED, _payload(SOURCE, size=too_big))
        self.assertEqual(self.run_status(get), (ov.NO_OVERLAP, FAILING))

    def test_empty_dependency_map_keeps_existing_result(self):
        self.assertEqual(
            task_advance._failing_test_dependencies(FAILING, HEAD, lambda path: []), {})
        get = self.make_get(CHANGED, _payload(''))
        self.assertEqual(self.run_status(get), (ov.NO_OVERLAP, FAILING))

    def test_unknown_head_reads_nothing(self):
        for head in (None, 'main', 'B' * 40, 5):
            with self.subTest(head=head):
                get = self.make_get(CHANGED, _payload(SOURCE))
                record = {'task_id': '1' * 32}
                run = {'output': {'summary': 'failing modules: test_task_advance'}}
                from unittest.mock import patch
                with patch.object(task_advance, '_declared_test_modules', return_value=()):
                    result = task_advance._ci_failure_overlap_status(
                        run, record, 17, get, head=head)
                self.assertEqual(result, (ov.NO_OVERLAP, FAILING))
                self.assertFalse([c for c in get.calls if c.startswith('contents/')])

    def test_no_source_read_when_existing_rules_already_overlap(self):
        get = self.make_get(['tools/llmtool/llmtool/task_advance.py'], _payload(''))
        self.assertEqual(self.run_status(get), (ov.OVERLAP, FAILING))
        self.assertFalse([c for c in get.calls if c.startswith('contents/')])


if __name__ == '__main__':
    unittest.main()

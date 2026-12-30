"""#3839: the Developer route screen and the task-store screen agree.

The route consults the task store's own write decision for the exact artifact
it is about to write, through the store's existing functions. A store refusal
is never released by the route's source proof, and every clean artifact the
route admitted before is still admitted.

Test data rule (Owner #763 A): values are plain synthetic code, assembled at
run time so this module holds no credential-shaped literal.
"""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import task_store
from llmtool.developer_diff_screen import developer_diff_sensitive
from llmtool.task_submission_cli import (
    _added_diff_content, _developer_output_rejection, _developer_normalized_output,
    _patch_paths, _persist_developer_output_rejection,
    _strict_developer_output_rejection,
)
from llmtool.task_store import new_id

CODE = 'DEVELOPER_OUTPUT_SENSITIVE'
PY = 'pkg/mod.py'
SOURCE = 'previous_line\n'
KW = 'to' + 'ken'
VALUE = 'zq' + 'xv' * 6
MARK = 'lantern'


def _diff(path, lines):
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -1 +1,{len(lines)} @@\n-previous_line\n'
            + ''.join('+' + line + '\n' for line in lines))


def _context(value, *, source_sha='a' * 40, executor='executor-d6'):
    return {
        'artifact': value,
        'artifact_sha256': hashlib.sha256(value.encode('utf-8')).hexdigest(),
        'source_sha': source_sha,
        'executor_task_id': executor,
    }


def _source(path):
    return SOURCE


class AgreementTests(unittest.TestCase):
    def test_store_refusal_wins_even_when_sources_release(self):
        value = _diff(PY, [f'{KW} = other'])
        added = _added_diff_content(value)
        # The route's own screen releases this plain code when the sources prove it.
        self.assertFalse(developer_diff_sensitive(value, added, _patch_paths, _source))
        with mock.patch.object(task_store, '_artifact_released', return_value=False):
            self.assertTrue(developer_diff_sensitive(
                value, added, _patch_paths, _source, _context(value)))

    def test_store_only_refusal_is_refused_by_the_route(self):
        value = _diff(PY, ['colour = ' + MARK])
        added = _added_diff_content(value)
        real = task_store._emitted_sensitive

        def store_screen(text):
            return MARK in text or real(text)

        self.assertFalse(developer_diff_sensitive(value, added, _patch_paths))
        with mock.patch.object(task_store, '_emitted_sensitive', side_effect=store_screen):
            self.assertTrue(developer_diff_sensitive(
                value, added, _patch_paths, persistence=_context(value)))

    def test_route_consults_the_store_decision_for_the_exact_artifact(self):
        value = _diff(PY, ['colour = ' + MARK])
        context = _context(value)
        with mock.patch.object(task_store, '_artifact_refused_at_write',
                               return_value=False) as decision:
            self.assertFalse(developer_diff_sensitive(
                value, _added_diff_content(value), _patch_paths, persistence=context))
            decision.assert_called_once_with(context)

    def test_result_screen_passes_the_exact_artifact_and_digest(self):
        value = _diff(PY, ['colour = ' + MARK])
        context = {'source_sha': 'a' * 40, 'executor_task_id': 'executor-d6'}
        with mock.patch.object(task_store, '_artifact_refused_at_write',
                               return_value=False) as decision:
            self.assertIsNone(_strict_developer_output_rejection(
                value, [PY], persistence=context))
            passed = decision.call_args.args[0]
            self.assertEqual(passed['artifact'], value)
            self.assertEqual(passed['artifact_sha256'],
                             hashlib.sha256(value.encode('utf-8')).hexdigest())
            self.assertEqual(passed['source_sha'], context['source_sha'])
            self.assertEqual(passed['executor_task_id'], context['executor_task_id'])

    def test_route_and_store_agree_on_the_same_inputs(self):
        cases = (
            (_diff(PY, [f'{KW} = other']), PY),
            (_diff(PY, [f'{KW} = "{VALUE}"']), PY),
            (_diff('deploy/app.yaml', [f'{KW}: other']), 'deploy/app.yaml'),
            (_diff(PY, ['clean = 1']), PY),
        )
        for value, path in cases:
            with self.subTest(path=path, added=_added_diff_content(value).splitlines()):
                context = _context(value)
                added = _added_diff_content(value)
                route_alone = developer_diff_sensitive(value, added, _patch_paths)
                route_with_store = developer_diff_sensitive(
                    value, added, _patch_paths, _source, context)
                store_refused = task_store._artifact_refused_at_write(context)
                self.assertEqual(route_with_store, store_refused or route_alone)

    def test_route_and_store_agree_on_partial_statements(self):
        # #3989: a changed function header whose body stays unchanged is
        # proved through the complete new file, by the route and the store alike.
        source = ('def load(other):\n    return other\n\n\n'
                  'def run(other):\n    first = load(other)\n    return first\n')
        old = source.split('\n')[:-1]

        def header_diff(header):
            return (f'diff --git a/{PY} b/{PY}\n--- a/{PY}\n+++ b/{PY}\n@@ -2,6 +2,6 @@\n'
                    + ''.join(' ' + line + '\n' for line in old[1:4])
                    + '-' + old[4] + '\n+' + header + '\n'
                    + ''.join(' ' + line + '\n' for line in old[5:7]))

        def reader(path):
            return source

        for header, refused in ((f'def run(other, {KW}=load):', False),
                                (f'def run(other, {KW}=7):', True)):
            value = header_diff(header)
            added = _added_diff_content(value)
            with self.subTest(refused=refused):
                self.assertTrue(task_store._emitted_sensitive(added))
                route = developer_diff_sensitive(value, added, _patch_paths, reader)
                with mock.patch.object(task_store, '_admission_sources', return_value=reader):
                    store = task_store._artifact_refused_at_write(_context(value))
                    both = developer_diff_sensitive(
                        value, added, _patch_paths, reader, _context(value))
                self.assertEqual(route, refused)
                self.assertEqual(store, refused)
                self.assertEqual(both, refused)
                # Without the earlier lines both screens refuse.
                with mock.patch.object(task_store, '_admission_sources', return_value=None):
                    self.assertTrue(task_store._artifact_refused_at_write(_context(value)))
                self.assertTrue(developer_diff_sensitive(value, added, _patch_paths))

    def test_route_and_store_agree_on_scheme_words(self):
        # #5182: a scheme word whose value comes from a variable, as a whole
        # statement and as one argument line of an unchanged call.
        word = 'Bear' + 'er'
        source = 'result = load(\n    other,\n)\n'

        def reader(path):
            return source

        for form, refused in ((f'"{word} " + other', False), (f'f"{word} {{other}}"', False),
                              (f'"{word} " + load(7)', True), (f'f"{word} {{other}}zq"', True)):
            for before, line in ((3, f'head = {form}'), (2, f'    head={form},')):
                old = source.splitlines()
                tail = ''.join(f' {item}\n' for item in old[before:])
                value = (f'diff --git a/{PY} b/{PY}\n--- a/{PY}\n+++ b/{PY}\n'
                         f'@@ -1,3 +1,4 @@\n'
                         + ''.join(f' {item}\n' for item in old[:before])
                         + f'+{line}\n' + tail)
                added = _added_diff_content(value)
                with self.subTest(refused=refused, before=before):
                    self.assertTrue(task_store._emitted_sensitive(added))
                    self.assertEqual(developer_diff_sensitive(
                        value, added, _patch_paths, reader), refused)
                    with mock.patch.object(task_store, '_admission_sources', return_value=reader):
                        self.assertEqual(
                            task_store._artifact_refused_at_write(_context(value)), refused)

    def test_route_and_store_agree_on_name_checks(self):
        # #5182: a name in a check that assigns nothing, as a whole statement
        # and as one line of a statement whose other lines are unchanged.
        whole = 'def run(other):\n    result = load(\n        other,\n    )\n    return result\n'
        # Here the line after the added header is already one level deeper.
        deeper = whole.replace('    return', '        return')
        for source, after, line, refused in (
                (whole, 4, f'    if {KW}: load(other)', False),
                (whole, 4, f'    if {KW}: {KW} = "{VALUE}"', True),
                (whole, 4, f'    if {KW}: other = "{VALUE}"', True),
                (whole, 4, f'    if {KW}: other["{VALUE}"] = result', False),
                (deeper, 4, f'    if {KW}:', False),
                (deeper, 4, f'    if "{VALUE}" == {KW}:', True),
                (whole, 3, f'        {KW} == other,', False),
                (whole, 3, f'        {KW} == "{VALUE}",', True),
                (whole, 3, f'        lambda {KW}: other,', False),
                (whole, 3, f'        lambda {KW}: "{VALUE}",', True),
                (whole, 3, f'        (lambda {KW}: other)("{VALUE}"),', True)):
            old = source.splitlines()

            def reader(path, text=source):
                return text

            value = (f'diff --git a/{PY} b/{PY}\n--- a/{PY}\n+++ b/{PY}\n'
                     f'@@ -{after},2 +{after},3 @@\n {old[after - 1]}\n+{line}\n {old[after]}\n')
            added = _added_diff_content(value)
            with self.subTest(line=line):
                self.assertTrue(task_store._emitted_sensitive(added))
                self.assertEqual(developer_diff_sensitive(
                    value, added, _patch_paths, reader), refused)
                with mock.patch.object(task_store, '_admission_sources',
                                       return_value=reader):
                    self.assertEqual(
                        task_store._artifact_refused_at_write(_context(value)), refused)

    def test_route_and_store_agree_on_dictionary_keys(self):
        # #5182: a quoted key, as a whole statement and as one line of a
        # dictionary whose other lines are unchanged.
        source = 'result = {\n    "first": other,\n}\nlast = 1\n'
        old = source.splitlines()

        def reader(path):
            return source

        for entry, refused in ((f'"{KW}": other', False), (f"'x-{KW}': load(other)", False),
                               (f'"{KW}": "{VALUE}"', True), (f'"{KW}": load(7)', True),
                               (f'"x.{KW}": other', True)):
            for after, line in ((3, f'head = {{{entry}}}'), (2, f'    {entry},')):
                value = (f'diff --git a/{PY} b/{PY}\n--- a/{PY}\n+++ b/{PY}\n'
                         f'@@ -{after},2 +{after},3 @@\n {old[after - 1]}\n+{line}\n {old[after]}\n')
                added = _added_diff_content(value)
                with self.subTest(line=line):
                    self.assertTrue(task_store._emitted_sensitive(added))
                    self.assertEqual(developer_diff_sensitive(
                        value, added, _patch_paths, reader), refused)
                    with mock.patch.object(task_store, '_admission_sources',
                                           return_value=reader):
                        self.assertEqual(
                            task_store._artifact_refused_at_write(_context(value)), refused)

    def test_previous_refusals_and_admissions_are_unchanged(self):
        cases = (
            (_diff(PY, [f'{KW} = "{VALUE}"']), PY, True),
            (_diff('deploy/app.yaml', [f'{KW}: other']), 'deploy/app.yaml', True),
            (_diff(PY, ['clean = 1']), PY, False),
        )
        for value, path, refused in cases:
            with self.subTest(path=path, refused=refused):
                self.assertEqual(
                    _strict_developer_output_rejection(
                        value, [path], persistence=_context(value)),
                    CODE if refused else None)

    def test_normalized_output_consults_the_store_decision(self):
        value = _diff(PY, [f'{KW} = other'])
        with mock.patch.object(task_store, '_artifact_refused_at_write', return_value=True):
            self.assertEqual(
                _developer_output_rejection(
                    value, [PY], normalize=True, persistence=_context(value)),
                CODE)
            self.assertEqual(
                _developer_normalized_output(
                    value, [PY], persistence=_context(value))[2],
                CODE)


class _Store:
    def __init__(self, root):
        self.root = Path(root)
        self.records = {}

    def get(self, task_id):
        return dict(self.records[task_id])

    def update(self, task_id, **changes):
        self.records[task_id].update(json.loads(json.dumps(changes)))
        return self.get(task_id)

    def compare_and_update(self, task_id, *, expected, **changes):
        self.records[task_id].update(json.loads(json.dumps(changes)))
        return self.get(task_id)


class SensitiveRefusalTextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='llmtool-route-store-3839-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = _Store(self.root / 'tasks')
        self.store._ensure_root = lambda: self.store.root.mkdir(
            mode=0o700, parents=True, exist_ok=True)
        self.task_id = new_id()
        self.store.records[self.task_id] = {
            'task_id': self.task_id,
            'completion': {'executor_task_id': 'executor-d6'},
        }

    def test_sensitive_refusal_keeps_no_provider_text_or_capture(self):
        value = _diff(PY, [f'{KW} = "{VALUE}"'])
        developer = {
            'state': 'DEVELOPER_DISPATCHING',
            'artifact': value,
            'artifact_sha256': hashlib.sha256(value.encode('utf-8')).hexdigest(),
            'reported': {'summary': 'provider reply ' + VALUE},
            'stderr_excerpt': 'provider stderr ' + VALUE,
            'blocked_reason': 'provider note ' + VALUE,
            'progress': 'provider progress ' + VALUE,
            'no_changes_diagnosis': {'reason': 'provider reason ' + VALUE},
        }
        saved = _persist_developer_output_rejection(
            self.store, self.task_id, developer, CODE, None, value)
        stored = saved['developer']
        self.assertIsNone(stored['artifact'])
        self.assertIsNone(stored['artifact_sha256'])
        for field in ('reported', 'stderr_excerpt', 'blocked_reason', 'progress',
                      'no_changes_diagnosis', 'rejected_output_capture'):
            self.assertNotIn(field, stored)
        shown = [json.dumps(stored), json.dumps(self.store.get(self.task_id))]
        for path in self.root.rglob('*'):
            if path.is_file():
                shown.append(path.read_text(encoding='utf-8', errors='replace'))
        for text in shown:
            self.assertNotIn(VALUE, text)
            self.assertNotIn(KW, text)
        self.assertFalse((self.root / 'tasks' / 'rejected-developer-output').exists())


if __name__ == '__main__':
    unittest.main()

"""#3833 F2: the task store admits a Developer artifact once, when it is written.

The store decides admission of an artifact that the plain screen refuses when
the Task is written, from worktree evidence (the pre-image at the dispatched
source revision), and records the decision bound to the artifact digest. A
later read checks only that binding, so the Task stays readable with the same
verdict after its D6 worktree is moved or removed.

The end-to-end cases drive the real run_task_opencode_delegate path against a
real TaskStore through the #3839 harness (provider, Git/D6 seams and skill
ledger faked in memory). The worktree evidence is injected: the pre-image
reader stands in for the D6 worktree, and "removed" is a reader that fails.
The Developer diff screen and the store screen themselves are real.

Test data rule (Owner #763 A): no value here is credential-shaped. The keyword
is assembled at run time (as in test_keyword_assign_call_value_3833) and its
value is a plain Python name, the Owner-A .py release case; the same line in a
non-.py file is the refusal case.
"""

import copy
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import developer_diff_screen
from llmtool import task_store as task_store_module
from llmtool import task_submission_cli as submission_cli
from llmtool.developer_diff_screen import developer_diff_sensitive
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore
from llmtool.test_output_excerpts import _emitted_sensitive

try:
    import test_opencode_store_sensitive_3839 as harness
except ImportError:
    from tests import test_opencode_store_sensitive_3839 as harness


def setUpModule():
    harness.setUpModule()


def tearDownModule():
    harness.tearDownModule()


KW = 'to' + 'ken'
_TASK_ID = harness._TASK_ID
_HEAD = harness._HEAD
_PRE_IMAGE = {'src.py': 'before\n', 'notes.txt': 'before\n'}
_SENSITIVE = 'TASK_STORE_ARTIFACT_SENSITIVE'


def _diff(path, line):
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -1 +1 @@\n-before\n+{line}\n')


def _keyword_line(value):
    """The keyword assignment line, assembled at run time like the tests' own lines."""
    return KW + ' = ' + value


_RELEASE_DIFF = _diff('src.py', _keyword_line('other'))
_REFUSAL_DIFF = _diff('notes.txt', _keyword_line('other'))


def _worktree(path):
    """The pre-image at the dispatched source revision, as the D6 holds it."""
    return _PRE_IMAGE[path]


def _removed_worktree(_path):
    raise FileNotFoundError('worktree removed')


def _sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _rewrite(store, record):
    """Replace a stored record on disk, bypassing every store decision."""
    record = dict(record)
    record['record_sha256'] = task_store_module._digest(record)
    raw = task_store_module._json_bytes(record)
    root = Path(store.root)
    temporary = root / ('.' + record['task_id'] + '.rewrite.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
    os.replace(temporary, root / (record['task_id'] + '.json'))


class StoreAdmissionBindingTests(unittest.TestCase):
    def _admitted_run(self):
        """A real OpenCode run whose Owner-A .py diff the route and store admit."""
        status, store, _printed, _stderr = harness.OpenCodeStoreSensitiveTests._run(
            self, diff=_RELEASE_DIFF, extra_patches=(
                patch.object(submission_cli, '_revision_sources', return_value=_worktree),
                patch.object(task_store_module, '_admission_sources',
                             return_value=_worktree),
            ))
        self.assertEqual(status, 0)
        return store

    def _read_without_judgement(self, store):
        """Read through a fresh store while any re-judgement would fail the test."""
        with patch.object(task_store_module, '_admission_sources',
                          side_effect=AssertionError('read re-judged the artifact')), \
                patch.object(task_store_module, '_artifact_released',
                             side_effect=AssertionError('read re-judged the artifact')), \
                patch.object(developer_diff_screen, 'developer_diff_sensitive',
                             side_effect=AssertionError('read re-judged the artifact')):
            return TaskStore(store.root).get(_TASK_ID)

    def _assert_refused_on_read(self, store):
        with self.assertRaises(LLMToolError) as raised:
            TaskStore(store.root).get(_TASK_ID)
        self.assertEqual(raised.exception.task_store_error_code, _SENSITIVE)

    def test_release_line_is_a_plain_screen_match(self):
        self.assertTrue(_emitted_sensitive(KW + ' = other'))

    def test_admission_is_recorded_bound_to_the_artifact_digest(self):
        store = self._admitted_run()
        record = self._read_without_judgement(store)
        developer = record['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertIsNone(developer['error_code'])
        self.assertEqual(developer['artifact'], _RELEASE_DIFF)
        self.assertEqual(record['artifact_admission'], {
            'artifact_sha256': _sha(_RELEASE_DIFF),
            'source_sha': _HEAD,
            'basis': 'DEVELOPER_DIFF_SCREEN_RELEASE',
        })

    def test_admitted_artifact_reads_the_same_after_the_worktree_is_removed(self):
        store = self._admitted_run()
        before = self._read_without_judgement(store)
        # The D6 worktree is gone: any evidence read now would fail.
        with patch.object(task_store_module, '_admission_sources',
                          return_value=_removed_worktree):
            after = TaskStore(store.root).get(_TASK_ID)
            # A later write of the same artifact keeps the recorded admission.
            saved = TaskStore(store.root).update(_TASK_ID)
        self.assertEqual(after, before)
        self.assertEqual(saved['developer'], before['developer'])
        self.assertEqual(saved['artifact_admission'], before['artifact_admission'])
        self.assertEqual(self._read_without_judgement(store)['developer']['artifact'],
                         _RELEASE_DIFF)

    def test_artifact_no_longer_matching_its_binding_is_refused(self):
        store = self._admitted_run()
        stored = self._read_without_judgement(store)
        changed = _diff('src.py', KW + ' = another')
        replaced = copy.deepcopy(stored)
        replaced['developer'].update(artifact=changed, artifact_sha256=_sha(changed))
        _rewrite(store, replaced)
        self._assert_refused_on_read(store)

        altered = copy.deepcopy(stored)
        altered['artifact_admission']['artifact_sha256'] = '0' * 64
        _rewrite(store, altered)
        self._assert_refused_on_read(store)

        unbound = copy.deepcopy(stored)
        unbound['developer'].update(artifact=None, artifact_sha256=None)
        _rewrite(store, unbound)
        self._assert_refused_on_read(store)

    def test_unbound_plain_sensitive_artifact_is_refused(self):
        store = self._admitted_run()
        stored = self._read_without_judgement(store)
        del stored['artifact_admission']
        _rewrite(store, stored)
        with patch.object(task_store_module, '_admission_sources', return_value=_worktree):
            self._assert_refused_on_read(store)

    def test_changed_artifact_is_judged_again_at_write(self):
        store = self._admitted_run()
        stored = self._read_without_judgement(store)
        refused = copy.deepcopy(stored)
        refused['developer'].update(artifact=_REFUSAL_DIFF,
                                    artifact_sha256=_sha(_REFUSAL_DIFF))
        with patch.object(task_store_module, '_admission_sources', return_value=_worktree):
            decided = task_store_module._admit_developer_artifact(refused, create=False)
        self.assertNotIn('artifact_admission', decided)

    def test_created_record_never_keeps_a_supplied_admission(self):
        store = self._admitted_run()
        stored = self._read_without_judgement(store)
        with patch.object(task_store_module, '_admission_sources',
                          return_value=_removed_worktree):
            decided = task_store_module._admit_developer_artifact(stored, create=True)
        self.assertNotIn('artifact_admission', decided)


class RouteStoreParityTests(unittest.TestCase):
    """The route screen and the store screen decide the same artifact alike."""

    def _developer(self, value):
        return {'artifact': value, 'artifact_sha256': _sha(value),
                'source_sha': _HEAD, 'executor_task_id': harness._EXECUTOR_ID}

    def test_same_decision_at_persistence(self):
        for path, value, refused in (('src.py', _RELEASE_DIFF, False),
                                     ('notes.txt', _REFUSAL_DIFF, True)):
            with self.subTest(path=path):
                added = submission_cli._added_diff_content(value)
                self.assertEqual(task_store_module._added_diff_content(value), added)
                route = developer_diff_sensitive(
                    value, added, submission_cli._patch_paths, _worktree)
                rejection = submission_cli._strict_developer_output_rejection(
                    value, [path], sources=_worktree)
                with patch.object(task_store_module, '_admission_sources',
                                  return_value=_worktree):
                    store = task_store_module._artifact_refused_at_write(
                        self._developer(value))
                    record = task_store_module._admit_developer_artifact(
                        {'developer': self._developer(value)}, create=True)
                self.assertIs(route, refused)
                self.assertIs(store, refused)
                self.assertEqual(rejection,
                                 'DEVELOPER_OUTPUT_SENSITIVE' if refused else None)
                self.assertEqual('artifact_admission' in record, not refused)

    def test_store_keeps_the_refusal_without_worktree_evidence(self):
        with patch.object(task_store_module, '_admission_sources',
                          return_value=_removed_worktree):
            self.assertTrue(task_store_module._artifact_refused_at_write(
                self._developer(_RELEASE_DIFF)))
        self.assertTrue(developer_diff_sensitive(
            _RELEASE_DIFF, submission_cli._added_diff_content(_RELEASE_DIFF),
            submission_cli._patch_paths, _removed_worktree))


if __name__ == '__main__':
    unittest.main()

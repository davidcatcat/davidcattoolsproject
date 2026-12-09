"""#3833 F2: the task store admits a Developer artifact once, at persistence.

The admission is decided when the Task is written, from worktree evidence
bound to the dispatched source revision, and recorded bound to the artifact
digest. A later read checks only that binding, so it never needs the worktree.

Test data (Owner #763 A): no value here looks like a credential. The shared
screen is injected: its keyword pattern is replaced by the plain word
``lantern`` in both the store and the Developer diff screen, so the real
release logic (diff layout, pre-image prefix, ast proof) runs unchanged on
harmless code. No production check is disabled.
"""

import contextlib
import copy
import hashlib
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import developer_diff_screen
from llmtool import task_store
from llmtool import task_submission_cli
from llmtool.errors import LLMToolError


SOURCE_SHA = 'a' * 40
OTHER_SHA = 'b' * 40
ASSIGNMENT_ID = 'c' * 32
PY_PATH = 'pkg/lamp.py'
TXT_PATH = 'notes/lamp.txt'
PRE_IMAGE = 'import os\nvalue = 1\n'

# A new .py file: the keyword assignment is plain code; no pre-image needed.
NEW_PY = (
    'diff --git a/pkg/lamp.py b/pkg/lamp.py\n'
    'new file mode 100644\n'
    'index 0000000..1111111\n'
    '--- /dev/null\n'
    '+++ b/pkg/lamp.py\n'
    '@@ -0,0 +1,2 @@\n'
    '+import os\n'
    '+lantern = os.getcwd()\n'
)
# A modified .py file: an unchanged line precedes the hunk, so the release
# needs the pre-image at the dispatched source revision.
MOD_PY = (
    'diff --git a/pkg/lamp.py b/pkg/lamp.py\n'
    'index 1111111..2222222 100644\n'
    '--- a/pkg/lamp.py\n'
    '+++ b/pkg/lamp.py\n'
    '@@ -2 +2,2 @@\n'
    ' value = 1\n'
    '+lantern = os.getcwd()\n'
)
# The same assignment in a non-.py file is never released.
NEW_TXT = (
    'diff --git a/notes/lamp.txt b/notes/lamp.txt\n'
    'new file mode 100644\n'
    'index 0000000..1111111\n'
    '--- /dev/null\n'
    '+++ b/notes/lamp.txt\n'
    '@@ -0,0 +1 @@\n'
    '+lantern = os.getcwd()\n'
)

_MARK = re.compile(r'lantern\s*[:=]')
_MARK_FORM = re.compile(r'(lantern)\s*([:=])')


def _plain_screen(text):
    """Injected shared screen: refuses the plain word ``lantern =``."""
    return _MARK.search(text) is not None


@contextlib.contextmanager
def injected_screen():
    with patch.object(developer_diff_screen, '_SENSITIVE', _MARK), \
            patch.object(developer_diff_screen, '_KEYWORD_FORM', _MARK_FORM), \
            patch.object(developer_diff_screen, '_emitted_sensitive', _plain_screen), \
            patch.object(task_store, '_emitted_sensitive', _plain_screen):
        yield


def developer(artifact, *, source_sha=SOURCE_SHA, assignment_id=ASSIGNMENT_ID):
    return {
        'assignment_id': assignment_id, 'source_sha': source_sha,
        'artifact': artifact,
        'artifact_sha256': hashlib.sha256(artifact.encode('utf-8')).hexdigest(),
    }


def record(artifact, **changes):
    return {'task_id': 'd' * 32, 'developer': developer(artifact, **changes)}


def error_code(raised):
    return getattr(raised.exception, 'task_store_error_code', None)


class _Worktree:
    """A Developer worktree holding the pre-image of PY_PATH at SOURCE_SHA."""

    def __init__(self, case):
        temp = tempfile.TemporaryDirectory()
        case.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'd6'
        (self.root / 'pkg').mkdir(parents=True)
        (self.root / PY_PATH).write_text(PRE_IMAGE, encoding='utf-8')

    def read(self, path):
        return (self.root / path).read_text(encoding='utf-8')

    def evidence(self, source_sha=SOURCE_SHA):
        return task_store.ArtifactAdmissionEvidence(source_sha, self.read)

    def remove(self):
        shutil.rmtree(self.root)


class AdmissionAtPersistenceTests(unittest.TestCase):
    def test_admitted_artifact_stays_readable_after_the_worktree_is_removed(self):
        worktree = _Worktree(self)
        with injected_screen():
            stored = record(MOD_PY)
            task_store._admit_developer_artifact(stored, worktree.evidence())
            binding = stored[task_store.ARTIFACT_ADMISSION_FIELD]
            self.assertEqual(binding['evidence'], 'SOURCE_REVISION')
            self.assertEqual(binding['decision'], 'ADMITTED')
            task_store._read_artifact_admission(stored)

            worktree.remove()
            # Re-judging now would refuse: the worktree evidence is gone.
            self.assertIs(developer_diff_screen.developer_diff_sensitive(
                MOD_PY, task_submission_cli._added_diff_content(MOD_PY),
                task_submission_cli._patch_paths, worktree.read), True)
            # The read checks only the binding, so the verdict is unchanged.
            task_store._read_artifact_admission(stored)
            # A later write of the same artifact keeps the decision made once.
            rewritten = copy.deepcopy(stored)
            task_store._admit_developer_artifact(rewritten, None)
            self.assertEqual(rewritten[task_store.ARTIFACT_ADMISSION_FIELD], binding)
            task_store._read_artifact_admission(rewritten)

    def test_admission_is_bound_to_the_artifact_digest_revision_and_assignment(self):
        with injected_screen():
            stored = record(NEW_PY)
            task_store._admit_developer_artifact(stored)
        binding = stored[task_store.ARTIFACT_ADMISSION_FIELD]
        self.assertEqual(set(binding), {
            'artifact_sha256', 'source_sha', 'assignment_id', 'screen', 'evidence',
            'decision', 'binding_sha256'})
        self.assertEqual(binding['artifact_sha256'],
                         hashlib.sha256(NEW_PY.encode('utf-8')).hexdigest())
        self.assertEqual(binding['source_sha'], SOURCE_SHA)
        self.assertEqual(binding['assignment_id'], ASSIGNMENT_ID)
        self.assertEqual(binding['evidence'], 'DIFF_ONLY')
        self.assertTrue(task_store._artifact_admission_holds(binding, stored['developer']))

    def test_read_does_not_rejudge_a_bound_artifact(self):
        with injected_screen():
            stored = record(NEW_PY)
            task_store._admit_developer_artifact(stored)
        calls = []

        def screen(*args, **kwargs):
            calls.append(args)
            return True

        with injected_screen(), \
                patch.object(task_submission_cli, 'developer_diff_sensitive', screen), \
                patch.object(developer_diff_screen, 'developer_diff_sensitive', screen):
            task_store._read_artifact_admission(stored)
        self.assertEqual(calls, [])

    def test_evidence_of_another_revision_is_not_used(self):
        worktree = _Worktree(self)
        with injected_screen():
            stored = record(MOD_PY)
            with self.assertRaises(LLMToolError) as raised:
                task_store._admit_developer_artifact(stored, worktree.evidence(OTHER_SHA))
        self.assertEqual(error_code(raised), 'TASK_STORE_ARTIFACT_SENSITIVE')
        self.assertNotIn(task_store.ARTIFACT_ADMISSION_FIELD, stored)

    def test_plain_artifact_needs_no_binding(self):
        plain = MOD_PY.replace('lantern', 'colour')
        with injected_screen():
            stored = record(plain)
            stored[task_store.ARTIFACT_ADMISSION_FIELD] = {'stale': True}
            task_store._admit_developer_artifact(stored)
            self.assertNotIn(task_store.ARTIFACT_ADMISSION_FIELD, stored)
            task_store._read_artifact_admission(stored)

    def test_write_decides_the_admission_before_encoding(self):
        worktree = _Worktree(self)
        captured = []

        class _Stop(Exception):
            pass

        def encoded(value):
            captured.append(copy.deepcopy(value))
            raise _Stop()

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = task_store.TaskStore(Path(temp.name) / 'tasks')
        with injected_screen(), \
                patch.object(task_store.TaskStore, '_encoded', staticmethod(encoded)):
            with self.assertRaises(_Stop):
                store._write(record(MOD_PY), create=True,
                             admission_evidence=worktree.evidence())
            self.assertEqual(
                captured[-1][task_store.ARTIFACT_ADMISSION_FIELD]['evidence'],
                'SOURCE_REVISION')
            count = len(captured)
            with self.assertRaises(LLMToolError) as raised:
                store._write(record(NEW_TXT), create=True)
            self.assertEqual(error_code(raised), 'TASK_STORE_ARTIFACT_SENSITIVE')
            self.assertEqual(len(captured), count)


class BindingRefusalTests(unittest.TestCase):
    def _admitted(self):
        with injected_screen():
            stored = record(NEW_PY)
            task_store._admit_developer_artifact(stored)
        return stored

    def _assert_sensitive(self, stored):
        with injected_screen():
            with self.assertRaises(LLMToolError) as raised:
                task_store._read_artifact_admission(stored)
        self.assertEqual(error_code(raised), 'TASK_STORE_ARTIFACT_SENSITIVE')

    def test_changed_artifact_no_longer_matches_its_binding(self):
        stored = self._admitted()
        changed = NEW_PY.replace('os.getcwd()', 'os.getpid()')
        stored['developer'] = dict(
            stored['developer'], artifact=changed,
            artifact_sha256=hashlib.sha256(changed.encode('utf-8')).hexdigest())
        self._assert_sensitive(stored)

    def test_altered_binding_is_refused(self):
        cases = {
            'digest': ('artifact_sha256', 'e' * 64),
            'revision': ('source_sha', OTHER_SHA),
            'assignment': ('assignment_id', 'f' * 32),
            'binding': ('binding_sha256', '0' * 64),
        }
        for name, (key, value) in cases.items():
            with self.subTest(case=name):
                stored = self._admitted()
                stored[task_store.ARTIFACT_ADMISSION_FIELD][key] = value
                self._assert_sensitive(stored)

    def test_validate_refuses_a_mismatched_binding_with_the_fixed_code(self):
        stored = self._admitted()
        stored[task_store.ARTIFACT_ADMISSION_FIELD]['binding_sha256'] = '0' * 64
        with injected_screen():
            with self.assertRaises(LLMToolError) as raised:
                task_store._validate(stored, strict=False)
        self.assertEqual(error_code(raised), 'TASK_STORE_ARTIFACT_SENSITIVE')
        # A binding that holds passes this check; this partial record then
        # fails only the ordinary shape check.
        stored = self._admitted()
        with injected_screen():
            with self.assertRaises(LLMToolError) as raised:
                task_store._validate(stored, strict=False)
        self.assertEqual(error_code(raised), 'TASK_STORE_INVALID')

    def test_unbound_sensitive_artifact_is_refused_by_the_plain_screen(self):
        for artifact in (NEW_PY, NEW_TXT):
            with self.subTest(artifact=artifact.splitlines()[0]):
                self._assert_sensitive(record(artifact))


class RouteStoreParityTests(unittest.TestCase):
    """The route screen and the store screen decide the same at persistence."""

    def _route(self, artifact, paths, sources=None):
        return task_submission_cli._strict_developer_output_rejection(
            artifact, paths, sources=sources)

    def _store(self, artifact, evidence=None):
        stored = record(artifact)
        try:
            task_store._admit_developer_artifact(stored, evidence)
        except LLMToolError as error:
            self.assertEqual(error.task_store_error_code, 'TASK_STORE_ARTIFACT_SENSITIVE')
            return 'REFUSED'
        task_store._read_artifact_admission(stored)
        return 'ADMITTED'

    def test_owner_a_py_release_is_admitted_by_both(self):
        worktree = _Worktree(self)
        with injected_screen():
            self.assertIsNone(self._route(NEW_PY, [PY_PATH]))
            self.assertEqual(self._store(NEW_PY), 'ADMITTED')
            self.assertIsNone(self._route(MOD_PY, [PY_PATH], worktree.read))
            self.assertEqual(self._store(MOD_PY, worktree.evidence()), 'ADMITTED')

    def test_py_release_without_pre_image_is_refused_by_both(self):
        with injected_screen():
            self.assertEqual(self._route(MOD_PY, [PY_PATH]), 'DEVELOPER_OUTPUT_SENSITIVE')
            self.assertEqual(self._store(MOD_PY), 'REFUSED')

    def test_non_py_case_is_refused_by_both(self):
        worktree = _Worktree(self)
        with injected_screen():
            self.assertEqual(self._route(NEW_TXT, [TXT_PATH]), 'DEVELOPER_OUTPUT_SENSITIVE')
            self.assertEqual(self._store(NEW_TXT), 'REFUSED')
            self.assertEqual(self._route(NEW_TXT, [TXT_PATH], worktree.read),
                             'DEVELOPER_OUTPUT_SENSITIVE')
            self.assertEqual(self._store(NEW_TXT, worktree.evidence()), 'REFUSED')


if __name__ == '__main__':
    unittest.main()

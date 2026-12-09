"""#3839: the route screen refuses a diff the task store's screen refuses.

The task store screens the added lines it extracts itself and decides
admission with its own source-revision evidence. The route reads the store's
existing extraction and screen functions, and, when the caller holds the store
record, the store's own write decision too, so a change to any of them moves
both screens together.

Every earlier refusal stays refused and a clean diff is still admitted. A
diff whose sources would release the match is still refused when the store's
evidence is unavailable, because the store is the authority.

Test data rule (Owner #763 A): no value here is credential-shaped. Keywords
are assembled at run time (as in test_developer_diff_screen); the screened
value is a plain Python name or a non-secret synthetic literal.
"""

import hashlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import task_store
from llmtool.developer_diff_screen import developer_diff_sensitive
from llmtool.task_submission_cli import (
    _added_diff_content, _developer_normalized_output, _developer_output_rejection,
    _patch_paths, _strict_developer_output_rejection,
)

try:
    import test_opencode_store_sensitive_3839 as _opencode_harness
except ImportError:
    from tests import test_opencode_store_sensitive_3839 as _opencode_harness


def setUpModule():
    _opencode_harness.setUpModule()


def tearDownModule():
    _opencode_harness.tearDownModule()

CODE = 'DEVELOPER_OUTPUT_SENSITIVE'
KW = 'to' + 'ken'
PW = 'pass' + 'word'
VALUE = 'zq' + 'xv' * 6
PY = 'pkg/mod.py'
HEAD = 'a' * 40
EXECUTOR = 'executor-d6'


def _diff(path, lines):
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -1 +1,{len(lines)} @@\n-previous_line\n'
            + ''.join('+' + line + '\n' for line in lines))


def _insert_diff(source, at, added, path=PY):
    """Git-shaped diff adding ``added`` after source line ``at``, 3 context lines."""
    old = source.split('\n')[:-1]
    before, after = old[max(0, at - 3):at], old[at:at + 3]
    start = at - len(before) + 1
    context = len(before) + len(after)
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -{start},{context} +{start},{context + len(added)} @@\n'
            + ''.join(' ' + line + '\n' for line in before)
            + ''.join('+' + line + '\n' for line in added)
            + ''.join(' ' + line + '\n' for line in after))


_SOURCE = ''.join(f'value_{index} = {index}\n' for index in range(20))


def _sources(_path):
    return _SOURCE


def _removed_worktree(_path):
    raise FileNotFoundError('worktree removed')


def _revision_reader(revision=HEAD):
    """A source reader that carries the dispatched revision like the route's."""
    def sources(_path):
        if revision is None:
            raise LookupError('revision unavailable')
        return _SOURCE
    return sources


class StoreAddedLineAuthorityTests(unittest.TestCase):
    """The route follows the store's own added-line extraction."""

    def test_store_refusal_beats_a_match_the_sources_would_release(self):
        value = _insert_diff(_SOURCE, 10, [KW + ' = other'])
        added = _added_diff_content(value)
        # The same diff and sources are admitted when both screens read the
        # store's added lines: the release is real.
        self.assertIs(developer_diff_sensitive(
            value, added, _patch_paths, _sources), False)
        # A narrower caller text has no match, but the store's extraction does.
        # The route must refuse the diff the store would refuse.
        self.assertIs(developer_diff_sensitive(
            value, 'unrelated = 1', _patch_paths, _sources), True)

    def test_store_refusal_beats_a_release_when_the_extraction_differs(self):
        value = _insert_diff(_SOURCE, 10, [KW + ' = other'])
        added = _added_diff_content(value)
        # The route's own screen and sources release this match.
        self.assertIs(developer_diff_sensitive(
            value, added, _patch_paths, _sources), False)
        # A differing store extraction is screened by the store screen, which
        # refuses it, so the release cannot admit the diff.
        with patch.object(task_store, '_added_diff_content',
                          return_value=KW + ' = not_released'):
            self.assertIs(developer_diff_sensitive(
                value, added, _patch_paths, _sources), True)

    def test_route_reads_the_store_extraction(self):
        value = _diff(PY, ['result = load_value(other)'])
        added = _added_diff_content(value)
        self.assertIs(developer_diff_sensitive(value, added, _patch_paths), False)
        with patch.object(task_store, '_added_diff_content',
                          return_value=KW + ' = other'):
            self.assertIs(developer_diff_sensitive(value, added, _patch_paths), True)

    def test_route_reads_the_store_screen_on_the_same_added_text(self):
        value = _diff(PY, ['result = load_value(other)'])
        added = _added_diff_content(value)
        self.assertIs(developer_diff_sensitive(value, added, _patch_paths), False)
        # Same extraction: only the store's own screen changes. The route must
        # follow it even though the route's shared screen sees no match.
        with patch.object(task_store, '_emitted_sensitive', return_value=True):
            self.assertIs(developer_diff_sensitive(value, added, _patch_paths), True)


class EarlierDecisionsKeptTests(unittest.TestCase):
    """Every earlier route refusal stays refused; a clean diff is admitted."""

    def test_previous_refusals_are_still_refused(self):
        cases = (
            (PY, [KW + ' = "' + VALUE + '"']),
            (PY, [PW + ' = "x"']),
            (PY, [KW + ' = "' + VALUE + '"', PW + ' = other']),
            ('notes.txt', [KW + ' = other']),
            ('deploy/app.yaml', [KW + ': other']),
        )
        for path, lines in cases:
            with self.subTest(path=path, lines=lines):
                self.assertEqual(
                    _strict_developer_output_rejection(_diff(path, lines), [path]),
                    CODE)

    def test_clean_diff_is_still_admitted(self):
        value = _diff(PY, ['result = load_value(other)'])
        self.assertIsNone(_strict_developer_output_rejection(value, [PY]))


class RefusalCarriesNoTextTests(unittest.TestCase):
    """No refusal, record or output repeats the refused text."""

    def test_no_refused_text_appears(self):
        value = _diff(PY, [KW + ' = "' + VALUE + '"'])
        rejection = _strict_developer_output_rejection(value, [PY])
        self.assertEqual(rejection, CODE)
        record = _developer_normalized_output(value, [PY])
        self.assertEqual(record[2], CODE)
        self.assertEqual(_developer_output_rejection(value, [PY], normalize=True), CODE)
        for text in (VALUE, KW, PW):
            self.assertNotIn(text, repr(rejection))
            self.assertNotIn(text, repr(record))


class StoreAgreementTests(unittest.TestCase):
    """The route and the store screen decide the same inputs alike."""

    def _developer(self, value):
        return {
            'artifact': value,
            'artifact_sha256': hashlib.sha256(value.encode('utf-8')).hexdigest(),
            'source_sha': HEAD,
            'executor_task_id': EXECUTOR,
        }

    def test_same_inputs_get_the_same_decision(self):
        cases = (
            _insert_diff(_SOURCE, 10, [KW + ' = other']),
            _diff(PY, [KW + ' = "' + VALUE + '"']),
            _diff('notes.txt', [KW + ' = other']),
            _diff(PY, ['result = load_value(other)']),
        )
        for value in cases:
            added = _added_diff_content(value)
            developer = self._developer(value)
            with self.subTest(value=value[:40]):
                with patch.object(task_store, '_admission_sources',
                                  return_value=_sources):
                    route = developer_diff_sensitive(
                        value, added, _patch_paths, _sources, developer)
                    store = task_store._artifact_refused_at_write(developer)
                self.assertIs(route, store)

    def test_route_refuses_when_the_store_evidence_is_unavailable(self):
        value = _insert_diff(_SOURCE, 10, [KW + ' = other'])
        added = _added_diff_content(value)
        developer = self._developer(value)
        # The route's own sources would release the match.
        self.assertIs(developer_diff_sensitive(
            value, added, _patch_paths, _sources), False)
        # The store's own evidence is unavailable, so the store refuses. The
        # route must reach the same decision from the same record.
        with patch.object(task_store, '_admission_sources',
                          return_value=_removed_worktree):
            route = developer_diff_sensitive(
                value, added, _patch_paths, _sources, developer)
            store = task_store._artifact_refused_at_write(developer)
        self.assertIs(route, store)
        self.assertTrue(route)

    def test_route_without_a_record_does_not_read_store_evidence(self):
        value = _insert_diff(_SOURCE, 10, [KW + ' = other'])
        added = _added_diff_content(value)
        # A source reader alone does not carry the store record. The route
        # still follows the store's added-line screen, but it must not look up
        # the store's write evidence: that would read the worktree again and
        # change the route's earlier source read.
        with patch.object(task_store, '_admission_sources',
                          side_effect=AssertionError('route read store evidence')), \
                patch.object(task_store, '_artifact_refused_at_write',
                             side_effect=AssertionError('route asked the store write decision')):
            self.assertIs(developer_diff_sensitive(
                value, added, _patch_paths, _revision_reader()), False)

    def test_route_without_source_evidence_keeps_the_earlier_release(self):
        value = _insert_diff(_SOURCE, 10, [KW + ' = other'])
        added = _added_diff_content(value)
        # A reader that names no revision leaves the earlier decision alone;
        # the store still checks the artifact before it is written.
        self.assertIs(developer_diff_sensitive(
            value, added, _patch_paths, _sources), False)

    def test_store_screen_and_refusal_stay_unchanged(self):
        value = _diff(PY, [KW + ' = "' + VALUE + '"'])
        with patch.object(task_store, '_admission_sources', return_value=_sources):
            self.assertTrue(task_store._artifact_refused_at_write(
                self._developer(value)))


class PendingContextTests(unittest.TestCase):
    """The final pre-write screen takes the record the store will write."""

    def _developer(self, value):
        return {
            'artifact': value,
            'artifact_sha256': hashlib.sha256(value.encode('utf-8')).hexdigest(),
            'source_sha': HEAD,
            'executor_task_id': EXECUTOR,
        }

    def test_strict_and_normalized_screens_use_the_store_decision(self):
        value = _insert_diff(_SOURCE, 10, [KW + ' = other'])
        developer = self._developer(value)
        # The route's own sources release the match, but the store's evidence
        # is unavailable, so the store refuses. The pending record carries the
        # store's exact artifact, digest, source revision and executor D6.
        with patch.object(task_store, '_admission_sources',
                          return_value=_removed_worktree):
            self.assertIsNone(_strict_developer_output_rejection(
                value, [PY], sources=_sources))
            self.assertEqual(_strict_developer_output_rejection(
                value, [PY], sources=_sources, developer=developer), CODE)
            self.assertEqual(_developer_output_rejection(
                value, [PY], normalize=False, sources=_sources,
                developer=developer), CODE)
            self.assertEqual(_developer_output_rejection(
                value, [PY], normalize=True, developer=developer), CODE)

    def test_opencode_result_path_refuses_before_the_store_write(self):
        value = _insert_diff(_SOURCE, 10, [KW + ' = other'], path='src.py')

        def route_sources(_path):
            return _SOURCE

        status, store, _printed, _stderr = (
            _opencode_harness.OpenCodeStoreSensitiveTests._run(
                self, diff=value, extra_patches=(
                    patch.object(_opencode_harness.submission_cli, '_revision_sources',
                                 return_value=route_sources),
                    patch.object(task_store, '_admission_sources',
                                 return_value=_removed_worktree),
                )))
        self.assertEqual(status, 1)
        developer = store.get(_opencode_harness._TASK_ID)['developer']
        self.assertEqual((developer['state'], developer['error_code']),
                         ('DEVELOPER_OUTPUT_REJECTED', CODE))
        self.assertIsNone(developer['artifact'])


if __name__ == '__main__':
    unittest.main()

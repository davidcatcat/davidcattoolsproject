"""#4380: an unreadable PM-needed check names one fixed cause and no details.

Offline only, on the isolated TaskStore fixture of test_idle_route_notes.
``idle_route_reminder.pm_needed`` is replaced to raise or return None so the
refusal in ``idle_route_notes._refuse_pm_needed`` and the JSON line from
``idle_route_notes.run_idle_note`` can be checked. Synthetic test data only; no
credential-shaped strings are used.
"""

import json
import unittest
from argparse import Namespace
from io import StringIO
from unittest.mock import patch

from llmtool import idle_route_notes, idle_route_reminder
import test_idle_route_notes as notes_fixture
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


CODEX = notes_fixture.CODEX
PM_NEEDED_UNREADABLE = 'IDLE_NOTE_PM_NEEDED_UNREADABLE'
DETAIL = 'synthetic-detail-not-to-print'
PATH = '/synthetic/private/path/not-to-print'


class SyntheticStoreError(Exception):
    """A synthetic raised error for cause checks."""


class PmNeededUnreadableCauseTests(notes_fixture._NotesCase):
    def _run(self):
        out = StringIO()
        args = Namespace(route=CODEX, kind='NO_ELIGIBLE_WORK', reason='Synthetic reason.',
                         reference=None)
        code = idle_route_notes.run_idle_note(args, store=self.store, stdout=out)
        return code, out.getvalue()

    def _assert_refused(self, raw, cause):
        self.assertEqual(json.loads(raw), {
            'code': PM_NEEDED_UNREADABLE, 'cause': cause})
        self.assertNotIn(DETAIL, raw)
        self.assertNotIn(PATH, raw)
        self.assertFalse(self._path().exists())

    def test_a_valid_store_code_is_the_cause(self):
        error = SyntheticStoreError(DETAIL + ' ' + PATH)
        error.task_store_error_code = 'TASK_STORE_BUSY'
        with patch.object(idle_route_reminder, 'pm_needed', side_effect=error):
            code, raw = self._run()
        self.assertEqual(code, 1)
        self._assert_refused(raw, 'TASK_STORE_BUSY')

    def test_the_exception_type_name_is_the_cause_without_a_valid_store_code(self):
        for value in (None, '', 'lower', 'A-B', 'A' * 65):
            with self.subTest(store_code=value):
                error = SyntheticStoreError(DETAIL + ' ' + PATH)
                if value is not None:
                    error.task_store_error_code = value
                with patch.object(idle_route_reminder, 'pm_needed', side_effect=error):
                    code, raw = self._run()
                self.assertEqual(code, 1)
                self._assert_refused(raw, 'SyntheticStoreError')

    def test_an_unusable_type_name_is_unknown_exception(self):
        for name in ('Synthetic-Type', 'S' + 'x' * 64):
            with self.subTest(type_name=name):
                error = type(name, (Exception,), {})(DETAIL + ' ' + PATH)
                with patch.object(idle_route_reminder, 'pm_needed', side_effect=error):
                    code, raw = self._run()
                self.assertEqual(code, 1)
                self._assert_refused(raw, 'UNKNOWN_EXCEPTION')

    def test_a_none_answer_is_scan_in_doubt(self):
        with patch.object(idle_route_reminder, 'pm_needed', return_value=None):
            code, raw = self._run()
        self.assertEqual(code, 1)
        self._assert_refused(raw, 'SCAN_IN_DOUBT')


if __name__ == '__main__':
    unittest.main()

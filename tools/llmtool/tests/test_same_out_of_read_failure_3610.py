"""#3610: advance stops on a second identical failing set that lies outside read.

A counted CI or EC2 test repair cannot answer a failing test file the Developer
cannot see. When the next failure lists the same failing set as the failure the
last counted repair answered, and every failing test file is outside the Task
read list (read and write both), advance stops with
SAME_FAILURE_OUTSIDE_READ_SCOPE, names the files and opens no further counted
repair. The first such failure and a changed set open a counted repair as
before; a set with a failing file in read keeps the #3319 path (the write stop).

When both stops apply (outside read is always outside write too), the read stop
wins: it is the narrower case, the PM must widen read for the Developer to see
the files, and the choice depends on the stored Task alone.
"""

import copy
import unittest

from llmtool import repair_policy, task_advance

try:
    from tests import test_same_out_of_write_failure_3319 as w
except ImportError:
    import test_same_out_of_write_failure_3319 as w


READ_STOP = 'SAME_FAILURE_OUTSIDE_READ_SCOPE'
WRITE_STOP = 'SAME_FAILURE_OUTSIDE_WRITE_SCOPE'

# The Task reads two source files and writes one; the failing tests are in neither.
READ_OUTSIDE = ['tools/llmtool/llmtool/repair_policy.py',
                'tools/llmtool/llmtool/task_store.py']
# The failing test file is in read but not in write: the #3319 write stop applies.
READ_INSIDE = READ_OUTSIDE + [w.SAME_PATH]
# The read list holds the whole test directory, so the failing file is in read.
READ_DIRECTORY = READ_OUTSIDE + ['tools/llmtool/tests/']


def _with_read(record, read_paths):
    if read_paths is not None:
        record['developer']['read_paths'] = list(read_paths)
    return record


class _ReadCase(w._AdvanceCase):
    def assert_read_stop(self, result, repair, dispatch, record_before, record):
        self.assertEqual(result['step'], 'STOPPED')
        self.assertEqual(result['codes'], [READ_STOP])
        detail = result['result']
        self.assertEqual(detail['failing_modules'], [w.SAME_MODULE])
        self.assertEqual(detail['outside_read_files'], [w.SAME_PATH])
        self.assertEqual(detail['head'], w.HEAD)
        self.assertEqual(detail['previous_head'], w.PREV_HEAD)
        self.assertIn(w.SAME_PATH, detail['message'])
        self.assertIn('read', detail['next_step'])
        self.assertIn('PM_SPEC_CORRECTION', detail['next_step'])
        self.assertEqual(result['next'], detail['next_step'])
        # No repair is claimed and no count is added.
        repair.assert_not_called()
        dispatch.assert_not_called()
        self.assertEqual(record, record_before)

    def assert_write_stop(self, result, repair):
        self.assertEqual(result['step'], 'STOPPED')
        self.assertEqual(result['codes'], [WRITE_STOP])
        self.assertNotIn('outside_read_files', result['result'])
        self.assertIn('write', result['next'])
        repair.assert_not_called()

    def run_both(self, record, github_get):
        """The real advance and the plan on the same stored Task."""
        before = copy.deepcopy(record)
        real, repair, dispatch = self._real(record, github_get)
        planned = self._plan(record, github_get)
        return real, repair, dispatch, planned, before


class SameOutOfReadCiTests(_ReadCase):
    """An exact-head hosted-CI failure that names its failing test modules."""

    def _runs(self, previous_module=w.SAME_MODULE):
        runs = {w.HEAD: w._check_run(w.HEAD, w.CURRENT_CI_RUN, w.SAME_MODULE, w.SAME_PATH)}
        if previous_module is not None:
            previous_path = w.SAME_PATH if previous_module == w.SAME_MODULE else None
            runs[w.PREV_HEAD] = w._check_run(
                w.PREV_HEAD, w.PREV_CI_RUN, previous_module, previous_path)
        return w._github(runs)

    def _after_ci_repair(self, read_paths=READ_OUTSIDE):
        return w._claimed(_with_read(w._record(), read_paths), 'ci')

    def test_identical_out_of_read_set_twice_stops(self):
        record = self._after_ci_repair()
        real, repair, dispatch, planned, before = self.run_both(record, self._runs())
        self.assert_read_stop(real, repair, dispatch, before, record)
        self.assert_plan_matches(planned, real)

    def test_first_failure_opens_counted_repair(self):
        record = _with_read(w._record(), READ_OUTSIDE)
        real, repair, _dispatch = self._real(record, self._runs(previous_module=None))
        self.assertEqual(real['step'], 'CI_FAILED')
        self.assertEqual(real['codes'], [])
        repair.assert_called_once()

    def test_changed_set_opens_counted_repair(self):
        real, repair, _dispatch = self._real(
            self._after_ci_repair(), self._runs(previous_module=w.OTHER_MODULE))
        self.assertEqual(real['step'], 'CI_FAILED')
        self.assertEqual(real['codes'], [])
        repair.assert_called_once()

    def test_failing_file_in_read_keeps_the_write_stop(self):
        for read_paths in (READ_INSIDE, READ_DIRECTORY, None):
            with self.subTest(read_paths=read_paths):
                record = self._after_ci_repair(read_paths=read_paths)
                real, repair, _dispatch, planned, _before = self.run_both(
                    record, self._runs())
                self.assert_write_stop(real, repair)
                self.assert_plan_matches(planned, real)

    def test_failing_file_in_write_opens_counted_repair(self):
        record = w._claimed(_with_read(w._record(write_paths=w.WRITE_INSIDE),
                                       READ_INSIDE), 'ci')
        real, repair, _dispatch = self._real(record, self._runs())
        self.assertEqual(real['step'], 'CI_FAILED')
        self.assertEqual(real['codes'], [])
        repair.assert_called_once()


class SameOutOfReadRemoteTests(_ReadCase):
    """An EC2 remote-test FAIL receipt, plain and GitHub-hosted alike."""

    def _record(self, *, hosted, previous_module=w.SAME_MODULE, read_paths=READ_OUTSIDE,
                answered='receipt'):
        failures = {}
        if previous_module is not None:
            failures[w.PREV_HEAD] = (previous_module, None)
        failures[w.HEAD] = (w.SAME_MODULE, None)
        record = _with_read(w._record(remote_failures=failures, hosted=hosted), read_paths)
        return w._claimed(record, answered)

    def _each_variant(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                yield hosted

    def test_identical_out_of_read_set_twice_stops(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted)
            real, repair, dispatch, planned, before = self.run_both(record, w._github())
            self.assert_read_stop(real, repair, dispatch, before, record)
            self.assert_plan_matches(planned, real)

    def test_first_failure_opens_counted_repair(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=None, answered=None)
            real, repair, _dispatch = self._real(record, w._github())
            self.assertEqual(real['step'], 'REPAIR_REVIEW')
            self.assertEqual(real['codes'], [])
            repair.assert_called_once()

    def test_changed_set_opens_counted_repair(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=w.OTHER_MODULE)
            real, repair, _dispatch = self._real(record, w._github())
            self.assertEqual(real['step'], 'REPAIR_REVIEW')
            self.assertEqual(real['codes'], [])
            repair.assert_called_once()

    def test_failing_file_in_read_keeps_the_write_stop(self):
        for hosted in self._each_variant():
            for read_paths in (READ_INSIDE, READ_DIRECTORY, None):
                with self.subTest(read_paths=read_paths):
                    record = self._record(hosted=hosted, read_paths=read_paths)
                    real, repair, _dispatch, planned, _before = self.run_both(
                        record, w._github())
                    self.assert_write_stop(real, repair)
                    self.assert_plan_matches(planned, real)

    def test_counted_ci_repair_then_same_set_on_ec2_stops(self):
        for hosted in self._each_variant():
            record = self._record(hosted=hosted, previous_module=None, answered='ci')
            github_get = w._github({w.PREV_HEAD: w._check_run(
                w.PREV_HEAD, w.PREV_CI_RUN, w.SAME_MODULE, w.SAME_PATH)})
            real, repair, dispatch, planned, before = self.run_both(record, github_get)
            self.assert_read_stop(real, repair, dispatch, before, record)
            self.assert_plan_matches(planned, real)


class RepeatBeforeLimitTests(_ReadCase):
    """On the last counted repair, the repeat names the read stop, not the plain limit."""

    def _used_up(self, previous_module):
        record = _with_read(w._record(remote_failures={
            w.PREV_HEAD: (previous_module, None), w.HEAD: (w.SAME_MODULE, None)}),
            READ_OUTSIDE)
        limit = repair_policy.load_policy()['test_fail_max']
        spent = [w._claim(answered='d' * 64, head=f'{index:x}' * 40, attempt=index)
                 for index in range(1, limit)]
        record['review_repair_claims'] = spent + [
            w._claim(answered=w._answered_sha(record, 'receipt'), attempt=limit)]
        return record

    def test_repeat_on_the_last_counted_repair_stops_outside_read(self):
        record = self._used_up(w.SAME_MODULE)
        real, repair, dispatch, planned, before = self.run_both(record, w._github())
        self.assert_read_stop(real, repair, dispatch, before, record)
        self.assert_plan_matches(planned, real)

    def test_changed_set_still_reaches_the_plain_limit(self):
        real, repair, _dispatch = self._real(self._used_up(w.OTHER_MODULE), w._github())
        self.assertEqual(real['step'], 'STOPPED')
        self.assertEqual(real['codes'], ['TEST_FAIL_LIMIT_REACHED'])
        repair.assert_not_called()


class OutsideReadHelperTests(unittest.TestCase):
    def _record(self, read_paths, write_paths=w.WRITE_OUTSIDE):
        return _with_read(w._record(write_paths=write_paths), read_paths)

    def test_outside_read_stems(self):
        outside = task_advance._outside_read_stems
        self.assertEqual(outside(self._record(READ_OUTSIDE), [w.SAME_PATH]),
                         [w.SAME_MODULE])
        self.assertIsNone(outside(self._record(READ_INSIDE), [w.SAME_PATH]))
        self.assertIsNone(outside(self._record(READ_DIRECTORY), [w.SAME_PATH]))
        # The Developer also reads its write paths.
        self.assertIsNone(outside(self._record(READ_OUTSIDE, w.WRITE_INSIDE), [w.SAME_PATH]))
        # An unreadable read list is doubt, so no read stop.
        self.assertIsNone(outside(self._record(None), [w.SAME_PATH]))
        self.assertIsNone(outside(self._record(['']), [w.SAME_PATH]))
        # One failing file in read is enough to keep the existing path.
        self.assertIsNone(outside(self._record(READ_INSIDE), [w.SAME_PATH, w.OTHER_PATH]))

    def test_outside_read_files_name_every_place_a_bare_name_may_live(self):
        files = task_advance._outside_read_files
        self.assertEqual(files([w.SAME_PATH], None), [w.SAME_PATH])
        self.assertEqual(files([w.SAME_MODULE, w.SAME_PATH], None), [w.SAME_PATH])
        self.assertEqual(files([w.SAME_MODULE], None),
                         sorted([w.SAME_PATH, w.SCRIPTS_SAME_NAME_PATH]))

    def test_stop_code_follows_the_result(self):
        code = task_advance._same_failure_code
        self.assertEqual(code({'outside_read_files': [w.SAME_PATH]}), READ_STOP)
        self.assertEqual(code({'failing_modules': [w.SAME_MODULE]}), WRITE_STOP)


if __name__ == '__main__':
    unittest.main()

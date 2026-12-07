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
import os
import tempfile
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


class BareNameInOtherTestDirectoryTests(unittest.TestCase):
    """A bare failing module name is matched to the Task's own listed files.

    The failure log names the module by bare name only. A Task whose test file
    lives outside the two fixed test directories (here tools/treeguard/tests)
    has that file judged as the module's file, so neither stop fires on its own
    write file, and no stop names a fixed-directory path the D6 does not hold.
    """

    MODULE = 'test_scope_gate_sample'
    TREEGUARD_PATH = f'tools/treeguard/tests/{MODULE}.py'
    OTHER_DIR_PATH = f'tools/other/tests/{MODULE}.py'
    LLMTOOL_PATH = f'tools/llmtool/tests/{MODULE}.py'
    SCRIPTS_PATH = f'scripts/{MODULE}.py'
    SOURCE_PATH = 'tools/llmtool/llmtool/repair_policy.py'
    HEAD = 'a' * 40
    PREV_HEAD = 'b' * 40
    ANSWERED = 'c' * 64
    PR = 7

    def _record(self, write_paths, read_paths):
        return {'developer': {'write_paths': list(write_paths),
                              'read_paths': list(read_paths)}}

    def _related(self):
        return {'repair_claims': [{
            'pr': self.PR, 'state': 'DISPATCHED', 'comment_id': None,
            'family': 'repair-ec2', 'head_sha': self.PREV_HEAD,
            'packet_sha256': self.ANSWERED}]}

    def _gate(self, record, current=None, previous=None, d6_root=None):
        current = [self.MODULE] if current is None else current
        previous = list(current) if previous is None else previous
        seen = []

        def previous_failures(previous_head):
            seen.append(previous_head)
            yield (self.ANSWERED, previous)

        result = task_advance._same_out_of_write_failure(
            record, self._related(), self.PR, self.HEAD, current,
            previous_failures, d6_root)
        self.assertIn(seen, ([], [self.PREV_HEAD]))
        return result

    def _d6_with(self, *paths):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        for path in paths:
            full = os.path.join(root.name, *path.split('/'))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, 'w', encoding='utf-8') as handle:
                handle.write('# synthetic test module\n')
        return root.name

    def test_write_file_in_other_test_directory_gets_no_stop(self):
        # The same failure set repeats after a counted repair; the test file is
        # the Task's own write file, so the next counted repair is opened (no
        # stop), exactly as for a write file in tools/llmtool/tests.
        d6_root = self._d6_with(self.TREEGUARD_PATH)
        for write_paths in ([self.TREEGUARD_PATH], [self.LLMTOOL_PATH]):
            with self.subTest(write_paths=write_paths):
                record = self._record(write_paths, READ_OUTSIDE)
                self.assertIsNone(self._gate(record))
                self.assertIsNone(self._gate(record, d6_root=d6_root))
                self.assertIsNone(task_advance._outside_write_stems(record, [self.MODULE]))
                self.assertIsNone(task_advance._outside_read_stems(record, [self.MODULE]))

    def test_read_only_file_gives_the_write_stop_not_the_read_stop(self):
        d6_root = self._d6_with(self.TREEGUARD_PATH)
        record = self._record([self.SOURCE_PATH], READ_OUTSIDE + [self.TREEGUARD_PATH])
        self.assertIsNone(task_advance._outside_read_stems(record, [self.MODULE]))
        self.assertEqual(task_advance._outside_write_stems(record, [self.MODULE]),
                         [self.MODULE])
        for root in (None, d6_root):
            with self.subTest(d6_root=root):
                result = self._gate(record, d6_root=root)
                self.assertIsNotNone(result)
                self.assertEqual(task_advance._same_failure_code(result), WRITE_STOP)
                self.assertNotIn('outside_read_files', result)
                self.assertEqual(result['failing_modules'], [self.MODULE])
                self.assertEqual(result['previous_head'], self.PREV_HEAD)
                # The stop names the module, never a fixed-directory path that
                # the D6 does not hold.
                self.assertNotIn(self.LLMTOOL_PATH, result['message'])
                self.assertNotIn(self.SCRIPTS_PATH, result['message'])
                self.assertIn('write', result['next_step'])
                # The stop names the real path of the Task's read-only file.
                self.assertIn(self.TREEGUARD_PATH, result['message'])
                self.assertIn(self.MODULE, result['message'])

    def test_write_stop_never_names_a_listed_file_the_d6_shows_absent(self):
        record = self._record([self.SOURCE_PATH], READ_OUTSIDE + [self.TREEGUARD_PATH])
        d6_root = self._d6_with(self.SOURCE_PATH)
        result = self._gate(record, d6_root=d6_root)
        self.assertEqual(task_advance._same_failure_code(result), WRITE_STOP)
        self.assertNotIn(self.TREEGUARD_PATH, result['message'])
        self.assertNotIn(self.LLMTOOL_PATH, result['message'])
        self.assertNotIn(self.SCRIPTS_PATH, result['message'])
        self.assertIn(self.MODULE, result['message'])

    def test_write_file_in_a_directory_not_named_tests_gets_no_stop(self):
        # The file name decides, not the directory name: a Task-owned test
        # file under tools/custom/specs is that module's file.
        specs_path = f'tools/custom/specs/{self.MODULE}.py'
        for root in (None, self._d6_with(specs_path)):
            with self.subTest(d6_root=root):
                record = self._record([specs_path], READ_OUTSIDE)
                self.assertIsNone(self._gate(record, d6_root=root))
                self.assertIsNone(task_advance._outside_write_stems(
                    record, [self.MODULE], root))
                self.assertIsNone(task_advance._outside_read_stems(
                    record, [self.MODULE], root))

    def test_read_only_file_in_a_directory_not_named_tests_names_its_path(self):
        specs_path = f'tools/custom/specs/{self.MODULE}.py'
        record = self._record([self.SOURCE_PATH], READ_OUTSIDE + [specs_path])
        self.assertIsNone(task_advance._outside_read_stems(record, [self.MODULE]))
        result = self._gate(record)
        self.assertEqual(task_advance._same_failure_code(result), WRITE_STOP)
        self.assertNotIn('outside_read_files', result)
        self.assertIn(specs_path, result['message'])
        self.assertNotIn(self.LLMTOOL_PATH, result['message'])
        self.assertNotIn(self.SCRIPTS_PATH, result['message'])

    def test_two_listed_files_outside_test_directories_are_doubt_so_no_stop(self):
        first = f'tools/custom/specs/{self.MODULE}.py'
        second = f'tools/other/specs/{self.MODULE}.py'
        d6_root = self._d6_with(first, second)
        cases = (
            ([first], READ_OUTSIDE + [second]),
            ([self.SOURCE_PATH], READ_OUTSIDE + [first, second]),
        )
        for write_paths, read_paths in cases:
            with self.subTest(write_paths=write_paths, read_paths=read_paths):
                record = self._record(write_paths, read_paths)
                self.assertIsNone(task_advance._outside_write_stems(record, [self.MODULE]))
                self.assertIsNone(task_advance._outside_read_stems(record, [self.MODULE]))
                self.assertIsNone(self._gate(record))
                self.assertIsNone(self._gate(record, d6_root=d6_root))

    def test_read_only_file_in_fixed_directory_keeps_the_write_stop(self):
        # The same judgement as before this change for a file in tools/llmtool/tests.
        record = self._record([self.SOURCE_PATH], READ_OUTSIDE + [self.LLMTOOL_PATH])
        result = self._gate(record)
        self.assertEqual(task_advance._same_failure_code(result), WRITE_STOP)
        self.assertNotIn('outside_read_files', result)
        self.assertEqual(result['failing_modules'], [self.MODULE])

    def test_unlisted_bare_name_keeps_the_read_stop_and_files(self):
        # A bare name that matches no listed file and no existing file keeps
        # the earlier behaviour: the read stop names every fixed directory.
        record = self._record([self.SOURCE_PATH], READ_OUTSIDE)
        for root in (None, self._d6_with(self.SOURCE_PATH)):
            with self.subTest(d6_root=root):
                result = self._gate(record, d6_root=root)
                self.assertEqual(task_advance._same_failure_code(result), READ_STOP)
                self.assertEqual(result['outside_read_files'],
                                 sorted([self.LLMTOOL_PATH, self.SCRIPTS_PATH]))
                self.assertEqual(result['failing_modules'], [self.MODULE])

    def test_unlisted_bare_name_with_one_existing_file_names_that_file(self):
        record = self._record([self.SOURCE_PATH], READ_OUTSIDE)
        d6_root = self._d6_with(self.LLMTOOL_PATH)
        result = self._gate(record, d6_root=d6_root)
        self.assertEqual(task_advance._same_failure_code(result), READ_STOP)
        self.assertEqual(result['outside_read_files'], [self.LLMTOOL_PATH])

    def test_two_listed_files_of_that_name_are_doubt_so_no_stop(self):
        d6_root = self._d6_with(self.TREEGUARD_PATH, self.OTHER_DIR_PATH)
        cases = (
            # One in write, one in read.
            ([self.TREEGUARD_PATH], READ_OUTSIDE + [self.OTHER_DIR_PATH]),
            # Both in read, neither in write.
            ([self.SOURCE_PATH], READ_OUTSIDE + [self.TREEGUARD_PATH, self.OTHER_DIR_PATH]),
            # One outside the fixed directories in write, one inside in read.
            ([self.TREEGUARD_PATH], READ_OUTSIDE + [self.LLMTOOL_PATH]),
        )
        for write_paths, read_paths in cases:
            with self.subTest(write_paths=write_paths, read_paths=read_paths):
                record = self._record(write_paths, read_paths)
                self.assertIsNone(task_advance._outside_write_stems(record, [self.MODULE]))
                self.assertIsNone(task_advance._outside_read_stems(record, [self.MODULE]))
                self.assertIsNone(self._gate(record))
                self.assertIsNone(self._gate(record, d6_root=d6_root))

    def test_source_package_file_and_other_listed_file_are_doubt_so_no_stop(self):
        # A same-named file in the llmtool source package alone is a different
        # file (#3319), but when the Task lists it beside another file of that
        # name, which one the bare name means is unknown, so no stop.
        source_named = f'tools/llmtool/llmtool/{self.MODULE}.py'
        cases = (
            ([self.SOURCE_PATH, source_named], READ_OUTSIDE + [self.TREEGUARD_PATH]),
            ([self.SOURCE_PATH, self.TREEGUARD_PATH], READ_OUTSIDE + [source_named]),
        )
        for write_paths, read_paths in cases:
            listed = [path for path in write_paths + read_paths
                      if path.endswith(f'/{self.MODULE}.py')]
            d6_root = self._d6_with(*listed)
            with self.subTest(write_paths=write_paths, read_paths=read_paths):
                record = self._record(write_paths, read_paths)
                self.assertIsNone(task_advance._outside_write_stems(record, [self.MODULE]))
                self.assertIsNone(task_advance._outside_read_stems(record, [self.MODULE]))
                self.assertIsNone(self._gate(record))
                self.assertIsNone(self._gate(record, d6_root=d6_root))
        # A read file in tools/llmtool/tests beside the source-package write
        # file: without a D6 it is doubt, so no stop; when the D6 shows the
        # tools/llmtool/tests file, the bare name is that file, as before.
        record = self._record([self.SOURCE_PATH, source_named],
                              READ_OUTSIDE + [self.LLMTOOL_PATH])
        self.assertIsNone(task_advance._outside_write_stems(record, [self.MODULE]))
        self.assertIsNone(self._gate(record))
        result = self._gate(record, d6_root=self._d6_with(source_named, self.LLMTOOL_PATH))
        self.assertEqual(task_advance._same_failure_code(result), WRITE_STOP)
        # The single source-package file keeps the earlier judgement.
        record = self._record([self.SOURCE_PATH, source_named], READ_OUTSIDE)
        self.assertEqual(task_advance._outside_write_stems(record, [self.MODULE]),
                         [self.MODULE])

    def test_known_path_is_still_judged_by_its_full_path(self):
        # A failure that names its full path in another directory is a
        # different file from the Task's same-named write file, as before.
        record = self._record([self.TREEGUARD_PATH], READ_OUTSIDE)
        result = self._gate(record, current=[self.LLMTOOL_PATH])
        self.assertEqual(task_advance._same_failure_code(result), READ_STOP)
        self.assertEqual(result['outside_read_files'], [self.LLMTOOL_PATH])

    def test_bare_name_the_d6_shows_in_a_fixed_directory_is_that_file(self):
        # The D6 holds the module only in tools/llmtool/tests, so the bare name
        # is that file, as before: the Task's same-named write file in another
        # directory (absent from the D6) does not take it into scope.
        record = self._record([self.TREEGUARD_PATH], READ_OUTSIDE)
        d6_root = self._d6_with(self.LLMTOOL_PATH)
        self.assertEqual(task_advance._outside_write_stems(
            record, [self.MODULE], d6_root), [self.MODULE])
        result = self._gate(record, d6_root=d6_root)
        self.assertEqual(task_advance._same_failure_code(result), READ_STOP)
        self.assertEqual(result['outside_read_files'], [self.LLMTOOL_PATH])
        # Without the D6 the listed write file decides, so no stop.
        self.assertIsNone(self._gate(record))

    def test_bare_name_in_both_d6_files_is_doubt_so_no_stop(self):
        # The D6 holds the module in tools/llmtool/tests and the Task's own
        # write file of that name exists too: which one failed is unknown.
        record = self._record([self.TREEGUARD_PATH], READ_OUTSIDE)
        d6_root = self._d6_with(self.LLMTOOL_PATH, self.TREEGUARD_PATH)
        self.assertIsNone(task_advance._outside_write_stems(
            record, [self.MODULE], d6_root))
        self.assertIsNone(task_advance._outside_read_stems(
            record, [self.MODULE], d6_root))
        self.assertIsNone(self._gate(record, d6_root=d6_root))

    def test_same_named_file_outside_any_test_directory_is_a_different_file(self):
        # As in #3319: tools/llmtool/llmtool/<module>.py shares only the file
        # name with the failing test module, so it does not take it into scope.
        source_named = f'tools/llmtool/llmtool/{self.MODULE}.py'
        record = self._record([self.SOURCE_PATH, source_named], READ_OUTSIDE)
        self.assertEqual(task_advance._listed_module_files(self.MODULE, [source_named]), [])
        self.assertEqual(task_advance._outside_write_stems(record, [self.MODULE]),
                         [self.MODULE])
        # Without a D6 the read stop names every fixed directory, as before.
        result = self._gate(record)
        self.assertEqual(task_advance._same_failure_code(result), READ_STOP)
        self.assertEqual(result['outside_read_files'],
                         sorted([self.LLMTOOL_PATH, self.SCRIPTS_PATH]))

    def test_stop_never_names_absent_files_when_the_task_lists_that_name(self):
        # The D6 holds neither fixed-directory candidate and the Task lists a
        # file of the module's name: the read stop would name absent files, so
        # the read side is doubt and the write stop (naming no path) is given.
        source_named = f'tools/llmtool/llmtool/{self.MODULE}.py'
        record = self._record([self.SOURCE_PATH], READ_OUTSIDE + [source_named])
        d6_root = self._d6_with(source_named)
        self.assertIsNone(task_advance._outside_read_stems(record, [self.MODULE], d6_root))
        result = self._gate(record, d6_root=d6_root)
        self.assertEqual(task_advance._same_failure_code(result), WRITE_STOP)
        self.assertNotIn('outside_read_files', result)
        self.assertNotIn(self.LLMTOOL_PATH, result['message'])
        self.assertNotIn(self.SCRIPTS_PATH, result['message'])
        # When the D6 does hold the fixed-directory file, the read stop names it.
        d6_with_test = self._d6_with(source_named, self.LLMTOOL_PATH)
        result = self._gate(record, d6_root=d6_with_test)
        self.assertEqual(task_advance._same_failure_code(result), READ_STOP)
        self.assertEqual(result['outside_read_files'], [self.LLMTOOL_PATH])

    def test_changed_set_still_gives_no_stop(self):
        record = self._record([self.SOURCE_PATH], READ_OUTSIDE + [self.TREEGUARD_PATH])
        self.assertIsNone(self._gate(record, previous=['test_scope_gate_other']))

    def test_module_in_write_without_listed_paths_is_unchanged(self):
        in_write = task_advance._module_in_write
        self.assertFalse(in_write(self.MODULE, [self.TREEGUARD_PATH]))
        self.assertTrue(in_write(self.MODULE, [self.TREEGUARD_PATH], [self.TREEGUARD_PATH]))
        self.assertFalse(in_write(self.MODULE, [self.SOURCE_PATH],
                                  [self.SOURCE_PATH, self.TREEGUARD_PATH]))
        self.assertTrue(in_write(self.MODULE, [self.SOURCE_PATH],
                                 [self.TREEGUARD_PATH, self.OTHER_DIR_PATH]))
        # Globs and directories in the listed files never stand for the module.
        self.assertEqual(task_advance._listed_module_files(
            self.MODULE, ['tools/treeguard/tests/', 'tools/*/tests/x.py']), [])


if __name__ == '__main__':
    unittest.main()

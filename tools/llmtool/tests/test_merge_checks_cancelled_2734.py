"""#2734: a cancelled run is excused by a newer success or skipped run of the same check.

A cancelled check with an unfilled matrix name is excused by one newer green suite.
"""

import unittest

from llmtool import task_advance


HEAD = 'a' * 40
MAIN_SHA = 'e' * 40
LINUX = 'check (Linux 3.14)'
MACOS = 'check (macOS 3.13)'
CODE_FILES = ['tools/llmtool/llmtool/module.py']


def run(name, conclusion='success', status='completed', head=HEAD):
    return {'name': name, 'head_sha': head, 'status': status, 'conclusion': conclusion}


def fake_github(paths, runs):
    """Return an in-memory github_get; ids follow the list order like the fixtures."""
    def github_get(path):
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            numbered = [dict(item, id=index + 1) for index, item in enumerate(runs)]
            return {'total_count': len(numbered), 'check_runs': numbered}
        if path == 'pulls/17/files?per_page=100':
            return [{'filename': item} for item in paths]
        if path == 'pulls/17':
            return open_pr()
        if path == 'branches/main':
            return {'commit': {'sha': MAIN_SHA}}
        if path == f'compare/{MAIN_SHA}...{HEAD}':
            return {'status': 'ahead'}
        if path.endswith('/comments?per_page=100'):
            return []
        raise AssertionError(f'unexpected read: {path}')

    return github_get


def open_pr():
    return {'number': 17, 'head': {'sha': HEAD}, 'state': 'open', 'merged': False,
            'mergeable': True, 'labels': [{'name': 'mac-ci'}]}


def merge_checks(paths, runs):
    return task_advance._merge_checks({}, 17, HEAD, open_pr(),
                                      fake_github(paths, runs))


class CancelledSupersededByNewerSkippedTests(unittest.TestCase):
    def test_cancelled_shards_with_newer_skipped_shards_are_green(self):
        runs = [run('shards (1)', 'cancelled'), run('shards (2)', 'cancelled'),
                run('shards (1)', 'skipped'), run('shards (2)', 'skipped'),
                run(LINUX), run(MACOS)]
        self.assertIsNone(merge_checks(CODE_FILES, runs))

    def test_failure_with_newer_skipped_run_stays_not_green(self):
        runs = [run('shards', 'failure'), run('shards', 'skipped'),
                run(LINUX), run(MACOS)]
        self.assertEqual(merge_checks(CODE_FILES, runs), 'MERGE_CHECKS_NOT_GREEN')

    def test_cancelled_required_linux_with_newer_skipped_is_required_check_skipped(self):
        runs = [run(LINUX, 'cancelled'), run(LINUX, 'skipped'), run(MACOS)]
        self.assertEqual(merge_checks(CODE_FILES, runs),
                         'MERGE_REQUIRED_CHECK_SKIPPED')

    def test_cancelled_run_with_older_skipped_run_stays_not_green(self):
        runs = [run('shards', 'skipped'), run('shards', 'cancelled'),
                run(LINUX), run(MACOS)]
        self.assertEqual(merge_checks(CODE_FILES, runs), 'MERGE_CHECKS_NOT_GREEN')


UNFILLED = 'shards (${{ matrix.shard }}/3)'


def suite_run(suite, name, conclusion='success', status='completed'):
    return dict(run(name, conclusion, status), check_suite={'id': suite})


def shards(suite, *conclusions):
    return [suite_run(suite, f'shards ({index}/3)', conclusion)
            for index, conclusion in enumerate(conclusions, 1)]


class CancelledUnfilledMatrixNameTests(unittest.TestCase):
    GREEN = ('success',) * 3

    def assert_refused(self, runs):
        self.assertEqual(merge_checks(CODE_FILES, runs), 'MERGE_CHECKS_NOT_GREEN')

    def head(self, *, first=None, newer=None, macos_suite=20):
        """The PR 4899 shape: suite 10 cancelled early, suite 20 ran in full."""
        return [suite_run(10, UNFILLED, 'cancelled') if first is None else first,
                suite_run(15, LINUX),
                *(shards(20, *self.GREEN) if newer is None else newer),
                suite_run(macos_suite, MACOS)]

    def test_pr_4899_newer_green_suite_excuses_the_unfilled_name(self):
        self.assertIsNone(merge_checks(CODE_FILES, self.head()))

    def test_name_with_two_expressions_is_compared(self):
        first = suite_run(10, 'linux shard ${{ matrix.shard }}/3 (${{ matrix.python }})',
                          'cancelled')
        newer = [suite_run(20, 'linux shard 1/3 (3.14)')]
        self.assertIsNone(merge_checks(CODE_FILES, self.head(first=first, newer=newer)))

    def test_other_conclusion_or_full_name_stays_refused(self):
        for name, conclusion in ((UNFILLED, 'failure'), (UNFILLED, 'timed_out'),
                                 ('shards (4/3)', 'cancelled')):
            with self.subTest(name=name, conclusion=conclusion):
                self.assert_refused(self.head(first=suite_run(10, name, conclusion)))

    def test_older_or_same_suite_stays_refused(self):
        for suite in (20, 30):
            with self.subTest(suite=suite):
                self.assert_refused(self.head(first=suite_run(suite, UNFILLED, 'cancelled')))

    def test_fitting_check_that_is_not_a_success_stays_refused(self):
        # The skipped check is no refusal by itself: only the new rule sees it.
        self.assert_refused(self.head(newer=shards(20, 'success', 'success', 'skipped')))
        self.assert_refused(self.head(newer=shards(20, 'success', 'success', 'failure')))
        self.assert_refused(self.head(newer=[
            *shards(20, 'success', 'success'),
            suite_run(20, 'shards (3/3)', None, 'in_progress')]))

    def test_no_filled_name_that_fits_stays_refused(self):
        for newer in ([], [suite_run(20, 'shards (1/4)')], [suite_run(20, 'shards (/3)')],
                      [suite_run(20, 'shards (${{ matrix.part }}/3)')]):
            with self.subTest(newer=newer):
                self.assert_refused(self.head(newer=newer))

    def test_two_suites_put_together_stay_refused(self):
        # Suite 20 has the green matrix, suite 30 the required check.
        self.assert_refused(self.head(macos_suite=30))

    def test_suite_not_given_stays_refused(self):
        self.assert_refused(self.head(first=run(UNFILLED, 'cancelled')))
        self.assert_refused(self.head(newer=[*shards(20, 'success', 'success'),
                                             run('shards (3/3)')]))

    def test_name_that_cannot_be_compared_stays_refused(self):
        for name in ('${{ matrix.name }}', 'shards (${{ matrix.shard'):
            with self.subTest(name=name):
                self.assert_refused(self.head(first=suite_run(10, name, 'cancelled')))

    def test_required_check_is_still_judged(self):
        runs = [item for item in self.head() if item['name'] != LINUX]
        self.assertEqual(merge_checks(CODE_FILES, runs), 'MERGE_REQUIRED_CHECK_MISSING')


if __name__ == '__main__':
    unittest.main()

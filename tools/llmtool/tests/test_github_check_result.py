"""A13.2 GitHub exact-head check result selection tests (#2793).

Every listing here is synthetic.  The tests exercise a pure function and use
no network, file, Git, ``gh`` or credential access.
"""

import unittest

from llmtool import github_check_result as g

HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
CHECK = 'synthetic unit tests'
APP = 4242
OTHER_APP = 2424


def _run(run_id, **changes):
    values = {
        'name': CHECK,
        'head_sha': HEAD,
        'status': 'completed',
        'conclusion': 'success',
        'app_id': APP,
    }
    values.update(changes)
    return {
        'id': run_id,
        'name': values['name'],
        'head_sha': values['head_sha'],
        'status': values['status'],
        'conclusion': values['conclusion'],
        'app': {'id': values['app_id']},
    }


def _listing(*runs, total=None):
    items = list(runs)
    return {
        'total_count': len(items) if total is None else total,
        'check_runs': items,
    }


def _result(listing):
    return g.check_result(listing, CHECK, HEAD, APP)


class MappingTest(unittest.TestCase):
    def test_success_is_pass(self):
        result = _result(_listing(_run(7)))
        self.assertEqual(result, g.CheckResult(g.CHECK_RESULT_PASS, 7))
        self.assertEqual((result.status, result.run_id), ('PASS', 7))

    def test_failure_and_timed_out_are_fail(self):
        for conclusion in ('failure', 'timed_out'):
            with self.subTest(conclusion=conclusion):
                result = _result(_listing(_run(8, conclusion=conclusion)))
                self.assertEqual((result.status, result.run_id), ('FAIL', 8))

    def test_unfinished_statuses_are_pending(self):
        # waiting/requested cover runs held on an environment approval or a
        # concurrency group; PENDING is never a pass, so the caller stays
        # fail-closed until the run completes.
        for status in ('queued', 'in_progress', 'waiting', 'requested', 'pending'):
            with self.subTest(status=status):
                result = _result(_listing(_run(9, status=status, conclusion=None)))
                self.assertEqual((result.status, result.run_id), ('PENDING', 9))

    def test_other_conclusions_are_not_run(self):
        for conclusion in ('skipped', 'neutral', 'cancelled', 'stale', 'action_required'):
            with self.subTest(conclusion=conclusion):
                result = _result(_listing(_run(10, conclusion=conclusion)))
                self.assertEqual((result.status, result.run_id), ('NOT_RUN', 10))

    def test_no_matching_run_is_not_run_without_an_id(self):
        self.assertEqual(_result(_listing()), g.CheckResult(g.CHECK_RESULT_NOT_RUN, None))


class SelectionTest(unittest.TestCase):
    def test_run_from_another_app_is_ignored(self):
        listing = _listing(
            _run(1, conclusion='success'),
            _run(2, app_id=OTHER_APP, conclusion='failure'),
        )
        self.assertEqual(_result(listing), g.CheckResult(g.CHECK_RESULT_PASS, 1))

    def test_run_from_another_head_is_ignored(self):
        listing = _listing(
            _run(1, conclusion='success'),
            _run(2, head_sha=OTHER_HEAD, conclusion='failure'),
        )
        self.assertEqual(_result(listing), g.CheckResult(g.CHECK_RESULT_PASS, 1))

    def test_only_another_app_matches_nothing(self):
        listing = _listing(_run(1, app_id=OTHER_APP))
        self.assertEqual(_result(listing), g.CheckResult(g.CHECK_RESULT_NOT_RUN, None))

    def test_only_another_head_matches_nothing(self):
        listing = _listing(_run(1, head_sha=OTHER_HEAD))
        self.assertEqual(_result(listing), g.CheckResult(g.CHECK_RESULT_NOT_RUN, None))

    def test_a_similar_check_name_is_not_the_configured_check(self):
        listing = _listing(_run(1, name=CHECK + ' extra', conclusion='failure'))
        self.assertEqual(_result(listing), g.CheckResult(g.CHECK_RESULT_NOT_RUN, None))

    def test_newest_matching_run_decides(self):
        cases = (
            (('success', 'failure'), g.CHECK_RESULT_FAIL),
            (('failure', 'success'), g.CHECK_RESULT_PASS),
            (('success', 'skipped'), g.CHECK_RESULT_NOT_RUN),
        )
        for conclusions, expected in cases:
            with self.subTest(conclusions=conclusions):
                listing = _listing(
                    _run(1, conclusion=conclusions[0]),
                    _run(2, conclusion=conclusions[1]),
                )
                self.assertEqual(_result(listing).status, expected)

    def test_a_newer_pending_run_decides_over_an_older_success(self):
        listing = _listing(
            _run(1, conclusion='success'),
            _run(2, status='queued', conclusion=None),
        )
        self.assertEqual(_result(listing), g.CheckResult(g.CHECK_RESULT_PENDING, 2))

    def test_run_ids_order_newest_even_when_the_listing_does_not(self):
        listing = _listing(
            _run(30, conclusion='failure'),
            _run(10, conclusion='success'),
        )
        self.assertEqual(_result(listing), g.CheckResult(g.CHECK_RESULT_FAIL, 30))


class RefusalTest(unittest.TestCase):
    def assertRefusal(self, listing, code, *args):
        with self.assertRaises(g.GithubCheckResultError) as raised:
            g.check_result(listing, *args)
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(str(raised.exception), code)

    def test_incomplete_listing_refuses_in_both_directions(self):
        for listing in (_listing(_run(1), total=0), _listing(total=1)):
            with self.subTest(total_count=listing['total_count']):
                self.assertRefusal(listing, g.GITHUB_CHECK_RESULT_INCOMPLETE,
                                   CHECK, HEAD, APP)

    def test_malformed_listing_envelopes_refuse(self):
        values = (
            None,
            [],
            {},
            {'total_count': 0},
            {'total_count': 0, 'check_runs': {}},
            {'total_count': '0', 'check_runs': []},
            {'total_count': True, 'check_runs': []},
            {'total_count': -1, 'check_runs': []},
        )
        for value in values:
            with self.subTest(value=value):
                self.assertRefusal(value, g.GITHUB_CHECK_RESULT_INVALID,
                                   CHECK, HEAD, APP)

    def test_malformed_check_run_items_refuse(self):
        good = _run(1)
        values = (
            [None],
            [{}],
            [{key: value for key, value in good.items() if key != 'id'}],
            [dict(good, id=0)],
            [dict(good, id=True)],
            [dict(good, id='1')],
            [dict(good, name='')],
            [dict(good, name=None)],
            [dict(good, head_sha=None)],
            [dict(good, status=None)],
            [dict(good, status='mystery-status')],
            [dict(good, app=None)],
            [dict(good, app={})],
            [dict(good, app={'id': '4242'})],
            [{key: value for key, value in good.items() if key != 'conclusion'}],
            [dict(good, conclusion=None)],
            [dict(good, conclusion='mystery-conclusion')],
        )
        for runs in values:
            with self.subTest(runs=runs):
                listing = {'total_count': len(runs), 'check_runs': runs}
                self.assertRefusal(listing, g.GITHUB_CHECK_RESULT_INVALID,
                                   CHECK, HEAD, APP)

    def test_unknown_status_strings_refuse(self):
        for status in ('waiting-for-deploy', 'completed-again', 'running', 'mystery-status'):
            with self.subTest(status=status):
                self.assertRefusal(_listing(_run(1, status=status, conclusion=None)),
                                   g.GITHUB_CHECK_RESULT_INVALID,
                                   CHECK, HEAD, APP)

    def test_non_string_status_refuses(self):
        for status in (1, 1.0, ['completed'], {'status': 'completed'}):
            with self.subTest(status=status):
                self.assertRefusal(_listing(_run(1, status=status)),
                                   g.GITHUB_CHECK_RESULT_INVALID,
                                   CHECK, HEAD, APP)

    def test_duplicate_newest_run_ids_refuse(self):
        listing = _listing(_run(5), _run(5, conclusion='failure'))
        self.assertRefusal(listing, g.GITHUB_CHECK_RESULT_INVALID, CHECK, HEAD, APP)

    def test_malformed_parameters_refuse(self):
        listing = _listing(_run(1))
        cases = (
            ('', HEAD, APP),
            ('   ', HEAD, APP),
            (None, HEAD, APP),
            (CHECK, 'a' * 39, APP),
            (CHECK, 'A' * 40, APP),
            (CHECK, None, APP),
            (CHECK, HEAD, 0),
            (CHECK, HEAD, True),
            (CHECK, HEAD, '4242'),
        )
        for args in cases:
            with self.subTest(args=args):
                self.assertRefusal(listing, g.GITHUB_CHECK_RESULT_INVALID, *args)

    def test_refusal_never_shows_an_input_value(self):
        listing = _listing({'name': 'sensitive-check-value'})
        with self.assertRaises(g.GithubCheckResultError) as raised:
            g.check_result(listing, CHECK, HEAD, APP)
        self.assertEqual(raised.exception.code, g.GITHUB_CHECK_RESULT_INVALID)
        self.assertNotIn('sensitive-check-value', str(raised.exception))


if __name__ == '__main__':
    unittest.main()

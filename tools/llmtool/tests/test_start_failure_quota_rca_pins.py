"""#3376: pin quota_stop_no_change and local_rca_entries.

Every record, report and ID below is synthetic. The tests read no Task, D6 or
provider and change no production code.
"""

import hashlib
import unittest

from llmtool import start_failure

SOURCE = 'a' * 40
HEAD = 'c' * 40
EARLIER_HEAD = 'd' * 40
SESSION = 'synthetic-session-0001'
REPORT = 'Synthetic RCA: the synthetic configuration value was read in the wrong order.'


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def quota_developer(**overrides):
    """A complete #2367 no-change quota-stop developer record."""
    developer = {
        'state': 'BLOCKED',
        'provider_profile': 'claude',
        'error_code': 'CLAUDE_QUOTA_EXHAUSTED',
        'source_sha': SOURCE,
        'progress': {
            'state': 'QUOTA_EXHAUSTED',
            'head_sha': SOURCE,
            'changed_files': [],
            'unfinished_checks': ['synthetic-check'],
            'session_id': SESSION,
        },
        'execution': {'status': 'BLOCKED', 'native_session_id': None},
    }
    developer.update(overrides)
    return developer


class QuotaStopNoChangeTests(unittest.TestCase):
    """#2367: only the complete, consistent no-change shape is proof."""

    def assertQuota(self, developer, expected):
        self.assertIs(start_failure.quota_stop_no_change(developer), expected)

    def test_complete_shape_is_true_for_both_routes(self):
        self.assertQuota(quota_developer(), True)
        self.assertQuota(quota_developer(provider_profile='agy',
                                         error_code='AGY_QUOTA_EXHAUSTED'), True)
        execution = {'status': 'BLOCKED', 'native_session_id': SESSION}
        self.assertQuota(quota_developer(execution=execution), True)
        progress = dict(quota_developer()['progress'], unfinished_checks=[])
        self.assertQuota(quota_developer(progress=progress), True)

    def test_non_dict_developer_is_false(self):
        for value in (None, [], 'a record', 7, object()):
            with self.subTest(developer=value):
                self.assertQuota(value, False)

    def test_unreadable_developer_is_false(self):
        class Unreadable(dict):
            def get(self, key, default=None):
                raise RuntimeError('synthetic unreadable record')

        self.assertQuota(Unreadable(), False)

    def test_missing_partial_or_non_dict_progress_is_false(self):
        developer = quota_developer()
        del developer['progress']
        self.assertQuota(developer, False)
        for value in (None, [], 'progress', ('state',)):
            with self.subTest(progress=value):
                self.assertQuota(quota_developer(progress=value), False)
        self.assertQuota(quota_developer(progress={'state': 'QUOTA_EXHAUSTED'}), False)
        for field in sorted(start_failure.QUOTA_PROGRESS_FIELDS):
            progress = dict(quota_developer()['progress'])
            del progress[field]
            with self.subTest(missing=field):
                self.assertQuota(quota_developer(progress=progress), False)
        progress = dict(quota_developer()['progress'], extra='synthetic')
        self.assertQuota(quota_developer(progress=progress), False)

    def test_state_profile_and_error_code_must_agree(self):
        for state in ('DONE', 'DEVELOPER_RESPONDED', None):
            with self.subTest(state=state):
                self.assertQuota(quota_developer(state=state), False)
        developer = quota_developer()
        del developer['provider_profile']
        self.assertQuota(developer, False)
        for field in ('state', 'error_code'):
            developer = quota_developer()
            del developer[field]
            with self.subTest(missing=field):
                self.assertQuota(developer, False)
        for profile in (None, 7, 'other-route'):
            with self.subTest(profile=profile):
                self.assertQuota(quota_developer(provider_profile=profile), False)
        for code in (None, 'AGY_QUOTA_EXHAUSTED', 'CLAUDE_STATUS_FAILED'):
            with self.subTest(code=code):
                self.assertQuota(quota_developer(error_code=code), False)
        self.assertQuota(quota_developer(provider_profile='agy',
                                         error_code='CLAUDE_QUOTA_EXHAUSTED'), False)
        for progress_state in ('DONE', 'QUOTA_UNKNOWN', None):
            progress = dict(quota_developer()['progress'], state=progress_state)
            with self.subTest(progress_state=progress_state):
                self.assertQuota(quota_developer(progress=progress), False)

    def test_source_and_head_must_be_the_same_40_hex_sha(self):
        for source in (None, 7, 'a' * 39, 'a' * 41, 'A' * 40, 'g' * 40):
            with self.subTest(source=source):
                self.assertQuota(quota_developer(source_sha=source), False)
        developer = quota_developer()
        del developer['source_sha']
        self.assertQuota(developer, False)
        for head in (EARLIER_HEAD, None, 'a' * 39):
            progress = dict(quota_developer()['progress'], head_sha=head)
            with self.subTest(head=head):
                self.assertQuota(quota_developer(progress=progress), False)

    def test_changed_files_and_unfinished_checks_shapes(self):
        for changed_files in (['synthetic.py'], 'none', None, ('synthetic.py',)):
            progress = dict(quota_developer()['progress'], changed_files=changed_files)
            with self.subTest(changed_files=changed_files):
                self.assertQuota(quota_developer(progress=progress), False)
        for checks in ('synthetic-check', None, [1], [None], ['ok', 2]):
            progress = dict(quota_developer()['progress'], unfinished_checks=checks)
            with self.subTest(checks=checks):
                self.assertQuota(quota_developer(progress=progress), False)

    def test_session_id_must_be_well_formed(self):
        for value in (None, 7, 'short', 'a' * 7, 'a' * 129,
                      'bad session id', 'bad/session'):
            progress = dict(quota_developer()['progress'], session_id=value)
            with self.subTest(session_id=value):
                self.assertQuota(quota_developer(progress=progress), False)
        for value in ('a' * 8, 'a' * 128, 'A_b-9cD0'):
            progress = dict(quota_developer()['progress'], session_id=value)
            with self.subTest(session_id=value):
                self.assertQuota(quota_developer(progress=progress), True)

    def test_execution_must_be_a_blocked_record(self):
        developer = quota_developer()
        del developer['execution']
        self.assertQuota(developer, False)
        for value in (None, 'BLOCKED', [], {}):
            with self.subTest(execution=value):
                self.assertQuota(quota_developer(execution=value), False)
        for status in ('DONE', 'SUCCEEDED', 'RUNNING', None):
            execution = {'status': status, 'native_session_id': None}
            with self.subTest(status=status):
                self.assertQuota(quota_developer(execution=execution), False)
        self.assertQuota(quota_developer(execution={'native_session_id': None}), False)

    def test_native_session_must_match_when_recorded(self):
        execution = {'status': 'BLOCKED', 'native_session_id': SESSION}
        self.assertQuota(quota_developer(execution=execution), True)
        for native in ('synthetic-other-0001', '', 7):
            execution = {'status': 'BLOCKED', 'native_session_id': native}
            with self.subTest(native=native):
                self.assertQuota(quota_developer(execution=execution), False)
        self.assertQuota(quota_developer(execution={'status': 'BLOCKED'}), True)


def high_debug_entry(report=REPORT, **overrides):
    entry = {
        'family': 'pr-41',
        'status': 'RCA_CONFIRMED',
        'examined_sha': HEAD,
        'report': report,
        'report_sha256': digest(report),
        'no_pr': False,
    }
    entry.update(overrides)
    return entry


def repair_claim(report=REPORT, **overrides):
    claim = {
        'pr': 41,
        'family': 'pr-41',
        'head_sha': HEAD,
        'attempt': 2,
        'high_debug_report_sha256': digest(report),
    }
    claim.update(overrides)
    return claim


def root_record(entries, claims=()):
    return {'task_id': SOURCE, 'review_repair_claims': list(claims),
            'high_debug': entries}


def packet(report=REPORT):
    return {'high_debug_report_untrusted_data': report[:6000]}


class LocalRcaEntriesTests(unittest.TestCase):
    """Only a matching local High Debug entry may bind a repair claim."""

    def test_family_matches_the_claim_and_defaults_from_pr(self):
        entry = high_debug_entry()
        root = root_record([entry])
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root), [entry])
        default_claim = repair_claim()
        del default_claim['family']
        self.assertEqual(start_failure.local_rca_entries(
            packet(), default_claim, root), [entry])
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(family='pr-99'), root), [])
        other = high_debug_entry(family='pr-99')
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([other])), [])
        missing = high_debug_entry()
        del missing['family']
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([missing])), [])
        earlier = {'pr': 41, 'attempt': 1, 'head_sha': EARLIER_HEAD}
        bound = high_debug_entry(examined_sha=EARLIER_HEAD)
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([bound], [earlier])), [bound])

    def test_earlier_claims_add_heads_only_before_the_claim_attempt(self):
        entry = high_debug_entry(examined_sha=EARLIER_HEAD)
        claim = repair_claim()
        earlier = {'family': 'pr-41', 'attempt': 1, 'head_sha': EARLIER_HEAD}
        self.assertEqual(start_failure.local_rca_entries(
            packet(), claim, root_record([entry], [earlier])), [entry])
        for attempt in (2, 3):
            blocker = {'family': 'pr-41', 'attempt': attempt,
                       'head_sha': EARLIER_HEAD}
            with self.subTest(attempt=attempt):
                self.assertEqual(start_failure.local_rca_entries(
                    packet(), claim, root_record([entry], [blocker])), [])
        claims = [{'family': 'pr-41', 'attempt': 3, 'head_sha': 'e' * 40},
                  {'family': 'pr-41', 'attempt': 1, 'head_sha': EARLIER_HEAD}]
        self.assertEqual(start_failure.local_rca_entries(
            packet(), claim, root_record([entry], claims)), [])
        other_family = {'family': 'pr-99', 'attempt': 1, 'head_sha': EARLIER_HEAD}
        self.assertEqual(start_failure.local_rca_entries(
            packet(), claim, root_record([entry], [other_family])), [])

    def test_no_pr_entries_are_excluded(self):
        entry = high_debug_entry(no_pr=True)
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([entry])), [])
        absent = high_debug_entry()
        del absent['no_pr']
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([absent])), [absent])

    def test_only_confirmed_status_matches(self):
        for status in ('RCA_UNCONFIRMED', 'RCA_PROPOSED', None):
            entry = high_debug_entry(status=status)
            with self.subTest(status=status):
                self.assertEqual(start_failure.local_rca_entries(
                    packet(), repair_claim(), root_record([entry])), [])
        missing = high_debug_entry()
        del missing['status']
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([missing])), [])

    def test_examined_sha_must_be_a_bound_head(self):
        entry = high_debug_entry(examined_sha=EARLIER_HEAD)
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([entry])), [])
        earlier = {'family': 'pr-41', 'attempt': 1, 'head_sha': EARLIER_HEAD}
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([entry], [earlier])), [entry])
        missing = high_debug_entry()
        del missing['examined_sha']
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([missing])), [])

    def test_report_digest_must_match_the_claim(self):
        entry = high_debug_entry()
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(high_debug_report_sha256='0' * 64),
            root_record([entry])), [])
        wrong = high_debug_entry(report_sha256='0' * 64)
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([wrong])), [])
        missing = high_debug_entry()
        del missing['report_sha256']
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([missing])), [])

    def test_report_excerpt_must_match(self):
        long_report = REPORT + ' Synthetic detail.' * 400
        self.assertGreater(len(long_report), 6000)
        entry = high_debug_entry(report=long_report)
        claim = repair_claim(report=long_report)
        self.assertEqual(start_failure.local_rca_entries(
            packet(long_report), claim, root_record([entry])), [entry])
        for text in (long_report[:5999], long_report[:6000] + 'x'):
            with self.subTest(length=len(text)):
                other = {'high_debug_report_untrusted_data': text}
                self.assertEqual(start_failure.local_rca_entries(
                    other, claim, root_record([entry])), [])
        non_text = high_debug_entry()
        non_text['report'] = None
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record([non_text])), [])

    def test_non_list_high_debug_gives_no_entries(self):
        for value in ('not a list', None, {'family': 'pr-41'}, ('entry',), 7):
            root = {'task_id': SOURCE, 'review_repair_claims': [],
                    'high_debug': value}
            with self.subTest(high_debug=value):
                self.assertEqual(start_failure.local_rca_entries(
                    packet(), repair_claim(), root), [])
        missing = {'task_id': SOURCE, 'review_repair_claims': []}
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), missing), [])
        entry = high_debug_entry()
        self.assertEqual(start_failure.local_rca_entries(
            packet(), repair_claim(), root_record(['not an entry', None, entry])),
            [entry])


if __name__ == '__main__':
    unittest.main()

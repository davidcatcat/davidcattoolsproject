"""#3662: parse stated reset clock time and named time zone from Claude refusals.

Uses made-up refusal sentences only, needs no network, and uses no
credential-shaped values (Owner #763 A).
"""

from __future__ import annotations

import ast
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llmtool import claude_stated_reset as csr  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402


class _NullOffsetTz(tzinfo):
    def utcoffset(self, dt):
        return None

    def dst(self, dt):
        return None

    def tzname(self, dt):
        return 'NULL'


class _BrokenStr:
    def __str__(self):
        raise RuntimeError('boom')


class ClaudeStatedResetTests(unittest.TestCase):
    def test_later_same_day_past_day_exact_time_and_utc_date_difference(self):
        # 2026-12-06 13:00-05:00 in America/New_York (EST) -> 5pm same day.
        observed_before = datetime(2026, 12, 6, 18, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            csr.parse_stated_reset(
                'Usage limit reached; resets 5pm (America/New_York).',
                observed_before,
            ),
            datetime(2026, 12, 6, 22, 0, 0, tzinfo=timezone.utc),
        )

        # 2026-12-06 18:00-05:00 in America/New_York -> 5pm already past -> next day.
        observed_after = datetime(2026, 12, 6, 23, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            csr.parse_stated_reset(
                'Usage limit reached; resets 5pm (America/New_York).',
                observed_after,
            ),
            datetime(2026, 12, 7, 22, 0, 0, tzinfo=timezone.utc),
        )

        # Observation exactly at the stated time -> strictly after -> next day.
        observed_exact = datetime(2026, 12, 6, 22, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            csr.parse_stated_reset(
                'Quota reached. Resets at 5:00 PM (America/New_York).',
                observed_exact,
            ),
            datetime(2026, 12, 7, 22, 0, 0, tzinfo=timezone.utc),
        )

        # UTC date is 2026-12-07, but America/New_York date is 2026-12-06 (21:00-05:00).
        observed_utc_next_day = datetime(2026, 12, 7, 2, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            csr.parse_stated_reset(
                'Limit hit - resets 10pm (America/New_York)',
                observed_utc_next_day,
            ),
            datetime(2026, 12, 7, 3, 0, 0, tzinfo=timezone.utc),
        )

        # UTC date is 2026-12-06, but Asia/Taipei date is 2026-12-07 (04:00+08:00).
        observed_taipei_next_day = datetime(2026, 12, 6, 20, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            csr.parse_stated_reset(
                'Limit hit, resets 05:00 (Asia/Taipei).',
                observed_taipei_next_day,
            ),
            datetime(2026, 12, 6, 21, 0, 0, tzinfo=timezone.utc),
        )

    def test_dst_zone_summer_and_day_boundaries(self):
        # Summer EDT (UTC-4) in America/New_York.
        summer_obs = datetime(2026, 7, 15, 19, 0, 0, tzinfo=timezone.utc)  # 15:00-04:00
        self.assertEqual(
            csr.parse_stated_reset(
                'Quota limit reached. Resets at 5pm (America/New_York).',
                summer_obs,
            ),
            datetime(2026, 7, 15, 21, 0, 0, tzinfo=timezone.utc),
        )

        # Europe/London in BST (UTC+1), crossing from after spring-forward to next day.
        london_after_gap = datetime(2026, 3, 29, 2, 30, 0, tzinfo=timezone.utc)  # 03:30+01:00
        self.assertEqual(
            csr.parse_stated_reset(
                'Quota limit reached, resets 01:30 (Europe/London).',
                london_after_gap,
            ),
            datetime(2026, 3, 30, 0, 30, 0, tzinfo=timezone.utc),
        )

    def test_clock_formats_and_non_utc_aware_observation(self):
        obs_plus8 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        # 12:00+08:00 == 04:00Z; 12am UTC is 2026-12-07 00:00Z.
        self.assertEqual(
            csr.parse_stated_reset('Resets 12am (UTC).', obs_plus8),
            datetime(2026, 12, 7, 0, 0, 0, tzinfo=timezone.utc),
        )
        # 12pm UTC is 2026-12-06 12:00Z.
        self.assertEqual(
            csr.parse_stated_reset('Resets 12pm (UTC).', obs_plus8),
            datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc),
        )
        # Identical repeated statements resolve to the same moment.
        self.assertEqual(
            csr.parse_stated_reset(
                'Resets 14:30 (UTC); note: resets 2:30pm (UTC).',
                obs_plus8,
            ),
            datetime(2026, 12, 6, 14, 30, 0, tzinfo=timezone.utc),
        )

    def test_accepted_unchanged_by_worker_availability_reset_time(self):
        observed = datetime(2026, 12, 6, 18, 0, 0, tzinfo=timezone.utc)
        answer = csr.parse_stated_reset(
            'Usage limit reached; resets 5pm (America/New_York).',
            observed,
        )
        self.assertIsNotNone(answer)
        self.assertIs(type(answer), datetime)
        checked = wa._reset_time(answer, observed)
        self.assertEqual(checked, answer)

    def test_no_guessing_table(self):
        normal_obs = datetime(2026, 12, 6, 18, 0, 0, tzinfo=timezone.utc)
        # 2026-03-08 01:00 EST in America/New_York (spring-forward gap 02:00..02:59).
        spring_obs = datetime(2026, 3, 8, 6, 0, 0, tzinfo=timezone.utc)
        # 2026-11-01 00:30 EDT in America/New_York (fall-back fold 01:00..01:59).
        fall_before_fold = datetime(2026, 11, 1, 4, 30, 0, tzinfo=timezone.utc)
        # 2026-11-01 01:15 EDT (inside fold, first occurrence).
        fall_in_fold = datetime(2026, 11, 1, 5, 15, 0, tzinfo=timezone.utc)

        cases = (
            ('empty_text', '', normal_obs),
            ('no_reset_statement', 'Usage limit reached. Try again later.', normal_obs),
            (
                'differing_statements',
                'Resets 5pm (America/New_York); actually resets 6pm (America/New_York).',
                normal_obs,
            ),
            ('unknown_zone', 'Limit reached, resets 5pm (Mars/Olympus_Mons).', normal_obs),
            ('invalid_24h_hour', 'Limit reached, resets 25:00 (UTC).', normal_obs),
            ('invalid_12h_hour', 'Limit reached, resets 13:00pm (America/New_York).', normal_obs),
            ('invalid_zero_am', 'Limit reached, resets 0am (UTC).', normal_obs),
            ('invalid_minute', 'Limit reached, resets 5:60pm (UTC).', normal_obs),
            ('missing_zone', 'Limit reached, resets 5pm.', normal_obs),
            ('missing_zone_24h', 'Limit reached, resets at 17:00.', normal_obs),
            ('skipped_dst_time', 'Limit reached, resets 2:30am (America/New_York).', spring_obs),
            (
                'ambiguous_dst_time_before_fold',
                'Limit reached, resets 1:30am (America/New_York).',
                fall_before_fold,
            ),
            (
                'ambiguous_dst_time_in_fold',
                'Limit reached, resets 1:30am (America/New_York).',
                fall_in_fold,
            ),
        )
        for label, text, observed in cases:
            with self.subTest(case=label):
                self.assertIsNone(csr.parse_stated_reset(text, observed))

    def test_observation_requires_timezone_and_handles_any_input_without_raising(self):
        naive_obs = datetime(2026, 12, 6, 18, 0, 0)
        self.assertIsNone(
            csr.parse_stated_reset('Resets 5pm (America/New_York).', naive_obs)
        )
        null_tz_obs = datetime(2026, 12, 6, 18, 0, 0, tzinfo=_NullOffsetTz())
        self.assertIsNone(
            csr.parse_stated_reset('Resets 5pm (America/New_York).', null_tz_obs)
        )

        valid_obs = datetime(2026, 12, 6, 18, 0, 0, tzinfo=timezone.utc)
        for bad_text in (None, 123, b'resets 5pm (UTC)', ['resets 5pm (UTC)'], _BrokenStr()):
            with self.subTest(bad_text=type(bad_text).__name__):
                self.assertIsNone(csr.parse_stated_reset(bad_text, valid_obs))

        for bad_obs in (None, '2026-12-06T18:00:00Z', 123, date(2026, 12, 6), _BrokenStr()):
            with self.subTest(bad_obs=type(bad_obs).__name__):
                self.assertIsNone(
                    csr.parse_stated_reset('Resets 5pm (America/New_York).', bad_obs)
                )

    def test_module_is_standalone_stdlib_only(self):
        source_path = ROOT / 'llmtool' / 'claude_stated_reset.py'
        tree = ast.parse(source_path.read_text(encoding='utf-8'))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    self.fail(f'Unexpected relative import in {source_path}')
                if node.module:
                    imported.add(node.module.split('.')[0])
        self.assertEqual(imported, {'__future__', 'datetime', 're', 'zoneinfo'})


if __name__ == '__main__':
    unittest.main()

"""Tests for claude_stated_reset: parsing stated clock-time + zone resets.

Uses only made-up refusal sentences written for these tests, requires no
network, and targets Python 3.9+ standard library zoneinfo.
"""

from __future__ import annotations

import ast
from datetime import date, datetime, time, timezone, tzinfo
from pathlib import Path
import sys
import unittest
from zoneinfo import ZoneInfo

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
        return None


class _FailingOffsetTz(tzinfo):
    def utcoffset(self, dt):
        raise RuntimeError('utcoffset failed')

    def dst(self, dt):
        return None

    def tzname(self, dt):
        return None


class ClaudeStatedResetTests(unittest.TestCase):
    def test_same_day_next_day_exact_match_and_utc_date_difference(self):
        ny = ZoneInfo('America/New_York')
        la = ZoneInfo('America/Los_Angeles')
        tokyo = ZoneInfo('Asia/Tokyo')

        # 1. Stated time later the same day in that zone (winter EST = UTC-5).
        obs_same = datetime(2026, 12, 6, 10, 0, 0, tzinfo=ny)
        expected_same = datetime(2026, 12, 6, 15, 0, 0, tzinfo=ny).astimezone(timezone.utc)
        self.assertEqual(
            csr.parse_stated_reset(
                'Synthetic limit notice: resets 3pm (America/New_York).',
                obs_same,
            ),
            expected_same,
        )

        # 2. Stated time already past that day -> falls on the next day.
        obs_past = datetime(2026, 12, 6, 16, 30, 0, tzinfo=ny)
        expected_next = datetime(2026, 12, 7, 15, 0, 0, tzinfo=ny).astimezone(timezone.utc)
        self.assertEqual(
            csr.parse_stated_reset(
                'Synthetic limit notice: resets at 15:00 (America/New_York).',
                obs_past,
            ),
            expected_next,
        )

        # 3. Observation exactly at the stated time -> strictly after (next day).
        obs_exact = datetime(2026, 12, 6, 15, 0, 0, tzinfo=ny)
        self.assertEqual(
            csr.parse_stated_reset(
                'Synthetic limit notice: resets 3:00 PM (America/New_York).',
                obs_exact,
            ),
            expected_next,
        )

        # 4a. UTC date (Dec 7) is ahead of local date in stated zone (Dec 6 in LA).
        obs_utc_ahead = datetime(2026, 12, 7, 2, 0, 0, tzinfo=timezone.utc)
        expected_la_same_local_day = datetime(2026, 12, 6, 22, 0, 0, tzinfo=la).astimezone(
            timezone.utc
        )
        self.assertEqual(
            csr.parse_stated_reset(
                'Synthetic limit notice: resets 10pm (America/Los_Angeles).',
                obs_utc_ahead,
            ),
            expected_la_same_local_day,
        )

        # 4b. UTC date (Dec 6) is behind local date in stated zone (Dec 7 in Tokyo).
        obs_utc_behind = datetime(2026, 12, 6, 20, 0, 0, tzinfo=timezone.utc)
        # 20:00 UTC on Dec 6 is 05:00 JST on Dec 7.
        expected_tokyo_same_local_day = datetime(
            2026, 12, 7, 8, 0, 0, tzinfo=tokyo
        ).astimezone(timezone.utc)
        self.assertEqual(
            csr.parse_stated_reset(
                'Synthetic limit notice: resets 8am (Asia/Tokyo).',
                obs_utc_behind,
            ),
            expected_tokyo_same_local_day,
        )

    def test_answer_accepted_unchanged_by_worker_availability_reset_time(self):
        london = ZoneInfo('Europe/London')
        # Summer BST (UTC+1) in a zone that changes its clocks during the year.
        observed = datetime(2026, 7, 15, 11, 0, 0, tzinfo=london)
        answer = csr.parse_stated_reset(
            'Synthetic quota message: resets 14:30 (Europe/London).',
            observed,
        )
        self.assertIsNotNone(answer)
        checked = wa._reset_time(answer, observed.astimezone(timezone.utc))
        self.assertEqual(checked, answer)
        self.assertEqual(
            checked,
            datetime(2026, 7, 15, 13, 30, 0, tzinfo=timezone.utc),
        )

    def test_no_guessing_table(self):
        ny = ZoneInfo('America/New_York')
        normal_obs = datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc)
        spring_forward_obs = datetime(2026, 3, 8, 1, 30, 0, tzinfo=ny)
        fall_back_obs = datetime(2026, 11, 1, 0, 30, 0, tzinfo=ny)

        cases = [
            (
                'no_statement',
                'Synthetic quota message: usage limit reached, try again later.',
                normal_obs,
            ),
            (
                'differing_times',
                'Synthetic message: resets 3pm (UTC) or resets 4pm (UTC).',
                normal_obs,
            ),
            (
                'differing_zones',
                'Synthetic message: resets 3pm (America/New_York) or 3pm (America/Los_Angeles).',
                normal_obs,
            ),
            (
                'unknown_zone',
                'Synthetic message: resets 3pm (Mars/Olympus).',
                normal_obs,
            ),
            (
                'abbreviation_zone_not_known',
                'Synthetic message: resets 3pm (PST).',
                normal_obs,
            ),
            (
                'invalid_24h_hour',
                'Synthetic message: resets 25:00 (UTC).',
                normal_obs,
            ),
            (
                'invalid_12h_hour_13',
                'Synthetic message: resets 13pm (UTC).',
                normal_obs,
            ),
            (
                'invalid_12h_hour_0',
                'Synthetic message: resets 0am (UTC).',
                normal_obs,
            ),
            (
                'invalid_minute',
                'Synthetic message: resets 3:60pm (UTC).',
                normal_obs,
            ),
            (
                'no_zone',
                'Synthetic message: resets 3pm.',
                normal_obs,
            ),
            (
                'skipped_dst_time_on_answer_day',
                'Synthetic message: resets 2:30am (America/New_York).',
                spring_forward_obs,
            ),
            (
                'ambiguous_dst_time_on_answer_day',
                'Synthetic message: resets 1:30am (America/New_York).',
                fall_back_obs,
            ),
        ]
        for label, text, obs in cases:
            with self.subTest(case=label):
                self.assertIsNone(csr.parse_stated_reset(text, obs))

    def test_naive_and_invalid_inputs_return_none_without_raising(self):
        valid_obs = datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc)
        valid_text = 'Synthetic message: resets 3pm (UTC).'

        bad_observations = [
            datetime(2026, 12, 6, 10, 0, 0),  # naive datetime
            datetime(2026, 12, 6, 10, 0, 0, tzinfo=_NullOffsetTz()),
            None,
            '2026-12-06T10:00:00Z',
            123,
            date(2026, 12, 6),
            datetime.max.replace(tzinfo=timezone.utc),
            object(),
        ]
        for obs in bad_observations:
            with self.subTest(obs=repr(obs)):
                self.assertIsNone(csr.parse_stated_reset(valid_text, obs))

        bad_texts = [
            None,
            123,
            True,
            b'resets 3pm (UTC)',
            ['resets 3pm (UTC)'],
            {'text': 'resets 3pm (UTC)'},
            object(),
        ]
        for text in bad_texts:
            with self.subTest(text=repr(text)):
                self.assertIsNone(csr.parse_stated_reset(text, valid_obs))

    def test_failing_supplied_tzinfo_returns_none_without_raising(self):
        valid_text = 'Synthetic message: resets 3pm (UTC).'
        failing_obs = datetime(2026, 12, 6, 10, 0, 0, tzinfo=_FailingOffsetTz())
        self.assertIsNone(csr.parse_stated_reset(valid_text, failing_obs))

    def test_each_helper_step_produces_result_for_valid_statement(self):
        ny = ZoneInfo('America/New_York')
        observed = datetime(2026, 12, 6, 10, 0, 0, tzinfo=ny)
        text = 'Synthetic limit notice: resets 3pm (America/New_York).'

        obs_utc = csr._validate_observation(observed)
        self.assertEqual(obs_utc, observed.astimezone(timezone.utc))

        extracted = csr._extract_statement(text)
        self.assertEqual(extracted, (time(15, 0, 0), 'America/New_York'))

        target_time, zone_name = extracted
        tz = csr._load_zone(zone_name)
        self.assertEqual(tz, ny)

        resolved = csr._resolve_next_occurrence(obs_utc, target_time, tz)
        expected = datetime(2026, 12, 6, 15, 0, 0, tzinfo=ny).astimezone(timezone.utc)
        self.assertEqual(resolved, expected)
        self.assertEqual(csr.parse_stated_reset(text, observed), expected)

    def test_module_uses_stdlib_only_with_no_io_env_clock_or_logging(self):
        source_path = ROOT / 'llmtool' / 'claude_stated_reset.py'
        tree = ast.parse(source_path.read_text(encoding='utf-8'), filename=str(source_path))
        imported_roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    self.fail('Relative imports are forbidden in claude_stated_reset.py')
                if node.module:
                    imported_roots.add(node.module.split('.')[0])
        self.assertEqual(imported_roots, {'__future__', 'datetime', 're', 'zoneinfo'})


if __name__ == '__main__':
    unittest.main()

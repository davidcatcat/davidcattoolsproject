"""#3662: a limit message's clock time with a zone gives the Reviewer's reset time.

Every message is synthetic text shaped like the Claude account's usage-limit
refusal. The present time is fixed by the test; no process or network is used.
"""

from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, worker_availability
from llmtool.errors import LLMToolError

NOW = datetime(2026, 12, 13, 5, 0, 0, tzinfo=timezone.utc)  # 13:00 in Taipei, a Sunday
HIT = "You've hit your 5-hour limit"


class ReviewerClockResetTests(unittest.TestCase):
    def _at(self, now):
        clock = patch.object(worker_availability, '_utc_now', return_value=now)
        clock.start()
        self.addCleanup(clock.stop)

    def _held_until(self, text):
        """The reset passed on to the Reviewer hold, after the window check."""
        error = LLMToolError('synthetic')
        error.review_quota_reset_at = review_dispatch._limit_reset_at(text)
        return review_dispatch._quota_reset_kwargs(error).get('reset_at')

    def test_clock_time_with_zone_gives_the_next_such_time(self):
        for now, expected in (
                (NOW, '2026-12-13T07:00:00Z'),
                (NOW.replace(hour=8), '2026-12-14T07:00:00Z')):
            self._at(now)
            for text in (
                    f'{HIT} · resets 3pm (Asia/Taipei)',
                    f'{HIT}. Your limit resets at 15:00 (Asia/Taipei).',
                    f'{HIT} · resets 3:00 PM (Asia/Taipei)\n'
                    '/upgrade to increase your usage limit'):
                with self.subTest(now=now, text=text):
                    self.assertTrue(review_dispatch._limit_only_answer(text))
                    self.assertEqual(self._held_until(text), expected)

    def test_day_or_date_or_unclear_zone_gives_no_reset_time(self):
        self._at(NOW)
        for reset in (
                'resets Dec 30 at 3pm (Asia/Taipei)',
                'resets Dec 30, 3pm (Asia/Taipei)',
                'resets Monday at 3pm (Asia/Taipei)',
                'resets 3pm (Asia/Taipei) on Monday',
                'resets 3pm (Asia/Taipei) tomorrow',
                'resets 2026-12-30 15:00 (Asia/Taipei)',
                'resets 3pm',
                'resets 3pm (Mars/Olympus)',
                'resets 3pm (Asia/Taipei) or 4pm (Asia/Taipei)'):
            with self.subTest(reset=reset):
                self.assertIsNone(review_dispatch._limit_reset_at(f'{HIT} · {reset}'))

    def test_known_forms_are_read_without_the_clock_time_module(self):
        self._at(NOW)
        epoch = int(datetime(2026, 12, 13, 9, tzinfo=timezone.utc).timestamp())
        with patch.object(review_dispatch.claude_stated_reset, 'parse_stated_reset',
                          side_effect=AssertionError('not for a known form')):
            for text, expected in (
                    (f'{HIT}. Your limit resets at 2026-12-13T09:00:00Z.',
                     '2026-12-13T09:00:00Z'),
                    (f'{HIT}. Your limit resets at 2026-12-13T09:00Z.',
                     '2026-12-13T09:00:00Z'),
                    (f'Claude AI usage limit reached|{epoch}', '2026-12-13T09:00:00Z'),
                    # Behind the present time: the window check refuses it.
                    (f'{HIT}. Your limit resets at 2026-12-13T04:00:00Z.', None)):
                with self.subTest(text=text):
                    self.assertEqual(self._held_until(text), expected)


if __name__ == '__main__':
    unittest.main()

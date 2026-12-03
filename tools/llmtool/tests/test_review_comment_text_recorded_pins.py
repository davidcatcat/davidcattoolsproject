"""#3391: unit pins for review_result.comment_text_recorded."""

import unittest

from llmtool import review_result


HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
EVENT_ID = 'c' * 32
OTHER_EVENT_ID = 'd' * 32
TEXT = 'Verdict: FAIL\nFinding: F1 [High] tools/a.py:3 missing guard\n'


def _live_event(*, event_id=EVENT_ID, source='REVIEWER', source_sha=HEAD,
                text=TEXT):
    return {
        'event_id': event_id,
        'source': source,
        'source_sha': source_sha,
        'review_text_sha256': review_result.review_text_digest(text),
    }


def _tombstone(*, event_id=EVENT_ID, source='REVIEWER', text=TEXT):
    return {
        'event_id': event_id,
        'source': source,
        'review_text_sha256': review_result.review_text_digest(text),
    }


class CommentTextRecordedTests(unittest.TestCase):
    def test_non_str_text_returns_false(self):
        task = {'completion_events': [_live_event()]}
        for bad_text in (None, TEXT.encode('utf-8'), 123, [TEXT]):
            with self.subTest(bad_text=type(bad_text).__name__):
                self.assertFalse(
                    review_result.comment_text_recorded(
                        task, HEAD, EVENT_ID, bad_text))

    def test_live_reviewer_event_matching_id_head_and_digest_returns_true(self):
        task = {'completion_events': [_live_event()]}
        self.assertTrue(
            review_result.comment_text_recorded(task, HEAD, EVENT_ID, TEXT))

    def test_wrong_event_id_returns_false(self):
        task = {'completion_events': [_live_event(event_id=OTHER_EVENT_ID)]}
        self.assertFalse(
            review_result.comment_text_recorded(task, HEAD, EVENT_ID, TEXT))

    def test_wrong_source_returns_false(self):
        task = {'completion_events': [_live_event(source='DEVELOPER')]}
        self.assertFalse(
            review_result.comment_text_recorded(task, HEAD, EVENT_ID, TEXT))

    def test_wrong_head_returns_false(self):
        task = {'completion_events': [_live_event(source_sha=OTHER_HEAD)]}
        self.assertFalse(
            review_result.comment_text_recorded(task, HEAD, EVENT_ID, TEXT))

    def test_one_character_text_change_returns_false(self):
        task = {'completion_events': [_live_event()]}
        changed = TEXT.replace('guard', 'guare')
        self.assertNotEqual(changed, TEXT)
        self.assertEqual(len(changed), len(TEXT))
        self.assertFalse(
            review_result.comment_text_recorded(task, HEAD, EVENT_ID, changed))

    def test_compacted_tombstone_matching_id_source_and_digest_returns_true_without_head(self):
        tombstone = _tombstone()
        self.assertNotIn('source_sha', tombstone)
        task = {'completion_event_tombstones': [tombstone]}
        self.assertTrue(
            review_result.comment_text_recorded(task, HEAD, EVENT_ID, TEXT))

    def test_tombstone_wrong_source_returns_false(self):
        task = {'completion_event_tombstones': [_tombstone(source='PM')]}
        self.assertFalse(
            review_result.comment_text_recorded(task, HEAD, EVENT_ID, TEXT))

    def test_tombstone_wrong_digest_returns_false(self):
        task = {
            'completion_event_tombstones': [
                _tombstone(text=TEXT.replace('guard', 'guare')),
            ],
        }
        self.assertFalse(
            review_result.comment_text_recorded(task, HEAD, EVENT_ID, TEXT))

    def test_missing_and_none_event_lists_are_tolerated(self):
        for task in ({}, {'completion_events': None,
                          'completion_event_tombstones': None}):
            with self.subTest(task=task):
                self.assertFalse(
                    review_result.comment_text_recorded(
                        task, HEAD, EVENT_ID, TEXT))

    def test_non_dict_entries_are_tolerated(self):
        only_bad = {
            'completion_events': [None, 'bad', 1],
            'completion_event_tombstones': [None, ['nested']],
        }
        self.assertFalse(
            review_result.comment_text_recorded(only_bad, HEAD, EVENT_ID, TEXT))

        with_live = {
            'completion_events': [None, 'bad', _live_event()],
            'completion_event_tombstones': [None],
        }
        self.assertTrue(
            review_result.comment_text_recorded(with_live, HEAD, EVENT_ID, TEXT))

        with_tombstone = {
            'completion_events': [None],
            'completion_event_tombstones': ['bad', _tombstone()],
        }
        self.assertTrue(
            review_result.comment_text_recorded(
                with_tombstone, HEAD, EVENT_ID, TEXT))


if __name__ == '__main__':
    unittest.main()

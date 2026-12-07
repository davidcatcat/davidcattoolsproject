"""#3672 OC-2: OpenCode retry notices are accepted and counted without masking failures.

Synthetic newline-delimited JSON events built in this module. No provider is called.
"""

from __future__ import annotations

import json
import unittest

from llmtool.opencode_direct_developer import (
    DirectOpenCodeError,
    _classify_provider_error,
    _json_event_prefix,
    parse_json_events,
    step_usage_evidence,
    summarize_events,
)


def event(kind, session_id='ses_Abc123', **fields):
    payload = {'type': kind, **fields}
    if session_id is not None:
        payload['sessionID'] = session_id
    return json.dumps(payload)


def stream(*events):
    return ('\n'.join(events) + '\n').encode('utf-8')


class OpenCodeRetryNoticeTests(unittest.TestCase):
    def assert_refused(self, raw, expected_code, *, step_limit=5):
        with self.assertRaises(DirectOpenCodeError) as caught:
            parse_json_events(raw, step_limit=step_limit)
        self.assertEqual(caught.exception.direct_opencode_code, expected_code)
        return caught.exception

    def test_same_session_retry_is_accepted_and_counted(self):
        raw = stream(
            event('step_start'),
            event('retry', attempt=1),
            event('retry', attempt=2),
            event('text', part={'text': 'done'}),
            event('step_finish', part={'tokens': {'input': 10, 'output': 5}}),
        )
        sid, text, usage = parse_json_events(raw, step_limit=5)
        self.assertEqual(sid, 'ses_Abc123')
        self.assertEqual(text, 'done')
        self.assertEqual(usage, {
            'prompt_tokens': 10,
            'completion_tokens': 5,
            'total_tokens': 15,
        })

        summary = summarize_events(raw, step_limit=5)
        self.assertEqual(summary['event_counts'], {
            'step_start': 1,
            'retry': 2,
            'text': 1,
            'step_finish': 1,
        })
        self.assertEqual(summary['step_finishes'], 1)

    def test_retry_without_later_step_finish_is_refused(self):
        raw = stream(event('step_start'), event('retry', attempt=1))
        events, complete = _json_event_prefix(raw)
        self.assertTrue(complete)
        self.assertIsNone(step_usage_evidence(events))

        self.assert_refused(raw, 'OPENCODE_OUTPUT_INCOMPLETE')
        summary = summarize_events(raw, step_limit=5)
        self.assertEqual(summary['event_counts'], {'step_start': 1, 'retry': 1})
        self.assertEqual(summary['step_finishes'], 0)

        prior_finish_then_retry = stream(
            event('step_start'),
            event('text', part={'text': 'partial'}),
            event('step_finish', part={'tokens': {'input': 10, 'output': 5}}),
            event('retry', attempt=1),
        )
        self.assert_refused(prior_finish_then_retry, 'OPENCODE_OUTPUT_INCOMPLETE')

        retry_then_text_without_finish = stream(
            event('step_start'),
            event('retry', attempt=1),
            event('text', part={'text': 'unconfirmed'}),
        )
        self.assert_refused(retry_then_text_without_finish, 'OPENCODE_OUTPUT_INCOMPLETE')

    def test_unfinished_stream_after_retry_still_fails_as_before(self):
        transport_then_retry = stream(
            event('error', error={'type': 'provider.transport'}),
            event('retry', attempt=1),
        )
        self.assertEqual(
            _classify_provider_error(transport_then_retry),
            'OPENCODE_PROVIDER_FAILED',
        )
        self.assert_refused(transport_then_retry, 'OPENCODE_PROVIDER_FAILED')

        retry_then_unavailable = stream(
            event('step_start'),
            event('retry', attempt=1),
            event('error', error={'type': 'provider.unavailable'}),
        )
        self.assert_refused(retry_then_unavailable, 'OPENCODE_PROVIDER_FAILED')

        retry_then_malformed = stream(
            event('step_start'),
            event('retry', attempt=1),
            '{not-json',
        )
        self.assert_refused(retry_then_malformed, 'OPENCODE_OUTPUT_INVALID')

    def test_transport_error_recovered_only_when_step_finish_follows_retry(self):
        raw = stream(
            event('error', error={'type': 'provider.transport'}),
            event('retry', attempt=1),
            event('text', part={'text': 'recovered'}),
            event('step_finish', part={'tokens': {'input': 3, 'output': 2}}),
        )
        self.assertIsNone(_classify_provider_error(raw))
        sid, text, usage = parse_json_events(raw, step_limit=5)
        self.assertEqual((sid, text), ('ses_Abc123', 'recovered'))
        self.assertEqual(usage['total_tokens'], 5)

    def test_step_limit_detection_unchanged_with_retry_present(self):
        exhausted = stream(
            event('retry', attempt=1),
            *[event('step_finish', part={'tokens': {'input': 2, 'output': 1}})
              for _ in range(5)],
            event('text', part={'text': 'summary'}),
        )
        err = self.assert_refused(exhausted, 'OPENCODE_STEPS_EXHAUSTED', step_limit=5)
        self.assertEqual(err.provider_evidence, {'basis': 'STEP_USAGE', 'accepted': True})

        below_limit = stream(
            event('retry', attempt=1),
            *[event('step_finish', part={'tokens': {'input': 2, 'output': 1}})
              for _ in range(4)],
            event('text', part={'text': 'done'}),
        )
        sid, text, usage = parse_json_events(below_limit, step_limit=5)
        self.assertEqual((sid, text), ('ses_Abc123', 'done'))
        self.assertEqual(usage['total_tokens'], 12)

    def test_quota_auth_and_tool_denial_unchanged_with_retry_present(self):
        quota = stream(
            event('step_start'),
            event('retry', attempt=1),
            event('error', error={'type': 'provider.free-limit'}),
        )
        err = self.assert_refused(quota, 'OPENCODE_FREE_LIMIT')
        self.assertEqual(err.provider_evidence, {'condition': 'QUOTA_EXHAUSTED'})

        rate_limit = stream(
            event('step_start'),
            event('retry', attempt=1),
            event('error', error={'type': 'provider.rate-limit'}),
        )
        err = self.assert_refused(rate_limit, 'OPENCODE_RATE_LIMITED')
        self.assertEqual(err.provider_evidence, {'condition': 'RATE_LIMITED'})

        auth = stream(
            event('step_start'),
            event('retry', attempt=1),
            event('error', error={'type': 'provider.auth'}),
        )
        self.assert_refused(auth, 'OPENCODE_AUTH_REQUIRED')

        denied = stream(
            event('step_start'),
            event('retry', attempt=1),
            event('tool_use', part={'state': {'status': 'denied'}}),
        )
        self.assert_refused(denied, 'TOOL_DENIED')

    def test_retry_from_different_or_invalid_session_is_refused(self):
        cases = (
            stream(event('step_start'), event('retry', session_id='ses_Other')),
            stream(event('retry', session_id='ses_Other'), event('step_start')),
            stream(event('step_start'), event('retry', session_id=None)),
            stream(event('step_start'), event('retry', session_id='not-a-session')),
        )
        for raw in cases:
            with self.subTest(raw=raw):
                self.assert_refused(raw, 'OPENCODE_OUTPUT_INVALID')

    def test_background_wait_and_other_unknown_kinds_stay_refused(self):
        for kind in ('background_wait', 'unknown_kind'):
            with self.subTest(kind=kind):
                raw = stream(
                    event('step_start'),
                    event(kind),
                    event('step_finish', part={}),
                )
                self.assert_refused(raw, 'OPENCODE_OUTPUT_INVALID')
                summary = summarize_events(raw, step_limit=5)
                self.assertEqual(summary['event_counts'].get('other'), 1)


if __name__ == '__main__':
    unittest.main()

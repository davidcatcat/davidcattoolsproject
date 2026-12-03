"""#3390: telegram_bot_api.send classifies a failed reply as RATE_LIMITED only for
error_code 429 with a valid retry_after (a non-negative int, not a bool); every
other retry_after shape or missing parameters yields FAILED.

Each case goes through the public transport with a stub http_call, the same way
test_telegram_bot_api.py does. Synthetic values only; no network.
"""
import unittest

from llmtool import telegram_bot_api as api

CHAT = 'opaque-chat-value'
SECRET_TEXT = 'provider says something private'
OMIT = object()  # sentinel: omit the key entirely from the stub reply


class FakeHttp:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def __call__(self, method, params):
        self.calls.append((method, params))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def resolve(alias):
    return CHAT if alias == 'owner' else None


def failed_reply(error_code, parameters):
    reply = {'ok': False, 'error_code': error_code, 'description': SECRET_TEXT}
    if parameters is not OMIT:
        reply['parameters'] = parameters
    return reply


class RateLimitPinTests(unittest.TestCase):
    def transport(self, reply):
        http = FakeHttp(reply)
        return api.BotApiTransport(http, resolve), http

    def send_failed(self, error_code, parameters, alias='owner', text='hello'):
        """Drive one failed reply through the public transport; expect FAILED."""
        transport, http = self.transport(failed_reply(error_code, parameters))
        self.assertEqual(transport.send(alias, text), {'status': 'FAILED'})
        self.assertEqual(http.calls, [('sendMessage', {'chat_id': CHAT, 'text': text})])

    def test_parameters_missing(self):
        transport, http = self.transport(failed_reply(429, OMIT))
        self.assertNotIn('parameters', http.reply)
        self.assertEqual(transport.send('owner', 'hello'), {'status': 'FAILED'})
        self.assertEqual(http.calls, [('sendMessage', {'chat_id': CHAT, 'text': 'hello'})])

    def test_parameters_not_a_dict(self):
        self.send_failed(429, [7])
        self.send_failed(429, '429')
        self.send_failed(429, 429)

    def test_retry_after_missing(self):
        self.send_failed(429, {})
        self.send_failed(429, {'some_other_key': 7})

    def test_retry_after_negative(self):
        self.send_failed(429, {'retry_after': -1})

    def test_retry_after_bool(self):
        self.send_failed(429, {'retry_after': True})
        self.send_failed(429, {'retry_after': False})

    def test_retry_after_float(self):
        self.send_failed(429, {'retry_after': 7.0})
        self.send_failed(429, {'retry_after': float('nan')})
        self.send_failed(429, {'retry_after': float('inf')})

    def test_retry_after_str(self):
        self.send_failed(429, {'retry_after': '7'})

    def test_retry_after_zero(self):
        transport, http = self.transport(failed_reply(429, {'retry_after': 0}))
        self.assertEqual(transport.send('owner', 'hello'),
                         {'status': 'RATE_LIMITED', 'retry_after': 0})
        self.assertEqual(http.calls, [('sendMessage', {'chat_id': CHAT, 'text': 'hello'})])

    def test_429_without_a_valid_retry_after(self):
        for parameters in (OMIT, [7], {}, {'retry_after': -1},
                           {'retry_after': True}, {'retry_after': 7.0},
                           {'retry_after': '7'}):
            with self.subTest(parameters=repr(parameters)):
                self.send_failed(429, parameters)

    def test_non_429_code_with_valid_retry_after(self):
        self.send_failed(503, {'retry_after': 7})
        self.send_failed(403, {'retry_after': 3})
        self.send_failed(400, {'retry_after': 0})
        self.send_failed(None, {'retry_after': 7})

    def test_outcome_leaks_neither_chat_nor_provider_text(self):
        transport, _http = self.transport(failed_reply(429, {'retry_after': 7}))
        outcome = repr(transport.send('owner', 'hello'))
        self.assertNotIn(CHAT, outcome)
        self.assertNotIn(SECRET_TEXT, outcome)


if __name__ == '__main__':
    unittest.main()

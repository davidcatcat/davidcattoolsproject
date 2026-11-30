"""Synthetic tests for the pure review-exchange caller-session gate.

Every value here is a fabricated fixture. No real session id, credential,
file, process, Git, ``gh`` or network resource is used.
"""
import builtins
import inspect
import os
import socket
import subprocess
import unittest
from unittest.mock import patch

from llmtool import exchange_caller_session as m
from llmtool.errors import LLMToolError

LIVE = 'synthetic-live-session'
BOUND = 'synthetic-bound-session'
ROOT = '/synthetic/bound/root'


class ForbiddenEnvironment:
    """Mapping-shaped guard that fails on any environment read."""

    def _fail(self, *_args, **_kwargs):
        raise AssertionError('environment read')

    __getitem__ = __contains__ = get = __iter__ = __len__ = _fail


class CallerSessionTests(unittest.TestCase):
    def refusal(self, live, bound, caller_root, bound_root):
        with self.assertRaises(LLMToolError) as caught:
            m.require_bound_caller(live, bound, caller_root, bound_root)
        self.assertEqual(getattr(caught.exception, 'review_code', None),
                         'EXCHANGE_RECIPIENT_INVALID')
        return caught.exception

    def test_bound_session_and_root_pass(self):
        self.assertIs(m.require_bound_caller(LIVE, LIVE, ROOT, ROOT), True)

    def test_mismatched_live_session_refuses(self):
        self.refusal('synthetic-other-session', BOUND, ROOT, ROOT)

    def test_empty_live_session_refuses(self):
        self.refusal('', BOUND, ROOT, ROOT)
        self.refusal('', '', ROOT, ROOT)

    def test_non_string_live_session_refuses(self):
        for value in (None, 0, True, [], {}, b'synthetic', object()):
            with self.subTest(value=repr(value)):
                self.refusal(value, BOUND, ROOT, ROOT)

    def test_missing_bound_session_refuses(self):
        for bound in (None, '', 0):
            with self.subTest(bound=repr(bound)):
                self.refusal(LIVE, bound, ROOT, ROOT)

    def test_mismatched_root_refuses(self):
        self.refusal(LIVE, BOUND, '/synthetic/other/root', ROOT)

    def test_roots_must_match_without_normalisation(self):
        self.refusal(LIVE, BOUND, ROOT + '/', ROOT)

    def test_refusal_never_shows_offending_value(self):
        live = 'synthetic-offending-session'
        root = '/synthetic/offending/root'
        for exc, offending in (
                (self.refusal(live, BOUND, ROOT, ROOT), live),
                (self.refusal(LIVE, BOUND, root, ROOT), root)):
            text = str(exc) + repr(exc)
            self.assertNotIn(offending, text)

    def test_no_session_or_root_defaults(self):
        parameters = list(inspect.signature(m.require_bound_caller).parameters.values())
        self.assertEqual([p.name for p in parameters],
                         ['live_session_id', 'bound_session_id',
                          'caller_root', 'bound_root'])
        for parameter in parameters:
            self.assertIs(parameter.default, inspect.Parameter.empty)
        with self.assertRaises(TypeError):
            m.require_bound_caller(LIVE, BOUND, ROOT)

    def test_no_file_git_gh_network_or_environment_access(self):
        before = dict(vars(m))
        guard = ForbiddenEnvironment()
        with patch.object(builtins, 'open', side_effect=AssertionError('file access')), \
             patch.object(os, 'environ', guard), \
             patch.object(os, 'getenv', side_effect=AssertionError('environment read')), \
             patch.object(subprocess, 'Popen', side_effect=AssertionError('process spawn')), \
             patch.object(socket, 'socket', side_effect=AssertionError('network')), \
             patch.object(socket, 'create_connection', side_effect=AssertionError('network')):
            self.assertIs(m.require_bound_caller(LIVE, LIVE, ROOT, ROOT), True)
            self.refusal('synthetic-other-session', BOUND, ROOT, ROOT)
        self.assertEqual(vars(m), before)

    def test_module_exposes_no_io_modules(self):
        for name in ('os', 'subprocess', 'socket', 'pathlib', 'shutil'):
            self.assertFalse(hasattr(m, name), name)


if __name__ == '__main__':
    unittest.main()

"""Pin the refusal codes of ``pm_caller.owner_refusal_code`` and
``pm_caller.fence_refusal_code`` (Issue #3368).

No test named either function before this module.  Every branch is pinned:

``owner_refusal_code``
    ``TASK_RECORD_UNAVAILABLE`` when the store ``get`` raises or returns a
    non-dict; ``NOT_TASK_OWNER`` when the stored ``pm_session_id`` is
    missing, empty or not a string, when the caller key is not a string,
    or when the two differ; and ``None`` when they match.  Every owner
    test drives a stub store, so no real Task store is touched.

``fence_refusal_code``
    ``None`` for a key that is not a string or does not start with
    ``pm-``, and for a ``pm-`` key whose rest is not a valid native
    session ID.  The fence tests stand a stub in for
    ``llmtool.pm_runtime.read_session_fence`` (the only thing that would
    read the state root); the early-exit cases additionally assert the
    stub was never called, so no real store or state root is touched.
    The valid-native-key cases pin
    ``llmtool.active_pm_inbox.PM_NATIVE_SESSION_ID`` to a known synthetic
    pattern before driving them, so the valid/invalid split does not
    depend on the pattern's concrete shape, and the stubbed fence lookup
    keeps them off the state root.

The module is stdlib-only (``unittest``) so it also imports on remote
runners that have no pytest.  Only synthetic IDs are used and no
credential-shaped string appears here (Owner rule #763 A), so the
sensitive-detector exception is not needed.
"""

import re
import sys
import types
import unittest

try:
    import llmtool
except ImportError:
    # A stdlib unittest runner puts the tests directory, not the
    # package's parent, on ``sys.path``; add the parent so the
    # ``llmtool`` package resolves.
    import os
    sys.path.insert(
        0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import llmtool

from llmtool.pm_caller import (
    NOT_TASK_OWNER,
    SESSION_FENCED,
    TASK_RECORD_UNAVAILABLE,
    fence_refusal_code,
    owner_refusal_code,
)

TASK_ID = 'task-syn-001'
CALLER_KEY = 'pm-syn-001'
# Synthetic native session ID that matches the pattern pinned by the
# ``FenceRefusalCodeTest`` setup; labelled "syn" so it cannot be
# mistaken for a real credential.
VALID_NATIVE_ID = 'syn-123456'
# Synthetic native IDs that do not match that pattern.
INVALID_NATIVE_IDS = ('', 'syn-1234', 'synx123456', '123456')
ABSENT = object()
_MISSING = object()


class _StubStore:
    """Stub Task store: returns a fixed record or raises a fixed error."""

    def __init__(self, record=ABSENT, error=None):
        self.record = None if record is ABSENT else record
        self.error = error
        self.get_calls = []

    def get(self, task_id):
        self.get_calls.append(task_id)
        if self.error is not None:
            raise self.error
        return self.record


class _FenceStub:
    """Stands in for ``llmtool.pm_runtime.read_session_fence``.

    Records every call and returns a fixed fence value instead of reading
    any state root, so no fence case can reach the real store or state
    root; the early-exit tests additionally assert the stub was never
    called.
    """

    def __init__(self, fence=None):
        self.fence = fence
        self.calls = []

    def read_session_fence(self, native, state_root=None):
        self.calls.append((native, state_root))
        return self.fence


class OwnerRefusalCodeTest(unittest.TestCase):
    """Pin ``owner_refusal_code``; every case drives a stub store, so no
    real Task store is touched."""

    def test_store_get_raises(self):
        store = _StubStore(error=RuntimeError('stub store backend offline'))
        self.assertIs(owner_refusal_code(store, TASK_ID, CALLER_KEY),
                      TASK_RECORD_UNAVAILABLE)
        self.assertEqual(store.get_calls, [TASK_ID])

    def test_non_dict_record(self):
        for record in (None, 'pm-syn-001', 42, []):
            store = _StubStore(record=record)
            self.assertIs(owner_refusal_code(store, TASK_ID, CALLER_KEY),
                          TASK_RECORD_UNAVAILABLE,
                          msg='record=%r' % (record,))

    def test_missing_pm_session_id(self):
        store = _StubStore(record={'task_id': TASK_ID})
        self.assertIs(owner_refusal_code(store, TASK_ID, CALLER_KEY),
                      NOT_TASK_OWNER)

    def test_empty_pm_session_id(self):
        store = _StubStore(record={'pm_session_id': ''})
        self.assertIs(owner_refusal_code(store, TASK_ID, CALLER_KEY),
                      NOT_TASK_OWNER)

    def test_non_string_pm_session_id(self):
        for owner in (None, 42, ['pm-syn-001']):
            store = _StubStore(record={'pm_session_id': owner})
            self.assertIs(owner_refusal_code(store, TASK_ID, CALLER_KEY),
                          NOT_TASK_OWNER,
                          msg='owner=%r' % (owner,))

    def test_non_string_caller_key(self):
        store = _StubStore(record={'pm_session_id': CALLER_KEY})
        for caller_key in (None, 42):
            self.assertIs(owner_refusal_code(store, TASK_ID, caller_key),
                          NOT_TASK_OWNER,
                          msg='caller_key=%r' % (caller_key,))

    def test_caller_key_differs(self):
        store = _StubStore(record={'pm_session_id': 'pm-syn-222'})
        self.assertIs(owner_refusal_code(store, TASK_ID, CALLER_KEY),
                      NOT_TASK_OWNER)

    def test_caller_key_matches(self):
        store = _StubStore(record={'pm_session_id': CALLER_KEY})
        self.assertIsNone(owner_refusal_code(store, TASK_ID, CALLER_KEY))


class FenceRefusalCodeTest(unittest.TestCase):
    """Pin ``fence_refusal_code`` with the state-root reader stubbed out.

    ``fence_refusal_code`` imports ``pm_runtime`` lazily via
    ``from . import pm_runtime``; both the ``sys.modules`` entry and the
    package attribute are replaced so the stub stands in for every
    resolution path, and ``PM_NATIVE_SESSION_ID`` is pinned to a known
    synthetic pattern so the valid/invalid native-ID split is
    deterministic.  The early-exit cases assert the stub was never
    called, so no real store or state root is touched.  ``tearDown``
    restores every replacement.
    """

    def setUp(self):
        self.stub = _FenceStub()
        self._restorations = []
        pattern_module = sys.modules.get('llmtool.active_pm_inbox')
        if pattern_module is None:
            pattern_module = llmtool.active_pm_inbox
        self._set_module_attr(
            pattern_module, 'PM_NATIVE_SESSION_ID',
            re.compile(r'syn-\d{6}'))
        fake = types.ModuleType('llmtool.pm_runtime')
        fake.read_session_fence = self.stub.read_session_fence
        self._set_sys_module('llmtool.pm_runtime', fake)
        self._set_module_attr(llmtool, 'pm_runtime', fake)

    def _set_module_attr(self, target, name, value):
        self._restorations.append(
            (target, name, getattr(target, name, _MISSING)))
        setattr(target, name, value)

    def _set_sys_module(self, name, value):
        self._restorations.append(
            (sys.modules, name, sys.modules.get(name, _MISSING)))
        sys.modules[name] = value

    def tearDown(self):
        while self._restorations:
            target, name, original = self._restorations.pop()
            if original is _MISSING:
                if target is sys.modules:
                    sys.modules.pop(name, None)
                else:
                    delattr(target, name)
            else:
                setattr(target, name, original)

    def test_non_string_key(self):
        for caller_key in (None, 42):
            self.assertIsNone(fence_refusal_code(caller_key))
        self.assertEqual(self.stub.calls, [])

    def test_key_without_pm_prefix(self):
        for caller_key in ('claude-syn-001', 'not-pm-syn-001'):
            self.assertIsNone(fence_refusal_code(caller_key))
        self.assertEqual(self.stub.calls, [])

    def test_pm_key_with_invalid_native_id(self):
        for native in INVALID_NATIVE_IDS:
            self.assertIsNone(fence_refusal_code('pm-' + native))
        self.assertEqual(self.stub.calls, [])

    def test_valid_native_key_reads_fence(self):
        self.stub.fence = {'reason': 'synthetic-fence'}
        self.assertIs(fence_refusal_code('pm-' + VALID_NATIVE_ID),
                      SESSION_FENCED)
        self.assertEqual(self.stub.calls, [(VALID_NATIVE_ID, None)])

    def test_valid_native_key_without_fence(self):
        self.stub.fence = None
        self.assertIsNone(fence_refusal_code('pm-' + VALID_NATIVE_ID))
        self.assertEqual(self.stub.calls, [(VALID_NATIVE_ID, None)])


if __name__ == '__main__':
    unittest.main()

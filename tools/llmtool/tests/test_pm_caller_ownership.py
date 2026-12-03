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

Only synthetic IDs are used and no credential-shaped string appears here
(Owner rule #763 A), so the sensitive-detector exception is not needed.
"""

import re
import sys
import types

import pytest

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
# ``fence_stub`` fixture; labelled "syn" so it cannot be mistaken for a
# real credential.
VALID_NATIVE_ID = 'syn-123456'
# Synthetic native IDs that do not match that pattern.
INVALID_NATIVE_IDS = ('', 'syn-1234', 'synx123456', '123456')
ABSENT = object()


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


@pytest.fixture
def fence_stub(monkeypatch):
    """Replace ``pm_runtime`` and pin the production native-ID pattern.

    ``fence_refusal_code`` imports ``pm_runtime`` lazily via
    ``from . import pm_runtime``, which can resolve through the package
    attribute or through ``sys.modules``; both are replaced so the stub
    stands in for every path the function could take.  The production
    ``PM_NATIVE_SESSION_ID`` is pinned to a known synthetic pattern so the
    valid/invalid native-ID split is deterministic regardless of the
    pattern's concrete shape; the early-exit cases never get that far.
    """
    stub = _FenceStub()
    fake = types.ModuleType('llmtool.pm_runtime')
    fake.read_session_fence = stub.read_session_fence
    monkeypatch.setitem(sys.modules, 'llmtool.pm_runtime', fake)
    monkeypatch.setattr(llmtool, 'pm_runtime', fake, raising=False)
    monkeypatch.setattr(
        llmtool.active_pm_inbox, 'PM_NATIVE_SESSION_ID',
        re.compile(r'syn-\d{6}'), raising=False)
    return stub


# --- owner_refusal_code ----------------------------------------------------


def test_owner_refusal_store_get_raises():
    store = _StubStore(error=RuntimeError('stub store backend offline'))
    assert owner_refusal_code(store, TASK_ID, CALLER_KEY) \
        is TASK_RECORD_UNAVAILABLE
    assert store.get_calls == [TASK_ID]


def test_owner_refusal_non_dict_record():
    for record in (None, 'pm-syn-001', 42, []):
        store = _StubStore(record=record)
        assert owner_refusal_code(store, TASK_ID, CALLER_KEY) \
            is TASK_RECORD_UNAVAILABLE


def test_owner_refusal_missing_pm_session_id():
    store = _StubStore(record={'task_id': TASK_ID})
    assert owner_refusal_code(store, TASK_ID, CALLER_KEY) is NOT_TASK_OWNER


def test_owner_refusal_empty_pm_session_id():
    store = _StubStore(record={'pm_session_id': ''})
    assert owner_refusal_code(store, TASK_ID, CALLER_KEY) is NOT_TASK_OWNER


def test_owner_refusal_non_string_pm_session_id():
    for owner in (None, 42, ['pm-syn-001']):
        store = _StubStore(record={'pm_session_id': owner})
        assert owner_refusal_code(store, TASK_ID, CALLER_KEY) \
            is NOT_TASK_OWNER


def test_owner_refusal_non_string_caller_key():
    store = _StubStore(record={'pm_session_id': CALLER_KEY})
    for caller_key in (None, 42):
        assert owner_refusal_code(store, TASK_ID, caller_key) \
            is NOT_TASK_OWNER


def test_owner_refusal_other_session_owner():
    store = _StubStore(record={'pm_session_id': 'pm-syn-222'})
    assert owner_refusal_code(store, TASK_ID, CALLER_KEY) is NOT_TASK_OWNER


def test_owner_refusal_matching_session():
    store = _StubStore(record={'pm_session_id': CALLER_KEY})
    assert owner_refusal_code(store, TASK_ID, CALLER_KEY) is None


# --- fence_refusal_code ----------------------------------------------------


def test_fence_refusal_non_string_key(fence_stub):
    for caller_key in (None, 42):
        assert fence_refusal_code(caller_key) is None
    assert fence_stub.calls == []


def test_fence_refusal_key_without_pm_prefix(fence_stub):
    for caller_key in ('claude-syn-001', 'not-pm-syn-001'):
        assert fence_refusal_code(caller_key) is None
    assert fence_stub.calls == []


def test_fence_refusal_pm_key_with_invalid_native_id(fence_stub):
    for native in INVALID_NATIVE_IDS:
        assert fence_refusal_code('pm-' + native) is None
    assert fence_stub.calls == []


def test_fence_refusal_valid_native_key_reads_fence(fence_stub):
    fence_stub.fence = {'reason': 'synthetic-fence'}
    assert fence_refusal_code('pm-' + VALID_NATIVE_ID) is SESSION_FENCED
    assert fence_stub.calls == [(VALID_NATIVE_ID, None)]


def test_fence_refusal_valid_native_key_without_fence(fence_stub):
    fence_stub.fence = None
    assert fence_refusal_code('pm-' + VALID_NATIVE_ID) is None
    assert fence_stub.calls == [(VALID_NATIVE_ID, None)]

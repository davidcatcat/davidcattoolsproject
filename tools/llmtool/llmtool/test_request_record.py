"""Build and validate the test-request record kept with a run (#4139).

This module deliberately uses no other ``llmtool`` module. Nothing imports it
yet; the run record is wired to it in a later item.
"""

import re
from collections.abc import Mapping

__all__ = [
    "RECORD_ERROR_CODE",
    "TestRequestRecordError",
    "build_test_request_record",
    "validate_test_request_record",
]

#: The one fixed code carried by every refusal.
RECORD_ERROR_CODE = "TEST_REQUEST_RECORD_INVALID"

_RECORD_KEYS = frozenset(("count", "results"))
_RESULT_KEYS = frozenset(("exit_code", "output_sha256"))
_DIGEST = re.compile(r"[0-9a-f]{64}")


class TestRequestRecordError(ValueError):
    """A value is not the test-request record this module defines.

    The message is only the fixed code, so a refused value is never echoed.
    """

    code = RECORD_ERROR_CODE

    def __init__(self):
        super().__init__(RECORD_ERROR_CODE)


def _is_integer(value):
    # type(...) is int refuses bool, a subclass of int.
    return type(value) is int


def _is_digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def build_test_request_record(results):
    """Return the record for requested tests, in the order they were made.

    ``results`` holds one ``(exit_code, output_sha256)`` pair per test request.
    """
    entries = []
    for result in results:
        if (not isinstance(result, (tuple, list)) or len(result) != 2):
            raise TestRequestRecordError()
        exit_code, digest = result
        if not _is_integer(exit_code) or not _is_digest(digest):
            raise TestRequestRecordError()
        entries.append({"exit_code": exit_code, "output_sha256": digest})
    return {"count": len(entries), "results": entries}


def validate_test_request_record(value):
    """Return True when ``value`` is exactly the record built above.

    Anything else raises :class:`TestRequestRecordError` with the fixed code.
    """
    if not isinstance(value, Mapping):
        raise TestRequestRecordError()
    if set(value) != _RECORD_KEYS:
        raise TestRequestRecordError()
    count = value["count"]
    entries = value["results"]
    if not isinstance(entries, list):
        raise TestRequestRecordError()
    if not _is_integer(count) or count != len(entries):
        raise TestRequestRecordError()
    for entry in entries:
        if not isinstance(entry, Mapping) or set(entry) != _RESULT_KEYS:
            raise TestRequestRecordError()
        if not _is_integer(entry["exit_code"]):
            raise TestRequestRecordError()
        if not _is_digest(entry["output_sha256"]):
            raise TestRequestRecordError()
    return True

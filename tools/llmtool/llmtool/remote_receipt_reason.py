"""A fixed, non-sensitive reason for a refused remote-test receipt (#3927).

The receipt validator refuses malformed results without keeping them, so a
repeated refusal cannot be diagnosed. This module classifies the refusal and
writes one line with a fixed reason word and the result's byte count; it never
prints any part of the result's own text.
"""

import json
import sys

PREFIX = 'REMOTE_TEST_RECEIPT_REFUSED'
NOT_BYTES = 'NOT_BYTES'
EMPTY = 'EMPTY'
TOO_LARGE = 'TOO_LARGE'
NOT_JSON = 'NOT_JSON'
FIELDS = 'FIELDS'
VALUE = 'VALUE'


def refusal_reason(raw, *, limit, shapes):
    """Return one fixed reason word for bytes the receipt validator refused.

    ``limit`` and ``shapes`` are the validator's own byte limit and accepted
    top-level field sets. The result's text is only decoded to classify it.
    """
    if type(raw) is not bytes:
        return NOT_BYTES
    if not raw:
        return EMPTY
    if len(raw) > limit:
        return TOO_LARGE
    try:
        receipt = json.loads(raw.decode('utf-8'))
    except Exception:
        return NOT_JSON
    if type(receipt) is not dict or set(receipt) not in shapes:
        return FIELDS
    return VALUE


def report_refusal(raw, *, limit, shapes, stream=None):
    """Write the one fixed refusal line to stderr and return its reason word."""
    reason = refusal_reason(raw, limit=limit, shapes=shapes)
    size = len(raw) if type(raw) is bytes else 0
    out = sys.stderr if stream is None else stream
    out.write('%s reason=%s bytes=%d\n' % (PREFIX, reason, size))
    return reason

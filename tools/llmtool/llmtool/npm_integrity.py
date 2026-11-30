"""Parse an npm integrity value of the form ``sha512-<base64>``.

Pure: no filesystem, environment, network or Git access. A valid value
returns the 2-tuple ``(algorithm, digest_length)``, the algorithm name and
the decoded digest length in bytes; every refusal is one of the fixed
codes below and never repeats any part of the input value.
"""

import base64
import binascii
import re

NPM_INTEGRITY_MALFORMED = 'NPM_INTEGRITY_MALFORMED'
NPM_INTEGRITY_MISSING_PREFIX = 'NPM_INTEGRITY_MISSING_PREFIX'
NPM_INTEGRITY_UNSUPPORTED_ALGORITHM = 'NPM_INTEGRITY_UNSUPPORTED_ALGORITHM'
NPM_INTEGRITY_INVALID_BASE64 = 'NPM_INTEGRITY_INVALID_BASE64'
NPM_INTEGRITY_WRONG_LENGTH = 'NPM_INTEGRITY_WRONG_LENGTH'

_SHA512 = 'sha512'
_SHA512_LENGTH = 64
# Standard base64 alphabet, padding (at most two '=') only at the end.
_BASE64 = re.compile(r'[A-Za-z0-9+/]*={0,2}')


def _decode_base64(text):
    """Return the decoded bytes, or ``None`` when ``text`` is not standard base64.

    Only the padded standard alphabet is accepted: character groups of
    four and padding restricted to the end.
    """
    if not text or len(text) % 4 or not _BASE64.fullmatch(text):
        return None
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None


def parse_npm_integrity(value):
    """Parse ``value`` as an npm integrity value of the form ``sha512-<base64>``.

    A valid value returns the 2-tuple ``('sha512', 64)``: the algorithm
    name and the decoded digest length in bytes. The checks run in a
    fixed order: the ``<algorithm>-`` prefix must be present, the
    algorithm must be exactly ``sha512``, the digest must be valid
    padded standard base64, and the decoded digest must be 64 bytes.
    Each failure is refused with a fixed code:
    ``NPM_INTEGRITY_MISSING_PREFIX``,
    ``NPM_INTEGRITY_UNSUPPORTED_ALGORITHM``,
    ``NPM_INTEGRITY_INVALID_BASE64`` or ``NPM_INTEGRITY_WRONG_LENGTH``.
    A non-string ``value`` is refused with ``NPM_INTEGRITY_MALFORMED``.
    Refusals never include any part of the input value.
    """
    if type(value) is not str:
        return NPM_INTEGRITY_MALFORMED
    algorithm, separator, digest = value.partition('-')
    if not separator or not algorithm:
        return NPM_INTEGRITY_MISSING_PREFIX
    if algorithm != _SHA512:
        return NPM_INTEGRITY_UNSUPPORTED_ALGORITHM
    decoded = _decode_base64(digest)
    if decoded is None:
        return NPM_INTEGRITY_INVALID_BASE64
    if len(decoded) != _SHA512_LENGTH:
        return NPM_INTEGRITY_WRONG_LENGTH
    return (_SHA512, _SHA512_LENGTH)

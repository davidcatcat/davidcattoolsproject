"""Decide artifact freshness for a source checkout or an installed artifact.

Pure: the function takes the install-mode decision, or its refusal code, and
the artifact identity result, and returns a fixed status. It performs no I/O
and does not consult the stale-source override.
"""

from .artifact_identity import (
    ARTIFACT_IDENTITY_MATCH,
    ARTIFACT_IDENTITY_MISMATCH,
    ARTIFACT_RECORD_MISSING,
    ARTIFACT_RECORD_UNREADABLE,
)
from .install_mode import ARTIFACT_ERROR_CODES, InstallDecision, InstallMode


FRESH = 'FRESH'
SOURCE_FRESHNESS_CHECK_REQUIRED = 'SOURCE_FRESHNESS_CHECK_REQUIRED'

LLMTOOL_ARTIFACT_IDENTITY_MISMATCH = 'LLMTOOL_ARTIFACT_IDENTITY_MISMATCH'
LLMTOOL_ARTIFACT_RECORD_MISSING = 'LLMTOOL_ARTIFACT_RECORD_MISSING'
LLMTOOL_ARTIFACT_RECORD_UNREADABLE = 'LLMTOOL_ARTIFACT_RECORD_UNREADABLE'
LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN = 'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN'

_IDENTITY_STATUS = {
    ARTIFACT_IDENTITY_MATCH: FRESH,
    ARTIFACT_RECORD_MISSING: LLMTOOL_ARTIFACT_RECORD_MISSING,
    ARTIFACT_RECORD_UNREADABLE: LLMTOOL_ARTIFACT_RECORD_UNREADABLE,
    ARTIFACT_IDENTITY_MISMATCH: LLMTOOL_ARTIFACT_IDENTITY_MISMATCH,
}


def decide_artifact_freshness(install_mode_result, identity_result):
    """Return the freshness status for one install-mode and identity result.

    ``install_mode_result`` is an ``InstallDecision`` or an install-mode
    refusal code. A source checkout always returns
    ``SOURCE_FRESHNESS_CHECK_REQUIRED`` so the existing source check still
    decides. An installed artifact is ``FRESH`` only on
    ``ARTIFACT_IDENTITY_MATCH``; every other identity result, every
    install-mode refusal, and any unrecognized input fails closed with an
    ``LLMTOOL_ARTIFACT_*`` status. Installed mode never returns an
    ``LLMTOOL_SOURCE_*`` code.
    """
    if isinstance(install_mode_result, InstallMode):
        install_mode_result = InstallDecision(mode=install_mode_result)
    if isinstance(install_mode_result, InstallDecision):
        if install_mode_result.mode is InstallMode.SOURCE:
            return SOURCE_FRESHNESS_CHECK_REQUIRED
        if install_mode_result.mode is InstallMode.INSTALLED:
            return _IDENTITY_STATUS.get(
                identity_result, LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN
            )
        return LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN
    if (isinstance(install_mode_result, str) and
            install_mode_result in ARTIFACT_ERROR_CODES):
        return install_mode_result
    return LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN

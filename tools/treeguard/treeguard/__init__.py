"""TreeGuard standalone package.

Importing this package has no side effects and performs no file, network, or
Git operations.
"""

from treeguard.codes import (
    KIND_EXIT_STATUS,
    OK,
    OUTCOME_CODES,
    UNSUPPORTED_PLATFORM_OR_FILESYSTEM,
    OutcomeInfo,
    OutcomeKind,
    UnknownOutcomeCodeError,
    lookup_outcome,
)

__version__ = "0.1.0"

__all__ = [
    "KIND_EXIT_STATUS",
    "OK",
    "OUTCOME_CODES",
    "OutcomeInfo",
    "OutcomeKind",
    "UNSUPPORTED_PLATFORM_OR_FILESYSTEM",
    "UnknownOutcomeCodeError",
    "__version__",
    "lookup_outcome",
]

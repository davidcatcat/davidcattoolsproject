"""TreeGuard: standalone tool with stable outcome codes and exit statuses.

Importing this package is pure: it defines the ``OutcomeKind`` enum and the
outcome codes and lookup defined in :mod:`treeguard.codes`, and touches no
file, network or Git.
"""
from treeguard.codes import (  # noqa: F401  (re-exported)
    OUTCOMES,
    OutcomeKind,
    UnknownCodeError,
    get_outcome,
)

__version__ = "0.1.0"

"""Pure fail-closed caller-session binding for review exchange.

The caller supplies every value, including the bound Developer session id and
the bound root. There is no default session or root constant. This module does
not read the environment, files, Git, ``gh`` or the network, and it does not
change the caller's session.

Design: docs/design/a13-1-github-target-identity-design.md section 6 item 3.
"""

from .task_review import reject


def require_bound_caller(live_session_id, bound_session_id, caller_root, bound_root):
    """Pass only for the bound Developer session in its bound root.

    Refuses with EXCHANGE_RECIPIENT_INVALID unless the live identifier is a
    non-empty string equal to the bound identifier and the caller root equals
    the bound root. The refusal carries only the code and never the offending
    value. Returns True on success.
    """
    if (type(live_session_id) is not str or not live_session_id or
            live_session_id != bound_session_id or caller_root != bound_root):
        reject('EXCHANGE_RECIPIENT_INVALID')
    return True

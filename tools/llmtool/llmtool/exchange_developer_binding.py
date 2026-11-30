"""Pure fail-closed binding check for review exchange Developer handoffs."""

from .task_lifecycle import Role
from .task_review import reject


def verify_developer_handoff(developer, bound_root, bound_session):
    """Verify that a handoff Developer matches the bound D6 root and session.

    The caller explicitly supplies either the bound native session or the bound
    logical session as ``bound_session``; this guard never selects between or
    conflates session types and performs no I/O. Refuses fail-closed with
    ``EXCHANGE_RECIPIENT_INVALID`` without exposing offending values.
    """
    role = getattr(developer, 'role', None)
    dev_root = getattr(developer, 'root', None)
    dev_session = getattr(developer, 'session_id', None)

    if (
        role is not Role.DEVELOPER
        or type(dev_root) is not str
        or type(bound_root) is not str
        or not dev_root.strip()
        or not bound_root.strip()
        or dev_root != bound_root
        or type(dev_session) is not str
        or type(bound_session) is not str
        or not dev_session.strip()
        or not bound_session.strip()
        or dev_session != bound_session
    ):
        reject('EXCHANGE_RECIPIENT_INVALID')

"""Pure fail-closed Reviewer D6 and session binding check for review exchange."""

from .task_lifecycle import Role
from .task_review import reject


def _non_empty_str(value):
    return isinstance(value, str) and bool(value.strip())


def validate_reviewer_binding(
    reviewer,
    developer,
    authored_by,
    bound_root,
    bound_session,
):
    """Verify that a review exchange handoff targets the bound Reviewer only.

    The caller supplies the bound Reviewer D6 root and session explicitly;
    this function never chooses a session source and performs no I/O.
    Refuses fail-closed with ``EXCHANGE_RECIPIENT_INVALID`` without including
    any offending value in the refusal.
    """
    if reviewer is None or developer is None:
        reject('EXCHANGE_RECIPIENT_INVALID')

    reviewer_role = getattr(reviewer, 'role', None)
    reviewer_root = getattr(reviewer, 'root', None)
    reviewer_session = getattr(reviewer, 'session_id', None)
    reviewer_agent_id = getattr(reviewer, 'agent_id', None)
    developer_agent_id = getattr(developer, 'agent_id', None)

    if reviewer_role is not Role.REVIEWER:
        reject('EXCHANGE_RECIPIENT_INVALID')

    if not _non_empty_str(bound_root) or not _non_empty_str(reviewer_root):
        reject('EXCHANGE_RECIPIENT_INVALID')
    if reviewer_root != bound_root:
        reject('EXCHANGE_RECIPIENT_INVALID')

    if not _non_empty_str(bound_session) or not _non_empty_str(reviewer_session):
        reject('EXCHANGE_RECIPIENT_INVALID')
    if reviewer_session != bound_session:
        reject('EXCHANGE_RECIPIENT_INVALID')

    if not _non_empty_str(developer_agent_id) or not _non_empty_str(reviewer_agent_id):
        reject('EXCHANGE_RECIPIENT_INVALID')
    if developer_agent_id == reviewer_agent_id:
        reject('EXCHANGE_RECIPIENT_INVALID')

    if authored_by is None or isinstance(authored_by, (str, bytes, dict)):
        reject('EXCHANGE_RECIPIENT_INVALID')
    try:
        is_authored = developer in authored_by
    except TypeError:
        reject('EXCHANGE_RECIPIENT_INVALID')
    if not is_authored:
        reject('EXCHANGE_RECIPIENT_INVALID')

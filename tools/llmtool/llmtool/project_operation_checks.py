"""Unsupported project-operation and trust-digest checks (A13.1 N20/N31).

Pure decision helpers for two refusal cases from
docs/design/a13-1-registration-trust-design.md (Tracking #2793):

* N20 -- a request to update, re-validate or unregister a project, or to
  roll back a migration, is refused with PROJECT_OPERATION_UNSUPPORTED;
  an operation name outside the fixed set is refused with the same code.
* N31 -- a project trust file whose digest differs between the start and
  the end of a run is refused with TRUST_CHANGED_DURING_RUN.

Both functions are pure: every input arrives as an argument, no file,
network or git I/O is performed, and the refusal style follows
project_trust_schema.py (raise TrustError through trust._fail with a
stable error code).
"""

from __future__ import annotations

from llmtool import trust

# Fixed set of project operation names the registration flow can be asked
# to perform (N20). A13.1 implements none of them, so every named
# operation is refused by check_project_operation.
_UNSUPPORTED_OPERATIONS = frozenset({
    "update_project",
    "revalidate_project",
    "unregister_project",
    "rollback_migration",
})


def check_project_operation(operation):
    """Refuse an unsupported project operation (N20).

    ``operation`` is the requested operation name. Each name in the fixed
    set ``_UNSUPPORTED_OPERATIONS`` (update a project, re-validate a
    project, unregister a project, roll back a migration) is refused with
    PROJECT_OPERATION_UNSUPPORTED because A13.1 supports no project
    mutation and no migration rollback. A name outside the fixed set --
    including a non-string -- is refused with the same code.
    """
    if type(operation) is not str or operation not in _UNSUPPORTED_OPERATIONS:
        trust._fail("PROJECT_OPERATION_UNSUPPORTED")
    trust._fail("PROJECT_OPERATION_UNSUPPORTED")


def check_trust_digest_unchanged(start_digest, end_digest):
    """Refuse a project trust file that changed during a run (N31).

    ``start_digest`` and ``end_digest`` are the byte digests taken from
    the project trust file at the start of the run and immediately after
    it. Equal byte digests pass. Anything else -- differing digests, or a
    digest that is not bytes -- is refused with TRUST_CHANGED_DURING_RUN
    so a run never trusts a file that changed underneath it.
    """
    if (
        type(start_digest) is not bytes
        or type(end_digest) is not bytes
        or start_digest != end_digest
    ):
        trust._fail("TRUST_CHANGED_DURING_RUN")

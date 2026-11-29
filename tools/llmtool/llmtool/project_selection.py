"""Project selection binding check for the A13.1 registry (section 2.5).

Binds an already-selected project key to its registered trust entry: the
key must be present in the registry, the sha256 of the supplied trust file
bytes must equal the registered digest, and the parsed project_id must
equal the key (cases N7, N8, N10 and the first half of N11; tracking
#2793). Key format validation is out of scope; the key is assumed already
checked. No file loading, git or network checks, or policy evaluation are
performed.
"""

from __future__ import annotations

import hashlib

from llmtool import trust


def check_project_selection(selected_key, registry, trust_bytes, project_id):
    """Check the project selection binding from section 2.5.

    selected_key: the selected project key, or None; its format is assumed
        already checked and is not validated here.
    registry: mapping from registered project key to trust_sha256.
    trust_bytes: the raw trust file bytes supplied for the selection.
    project_id: the project_id parsed from the trust file.

    Returns None on success; refuses with PROJECT_SELECTION_REQUIRED,
    PROJECT_NOT_REGISTERED, PROJECT_TRUST_DIGEST_MISMATCH or
    PROJECT_CONTEXT_MISMATCH.
    """
    if selected_key is None:
        trust._fail("PROJECT_SELECTION_REQUIRED")
    if selected_key not in registry:
        trust._fail("PROJECT_NOT_REGISTERED")
    if hashlib.sha256(trust_bytes).hexdigest() != registry[selected_key]:
        trust._fail("PROJECT_TRUST_DIGEST_MISMATCH")
    if project_id != selected_key:
        trust._fail("PROJECT_CONTEXT_MISMATCH")

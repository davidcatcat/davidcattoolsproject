"""Load llmtool's own repository trust.json regardless of project selection.

Always reads ``<home>/.config/llmtool/trust.json`` with the same checks,
refusals and :class:`llmtool.trust.TrustConfig` result type that
:func:`llmtool.trust.load_trust` produces when no project is selected.
Never reads ``LLMTOOL_PROJECT``, never consults the project registry, and
never reads or modifies ``trust._TRUST_CACHE``.
"""

from __future__ import annotations

import hashlib

from . import trust


def load_own_repository_trust(home=None, *, _allow_root=False):
    """Load and validate llmtool's own trust.json, ignoring project selection."""
    if trust.os.name != "posix" or trust.sys.platform.startswith("win"):
        trust._fail("TRUST_UNSUPPORTED_PLATFORM")
    if (not hasattr(trust.os, "getuid") or not hasattr(trust.os, "geteuid") or
            trust.os.getuid() != trust.os.geteuid() or
            (trust.os.geteuid() == 0 and not _allow_root)):
        trust._fail("TRUST_IDENTITY_INVALID")
    uid = trust.os.geteuid()
    if home is None:
        try:
            home = trust.pwd.getpwuid(uid).pw_dir
        except (KeyError, OSError):
            trust._fail("TRUST_HOME_INVALID")
    if (not trust._absolute_normalized(home) or
            trust.os.path.realpath(home) != home):
        trust._fail("TRUST_HOME_INVALID")
    raw = trust._read_trust_bytes(home, uid)
    value = trust._parse_document(raw)
    trust._validate_schema(value)
    trust._validate_roots(value, uid, home)
    trust._validate_tools(value["tools"], uid)
    if not trust._origins_consistent(value):
        trust._fail("TRUST_SCHEMA_INVALID")
    digest = hashlib.sha256(raw).hexdigest()
    return trust.TrustConfig(
        1, value["canonical_root"], value["workspace_root"], value["tasks_root"],
        trust._readonly(value["repository"]), trust._readonly(value["ci_trust"]),
        trust._readonly(value["tools"]), digest, trust._binding(value))


__all__ = ["load_own_repository_trust"]

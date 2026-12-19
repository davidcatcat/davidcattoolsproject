"""Refuse writes from an installed tree whose artifact is not verified fresh."""

from . import source_freshness
from .errors import LLMToolError


def require_fresh_install():
    """Refuse unless the install is a source checkout or a verified fresh artifact.

    A source checkout answers None and a verified installed tree answers FRESH;
    any other install_state answer refuses with its fixed LLMTOOL_ARTIFACT_*
    code, or LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN when it is not one. No
    environment variable or flag overrides the refusal.
    """
    state = source_freshness.install_state()
    if state is None or (type(state) is str and state == 'FRESH'):
        return
    if type(state) is str and state.startswith('LLMTOOL_ARTIFACT_'):
        code = state
    else:
        code = 'LLMTOOL_ARTIFACT_FRESHNESS_UNKNOWN'
    error = LLMToolError(code)
    error.completion_code = code
    raise error

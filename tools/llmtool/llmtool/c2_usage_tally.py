"""Pure tally for A11c C2 per-route usage counts.

Input is passed in as an argument: a list of run summaries.  This module
never touches the network, git or the filesystem.
"""

from collections.abc import Mapping

__all__ = [
    "KINDS",
    "OUTCOMES",
    "USAGE_CATEGORIES",
    "UNREADABLE",
    "summarize_runs",
]

KINDS = ("first", "repair", "retry", "correction")
OUTCOMES = ("success", "failure", "unknown")
USAGE_CATEGORIES = ("with_usage", "without_usage_with_reason",
                    "without_usage_without_reason")
UNREADABLE = "unreadable"

_ROUTE = "route"
_KIND = "kind"
_OUTCOME = "outcome"
_HAS_USAGE = "has_usage"
_REASON = "unknown_reason"
_MISSING = object()


def summarize_runs(run_summaries):
    """Tally per-route usage counts from run summaries.

    Parameters
    ----------
    run_summaries : list of mappings
        Each summary maps ``route`` to a non-empty string, ``kind`` to
        one of ``KINDS``, ``outcome`` to one of ``OUTCOMES``,
        ``has_usage`` to a bool and ``unknown_reason`` to a string or
        ``None``.  A run without usage is counted *with a reason* only
        when ``unknown_reason`` is a non-blank string; ``None`` or a
        blank string is *without a reason*.  A summary that is not a
        mapping, or that is missing a
        field or has a wrongly typed one, is counted in the per-route
        ``unreadable`` cell only when its route is itself readable; any
        other unreadable summary is counted under the top-level
        ``unreadable`` bucket.  Nothing is dropped silently.

    Returns
    -------
    dict
        ``routes`` maps each readable route string to its tally:
        ``run_count`` (readable runs), ``unreadable`` (summaries whose
        route read but whose other fields did not), ``with_usage``,
        ``without_usage_with_reason``, ``without_usage_without_reason``,
        ``splits`` (kind -> outcome -> usage category -> count) and
        ``usage_rate`` (``None`` when no run was readable for the
        route, else ``with_usage / run_count``).
        ``unreadable`` is the count of summaries whose route was missing
        or wrongly typed.  Every count is a plain int.
    """
    routes = {}
    unreadable = 0
    for summary in run_summaries:
        if not isinstance(summary, Mapping):
            unreadable += 1
            continue
        route = summary.get(_ROUTE)
        if not isinstance(route, str) or not route.strip():
            unreadable += 1
            continue
        entry = routes.get(route)
        if entry is None:
            entry = {"run_count": 0,
                     "unreadable": 0,
                     "with_usage": 0,
                     "without_usage_with_reason": 0,
                     "without_usage_without_reason": 0,
                     "splits": {kind: {outcome: {category: 0
                                                for category in USAGE_CATEGORIES}
                                       for outcome in OUTCOMES}
                                for kind in KINDS}}
            routes[route] = entry
        kind = summary.get(_KIND, _MISSING)
        outcome = summary.get(_OUTCOME, _MISSING)
        has_usage = summary.get(_HAS_USAGE, _MISSING)
        unknown_reason = summary.get(_REASON, _MISSING)
        if (kind is _MISSING or not isinstance(kind, str)
                or kind not in KINDS
                or outcome is _MISSING or not isinstance(outcome, str)
                or outcome not in OUTCOMES
                or has_usage is _MISSING
                or not isinstance(has_usage, bool)
                or unknown_reason is _MISSING
                or (unknown_reason is not None
                    and not isinstance(unknown_reason, str))):
            entry[UNREADABLE] += 1
            continue
        if has_usage:
            category = "with_usage"
        elif unknown_reason is not None and unknown_reason.strip():
            category = "without_usage_with_reason"
        else:
            category = "without_usage_without_reason"
        entry["run_count"] += 1
        entry[category] += 1
        entry["splits"][kind][outcome][category] += 1
    for entry in routes.values():
        if entry["run_count"]:
            entry["usage_rate"] = (
                entry["with_usage"] / entry["run_count"])
        else:
            entry["usage_rate"] = None
    return {"routes": routes, "unreadable": unreadable}

"""Pure read-only JSON view builders for TreeGuard registry records.

Documented input record fields (all required, non-empty ``str``):
    - ``worktree_path``
    - ``branch``
    - ``base``
    - ``head``
    - ``lease_state``

Documented summary fields for a valid record:
    - ``valid`` (``True``)
    - ``worktree_path``
    - ``branch``
    - ``base``
    - ``head``
    - ``lease_state``

Documented summary fields for an invalid record:
    - ``valid`` (``False``)
    - ``worktree_path`` (``str`` if present and valid, otherwise ``None``)
    - ``reason`` (upper-case reason constant)
    - ``field`` (offending field name, or ``None`` if the record is not a mapping)

Ordering in ``build_list_view``:
    Records with a valid non-empty ``str`` ``worktree_path`` appear first, sorted
    lexicographically by ``worktree_path`` (preserving original relative order
    for ties), followed by records without a valid ``worktree_path`` in their
    original relative order.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

CODE_LIST_OK = "TREEGUARD_LIST_OK"
CODE_LIST_HAS_INVALID = "TREEGUARD_LIST_HAS_INVALID"
CODE_INVALID_RECORDS = "TREEGUARD_RECORDS_INVALID"

CODE_STATUS_OK = "TREEGUARD_STATUS_OK"
CODE_STATUS_NOT_FOUND = "TREEGUARD_STATUS_NOT_FOUND"
CODE_STATUS_INVALID = "TREEGUARD_STATUS_INVALID"
CODE_STATUS_INVALID_PATH = "TREEGUARD_STATUS_INVALID_PATH"

REASON_NOT_MAPPING = "RECORD_NOT_MAPPING"
REASON_MISSING_FIELD = "RECORD_MISSING_FIELD"
REASON_WRONG_TYPE = "RECORD_WRONG_TYPE"
REASON_EMPTY_VALUE = "RECORD_EMPTY_VALUE"

REQUIRED_FIELDS = (
    "worktree_path",
    "branch",
    "base",
    "head",
    "lease_state",
)


def _is_record_sequence(records: object) -> bool:
    return isinstance(records, Sequence) and not isinstance(records, (str, bytes, bytearray))


def _is_non_empty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _extract_valid_path(record: Mapping[object, object]) -> str | None:
    raw_path = record.get("worktree_path")
    if _is_non_empty_str(raw_path):
        return str(raw_path)
    return None


def _summarise_record(record: object) -> tuple[dict[str, object], bool]:
    if not isinstance(record, Mapping):
        return (
            {
                "valid": False,
                "worktree_path": None,
                "reason": REASON_NOT_MAPPING,
                "field": None,
            },
            False,
        )

    maybe_path = _extract_valid_path(record)
    extracted: dict[str, str] = {}
    for field in REQUIRED_FIELDS:
        if field not in record:
            return (
                {
                    "valid": False,
                    "worktree_path": maybe_path,
                    "reason": REASON_MISSING_FIELD,
                    "field": field,
                },
                False,
            )
        value = record[field]
        if not isinstance(value, str):
            return (
                {
                    "valid": False,
                    "worktree_path": maybe_path,
                    "reason": REASON_WRONG_TYPE,
                    "field": field,
                },
                False,
            )
        if not value.strip():
            return (
                {
                    "valid": False,
                    "worktree_path": maybe_path,
                    "reason": REASON_EMPTY_VALUE,
                    "field": field,
                },
                False,
            )
        extracted[field] = str(value)

    summary: dict[str, object] = {
        "valid": True,
        "worktree_path": extracted["worktree_path"],
        "branch": extracted["branch"],
        "base": extracted["base"],
        "head": extracted["head"],
        "lease_state": extracted["lease_state"],
    }
    return summary, True


def build_list_view(records: object) -> dict[str, object]:
    """Build a JSON-serialisable list view from caller-supplied registry records."""
    if not _is_record_sequence(records):
        return {
            "code": CODE_INVALID_RECORDS,
            "count": 0,
            "records": [],
        }

    keyed_summaries: list[tuple[tuple[int, str, int], dict[str, object]]] = []
    has_invalid = False
    for index, record in enumerate(records):  # type: ignore[arg-type]
        summary, is_valid = _summarise_record(record)
        if not is_valid:
            has_invalid = True
        wt_path = summary.get("worktree_path")
        if isinstance(wt_path, str):
            sort_key = (0, wt_path, index)
        else:
            sort_key = (1, "", index)
        keyed_summaries.append((sort_key, summary))

    keyed_summaries.sort(key=lambda item: item[0])
    ordered_summaries = [item[1] for item in keyed_summaries]

    return {
        "code": CODE_LIST_HAS_INVALID if has_invalid else CODE_LIST_OK,
        "count": len(ordered_summaries),
        "records": ordered_summaries,
    }


def build_status_view(records: object, worktree_path: object) -> dict[str, object]:
    """Build a JSON-serialisable status view for one named worktree path."""
    if not _is_non_empty_str(worktree_path):
        return {
            "code": CODE_STATUS_INVALID_PATH,
            "worktree_path": None,
            "record": None,
        }

    target_path = str(worktree_path)
    if not _is_record_sequence(records):
        return {
            "code": CODE_INVALID_RECORDS,
            "worktree_path": target_path,
            "record": None,
        }

    for record in records:  # type: ignore[union-attr]
        if isinstance(record, Mapping):
            raw_path = record.get("worktree_path")
            if isinstance(raw_path, str) and raw_path == target_path:
                summary, is_valid = _summarise_record(record)
                return {
                    "code": CODE_STATUS_OK if is_valid else CODE_STATUS_INVALID,
                    "worktree_path": target_path,
                    "record": summary,
                }

    return {
        "code": CODE_STATUS_NOT_FOUND,
        "worktree_path": target_path,
        "record": None,
    }

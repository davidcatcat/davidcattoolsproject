"""Build TreeGuard command-line arguments from plain facts (issue #3989).

This module reads no file, environment, clock, process or network.
Given an operation name and a mapping of plain facts,
:func:`build_arguments` returns the arguments that ``python -m treeguard``
accepts for that operation, or a :class:`Refusal` with a stable code and no
arguments.

Facts use Python names; the command line uses TreeGuard's hyphenated spelling:

    create          name, path, branch, base (40-character commit id)
    retire-plan     name, optional generation, integrated_into, regenerable, expected_head
    retire-execute  retire-plan facts plus digest, backup_to, optional remove_seconds
    rebind          name, optional moved_computer
    verify          name
    status          name
    repair          name
    reconcile       none
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, List, Union

UNKNOWN_OPERATION = "UNKNOWN_OPERATION"
MISSING_FACT = "MISSING_FACT"
MALFORMED_FACT = "MALFORMED_FACT"
UNEXPECTED_FACT = "UNEXPECTED_FACT"

_COMMIT = re.compile(r"[0-9a-f]{40}")
_REF = re.compile(r"refs/[^\s]+")


@dataclass(frozen=True)
class Refusal:
    """A stable refusal: no arguments are produced."""

    code: str
    detail: str


def _text(value: Any) -> bool:
    """A non-empty single-line string that argparse will not read as an option."""
    return (
        isinstance(value, str)
        and value != ""
        and not value.startswith("-")
        and not any(char in value for char in "\x00\r\n")
    )


def _commit(value: Any) -> bool:
    return isinstance(value, str) and _COMMIT.fullmatch(value) is not None


def _digest(value: Any) -> bool:
    return _text(value) and not any(char.isspace() for char in value)


def _ref(value: Any) -> bool:
    return isinstance(value, str) and _REF.fullmatch(value) is not None


def _refs(value: Any) -> bool:
    if not isinstance(value, (list, tuple)):
        return False
    return all(_ref(ref) for ref in value)


def _positive_integer(value: Any) -> bool:
    return type(value) is int and value >= 1


def _boolean(value: Any) -> bool:
    return type(value) is bool


def _paths(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and all(_text(path) for path in value)


_RETIRE_OPTIONS = (("generation", _positive_integer), ("integrated_into", _refs),
                   ("regenerable", _paths), ("expected_head", _commit))


# operation -> (required facts, optional facts), each a tuple of (name, check).
_SPECS = {
    "create": (
        (("name", _text), ("path", _text), ("branch", _text), ("base", _commit)),
        (),
    ),
    "retire-plan": (
        (("name", _text),),
        _RETIRE_OPTIONS,
    ),
    "retire-execute": (
        (("name", _text), ("digest", _digest), ("backup_to", _text)),
        _RETIRE_OPTIONS + (("remove_seconds", _positive_integer),),
    ),
    "rebind": (
        (("name", _text),),
        (("moved_computer", _boolean),),
    ),
    "verify": (
        (("name", _text),),
        (),
    ),
    "status": (
        (("name", _text),),
        (),
    ),
    "repair": (
        (("name", _text),),
        (),
    ),
    "reconcile": (
        (),
        (),
    ),
}


def _describe(value: Any) -> str:
    return value if isinstance(value, str) else type(value).__name__


def _retire_options(arguments: List[str], facts: Mapping) -> None:
    if "generation" in facts:
        arguments.extend(("--generation", str(facts["generation"])))
    for ref in facts.get("integrated_into", ()):
        arguments.extend(("--integrated-into", ref))
    for path in facts.get("regenerable", ()):
        arguments.extend(("--regenerable", path))
    if "expected_head" in facts:
        arguments.extend(("--expected-head", facts["expected_head"]))
    if "remove_seconds" in facts:
        arguments.extend(("--remove-seconds", str(facts["remove_seconds"])))


def build_arguments(operation: Any, facts: Any) -> Union[List[str], Refusal]:
    """Return the TreeGuard arguments for one operation, or a :class:`Refusal`."""
    spec = _SPECS.get(operation) if isinstance(operation, str) else None
    if spec is None:
        return Refusal(UNKNOWN_OPERATION, _describe(operation))
    if not isinstance(facts, Mapping):
        return Refusal(MALFORMED_FACT, "facts")

    required, optional = spec
    allowed = {name for name, _ in required + optional}
    for key in facts:
        if key not in allowed:
            return Refusal(UNEXPECTED_FACT, _describe(key))
    for name, _ in required:
        if name not in facts:
            return Refusal(MISSING_FACT, name)
    for name, check in required + optional:
        if name in facts and not check(facts[name]):
            return Refusal(MALFORMED_FACT, name)

    if operation == "create":
        return ["create", facts["name"], "--path", facts["path"],
                "--branch", facts["branch"], "--base", facts["base"]]
    if operation == "retire-plan":
        arguments = ["retire-plan", facts["name"]]
        _retire_options(arguments, facts)
        return arguments
    if operation == "retire-execute":
        arguments = ["retire-execute", facts["name"]]
        _retire_options(arguments, facts)
        arguments.extend(("--digest", facts["digest"],
                          "--backup-to", facts["backup_to"]))
        return arguments
    if operation == "rebind" and facts.get("moved_computer", False):
        return ["rebind", facts["name"], "--moved-computer"]
    if operation in ("rebind", "verify", "status", "repair"):
        return [operation, facts["name"]]
    return ["reconcile"]

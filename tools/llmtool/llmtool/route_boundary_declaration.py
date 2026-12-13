"""Checked route boundary declarations (#4139).

This module only records what a route declares. Whether a declaration is
enough to grant command ability stays with the caller that judges routes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, NamedTuple

INVALID = 'ROUTE_BOUNDARY_DECLARATION_INVALID'
_POINTS = ('writes_confined', 'reads_confined', 'git_protected', 'network_confined')
_KEYS = _POINTS + ('mechanism',)
_MECHANISM_MAX = 200


class BoundaryDeclarationError(ValueError):
    """A declaration refusal carrying the module's one fixed code."""

    def __init__(self) -> None:
        super().__init__(INVALID)
        self.code = INVALID


class CheckedDeclaration(NamedTuple):
    declaration: dict[str, Any]
    digest: str


def check_boundary_declaration(value: Any) -> CheckedDeclaration:
    """Return a checked declaration and its canonical SHA-256 digest."""
    if not isinstance(value, Mapping) or set(value) != set(_KEYS):
        raise BoundaryDeclarationError()
    declaration = {key: value[key] for key in _KEYS}
    for point in _POINTS:
        if type(declaration[point]) is not bool:
            raise BoundaryDeclarationError()
    mechanism = declaration['mechanism']
    if (type(mechanism) is not str or not mechanism or
            len(mechanism) > _MECHANISM_MAX or not mechanism.isprintable()):
        raise BoundaryDeclarationError()
    canonical = json.dumps(
        declaration, ensure_ascii=False, sort_keys=True, separators=(',', ':')
    ).encode('utf-8')
    return CheckedDeclaration(declaration, hashlib.sha256(canonical).hexdigest())

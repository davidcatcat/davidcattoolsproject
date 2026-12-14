"""Checked route boundary declarations (#4139).

This module only records what a route declares. Whether a declaration is
enough to grant command ability stays with the caller that judges routes.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any, NamedTuple

INVALID = 'ROUTE_BOUNDARY_DECLARATION_INVALID'
_POINTS = ('writes_confined', 'reads_confined', 'git_protected', 'network_confined')
_KEYS = _POINTS + ('mechanism',)
_MECHANISM_MAX = 200
_NAME_RE = re.compile(r'\A[a-z][a-z0-9-]{0,31}\Z')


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


def evidence_for_place_and_route(value: Any, place: Any, route: Any) -> dict:
    """Return the eight evidence entries a declaration proves for a place.

    ``kind`` is ``'route'`` and ``probe_verified`` is ``False`` because a
    declaration is not a probe.
    """
    checked = check_boundary_declaration(value)
    for name in (place, route):
        if type(name) is not str or _NAME_RE.match(name) is None:
            raise BoundaryDeclarationError()
    return {
        'place': place,
        'route': route,
        'kind': 'route',
        'digest': checked.digest,
        'writes_confined': checked.declaration['writes_confined'],
        'reads_confined': checked.declaration['reads_confined'],
        'git_protected': checked.declaration['git_protected'],
        'network_confined': checked.declaration['network_confined'],
        'probe_verified': False,
    }

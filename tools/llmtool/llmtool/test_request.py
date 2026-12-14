"""Answer how one run may test its own work (#4139).

This module only answers the question. It runs no test, changes no prompt and
no setting. It deliberately uses no other ``llmtool`` module. Its only user is
``developer_place_selection`` (#4199), whose answer chooses the test line of
the Claude and OpenCode Developer prompts; the test request itself is not
built yet.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "INVALID",
    "NO_TESTS",
    "TESTS_IN_RUN_DIRECTORY",
    "TEST_REQUEST",
    "TestRequestError",
    "resolve_test_route",
    "test_place_for_request",
]

#: The one fixed code carried by every refusal.
INVALID = "TEST_REQUEST_INVALID"

#: Run the tests inside the run directory.
TESTS_IN_RUN_DIRECTORY = "tests_in_run_directory"
#: Ask the supervisor to run the listed tests at a test place.
TEST_REQUEST = "test_request"
#: Run no tests, because the run has no command tool.
NO_TESTS = "no_tests"

#: The empty list a deployment setting gives when it names no place.
DEFAULT_IN_RUN_PLACE_IDS: tuple[str, ...] = ()

#: The id form the place catalogue gives its ids.
_ID = re.compile(r"[a-z][a-z0-9-]{0,31}\Z")


class TestRequestError(ValueError):
    """An input this module cannot judge.

    The message is only the fixed code, so a refused value is never echoed.
    """

    code = INVALID

    def __init__(self) -> None:
        super().__init__(INVALID)


def _is_place_id(value: Any) -> bool:
    return type(value) is str and _ID.fullmatch(value) is not None


def resolve_test_route(
    commands_on: Any,
    place_id: Any,
    in_run_place_ids: Any = DEFAULT_IN_RUN_PLACE_IDS,
) -> str:
    """Return which way one run may test its own work.

    ``commands_on`` must be exactly ``True`` or ``False``. ``place_id`` must
    be an id in the place catalogue's form. ``in_run_place_ids`` must be a
    list or tuple of such ids; the empty list is valid and is the default, so
    a run with commands on always asks for a test request.
    """
    if type(commands_on) is not bool:
        raise TestRequestError()
    if not _is_place_id(place_id):
        raise TestRequestError()
    if not isinstance(in_run_place_ids, (list, tuple)):
        raise TestRequestError()
    for allowed in in_run_place_ids:
        if not _is_place_id(allowed):
            raise TestRequestError()
    if not commands_on:
        return NO_TESTS
    if place_id in in_run_place_ids:
        return TESTS_IN_RUN_DIRECTORY
    return TEST_REQUEST


def test_place_for_request(exact_head: Any, places: Any) -> dict | None:
    """Return the test place a test request may use, or ``None``.

    ``exact_head`` must be a list or tuple of place ids, ``places`` a
    mapping of place id to place. Only the first id counts: when its place
    is of kind ``'ssh'``, a new mapping of exactly that place's ``user``,
    ``host`` and ``repo_path`` comes back, and no later place is ever
    chosen. An empty list, a first place of another kind, an id the mapping
    does not hold, a place that lacks one of the three values, or
    arguments of the wrong kind give ``None``. Neither argument is changed.
    """
    if not isinstance(exact_head, (list, tuple)):
        return None
    if not exact_head:
        return None
    if not isinstance(places, dict):
        return None
    try:
        place = places.get(exact_head[0])
    except TypeError:
        return None
    if not isinstance(place, dict):
        return None
    if place.get('kind') != 'ssh':
        return None
    for key in ('user', 'host', 'repo_path'):
        if key not in place:
            return None
    return {'user': place['user'], 'host': place['host'],
            'repo_path': place['repo_path']}

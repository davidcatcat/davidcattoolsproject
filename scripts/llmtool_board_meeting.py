"""Advisor meeting room routes of the GUI board server.

The page (``meeting``) lets the Owner give a topic and then shows only what
needs the Owner: the advisors' questions and, at the end, both positions, so
the Owner can name who writes the meeting report. The meeting
itself is run by ``advisor_meeting.MeetingRoom``.

A POST here starts Claude and Codex runs on this machine and uses their quota,
so the routes follow the Terminal page: under the secret page token, loopback
only, and every POST must carry the Origin of this same page. The phone
listener serves none of them.
"""
from __future__ import annotations

import json

import advisor_meeting
import llmtool_board_term as board_term
from advisor_meeting import AdvisorError, MAX_CALLS, MAX_OWNER_ANSWERS, MAX_ROUNDS

BODY_MAX = 64 * 1024
POST_OPS = ("meeting-new", "meeting-answer", "meeting-report", "meeting-stop")
STATIC = ("meeting.js", "meeting.css")


def _json(handler, status, value, send_body=True):
    body = json.dumps(value, ensure_ascii=False).encode("utf-8") + b"\n"
    handler._send_reply(status, body, "application/json", send_body=send_body)


def state(handler, query, room, send_body=True):
    """meeting.json: the list of meetings and, with ``id``, one meeting in full."""
    _json(handler, 200, {"meetings": room.listing(),
                         "meeting": room.get(query.get("id")) if query.get("id") else None,
                         "limits": {"rounds": MAX_ROUNDS, "calls": MAX_CALLS,
                                    "owner_answers": MAX_OWNER_ANSWERS}}, send_body)


def post(handler, name, room):
    if not board_term.same_origin(handler):
        handler._send_reply(403, b"Forbidden\n")
        return
    try:
        size = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        size = -1
    if not 0 <= size <= BODY_MAX:
        handler._send_reply(400, b"Bad Request\n")
        return
    try:
        body = json.loads(handler.rfile.read(size) or b"{}")
    except ValueError:
        body = None
    if not isinstance(body, dict):
        handler._send_reply(400, b"Bad Request\n")
        return
    try:
        if name == "meeting-new":
            answer = {"ok": True, "id": room.start(body.get("topic"))}
        elif name == "meeting-answer":
            room.answer(body.get("id"), body.get("answer"))
            answer = {"ok": True}
        elif name == "meeting-report":
            room.report(body.get("id"), body.get("writer"), body.get("remarks") or "")
            answer = {"ok": True}
        else:
            room.stop(body.get("id"))
            answer = {"ok": True}
    except AdvisorError as error:
        _json(handler, 409 if error.code in ("MEETING_BUSY", "MEETING_NOT_WAITING",
                                             "MEETING_NOT_OPEN", "MEETING_NOT_IN_REVIEW") else 400,
              {"ok": False, "error": error.code})
        return
    _json(handler, 200, answer)

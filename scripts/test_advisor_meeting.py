"""Tests for the advisor meeting room: the meeting rules, the read-only Claude
call and the board routes, against stand-in advisors.

Run: python3 -B -m unittest discover -s scripts -p 'test_advisor_meeting.py'
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import advisor_meeting as am  # noqa: E402
import llmtool_board as board  # noqa: E402

D, A, Q = "\nSTATUS: DISAGREE", "\nSTATUS: AGREE", "\nSTATUS: QUESTION_FOR_OWNER"


class Scripted:
    """A stand-in advisor: gives its prepared replies in order and keeps what it was sent."""

    def __init__(self, replies):
        self.replies, self.sent = list(replies), []

    def ask(self, message):
        self.sent.append(message)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply, am.codex_advisor.reply_status(reply)


class RoomCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def room(self, claude=(), codex=(), sensitive=None):
        self.claude, self.codex = Scripted(claude), Scripted(codex)
        return am.MeetingRoom(self.tmp, sensitive=sensitive or (lambda text: False),
                              seats=lambda directory: {"claude": self.claude, "codex": self.codex})

    def held(self, room, topic="Split the module?"):
        meeting_id = room.start(topic)
        room.wait(meeting_id, 10)
        return room.get(meeting_id)


class MeetingRulesTest(RoomCase):
    def test_agreement_stops_for_the_owner_without_a_conclusion(self):
        room = self.room(["claude first" + D, "claude accepts" + A], ["codex first" + D, "codex accepts" + A])
        meeting = self.held(room)
        self.assertEqual((meeting["state"], meeting["outcome"]), ("REVIEW", "AGREED"))
        self.assertEqual(meeting["positions"],
                         {"claude": "claude accepts" + A, "codex": "codex accepts" + A})
        self.assertIsNone(meeting["report"])
        # First answers are independent: neither is shown the other's.
        self.assertNotIn("codex first", self.claude.sent[0])
        self.assertNotIn("claude first", self.codex.sent[0])
        self.assertIn("Split the module?", self.codex.sent[0])
        # Then each sees the other's reply; nobody is asked for a conclusion.
        self.assertIn("codex first", self.claude.sent[1])
        self.assertIn("claude first", self.codex.sent[1])
        self.assertEqual((len(self.claude.sent), len(self.codex.sent)), (2, 2))

    def test_owner_names_the_report_writer_and_adds_remarks(self):
        room = self.room(["a" + D, "b" + A], ["x" + D, "y" + A, "the report"])
        meeting = self.held(room)
        room.report(meeting["id"], "codex", "Use the smaller design.")
        room.wait(meeting["id"], 10)
        meeting = room.get(meeting["id"])
        self.assertEqual((meeting["state"], meeting["outcome"]), ("DONE", "AGREED"))
        self.assertEqual(meeting["report"], {"writer": "codex", "text": "the report",
                                             "remarks": "Use the smaller design."})
        self.assertIn("Use the smaller design.", self.codex.sent[2])
        self.assertIn("b", self.codex.sent[2])          # the other side's final position
        self.assertEqual(len(self.claude.sent), 2)      # only the named advisor writes
        self.assertEqual([(e["speaker"], e["kind"]) for e in meeting["entries"]][-2:],
                         [("owner", "remarks"), ("codex", "report")])
        with self.assertRaises(am.AdvisorError) as caught:
            room.report(meeting["id"], "claude")
        self.assertEqual(caught.exception.code, "MEETING_NOT_IN_REVIEW")

    def test_report_needs_a_known_writer_and_a_meeting_in_review(self):
        room = self.room(["a" + Q], ["x" + D])
        meeting = self.held(room)
        for writer, code in (("owner", "MEETING_WRITER_INVALID"), ("claude", "MEETING_NOT_IN_REVIEW")):
            with self.assertRaises(am.AdvisorError) as caught:
                room.report(meeting["id"], writer)
            self.assertEqual(caught.exception.code, code)

    def test_agreement_in_the_first_answers_does_not_end_the_discussion(self):
        room = self.room(["a" + A, "b" + A], ["x" + A, "y" + A])
        meeting = self.held(room)
        self.assertEqual(meeting["outcome"], "AGREED")
        self.assertEqual(len(self.claude.sent), 2)   # answer, then one exchange

    def test_three_rounds_without_agreement_reports_both_positions(self):
        room = self.room(["c%d" % n + D for n in range(4)], ["x%d" % n + D for n in range(4)])
        meeting = self.held(room)
        self.assertEqual((meeting["state"], meeting["outcome"]), ("REVIEW", "DISAGREED"))
        self.assertEqual(meeting["positions"], {"claude": "c3" + D, "codex": "x3" + D})
        self.assertEqual((len(self.claude.sent), len(self.codex.sent), meeting["rounds"]), (4, 4, 3))

    def test_question_waits_for_the_owner_then_both_get_the_answer(self):
        room = self.room(["a" + D, "b" + A], ["which budget?" + Q, "y" + A])
        meeting = self.held(room)
        self.assertEqual(meeting["state"], "WAITING_OWNER")
        self.assertEqual(meeting["questions"], [{"speaker": "codex", "text": "which budget?" + Q}])
        self.assertEqual(len(self.claude.sent), 1)   # nothing more runs while waiting
        room.answer(meeting["id"], "The small one.")
        room.wait(meeting["id"], 10)
        meeting = room.get(meeting["id"])
        self.assertEqual((meeting["state"], meeting["outcome"]), ("REVIEW", "AGREED"))
        for seat in (self.claude, self.codex):
            self.assertIn("The small one.", seat.sent[1])
        self.assertEqual(meeting["rounds"], 0)       # the answer step is not an exchange round

    def test_second_question_ends_the_discussion_for_the_owner(self):
        room = self.room(["a" + Q, "still unclear" + Q], ["x" + D, "y" + D])
        meeting = self.held(room)
        room.answer(meeting["id"], "An answer.")
        room.wait(meeting["id"], 10)
        meeting = room.get(meeting["id"])
        self.assertEqual((meeting["state"], meeting["outcome"]), ("REVIEW", "NEEDS_OWNER"))
        self.assertEqual(meeting["questions"][0]["text"], "still unclear" + Q)

    def test_failed_advisor_call_fails_the_meeting_with_its_code(self):
        room = self.room([am.AdvisorError("ADVISOR_TIMEOUT", "late")], ["x" + D])
        meeting = self.held(room)
        self.assertEqual(meeting["state"], "FAILED")
        self.assertIn("ADVISOR_TIMEOUT", meeting["error"])

    def test_one_meeting_at_a_time_and_stop(self):
        room = self.room(["a" + Q], ["x" + D])
        meeting = self.held(room)
        with self.assertRaises(am.AdvisorError) as caught:
            room.start("Another topic")
        self.assertEqual(caught.exception.code, "MEETING_BUSY")
        room.stop(meeting["id"])
        room.wait(meeting["id"], 10)
        self.assertEqual(room.get(meeting["id"])["state"], "STOPPED")
        with self.assertRaises(am.AdvisorError):
            room.answer(meeting["id"], "too late")

    def test_restart_keeps_a_meeting_in_review_and_it_can_still_get_its_report(self):
        room = self.room(["a" + D, "b" + A], ["x" + D, "y" + A])
        meeting = self.held(room)
        writer = Scripted(["late report"])
        again = am.MeetingRoom(self.tmp, sensitive=lambda text: False,
                               seats=lambda d: {"claude": writer, "codex": Scripted([])})
        self.assertEqual(again.get(meeting["id"])["state"], "REVIEW")
        again.report(meeting["id"], "claude")
        again.wait(meeting["id"], 10)
        self.assertEqual(again.get(meeting["id"])["report"]["text"], "late report")

    def test_restart_marks_an_open_meeting_interrupted(self):
        room = self.room(["a" + Q], ["x" + D])
        meeting = self.held(room)
        again = am.MeetingRoom(self.tmp, sensitive=lambda text: False, seats=lambda d: {})
        self.assertEqual(again.get(meeting["id"])["state"], "INTERRUPTED")
        self.assertEqual(again.listing()[0]["id"], meeting["id"])

    def test_refused_topic_starts_nothing(self):
        room = self.room(sensitive=lambda text: True)
        with self.assertRaises(am.AdvisorError) as caught:
            room.start("a topic the screen refuses")
        self.assertEqual(caught.exception.code, "ADVISOR_MESSAGE_SENSITIVE")
        for bad in ("", "   ", "x" * (am.MAX_TOPIC_CHARS + 1), None):
            with self.assertRaises(am.AdvisorError):
                self.room().start(bad)
        self.assertEqual(room.listing(), [])

    def test_unknown_ids_read_as_nothing(self):
        room = self.room()
        for bad in (None, "", "../x", "m20260101-000000-abcdef"):
            self.assertIsNone(room.get(bad))


FAKE_CLAUDE = """#!%s
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
with open(os.path.join(here, "claude-calls.jsonl"), "a") as log:
    log.write(json.dumps({"argv": argv, "stdin": sys.stdin.read()}) + "\\n")
flag = "--resume" if "--resume" in argv else "--session-id"
print(json.dumps({"result": "Looks fine.\\nSTATUS: AGREE", "is_error": False,
                  "session_id": argv[argv.index(flag) + 1]}))
"""


class ClaudeSeatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        with open(os.path.join(self.tmp, "claude"), "w") as stream:
            stream.write(FAKE_CLAUDE % sys.executable)
        os.chmod(os.path.join(self.tmp, "claude"), 0o755)
        self.seat = am.ClaudeSeat(self.tmp, cwd=self.tmp, environ={"PATH": self.tmp},
                                  timeout=30, sensitive=lambda text: False)

    def calls(self):
        with open(os.path.join(self.tmp, "claude-calls.jsonl")) as stream:
            return [json.loads(line) for line in stream]

    def test_read_only_tools_and_one_resumed_session(self):
        self.assertEqual(self.seat.ask("First question"), ("Looks fine." + A, "AGREE"))
        self.seat.ask("Second question")
        first, second = self.calls()
        for call in (first, second):
            self.assertEqual(call["argv"][call["argv"].index("--tools") + 1], "Read,Glob,Grep")
            self.assertIn("--restricted", call["argv"])
        session = first["argv"][first["argv"].index("--session-id") + 1]
        self.assertEqual(second["argv"][second["argv"].index("--resume") + 1], session)
        self.assertTrue(first["stdin"].startswith("You are the Claude advisor"))
        self.assertIn("with the Codex advisor", first["stdin"])
        self.assertEqual(second["stdin"], "Second question")

    def test_call_limit(self):
        for _ in range(am.MAX_CALLS):
            self.seat.ask("again")
        with self.assertRaises(am.AdvisorError) as caught:
            self.seat.ask("once more")
        self.assertEqual(caught.exception.code, "ADVISOR_CALL_LIMIT")
        self.assertEqual(len(self.calls()), am.MAX_CALLS)

    def test_missing_command(self):
        os.remove(os.path.join(self.tmp, "claude"))
        with self.assertRaises(am.AdvisorError) as caught:
            self.seat.ask("anyone there")
        self.assertEqual(caught.exception.code, "ADVISOR_CLAUDE_MISSING")


class RoutesTest(RoomCase):
    def serve(self, room, **options):
        server, url = board.make_board_server(lambda: b'{"cards":[]}', meetings=room, **options)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port, self.token = server.server_port, url.rstrip("/").rsplit("/", 1)[1]

    def call(self, method, name, body=None, origin=True, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = "http://127.0.0.1:%d" % self.port if origin is True else origin
        conn.request(method, "/%s/%s" % (token or self.token, name),
                     body=None if body is None else json.dumps(body), headers=headers)
        reply = conn.getresponse()
        data = reply.read()
        conn.close()
        return reply.status, data

    def test_page_start_answer_and_read(self):
        room = self.room(["a" + D, "b" + A, "the report"], ["budget?" + Q, "y" + A])
        self.serve(room)
        status, page = self.call("GET", "meeting")
        self.assertEqual(status, 200)
        self.assertIn("顧問會議室".encode("utf-8"), page)
        status, data = self.call("POST", "meeting-new", {"topic": "Split the module?"})
        self.assertEqual(status, 200)
        meeting_id = json.loads(data)["id"]
        room.wait(meeting_id, 10)
        self.assertEqual(self.call("POST", "meeting-new", {"topic": "Another"})[0], 409)
        state = json.loads(self.call("GET", "meeting.json?id=" + meeting_id)[1])
        self.assertEqual(state["meeting"]["state"], "WAITING_OWNER")
        self.assertEqual(state["limits"], {"rounds": 3, "calls": 6, "owner_answers": 1})
        self.assertEqual(self.call("POST", "meeting-answer",
                                   {"id": meeting_id, "answer": "The small one."})[0], 200)
        room.wait(meeting_id, 10)
        state = json.loads(self.call("GET", "meeting.json?id=" + meeting_id)[1])
        self.assertEqual((state["meeting"]["state"], state["meeting"]["outcome"]), ("REVIEW", "AGREED"))
        self.assertEqual(self.call("POST", "meeting-report", {"id": meeting_id, "writer": "nobody"})[0], 400)
        self.assertEqual(self.call("POST", "meeting-report",
                                   {"id": meeting_id, "writer": "claude", "remarks": ""})[0], 200)
        room.wait(meeting_id, 10)
        state = json.loads(self.call("GET", "meeting.json?id=" + meeting_id)[1])
        self.assertEqual(state["meeting"]["report"]["text"], "the report")
        self.assertEqual(state["meetings"][0]["id"], meeting_id)
        self.assertEqual(self.call("POST", "meeting-stop", {"id": meeting_id})[0], 409)

    def test_posts_need_this_pages_origin_and_token(self):
        room = self.room(["a" + D], ["x" + D])
        self.serve(room)
        body = {"topic": "Split the module?"}
        self.assertEqual(self.call("POST", "meeting-new", body, origin=False)[0], 403)
        self.assertEqual(self.call("POST", "meeting-new", body, origin="http://example.test")[0], 403)
        self.assertEqual(self.call("POST", "meeting-new", body, token="wrong")[0], 404)
        self.assertEqual(self.call("POST", "meeting-new", {"topic": ""})[0], 400)
        self.assertEqual(room.listing(), [])

    def test_no_room_no_routes(self):
        self.serve(None)
        self.assertEqual(self.call("GET", "meeting")[0], 404)
        self.assertEqual(self.call("GET", "meeting.json")[0], 404)
        self.assertEqual(self.call("POST", "meeting-new", {"topic": "x"})[0], 405)

    def test_terminal_only_server_has_no_room(self):
        self.serve(self.room(), mode="terminal", term_state_dir=os.path.join(self.tmp, "term"))
        self.assertEqual(self.call("GET", "meeting")[0], 404)
        self.assertEqual(self.call("POST", "meeting-new", {"topic": "x"})[0], 405)

    def test_phone_view_has_no_room(self):
        self.assertNotIn("meeting", board.PHONE_PAGES)
        self.assertFalse([name for name in board.PHONE_STATIC if name.startswith("meeting")])


if __name__ == "__main__":
    unittest.main()

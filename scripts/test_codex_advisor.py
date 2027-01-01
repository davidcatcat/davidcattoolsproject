"""Tests for the Codex advisor proof of concept, against a stand-in codex command.

Run: python3 -B -m unittest discover -s scripts -p 'test_codex_advisor.py'
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import codex_advisor as advisor  # noqa: E402

# A stand-in codex: records its arguments and input, then prints event lines.
FAKE = """#!%s
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "calls.jsonl"), "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "stdin": sys.stdin.read()}) + "\\n")
mode = open(os.path.join(here, "mode")).read().strip()
if mode == "fail":
    sys.exit(3)
print(json.dumps({"type": "thread.started", "thread_id": "other" if mode == "fork" else "thread-1"}))
print(json.dumps({"type": "item.completed",
                  "item": {"type": "agent_message", "text": "I see one risk.\\nSTATUS: DISAGREE"}}))
if mode != "cut":
    print(json.dumps({"type": "turn.completed", "usage": {}}))
"""


class CodexAdvisorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        self.state = os.path.join(self.tmp, "state")
        os.mkdir(self.bin)
        with open(os.path.join(self.bin, "codex"), "w") as stream:
            stream.write(FAKE % sys.executable)
        os.chmod(os.path.join(self.bin, "codex"), 0o755)
        self.mode("ok")

    def mode(self, value):
        with open(os.path.join(self.bin, "mode"), "w") as stream:
            stream.write(value)

    def calls(self):
        path = os.path.join(self.bin, "calls.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as stream:
            return [json.loads(line) for line in stream]

    def run_cli(self, command="ask", message="Should we split the module?", meeting="topic-1"):
        out, err = io.StringIO(), io.StringIO()
        argv = [command, "--meeting", meeting, "--state-root", self.state]
        if command == "ask":
            argv += ["--cwd", self.tmp]
        code = advisor.main(argv, environ={"PATH": self.bin, "HOME": self.tmp},
                            stdin=io.StringIO(message), stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()

    def transcript(self, meeting="topic-1"):
        with open(os.path.join(self.state, meeting, "transcript.md")) as stream:
            return stream.read()

    def test_first_call_is_read_only_and_recorded(self):
        code, out, err = self.run_cli()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("I see one risk.", out)
        self.assertIn("call 1 of 6, status DISAGREE", out)
        call = self.calls()[0]
        index = call["argv"].index("--sandbox")
        self.assertEqual(call["argv"][index + 1], "read-only")
        self.assertNotIn("resume", call["argv"])
        self.assertTrue(call["stdin"].startswith(advisor.PREAMBLE))
        self.assertTrue(call["stdin"].endswith("Should we split the module?"))
        record = self.transcript()
        self.assertIn("Should we split the module?", record)
        self.assertIn("I see one risk.", record)

    def test_later_call_resumes_the_same_conversation_without_preamble(self):
        self.run_cli()
        code, out, _ = self.run_cli(message="My reply to your risk.")
        self.assertEqual(code, 0)
        self.assertIn("call 2 of 6", out)
        call = self.calls()[1]
        index = call["argv"].index("resume")
        self.assertEqual(call["argv"][index + 1], "thread-1")
        self.assertEqual(call["argv"][call["argv"].index("--sandbox") + 1], "read-only")
        self.assertEqual(call["stdin"], "My reply to your risk.")

    def test_call_limit_refuses_the_seventh_call(self):
        for _ in range(advisor.MAX_CALLS):
            self.assertEqual(self.run_cli()[0], 0)
        code, out, err = self.run_cli()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("ADVISOR_CALL_LIMIT", err)
        self.assertEqual(len(self.calls()), advisor.MAX_CALLS)

    def test_meetings_are_counted_separately(self):
        self.run_cli()
        code, out, _ = self.run_cli(meeting="topic-2")
        self.assertEqual(code, 0)
        self.assertIn("call 1 of 6", out)
        self.assertNotIn("resume", self.calls()[1]["argv"])

    def test_sensitive_message_is_never_sent(self):
        with mock.patch.object(advisor, "_screen", return_value=lambda text: True):
            code, out, err = self.run_cli()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("ADVISOR_MESSAGE_SENSITIVE", err)
        self.assertEqual(self.calls(), [])

    def test_sensitive_reply_is_not_shown_or_kept(self):
        screen = lambda text: "I see one risk." in text  # noqa: E731
        with mock.patch.object(advisor, "_screen", return_value=screen):
            code, out, err = self.run_cli()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("ADVISOR_REPLY_WITHHELD", err)
        self.assertFalse(os.path.exists(os.path.join(self.state, "topic-1", "transcript.md")))

    def test_failed_codex_run_is_reported_and_counted(self):
        self.mode("fail")
        code, out, err = self.run_cli()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("ADVISOR_CODEX_FAILED", err)
        self.assertIn("1 of 6 calls used", self.run_cli(command="status")[1])

    def test_incomplete_answer_is_not_accepted(self):
        self.mode("cut")
        code, out, err = self.run_cli()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("ADVISOR_CODEX_FAILED", err)

    def test_different_conversation_on_resume_is_refused(self):
        self.run_cli()
        self.mode("fork")
        code, out, err = self.run_cli()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("ADVISOR_THREAD_CHANGED", err)

    def test_missing_codex_and_bad_input_are_refused(self):
        os.remove(os.path.join(self.bin, "codex"))
        self.assertIn("ADVISOR_CODEX_MISSING", self.run_cli()[2])
        self.assertIn("ADVISOR_MESSAGE_INVALID", self.run_cli(message="  \n")[2])
        self.assertIn("ADVISOR_MEETING_INVALID", self.run_cli(meeting="../x")[2])

    def test_reply_status(self):
        self.assertEqual(advisor.reply_status("Fine.\nSTATUS: AGREE\n"), "AGREE")
        self.assertEqual(advisor.reply_status("One thing.\nSTATUS: QUESTION_FOR_OWNER"),
                         "QUESTION_FOR_OWNER")
        self.assertEqual(advisor.reply_status("No marker here."), "UNKNOWN")
        self.assertEqual(advisor.reply_status("STATUS: MAYBE"), "UNKNOWN")


if __name__ == "__main__":
    unittest.main()

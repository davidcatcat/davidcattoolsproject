"""Who cannot work now (Owner 2026-12-09): the board's service list and the
pages' shared helper that draws those AIs and test machines half transparent."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import llmtool_board as board  # noqa: E402

WEB = os.path.join(HERE, "llmtool_board_web")
LINUX, MAC = (path for _key, path in board.CI_WORKFLOWS)


class FakeAvailability:
    """Stands in for llmtool.worker_availability: answers from a fixed table."""

    def __init__(self, paused=(), gw=None, broken=False):
        self.paused, self.gw, self.broken = set(paused), gw, broken

    def route_pause_code(self, store, worker):
        if self.broken:
            raise RuntimeError("unreadable")
        assert store.get_worker_observations() == {"view": 1}
        return "WORKER_ROUTE_PAUSED" if worker in self.paused else None

    def gw_agent_refusal(self, store):
        return self.gw


class FakeQuota:
    def __init__(self, holds):
        self.holds = holds

    def quota_hold_until(self, store, worker):
        return self.holds.get(worker)


def keys(entries):
    return [(e["kind"], e["key"], e["why"]) for e in entries]


class DispatchSwitchTests(unittest.TestCase):
    def test_reads_each_workers_switch(self):
        raw = json.dumps({"schema_version": 1, "workers": {
            "agy": {"dispatch": "PAUSED"}, "gw-agent": {"dispatch": "ALLOWED"},
            "claude-reviewer": {"dispatch": "OWNER_ASSIGNMENT_ONLY"},
            "codex-reviewer": {"dispatch": "paused"}}}).encode()
        self.assertEqual(board.dispatch_switches(raw), {
            "agy": "PAUSED", "gw-agent": "ALLOWED", "claude-reviewer": "OWNER_ASSIGNMENT_ONLY"})

    def test_an_unreadable_file_is_none_never_all_allowed(self):
        for raw in (None, b"", b"{", b'{"schema_version": 2, "workers": {}}',
                    b'{"schema_version": true, "workers": {}}', b'{"schema_version": 1}',
                    b'{"schema_version": 1, "workers": {}, "workers": {}}', b"[]"):
            self.assertIsNone(board.dispatch_switches(raw), raw)


class AiServiceTests(unittest.TestCase):
    def modules(self, **kw):
        return {"availability": FakeAvailability(**{k: v for k, v in kw.items() if k != "holds"}),
                "quota": FakeQuota(kw.get("holds", {}))}

    def test_every_ai_that_can_work_is_left_out(self):
        self.assertEqual(board.ai_service({"agy": "ALLOWED"}, {"view": 1}, self.modules()), [])

    def test_paused_switch_out_of_quota_and_paused_route(self):
        got = board.ai_service(
            {"codex-reviewer": "PAUSED", "claude-reviewer": "OWNER_ASSIGNMENT_ONLY"}, {"view": 1},
            self.modules(paused={"agy"}, holds={"claude-developer": "2026-12-09T12:00:00Z",
                                                "agy": "2026-12-09T13:00:00Z"}))
        self.assertEqual(keys(got), [("ai", "claude-developer", "quota"), ("ai", "agy", "down"),
                                     ("ai", "codex-reviewer", "paused")])
        self.assertEqual(got[0]["until"], "2026-12-09T12:00:00Z")
        self.assertEqual(got[0]["text"], "額度用完")
        self.assertEqual(got[2]["text"], "已停止派工")

    def test_the_owners_switch_wins_over_technical_state(self):
        got = board.ai_service({"agy": "PAUSED"}, {"view": 1},
                               self.modules(paused={"agy"}, holds={"agy": "2026-12-09T13:00:00Z"}))
        self.assertEqual(keys(got), [("ai", "agy", "paused")])

    def test_home_llm_gateway_holds(self):
        got = board.ai_service({}, {"view": 1}, self.modules(gw="WORKER_GW_AGENT_UNAVAILABLE"))
        self.assertEqual(keys(got), [("ai", "gw-agent", "down")])
        self.assertEqual(got[0]["text"], "連不上，已暫停")
        got = board.ai_service({}, {"view": 1}, self.modules(gw="WORKER_GW_AGENT_SECURITY_HOLD"))
        self.assertEqual(keys(got), [("ai", "gw-agent", "paused")])
        # an unknown availability is not a hold
        self.assertEqual(board.ai_service({}, {"view": 1}, self.modules(
            gw="WORKER_GW_AGENT_AVAILABILITY_UNKNOWN")), [])

    def test_unreadable_records_show_only_what_is_known(self):
        # no availability record: only the Owner's switches count
        self.assertEqual(keys(board.ai_service({"agy": "PAUSED"}, None, self.modules(paused={"gw-agent"}))),
                         [("ai", "agy", "paused")])
        # a reader that fails leaves that AI as it is
        self.assertEqual(board.ai_service(None, {"view": 1}, self.modules(broken=True)), [])
        self.assertEqual(board.ai_service(None, {"view": 1}, {}), [])


class MachineServiceTests(unittest.TestCase):
    ACTIVE = {LINUX: "active", MAC: "active"}

    def test_all_in_service(self):
        for backend in ("ec2", "ssh"):
            self.assertEqual(board.machine_service(backend, (100.0, ""), self.ACTIVE, "true"), [])
        self.assertEqual(board.machine_service(None, None, None, None), [])

    def test_ec2_unreachable_on_its_newest_run(self):
        for backend in ("ec2", "ssh"):
            got = board.machine_service(backend, (0.0, "SSH_FAILED"), self.ACTIVE, "true")
            self.assertEqual(keys(got), [("machine", "ec2", "down")])
            self.assertEqual(got[0]["until"], "1970-01-01T00:00:00Z")
            # busy is not out of service
            self.assertEqual(board.machine_service(backend, (0.0, "REMOTE_BUSY"), self.ACTIVE, "true"), [])

    def test_ec2_not_in_use_when_tests_go_elsewhere(self):
        for backend in ("github-hosted", "ci"):
            got = board.machine_service(backend, (0.0, "SSH_FAILED"), self.ACTIVE, "true")
            self.assertEqual(keys(got), [("machine", "ec2", "stopped")])
            self.assertEqual(got[0]["text"], "沒在用：測試改走 GitHub")

    def test_ci_switch_off_or_workflow_disabled(self):
        self.assertEqual(keys(board.machine_service(None, None, self.ACTIVE, "false")),
                         [("machine", "linux", "stopped"), ("machine", "mac", "stopped")])
        got = board.machine_service(None, None, {LINUX: "active", MAC: "disabled_manually"}, "true")
        self.assertEqual(keys(got), [("machine", "mac", "stopped")])
        self.assertEqual(got[0]["text"], "工作流程已停用")

    def test_ci_state_from_the_rest_answers(self):
        workflows = {"workflows": [{"path": LINUX, "state": "active"},
                                   {"path": MAC, "state": "disabled_manually"}, "junk"]}
        self.assertEqual(board.ci_state(workflows, {"value": "true"}),
                         ({LINUX: "active", MAC: "disabled_manually"}, "true"))
        for bad in ((None, {"value": "true"}), ({"workflows": []}, {"value": "true"}),
                    (workflows, {}), (workflows, None)):
            with self.assertRaises(ValueError):
                board.ci_state(*bad)

    def test_ci_source_reads_the_state_and_reports_a_failure(self):
        calls = []
        source = board.CiSource(read=lambda: {}, read_extra=lambda: (set(), [], 0),
                                read_ci_state=lambda: calls.append(1) or ({LINUX: "active"}, "true"))
        source.refresh()
        self.assertEqual(source.ci_state, ({LINUX: "active"}, "true"))
        source.refresh()   # read again only after SERVICE_REFRESH
        self.assertEqual(len(calls), 1)

        def broken():
            raise RuntimeError("HTTP 403")
        source = board.CiSource(read=lambda: {}, read_extra=lambda: (set(), [], 0),
                                read_ci_state=broken)
        source.refresh()
        self.assertIsNone(source.ci_state)
        self.assertIn("GITHUB_CI_STATE_UNAVAILABLE", source.problem)
        # a source given its own readers reads no CI state unless told to
        self.assertIsNone(board.CiSource(read=lambda: {}, read_extra=lambda: (set(), [], 0)).read_ci_state)


class Ec2LastTests(unittest.TestCase):
    @staticmethod
    def backend(entry):
        return "github-hosted" if entry.get("actions") else "ec2"

    @staticmethod
    def neutral_backend(entry):
        return "ci" if entry.get("actions") else "ssh"

    def test_newest_ec2_attempt_of_a_record(self):
        for backend_of in (self.backend, self.neutral_backend):
            record = {"remote_test_outcomes": [
                {"at": "2026-12-09T01:00:00Z", "result": "UNAVAILABLE", "code": "SSH_FAILED"},
                {"at": "2026-12-09T03:00:00Z", "result": "UNAVAILABLE", "code": "HOSTED_PENDING",
                 "actions": {"run_id": 1}}],
                "remote_test_receipts": [{"ended_at": "2026-12-09T00:00:00Z"}]}
            at, code = board._ec2_last(record, backend_of)
            self.assertEqual(code, "SSH_FAILED")
            record["remote_test_receipts"].append({"ended_at": "2026-12-09T02:00:00Z"})
            self.assertEqual(board._ec2_last(record, backend_of)[1], "")
            self.assertIsNone(board._ec2_last({}, backend_of))
        self.assertIsNone(board._ec2_last(record, None))

    def test_newest_across_records(self):
        self.assertEqual(board.newest_ec2({"a": {"ec2_last": [5.0, ""]}, "b": {"ec2_last": [9.0, "SSH_FAILED"]},
                                           "c": {"ec2_last": None}}), (9.0, "SSH_FAILED"))
        self.assertIsNone(board.newest_ec2({"a": {}}))


class BoardPayloadTests(unittest.TestCase):
    def test_a_test_board_reads_none_of_this_macs_records(self):
        b = board.Board(board.TaskScan(directory=os.devnull), process_source=lambda: [])
        self.assertEqual(b.service_source({}, None), ([], []))

    def test_the_service_list_goes_into_board_json(self):
        entry = board._service("ai", "agy", "paused", "已停止派工")
        b = board.Board(board.TaskScan(directory=os.devnull), process_source=lambda: [],
                        service_source=lambda summaries, ci: ([entry], ["X_PROBLEM"]))
        b.scan.scan = lambda now: {}
        b.scan.changed = lambda now: True
        payload = json.loads(b.refresh(now=1_800_000_000.0))
        self.assertEqual(payload["service"], [entry])
        self.assertIn("X_PROBLEM", payload["problems"])
        with open(os.path.join(WEB, "board_fields.json"), encoding="utf-8") as handle:
            table = json.load(handle)["sections"]
        self.assertEqual(table["top_level"]["service"]["section"], "service_item")
        self.assertEqual(set(table["service_item"]), set(entry))


NODE = shutil.which("node")
JS = r"""
const fs = require("fs"), vm = require("vm");
const box = { fetch: () => Promise.reject(new Error("no")) };
vm.runInNewContext(fs.readFileSync(process.argv[1], "utf8"), box);
const B = box.BoardCheck;
const d = { service: [
  { kind: "ai", key: "agy", why: "paused", text: "已停止派工", until: null },
  { kind: "ai", key: "codex-reviewer", why: "quota", text: "額度用完", until: "2026-12-09T04:05:00Z" },
  { kind: "machine", key: "ec2", why: "down", text: "連不上（最近一次測試）", until: "2026-12-09T04:05:00Z" }] };
const at = new Date("2026-12-09T04:05:00Z");
const hhmm = String(at.getHours()).padStart(2, "0") + ":" + String(at.getMinutes()).padStart(2, "0");
console.log(JSON.stringify({
  dev: B.serviceOf(d, "dev", "agy") && B.serviceOf(d, "dev", "agy").key,
  devOk: B.serviceOf(d, "dev", "claude"),
  rev: B.serviceSay(B.serviceOf(d, "rev", "codex")),
  revOk: B.serviceOf(d, "rev", "claude"),
  ec2: B.serviceSay(B.serviceOf(d, "machine", "ec2")),
  notMachine: B.serviceOf(d, "machine", "agy"),
  none: [B.serviceOf({}, "dev", "agy"), B.serviceOf(null, "dev", "agy"), B.serviceSay(null)],
  hhmm: hhmm }));
"""


@unittest.skipIf(NODE is None, "node is not installed")
class PageHelperTests(unittest.TestCase):
    def test_service_of_and_its_text(self):
        out = subprocess.run([NODE, "-e", JS, os.path.join(WEB, "board_check.js")],
                             capture_output=True, text=True, timeout=30, check=True).stdout
        got = json.loads(out)
        self.assertEqual(got["dev"], "agy")
        self.assertIsNone(got["devOk"])
        self.assertEqual(got["rev"], "額度用完，約 " + got["hhmm"] + " 恢復")
        self.assertIsNone(got["revOk"])
        self.assertEqual(got["ec2"], "連不上（最近一次測試）")   # only a quota hold names a time
        self.assertIsNone(got["notMachine"])
        self.assertEqual(got["none"], [None, None, ""])


class PageWiringTests(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(WEB, name), encoding="utf-8") as handle:
            return handle.read()

    def test_every_page_draws_the_service_list(self):
        home, office, page = self.read("home.js"), self.read("office.js"), self.read("board.js")
        for kind in ('"dev"', '"rev"'):
            self.assertIn("BoardCheck.serviceOf(d, " + kind, home)
        self.assertIn('BoardCheck.serviceOf(d, "dev", dk.route)', office)
        self.assertIn('BoardCheck.serviceOf(d, "rev", r.key)', office)
        self.assertIn('BoardCheck.serviceOf(d, "machine", mc.key)', office)
        for call in ('offSay("dev", c.route)', 'offSay("rev", r[0])', 'offSay("machine", x[0])'):
            self.assertIn(call, page)
        self.assertIn(".member.off .blob { opacity: .35; }", self.read("home.css"))
        self.assertIn(".v-bldg .v-fig.unavail, .v-bldg .v-robot.unavail { opacity: .4; }",
                      self.read("office.css"))
        self.assertIn(".office .who.off canvas, .office .bot.off { opacity: .4; }",
                      self.read("board.css"))


if __name__ == "__main__":
    unittest.main()

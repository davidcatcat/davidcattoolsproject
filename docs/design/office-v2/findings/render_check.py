"""Render the merged office page with made-up board.json data, under the real CSP, and check it."""
import json
import os
import subprocess
import sys

from playwright.sync_api import sync_playwright

WEB = "scripts/llmtool_board_web"
OUT = "."
CSP = ("default-src 'none'; frame-ancestors 'none'; form-action 'none'; "
       "script-src 'self'; style-src 'self'; connect-src 'self'")
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json"}
NOW = 1796528700.0
base = json.loads(subprocess.run([sys.executable, "scripts/llmtool_board.py", "--once", "--no-github"],
                                 capture_output=True, text=True).stdout)
N = [3700]


def card(column, step, route="claude", **kw):
    N[0] += 1
    n = N[0]
    c = {"id": "t%04d" % n, "short": "t%04d" % n, "column": column, "step": step, "step_text": step, "blocked": False,
         "title": "示意單 %d" % n, "goal": "", "issue": n, "pr": None, "route": route, "model": "", "repairs": 0, "verdict": "",
         "project": "llmtool", "line": "", "started": NOW - 3000, "work_seconds": 600.0, "dev_seconds": 300, "last": NOW - 60,
         "waiting_seconds": 30.0, "running": "", "tasks": 1, "events": [], "column_seconds": 400.0, "since_known": True, "stuck": False}
    c.update(kw)
    return c


def board(stage):
    N[0] = 3700
    cards = []
    for i in range(11):
        cards.append(card("issues", "ISSUE", "", kind="issue"))
    for i in range(10):
        cards.append(card("queued", "QUEUED", ""))
    cards += [card("developing", "DEVELOPER_RUNNING", "claude", running="developer"),
              card("developing", "DEVELOPER_RUNNING", "claude", running="developer"),
              card("developing", "DEVELOPER_RUNNING", "claude"),
              card("developing", "DEVELOPER_RUNNING", "agy", running="developer"),
              card("developing", "DEVELOPER_RUNNING", "gw-agent", running="developer")]
    mover = card("developing", "DEVELOPER_RUNNING", "opencode", running="developer")
    if stage >= 1:
        mover.update(column="testing", step="RUN_REMOTE_TEST", running="ec2", pr=3790)
    if stage >= 2:
        mover.update(column="reviewing", step="RECORD_REVIEW_RESULT", running="reviewer", review_by="codex-reviewer")
    cards.append(mover)
    cards += [card("testing", "RUN_REMOTE_TEST", "agy", running="ec2", pr=3781),
              card("testing", "RUN_REMOTE_TEST", "claude", pr=3782, ci={"linux": "running"}),
              card("testing", "RUN_REMOTE_TEST", "gw-agent", pr=3783),
              card("testing", "RUN_REMOTE_TEST", "opencode", pr=3784, repairs=1)]
    cards += [card("reviewing", "RECORD_REVIEW_RESULT", "agy", pr=3771, running="reviewer", review_by="codex-reviewer"),
              card("reviewing", "RECORD_REVIEW_RESULT", "gw-agent", pr=3772, running="reviewer", review_by="claude-reviewer"),
              card("reviewing", "DISPATCH_REVIEW", "claude", pr=3773), card("reviewing", "DISPATCH_REVIEW", "opencode", pr=3774),
              card("reviewing", "DISPATCH_REVIEW", "agy", pr=3775, stuck=True)]
    cards += [card("repairing", "WAITING_REPAIR", "agy", pr=3761, repairs=2, running="developer"),
              card("repairing", "REPAIR_REVIEW", "claude", pr=3762, repairs=1),
              card("repairing", "REPAIR_REVIEW", "gw-agent", pr=3763, repairs=3, debugs=1, rca=True),
              card("repairing", "REPAIR_REVIEW", "opencode", pr=3764, repairs=4, debugs=2)]
    cards += [card("repairing", "REPAIR_REVIEW", "agy", pr=3751, repairs=3, debugs=0, debug_now="codex-debug", debug_since=NOW - 500),
              card("repairing", "REPAIR_REVIEW", "claude", pr=3752, repairs=3, debugs=1, debug_now="claude-debug", debug_since=NOW - 90)]
    ship = card("merging", "READY_FOR_INTEGRATION", "claude", pr=3741, ready=True)
    if stage >= 1:
        ship.update(column="done", step="DONE")
    cards += [ship, card("merging", "READY_FOR_INTEGRATION", "gw-agent", pr=3742)]
    cards += [card("external", "RUN_REMOTE_TEST", "agy", pr=3731, stage="testing", wait="等 EC2 時段"),
              card("blocked", "WAITING_OWNER", "claude", pr=3732, blocked=True),
              card("blocked", "DEVELOPER_FAILED", "gw-agent", blocked=True)]
    d = dict(base)
    d.update(now=NOW + stage * 3, problems=[], cards=cards, pm={"line": "派工中", "state": "busy"}, issues_open=11,
             host={"load": 1.2, "cores": 8, "disk": 41, "free_gb": 120.0},
             consult=[{"room": "consult", "id": "c1", "ref": "#3690", "title": "拆單的主單", "text": "2 張子單進行中", "since": NOW - 4000, "state": "SPLIT"}],
             notices=[{"room": "notice", "id": "n1", "ref": "#3688", "title": "沒有成功結束", "text": "DROPPED", "since": NOW - 9000, "state": "DROPPED"}],
             advisor=[{"room": "advisor", "id": "a1", "ref": "PR #3699", "title": "獨立開發線", "text": "", "since": NOW - 700, "state": "OPEN"}])
    cnt = dict(base["counts"])
    for c in cards:
        if c["column"] in cnt:
            cnt[c["column"]] += 1
    d["counts"] = cnt
    return d


stage = [0]
errs, viol = [], []


def handle(route):
    name = route.request.url.split("://x/", 1)[1].split("?")[0] or "office"
    if name == "board.json":
        route.fulfill(status=200, body=json.dumps(board(stage[0]), ensure_ascii=False), content_type="application/json")
        return
    path = os.path.join(WEB, "office.html" if name == "office" else name)
    if not os.path.isfile(path):
        route.fulfill(status=404, body="")
        return
    route.fulfill(status=200, body=open(path, "rb").read(), headers={"Content-Type": TYPES.get(os.path.splitext(path)[1], "text/plain") + "; charset=utf-8",
                                                                  "Content-Security-Policy": CSP})


with sync_playwright() as p:
    b = p.chromium.launch()
    for name, vp in (("desk", {"width": 1480, "height": 1000}), ("phone", {"width": 390, "height": 844})):
        pg = b.new_page(viewport=vp, device_scale_factor=2 if name == "phone" else 1)
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("console", lambda m: m.type == "error" and viol.append(m.text[:160]))
        pg.route("http://x/**", handle)
        stage[0] = 0
        pg.goto("http://x/office")
        pg.wait_for_timeout(6000)
        pg.screenshot(path=f"{OUT}/{name}0.png", full_page=name == "phone")
        if name == "desk":
            stage[0] = 1
            for i in range(4):
                pg.wait_for_timeout(1800)
                pg.screenshot(path=f"{OUT}/move{i}.png")
            stage[0] = 2
            pg.wait_for_timeout(9000)
            pg.screenshot(path=f"{OUT}/desk2.png")
            print("problems:", pg.inner_text("#problems") if pg.locator("#problems:not([hidden])").count() else "(none)")
        pg.close()
    b.close()
print("page errors:", errs[:5])
print("console errors:", sorted(set(viol))[:8])

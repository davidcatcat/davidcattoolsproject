"""#3468: a chat TUI background worker that ends after its event loop is gone drops its result.

Each worker that hands a result back to the event loop is run in a real thread with
(a) no loop (``None``), (b) a closed loop, and (c) a live recording loop. In (a) and (b)
no exception may leave the worker thread; in (c) the result is handed back as before.
No credential-shaped data is used; collaborators are mocks.
"""

import asyncio
import contextlib
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import chat_tui, chat_tui_status, chat_tui_theme

KEY = "11111111-1111-4111-8111-111111111111"


class _RecordingLoop:
    """A live loop stand-in: records each handed-back callback by name."""

    def __init__(self):
        self.names = []

    def call_soon_threadsafe(self, callback, *args):
        self.names.append(getattr(callback, "__name__", repr(callback)))


def _bare_ui():
    """A ChatTUI without its application: workers only need the attributes set here."""
    ui = object.__new__(chat_tui.ChatTUI)
    ui.dev = False
    ui._pm_lock = threading.Lock()
    ui._pm_exiting = False
    ui._pm_unadopted = None
    ui._linker = None
    return ui


def _runtime(alive=None):
    runtime = Mock()
    runtime.send.return_value = [{"type": "TURN_END", "origin": None, "status": "OK"}]
    if alive is not None:
        runtime.is_alive.side_effect = alive
        runtime.background_turn.return_value = []
    return runtime


def _pm_api():
    api = Mock()
    api.read_history.return_value = []
    api.current_binding.return_value = {"native_session_id": "pm-session", "cwd": "/tmp/x"}
    api.runtime.return_value = _runtime()
    api.open_task_count.return_value = 0
    api.open_task_ids.return_value = []
    api.adopt_session.return_value = {"moved": [], "skipped": []}
    api.create_dedicated.return_value = {"native_session_id": "pm-new", "cwd": "/tmp/x"}
    return api


# name -> (expected hand-back callback name, call(ui, loop))
CASES = {
    "_read_list": ("finish_list", lambda ui, loop: ui._read_list(loop)),
    "_task_request": ("finish_task",
                      lambda ui, loop: ui._task_request("show", "task-x", "", False, loop)),
    "_request": ("finish_send", lambda ui, loop: ui._request("hello", threading.Event(), loop)),
    "_read_background": ("finish_background", lambda ui, loop: ui._read_background(loop, KEY)),
    "_read_task_view": ("finish_task_view", lambda ui, loop: ui._read_task_view(loop, 1, "t")),
    "_pm_handover": ("finish_pm_handover", lambda ui, loop: ui._pm_handover(
        {"old_session": "pm-old", "new_session": "pm-new", "cwd": "/tmp/x", "count": 1}, loop)),
    "_pm_new": ("finish_pm_new", lambda ui, loop: ui._pm_new("/tmp/x", None, None, None, loop)),
    "_pm_connect": ("finish_pm_connect",
                    lambda ui, loop: ui._pm_connect("pm-session", "/tmp/x", None, loop)),
    "_read_auto_resume": ("finish_auto_resume_read", lambda ui, loop: ui._read_auto_resume(
        object(), _runtime(), "pm-session", loop)),
    "_pm_disconnect": ("finish_pm_disconnect",
                       lambda ui, loop: ui._pm_disconnect(_runtime(), loop)),
    "_pm_history": ("finish_pm_history",
                    lambda ui, loop: ui._pm_history("pm-session", _runtime(), loop)),
    "_pm_turn": ("finish_pm_turn",
                 lambda ui, loop: ui._pm_turn(_runtime(), "hello", "key-1", loop, 1)),
    "_pm_watch": ("pm_background_end",
                  lambda ui, loop: ui._pm_watch(_runtime(alive=[True, False]), loop)),
}


@contextlib.contextmanager
def _isolated_collaborators():
    """Mock what the workers read, so nothing touches a real TaskStore, provider or git."""
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch.object(chat_tui, "task_store_absent", return_value=True))
        stack.enter_context(patch.object(chat_tui, "background_cli_invocation",
                                         contextlib.nullcontext))
        stack.enter_context(patch.object(chat_tui.ChatTUI, "_codex_pm_sessions",
                                         return_value=()))
        stack.enter_context(patch.object(chat_tui_status, "read_background", return_value=[]))
        stack.enter_context(patch.object(chat_tui_status, "read_attention", return_value=None))
        stack.enter_context(patch.object(chat_tui_status, "read_task_detail", return_value=None))
        stack.enter_context(patch.object(chat_tui_status, "task_detail_text",
                                         return_value="detail"))
        stack.enter_context(patch.object(chat_tui_theme, "repo_info",
                                         return_value=(None, None)))
        yield


def _run_worker(call, loop):
    """Run one worker in a real thread; return the exceptions that left the thread."""
    escaped = []
    ui = _bare_ui()
    ui.session = Mock()
    ui.session.send.return_value = "reply"
    ui.pm_api = _pm_api()
    with patch.object(threading, "excepthook", lambda args: escaped.append(args.exc_value)):
        thread = threading.Thread(target=call, args=(ui, loop), daemon=True)
        thread.start()
        thread.join(20)
    return ui, thread, escaped


class MissingLoopTests(unittest.TestCase):
    def check_dropped(self, loop):
        for name, (_expected, call) in CASES.items():
            with self.subTest(worker=name), _isolated_collaborators():
                _ui, thread, escaped = _run_worker(call, loop)
                self.assertFalse(thread.is_alive())
                self.assertEqual(escaped, [])

    def test_no_loop_ends_every_worker_without_raising(self):
        self.check_dropped(None)

    def test_closed_loop_ends_every_worker_without_raising(self):
        loop = asyncio.new_event_loop()
        loop.close()
        self.check_dropped(loop)

    def test_live_loop_still_receives_each_result(self):
        for name, (expected, call) in CASES.items():
            with self.subTest(worker=name), _isolated_collaborators():
                loop = _RecordingLoop()
                _ui, thread, escaped = _run_worker(call, loop)
                self.assertEqual(escaped, [])
                self.assertIn(expected, loop.names)

    def test_background_reader_posts_attention_then_background_when_loop_is_live(self):
        loop = _RecordingLoop()
        with _isolated_collaborators():
            _run_worker(CASES["_read_background"][1], loop)
        self.assertEqual(loop.names, ["finish_attention", "finish_background"])

    def test_background_reader_posts_nothing_when_loop_is_missing(self):
        with _isolated_collaborators():
            _ui, _thread, escaped = _run_worker(CASES["_read_background"][1], None)
        self.assertEqual(escaped, [])

    def test_unadopted_pm_runtime_is_closed_when_no_loop_can_adopt_it(self):
        runtime = _runtime()
        api = _pm_api()
        api.runtime.return_value = runtime
        ui = _bare_ui()
        ui.pm_api = api
        with _isolated_collaborators():
            ui._pm_connect("pm-session", "/tmp/x", None, None)
        runtime.close.assert_called_once()

    def test_repo_lookup_keeps_its_linker_when_the_loop_is_gone(self):
        loop = asyncio.new_event_loop()
        loop.close()
        for gone in (None, loop):
            with self.subTest(loop=gone), _isolated_collaborators():
                ui, _thread, escaped = _run_worker(lambda ui, lp: ui._lookup_repo(lp), gone)
                self.assertEqual(escaped, [])
                self.assertIsNotNone(ui._linker)

    def test_post_reports_whether_the_result_was_handed_back(self):
        ui = _bare_ui()
        live = _RecordingLoop()
        closed = asyncio.new_event_loop()
        closed.close()
        self.assertTrue(ui._post(live, ui.finish_list, ([], 0, None)))
        self.assertFalse(ui._post(None, ui.finish_list, ([], 0, None)))
        self.assertFalse(ui._post(closed, ui.finish_list, ([], 0, None)))


if __name__ == "__main__":
    unittest.main()

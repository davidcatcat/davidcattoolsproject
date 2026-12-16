"""#4366: a mouse event in a read pane is never mapped through rows of an older text.

Pinned on ``ConversationView`` alone (no window): between a text change and the next
drawing, a press and a drag map against rows of the current text; when the rows are
current, mapping, selection and copy are as before.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llmtool import chat_tui_view

WIDTH, HEIGHT = 20, 5


def ascii_width(_char):
    return 1   # every test text is plain ASCII


def make_view(text, following=True, layout=True):
    copies = []
    view = chat_tui_view.ConversationView(ascii_width, copier=lambda t: copies.append(t) or True)
    view.following = following
    view.set_text(text)
    if layout:
        view.layout(WIDTH, HEIGHT)
    return view, copies


def drawn_offset(text, following, pane_row, column):
    """Offset a freshly drawn pane of ``text`` maps the pointer cell to (the reference)."""
    reference, _copies = make_view(text, following)
    return reference.offset_at(reference.top + pane_row, column)


def stale_offset(old_text, new_text, following, pane_row, column):
    """Offset the old rows (of ``old_text``) would give for the pointer cell (the bug)."""
    old, _copies = make_view(old_text, following)
    row = max(0, min(old.top + pane_row, len(old.rows) - 1))
    _line, start, end = old.rows[row]
    return min(start + column, end, len(new_text))


LOADING = "Loading Task detail"
DETAIL = "\n".join("field %d: value %d" % (n, n) for n in range(8))
LINES = "\n".join("line %02d of output" % n for n in range(10))
GROWN = LINES + "\nline 10 of output\nline 11 of output\nline 12 of output"


class MouseAfterTextChangeTests(unittest.TestCase):
    def drag_before_drawing(self, old_text, new_text, following, press, drag, read_from_top=False):
        view, copies = make_view(old_text, following)
        view.set_text(new_text)                      # no drawing yet: the rows are old
        if read_from_top:
            # As the detail pane does after each text change (chat_tui ``_set_read_text``
            # keep=False, ``_show_detail``): a short loading text fitted the pane and
            # turned following on; the detail is read from its first line instead.
            view.top = view.top_offset = 0
            view.following = view.unseen = False
        self.assertFalse(view.rows_current())
        view.begin_drag(view.pointer_offset(*press))
        view.extend_drag(view.pointer_offset(*drag))
        copied = view.end_drag(view.head)
        self.assertTrue(view.wait_copy())
        return view, copies, copied

    def check(self, old_text, new_text, following, press, drag, read_from_top=False):
        start = drawn_offset(new_text, following, *press)
        end = drawn_offset(new_text, following, *drag)
        # The cells chosen discriminate: the old rows would anchor somewhere else.
        self.assertNotEqual(stale_offset(old_text, new_text, following, *press), start)
        view, copies, copied = self.drag_before_drawing(old_text, new_text, following, press,
                                                        drag, read_from_top)
        self.assertEqual(view.selected_range(), (start, end))
        self.assertEqual(copied, new_text[start:end])
        self.assertEqual(copies, [new_text[start:end]])
        self.assertEqual(view.text, new_text)           # the text is untouched

    def test_replaced_text_selects_the_text_under_the_pointer(self):
        # The Task detail going from its loading text to the full detail (read pane, top).
        self.check(LOADING, DETAIL, False, press=(2, 3), drag=(4, 9), read_from_top=True)
        self.assertEqual(DETAIL[drawn_offset(DETAIL, False, 2, 3):][:7], "ld 2: v")

    def test_growing_text_selects_the_text_under_the_pointer(self):
        # A following conversation that grew by three lines before the next drawing.
        self.check(LINES, GROWN, True, press=(0, 2), drag=(1, 7))
        self.assertEqual(GROWN[drawn_offset(GROWN, True, 0, 2):][:5], "ne 08")

    def test_press_before_drawing_and_drag_after_it_share_one_layout(self):
        view, _copies = make_view(LINES, True)
        view.set_text(GROWN)
        view.begin_drag(view.pointer_offset(0, 2))   # before the drawing
        view.layout(WIDTH, HEIGHT)                   # the drawing
        view.extend_drag(view.pointer_offset(1, 7))  # after it
        self.assertEqual(view.selected_range(), (drawn_offset(GROWN, True, 0, 2),
                                                 drawn_offset(GROWN, True, 1, 7)))

    def test_a_pane_never_laid_out_selects_nothing(self):
        view, copies = make_view(DETAIL, False, layout=False)
        self.assertIsNone(view.pointer_offset(1, 3))
        view.begin_drag(view.pointer_offset(1, 3))
        view.extend_drag(view.pointer_offset(3, 5))
        self.assertFalse(view.dragging)
        self.assertEqual(view.end_drag(None), "")
        self.assertIsNone(view.selected_range())
        self.assertTrue(view.wait_copy())
        self.assertEqual(copies, [])
        self.assertEqual(view.text, DETAIL)


class CurrentRowsUnchangedTests(unittest.TestCase):
    def test_current_rows_map_select_and_copy_as_before(self):
        view, copies = make_view(DETAIL, False)
        rows, top = view.rows, view.top
        self.assertTrue(view.ensure_layout())
        self.assertIs(view.rows, rows)               # no re-layout when the rows are current
        self.assertEqual(view.top, top)
        self.assertEqual(view.rows[2], (2, DETAIL.index("field 2"), DETAIL.index("\nfield 3")))
        start = view.pointer_offset(2, 3)
        self.assertEqual(start, view.offset_at(view.top + 2, 3))
        self.assertEqual(start, DETAIL.index("field 2") + 3)
        self.assertEqual(view.offset_at(2, 99), DETAIL.index("\nfield 3"))   # past the row end
        view.begin_drag(start)
        end = view.pointer_offset(4, 9)
        view.extend_drag(end)
        copied = view.end_drag(view.head)
        self.assertTrue(view.wait_copy())
        self.assertEqual(copied, DETAIL[start:end])
        self.assertEqual(copies, [copied])
        self.assertIs(view.rows, rows)

    def test_current_rows_click_and_double_click_as_before(self):
        view, copies = make_view(DETAIL, False)
        word = view.pointer_offset(1, 1)
        view.begin_drag(word)
        self.assertEqual(view.end_drag(word), "")
        view.begin_drag(view.pointer_offset(1, 1))
        self.assertEqual(view.end_drag(word), "field")
        self.assertTrue(view.wait_copy())
        self.assertEqual(copies, ["field"])


if __name__ == "__main__":
    unittest.main()

"""#3375: pin the docstring contract of ``contains_unsafe_controls``.

``llmtool/terminal.py`` guards untrusted text shown in task_review_part1,
diagnostics, context and feedback, but no test named that guard by its
contract. The docstring promises: allow ordinary Unicode whitespace; reject
controls and bidi formatting. Concretely:

* ordinary Unicode, including LF, CR and TAB, passes;
* C0 controls other than LF, CR and TAB are rejected;
* DEL is rejected;
* C1 controls are rejected;
* each bidi formatting character in the module's own ``_BIDI_CONTROLS``
  set is rejected;
* an empty string passes.

The bidi case iterates the module's own set, not a copied list. All test
text is synthetic; no production code is changed.
"""

import unittest

from llmtool.terminal import _BIDI_CONTROLS, contains_unsafe_controls


class ContainsUnsafeControlsContractTests(unittest.TestCase):
    def test_ordinary_unicode_passes(self):
        for text in (
            "hello world",
            "héllo wörld — «guillemets»",
            "測試 日本語 العربية",
            "digits 0123456789 and letters aBzZ",
            "punctuation !#$%&()*+,-./:;<=>?@[]^_`{|}~",
            "no-break \u00a0 and soft hyphen \u00ad",
        ):
            self.assertFalse(contains_unsafe_controls(text), text)

    def test_allowed_lf_cr_tab_pass(self):
        for text in ("\n", "\r", "\t"):
            self.assertFalse(contains_unsafe_controls(text), repr(text))
        self.assertFalse(contains_unsafe_controls("a\nb\rc\td\ne\r\nf"))

    def test_other_c0_controls_are_rejected(self):
        for code in range(0x00, 0x20):
            if code in (0x09, 0x0A, 0x0D):
                continue
            self.assertTrue(contains_unsafe_controls(chr(code)),
                            "U+%04X" % code)

    def test_del_is_rejected(self):
        self.assertTrue(contains_unsafe_controls("\x7f"))
        self.assertTrue(contains_unsafe_controls("a\x7fb"))

    def test_c1_controls_are_rejected(self):
        for code in range(0x7f, 0xa0):
            self.assertTrue(contains_unsafe_controls(chr(code)),
                            "U+%04X" % code)

    def test_each_bidi_character_in_the_module_set_is_rejected(self):
        self.assertTrue(_BIDI_CONTROLS)
        for char in _BIDI_CONTROLS:
            self.assertTrue(contains_unsafe_controls(char),
                            "U+%04X" % ord(char))

    def test_empty_string_passes(self):
        self.assertFalse(contains_unsafe_controls(""))

    def test_boundary_at_each_range_edge(self):
        # C0 range edges, 0x00 and 0x1F, are both rejected.
        self.assertTrue(contains_unsafe_controls("\x00"))
        self.assertTrue(contains_unsafe_controls("\x1f"))
        # The first code point outside C0 passes, as does the last one
        # before DEL.
        self.assertFalse(contains_unsafe_controls("\x20"))
        self.assertFalse(contains_unsafe_controls("\x7e"))
        # DEL/C1 range edges, 0x7F and 0x9F, are both rejected...
        self.assertTrue(contains_unsafe_controls("\x7f"))
        self.assertTrue(contains_unsafe_controls("\x9f"))
        # ...and the first code point past the C1 range passes.
        self.assertFalse(contains_unsafe_controls("\xa0"))

    def test_unsafe_character_in_ordinary_text_is_rejected(self):
        self.assertTrue(contains_unsafe_controls("hello\x1bworld"))
        self.assertTrue(contains_unsafe_controls("hello\x7fworld"))
        self.assertTrue(contains_unsafe_controls("hello\u202eworld"))


if __name__ == "__main__":
    unittest.main()
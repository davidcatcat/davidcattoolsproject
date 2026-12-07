"""Tests for treeguard.cli_output (issue #2787 R0).

Pins the fixed documented table: every documented outcome kind prints
its documented exit status with ``ok`` at zero and every other kind
non-zero and distinct; the output is one line of ASCII JSON with the
outcome kind and the code first and the other fields sorted, so the
same input always gives the same bytes; and an unknown outcome kind, a
malformed code, a reserved field name and an unsupported value type
each give the invalid-input line with its fixed code and never raise.

The tests are pure: they write nothing outside a temporary directory
(in fact, nothing at all), use no subprocess, network or environment
access, and import only the module under test plus the standard
library.  ``treeguard`` is imported by resolving the package root from
this test file, never from the cwd.
"""

import ast
import json
import sys
import typing
import unittest
from collections import UserDict
from collections.abc import Mapping
from pathlib import Path

_TREEGUARD_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_TREEGUARD_ROOT))

from treeguard.cli_output import (  # noqa: E402
    CODE_RE,
    EXIT_STATUSES,
    INVALID_INPUT_CODE,
    INVALID_INPUT_LINE,
    OutcomeKind,
    RESERVED_KEYS,
    render,
)


class _ReadOnlyMapping(Mapping):
    """A minimal read-only, non-dict flat mapping.

    Pins the F1 behaviour: ``render`` accepts any flat
    ``collections.abc.Mapping`` implementation, not only ``dict``.
    """

    def __init__(self, mapping):
        self._mapping = dict(mapping)

    def __getitem__(self, key):
        return self._mapping[key]

    def __iter__(self):
        return iter(self._mapping)

    def __len__(self):
        return len(self._mapping)


class ExitTableTest(unittest.TestCase):
    """Pin the fixed exit status table."""

    def test_documented_kinds_match_their_constants(self):
        self.assertEqual(
            list(OutcomeKind.all()),
            ["ok", "refused", "unknown", "invalid_input", "internal_error"])

    def test_exit_table_is_exact(self):
        self.assertEqual(EXIT_STATUSES, {
            OutcomeKind.OK: 0,
            OutcomeKind.REFUSED: 1,
            OutcomeKind.UNKNOWN: 2,
            OutcomeKind.INVALID_INPUT: 3,
            OutcomeKind.INTERNAL_ERROR: 4,
        })

    def test_ok_is_zero_and_others_nonzero_distinct(self):
        self.assertEqual(EXIT_STATUSES[OutcomeKind.OK], 0)
        others = [status for kind, status in EXIT_STATUSES.items()
                  if kind != OutcomeKind.OK]
        self.assertTrue(all(status != 0 for status in others))
        self.assertEqual(len(set(others)), len(others))

    def test_each_kind_gives_its_documented_exit_status(self):
        for kind, status in EXIT_STATUSES.items():
            line, exit_status = render(kind, "TEST_CODE")
            self.assertEqual(exit_status, status, kind)
            self.assertEqual(json.loads(line)["kind"], kind, kind)


class JsonLineTest(unittest.TestCase):
    """Pin the JSON line: one ASCII line, kind and code first, sorted."""

    def test_ok_has_no_extra_fields(self):
        line, _ = render(OutcomeKind.OK, "OK")
        self.assertEqual(line, '{"kind":"ok","code":"OK"}')
        self.assertEqual(json.loads(line), {"kind": "ok", "code": "OK"})

    def test_kind_and_code_come_first_then_sorted_fields(self):
        line, _ = render(
            OutcomeKind.REFUSED, "NO_PERMISSION",
            {"zeta": "v", "alpha": 1, "mid": ["a", "b"]})
        self.assertEqual(
            line,
            '{"kind":"refused","code":"NO_PERMISSION","alpha":1,'
            '"mid":["a","b"],"zeta":"v"}')

    def test_none_and_string_list_values(self):
        line, _ = render(
            OutcomeKind.UNKNOWN, "PATH_2",
            {"missing": None, "paths": ["a", "b"], "empty": []})
        self.assertEqual(
            line,
            '{"kind":"unknown","code":"PATH_2","empty":[],'
            '"missing":null,"paths":["a","b"]}')

    def test_integer_and_boolean_values(self):
        line, _ = render(
            OutcomeKind.INTERNAL_ERROR, "STACK", {"count": 2, "fatal": True})
        self.assertEqual(
            line,
            '{"kind":"internal_error","code":"STACK","count":2,'
            '"fatal":true}')

    def test_output_is_ascii_and_single_line(self):
        line, _ = render(
            OutcomeKind.OK, "OK", {"note": "\u00e9\u65e5", "path": "a\nb"})
        self.assertEqual(line.encode("ascii"), line.encode())
        self.assertNotIn("\n", line)
        self.assertNotIn("\r", line)
        self.assertNotIn("\x00", line)
        # ASCII-escaped: the raw non-ASCII characters never appear.
        self.assertNotIn("\u00e9", line)
        self.assertNotIn("\u65e5", line)
        self.assertIn("\\u00e9", line)

    def test_same_input_always_gives_the_same_bytes(self):
        kwargs = {"extra": {"k2": ["b", "a"], "k1": None, "k0": -7}}
        first = render(OutcomeKind.REFUSED, "SAME", **kwargs)
        for _ in range(3):
            self.assertEqual(render(OutcomeKind.REFUSED, "SAME", **kwargs),
                             first)
        self.assertIsInstance(first[0], str)
        self.assertIsInstance(first[1], int)

    def test_keys_are_sorted_not_insertion_order(self):
        line, _ = render(
            OutcomeKind.OK, "OK", {"one": 1, "two": 2, "three": 3})
        self.assertEqual(
            list(json.loads(line)), ["kind", "code", "one", "three", "two"])

    def test_accepts_any_flat_mapping(self):
        # The contract says "flat mapping": any Mapping implementation,
        # not just dict -- UserDict and a custom read-only Mapping are
        # accepted and give the same line as the dict with the same
        # contents.
        expected = ('{"kind":"ok","code":"OK","a":1,"m":["x"],"n":null}',
                    0)
        for extra in (
            {"a": 1, "m": ["x"], "n": None},
            UserDict({"a": 1, "m": ["x"], "n": None}),
            _ReadOnlyMapping({"a": 1, "m": ["x"], "n": None}),
        ):
            self.assertEqual(
                render(OutcomeKind.OK, "OK", extra), expected,
                type(extra).__name__)


class InvalidInputTest(unittest.TestCase):
    """Each invalid-input case gives the fixed line and never raises."""

    def assertInvalid(self, result):
        line, exit_status = result
        self.assertEqual(exit_status, 3)
        self.assertEqual(line, INVALID_INPUT_LINE)
        self.assertEqual(
            line,
            '{"kind":"invalid_input","code":"INVALID_INPUT"}')
        self.assertEqual(json.loads(line),
                         {"kind": "invalid_input",
                          "code": "INVALID_INPUT"})
        self.assertNotIn("\n", line)

    def test_fixed_code_and_line(self):
        self.assertEqual(INVALID_INPUT_CODE, "INVALID_INPUT")
        self.assertInvalid((INVALID_INPUT_LINE, 3))

    def test_unknown_outcome_kind(self):
        self.assertInvalid(render("maybe", "OK"))
        self.assertInvalid(render("ok ", "OK"))
        self.assertInvalid(render("OK", "OK"))
        self.assertInvalid(render(None, "OK"))
        self.assertInvalid(render(5, "OK"))
        self.assertInvalid(render(["ok"], "OK"))

    def test_malformed_code(self):
        for code in ("", "lower", "MiXed", "WITH-DASH", "WITH DASH",
                     "WITH.DOT", "UNICODE_\u00e9", "trailing-", "\nOK",
                     None, 1):
            self.assertInvalid(render(OutcomeKind.OK, code))

    def test_code_re_allows_upper_letters_digits_underscores(self):
        for code in ("A", "OK", "PATH_2", "_LEAD", "9"):
            self.assertTrue(CODE_RE.fullmatch(code), code)
            line, status = render(OutcomeKind.OK, code)
            self.assertEqual(status, 0)
            self.assertIn('"code":"%s"' % code, line)
        for code in ("", "a", "A-B", "A B", "A.B", "ok", "A\u00e9"):
            self.assertIsNone(CODE_RE.fullmatch(code), code)

    def test_reserved_field_names(self):
        self.assertEqual(tuple(RESERVED_KEYS), ("kind", "code"))
        for key in RESERVED_KEYS:
            self.assertInvalid(render(OutcomeKind.OK, "OK", {key: "x"}))
            self.assertInvalid(render(OutcomeKind.OK, "OK",
                                       {"ok": 1, key: None}))

    def test_unsupported_value_types(self):
        bad_values = (
            1.5,                                    # float
            {"nested": 1},                          # dict
            (1, 2),                                 # tuple
            [1],                                    # list of ints
            ["ok", 2],                              # mixed list
            b"raw",                                 # bytes
            object(),                               # arbitrary object
        )
        for value in bad_values:
            self.assertInvalid(render(OutcomeKind.OK, "OK", {"v": value}))

    def test_extra_must_be_a_mapping(self):
        self.assertInvalid(render(OutcomeKind.OK, "OK", extra=["a"]))
        self.assertInvalid(render(OutcomeKind.OK, "OK", extra="a"))
        self.assertInvalid(render(OutcomeKind.OK, "OK", extra=42))
        # Only the exact reserved names are rejected; the field "ok"
        # is allowed because it is not a reserved key.
        line, status = render(OutcomeKind.OK, "OK",
                              extra={"ok": 1, "b": 2, "c": 3})
        self.assertEqual(status, 0)
        self.assertEqual(line,
                         '{"kind":"ok","code":"OK","b":2,"c":3,"ok":1}')

    def test_non_string_field_key(self):
        self.assertInvalid(render(OutcomeKind.OK, "OK", {1: "x"}))
        self.assertInvalid(render(OutcomeKind.OK, "OK", {None: "x"}))

    def test_invalid_input_never_raises_on_odd_input(self):
        invalid_calls = (
            lambda: render(OutcomeKind.OK, "OK", {1: "x"}),
            lambda: render(None, None, {"a": None, "b": []}),
            lambda: render(object, object, object),
        )
        for make_call in invalid_calls:
            self.assertInvalid(make_call())
        # Signature mismatches are caller errors, not module errors.
        with self.assertRaises(TypeError):
            render(OutcomeKind.OK, "OK", None, {"a": 1})
        with self.assertRaises(TypeError):
            render(OutcomeKind.OK, "OK", **{"nope": 1})


class TypeAnnotationTest(unittest.TestCase):
    """Pin the typed public API (review finding F1).

    The module defers annotation evaluation (PEP 563), so the stored
    annotation strings are the contract: ``render`` takes the outcome
    kind, the stable code and an optional flat mapping and returns
    ``tuple[str, int]``; the :class:`OutcomeKind` constants are
    declared ``str``.
    """

    def test_render_annotations_are_pinned(self):
        self.assertEqual(
            render.__annotations__,
            {"outcome_kind": "str", "code": "str",
             "extra": "Mapping[str, object] | None",
             "return": "tuple[str, int]"})

    def test_module_defers_annotations(self):
        # Unevaluated (string) annotations prove PEP 563 deferral, so
        # the public API stays typed on interpreters whose runtime
        # generics syntax is newer than the annotation.
        self.assertIsInstance(render.__annotations__["return"], str)
        source = ((_TREEGUARD_ROOT / "treeguard" / "cli_output.py")
                  .read_text(encoding="utf-8"))
        self.assertIn("from __future__ import annotations", source)

    def test_outcome_kind_constants_are_declared_str(self):
        for name in ("OK", "REFUSED", "UNKNOWN", "INVALID_INPUT",
                     "INTERNAL_ERROR"):
            self.assertEqual(OutcomeKind.__annotations__[name],
                             "str", name)

    def test_outcome_kind_all_return_type(self):
        all_func = getattr(OutcomeKind.__dict__["all"],
                           "__func__",
                           OutcomeKind.__dict__["all"])
        self.assertEqual(all_func.__annotations__["return"],
                         "tuple[str, ...]")

    def test_outcome_kind_annotations_resolve(self):
        hints = typing.get_type_hints(OutcomeKind)
        for name in ("OK", "REFUSED", "UNKNOWN", "INVALID_INPUT",
                     "INTERNAL_ERROR"):
            self.assertIs(hints[name], str, name)

    @unittest.skipUnless(sys.version_info >= (3, 10),
                         "PEP 604 runtime unions need 3.10+")
    def test_render_annotations_resolve(self):
        hints = typing.get_type_hints(render)
        self.assertIs(hints["outcome_kind"], str)
        self.assertIs(hints["code"], str)
        self.assertEqual(hints["return"], tuple[str, int])
        self.assertEqual(hints["extra"],
                         typing.Optional[Mapping[str, object]])


class PurityTest(unittest.TestCase):
    """The module stays pure: standard library imports only."""

    @classmethod
    def setUpClass(cls):
        cls.source = (_TREEGUARD_ROOT / "treeguard" / "cli_output.py"
                      ).read_text(encoding="utf-8")

    def test_module_imports_only_json_and_re(self):
        tree = ast.parse(self.source)
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.append(node.module or "")
        self.assertEqual(sorted(imported),
                         ["__future__", "collections.abc", "json", "re"])

    def test_loaded_module_closes_over_no_treeguard(self):
        # The AST check above proves the module imports only __future__,
        # json and re, so its closure can contain no other TreeGuard
        # module.
        # Re-verify the loaded namespace at runtime.
        module = sys.modules["treeguard.cli_output"]
        stray = [name for name in vars(module)
                 if name.startswith("treeguard")]
        self.assertEqual(stray, [])

    def test_source_has_no_io_or_network_calls(self):
        for banned in ("os.environ", "os.getenv", "subprocess", "socket",
                       "urllib", "http.client", "tempfile", "shutil",
                       "open("):
            self.assertNotIn(banned, self.source, banned)


if __name__ == "__main__":
    unittest.main()

import unittest

from llmtool.codex_event_lines import iter_event_lines


class CodexEventLinesTest(unittest.TestCase):
    def test_line_split_across_chunks_yielded_once(self):
        out = list(iter_event_lines([b"ab", b"cd", b"ef\nxy", b"z\n"], 100))
        self.assertEqual(out, [b"abcdef", b"xyz"])

    def test_only_newline_splits(self):
        data = "a\u2028b\rc".encode("utf-8")
        out = list(iter_event_lines([data + b"\n", b"next\n"], 100))
        self.assertEqual(out, [data, b"next"])

    def test_overlong_line_skipped_and_counted(self):
        stats = {}
        out = list(iter_event_lines([b"ok\n", b"x" * 5, b"y" * 5, b"\nafter\n"], 6, stats))
        self.assertEqual(out, [b"ok", b"after"])
        self.assertEqual(stats["skipped"], 1)

    def test_line_of_exact_max_is_kept(self):
        stats = {}
        out = list(iter_event_lines([b"abcd\n"], 4, stats))
        self.assertEqual(out, [b"abcd"])
        self.assertEqual(stats["skipped"], 0)

    def test_large_stream_bounded(self):
        max_len = 64
        chunk_size = 16
        state = {"held": 0}

        def gen():
            for i in range(20000):
                line = b"L" * 10 if i % 2 == 0 else b"B" * 200
                data = line + b"\n"
                for j in range(0, len(data), chunk_size):
                    yield data[j:j + chunk_size]

        stats = {}
        count = 0
        for line in iter_event_lines(gen(), max_len, stats):
            self.assertEqual(line, b"L" * 10)
            count += 1
        self.assertEqual(count, 10000)
        self.assertEqual(stats["skipped"], 10000)

    def test_final_line_without_newline(self):
        self.assertEqual(list(iter_event_lines([b"a\nlast"], 10)), [b"a", b"last"])

    def test_final_overlong_without_newline_counted(self):
        stats = {}
        self.assertEqual(list(iter_event_lines([b"toolongline"], 3, stats)), [])
        self.assertEqual(stats["skipped"], 1)

    def test_empty_stream(self):
        stats = {}
        self.assertEqual(list(iter_event_lines([], 10, stats)), [])
        self.assertEqual(list(iter_event_lines([b""], 10)), [])
        self.assertEqual(stats["skipped"], 0)


if __name__ == "__main__":
    unittest.main()

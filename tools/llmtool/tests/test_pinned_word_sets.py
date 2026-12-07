"""The pinned search splits each test text into words once (#3735 follow-up).

One whole-word pattern search per changed name over every test module took
about 30 s for a Task changing many names, on every ``task advance`` decision
and every board card.  The word-set test must give the same answer as the
whole-word search it replaces.
"""

import unittest
from unittest import mock

from llmtool import pinned_tests

BASE = 'a' * 40
HEAD = 'b' * 40
SRC = 'tools/llmtool/llmtool/'
TESTS = 'tools/llmtool/tests/'
MODULE = SRC + 'gamma_words.py'
NAMES = [f'name_{index}' for index in range(40)]
OLD = ''.join(f'def {name}():\n    return 1\n\n\n' for name in NAMES)
NEW = ''.join(f'def {name}():\n    return 2\n\n\n' for name in NAMES)


def test_module(path):
    if not path.startswith(TESTS) or not path.endswith('.py'):
        return None
    stem = path.rsplit('/', 1)[-1][:-3]
    return stem if stem.startswith('test_') else None


def search(extra):
    files = {BASE: {MODULE: OLD}, HEAD: dict({MODULE: NEW}, **extra)}
    return pinned_tests.pinned_test_modules(
        base=BASE, head=HEAD,
        list_files=lambda revision: list(files[revision]),
        read=lambda revision, path: files[revision].get(path),
        test_module=test_module,
        is_test_path=lambda path: path.startswith(TESTS),
        changed_paths=[MODULE])


class WordSetTests(unittest.TestCase):
    def test_whole_words_only(self):
        modules, code = search({
            TESTS + 'test_words_pin.py':
                'from llmtool.gamma_words import name_7\nname_7()\n',
            # name_7 only inside longer words: never a reference.
            TESTS + 'test_words_longer.py':
                'from llmtool import gamma_words\nx_name_7 = 1\nname_70x = 2\n',
            # A digit before the name makes another word, as in the pattern.
            TESTS + 'test_words_digit.py':
                'from llmtool import gamma_words\ny = "1name_7"\n',
        })
        self.assertEqual((modules, code), (('test_words_pin',), None))

    def test_non_ascii_text_is_still_parsed(self):
        modules, code = search({
            TESTS + 'test_words_accent.py':
                '# café\nfrom llmtool.gamma_words import name_3\nname_3()\n',
        })
        self.assertEqual((modules, code), (('test_words_accent',), None))

    def test_the_module_name_must_be_a_whole_word(self):
        modules, code = search({
            TESTS + 'test_words_no_module.py':
                'from llmtool.other_gamma_words_x import name_5\nname_5()\n',
        })
        self.assertEqual((modules, code), ((), None))

    def test_each_test_text_is_split_once(self):
        tests = {TESTS + f'test_words_many_{index}.py':
                 'from llmtool.gamma_words import name_1\nname_1()\n'
                 for index in range(5)}
        real = pinned_tests._words
        with mock.patch.object(pinned_tests, '_words', side_effect=real) as words:
            modules, code = search(tests)
        self.assertIsNone(code)
        self.assertEqual(len(modules), 5)
        # One split per test text, whatever the number of changed names (40).
        self.assertEqual(words.call_count, 5)


if __name__ == '__main__':
    unittest.main()

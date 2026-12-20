"""#4380: the faster emitted-text screen gives the main-line answer for every input.

test_output_excerpts._emitted_sensitive skips the escaped second pass for ASCII
text, and test_output_excerpts._sensitive_jwt / _sensitive_url pre-check
cheaply. This module pins their answers against a verbatim copy of the
main-line functions as they were before #4380 over a corpus of positive and
negative cases, plus explicit expected answers. No timing assertion.

Every credential-shaped value below is a labelled synthetic screen-tool fixture
under the #763/#981 sensitive-detector exception, built by concatenation; none
is a real credential.
"""

import json
import unittest

from llmtool import test_output_excerpts as excerpts


# Verbatim main-line copies (test_output_excerpts._sensitive_jwt,
# _sensitive_url, _sensitive, _emitted_sensitive, _emitted_json_sensitive),
# bound to the unchanged module patterns.
def _main_sensitive_jwt(text):
    previous_end, first, second = None, False, False
    for segment in excerpts._JWT_SEGMENT.finditer(text):
        start, end = segment.span()
        adjacent = (previous_end is not None and start == previous_end + 1
                    and text[previous_end] == '.')
        if adjacent and second:
            if (excerpts._JWT_END.match(text, start)
                    or excerpts._JWT_END_NON_ASCII.match(text, start)):
                return True
        second = adjacent and first and end - start >= 8
        first = (end - start >= 11
                 and excerpts._JWT_START.search(text, start, end - 8) is not None)
        previous_end = end
    return False


def _main_sensitive_url(text):
    for scheme in excerpts._URL_SCHEME.finditer(text):
        start = scheme.end()
        if not text.startswith('://', start):
            continue
        authority = excerpts._URL_AUTHORITY.match(text, start + 3)
        if authority is not None:
            value = authority[0]
            colon = value.find(':', 1)
            if colon != -1 and value.find('@', colon + 2) != -1:
                return True
    return False


def _main_sensitive(text):
    return bool(excerpts._SENSITIVE.search(text) or _main_sensitive_jwt(text)
                or _main_sensitive_url(text))


def _main_emitted_sensitive(text):
    return (_main_sensitive(text)
            or _main_sensitive(text.encode('ascii', 'backslashreplace').decode('ascii')))


def _main_emitted_json_sensitive(text):
    return (_main_emitted_sensitive(text)
            or excerpts._SENSITIVE_JSON.search(json.dumps(text, ensure_ascii=True)[1:-1])
            is not None)


# synthetic-fixture: screen-tool test
_JWT = 'ey' + 'J' + 'a' * 8 + '.' + 'b' * 8 + '.' + 'c' * 8
# synthetic-fixture: screen-tool test
_UNICODE_JWT = 'ey' + 'J' + '\u0130' * 8 + '.' + '\u017f' * 8 + '.' + '\u212a' * 8
# synthetic-fixture: screen-tool test
_CLOUD = 'AK' + 'IA' + 'SYNTHETIC0TEST16'

# Texts whose _emitted_sensitive answer on main is True (POSITIVE) or False
# (NEGATIVE). Synthetic fixtures only.
# synthetic-fixture: screen-tool test
POSITIVE = (
    '-----BEGIN ' + 'RSA PRIVATE' + ' KEY-----',
    _CLOUD,
    'AS' + 'IA' + 'SYNTHETIC0TEST16',
    'sk' + '-' + 'a' * 24,
    'gh' + 'p_' + 'a' * 24,
    'github' + '_pat_' + 'a' * 24,
    'xox' + 'b-' + 'a' * 20,
    'bear' + 'er' + ' ' + 'SYNTHETICVALUE',
    'to' + 'ken' + '=' + 'SYNTHETICVALUE',
    'pass' + 'word: ' + 'SYNTHETICVALUE',
    'to' + 'ken = None trailing',
    _JWT,
    _JWT.upper(),
    'prefix.' + _JWT,
    _JWT + '-trailer',
    _UNICODE_JWT,
    '\u6e2c' + _JWT,
    'ey' + 'J' + 'a' * 8 + '.' + 'b' * 8 + '.' + 'a' * 7 + '-\u6e2c',
    'https://' + 'user' + ':' + 'SYNTHETIC' + '@example.invalid/path',
    'see ' + 'ftp://' + 'u' + ':' + 'SYNTHETIC' + '@host.invalid now',
    'R\u00e9sum\u00e9 ' + _CLOUD,
    '\u6e2c\u8a66 ' + 'sk' + '-' + 'a' * 24,
    # Only the escaped second pass finds this one: '\\u6e2c' becomes a scheme.
    '\u6e2c://' + 'u' + ':' + 'SYNTHETIC' + '@host',
)
# synthetic-fixture: screen-tool test
NEGATIVE = (
    '',
    'plain ascii text',
    'caf\u00e9 na\u00efve',
    '\u6e2c\u8a66 \u30c6\u30ad\u30b9\u30c8',
    'to' + 'ken = None',
    'pass' + 'word: null\n',
    'AK' + 'IB' + 'SYNTHETIC0TEST16',
    'AK' + 'IA' + 'SYNTHETIC0TEST1',
    'x' + _CLOUD,
    'ey' + 'J' + 'a' * 7 + '.' + 'b' * 8 + '.' + 'c' * 8,
    'ey' + 'J' + 'a' * 8 + '..' + 'b' * 8 + '.' + 'c' * 8,
    'ey' + 'J' + 'a' * 8 + '.' + 'b' * 8,
    'a' + _JWT,
    'ey' + 'J' + 'a' * 30,
    'a.b.c d.e.f',
    'https://example.invalid/path',
    'https://example.invalid:8080/path',
    'mailto:user@example.invalid',
    '://',
    'x://',
    'x:// user:name@host',
)
# Boundary characters around each corpus item: ASCII word/non-word, controls,
# and non-ASCII letters including IGNORECASE specials (İ, ı, ſ, K).
SIDES = ('', ' ', 'x', '_', '-', '.', ':', '@', '/', '\t', '\n',
         '\u6e2c', '\u00e9', '\u0130', '\u0131', '\u017f', '\u212a')

SCREENS = (
    ('_sensitive_jwt', _main_sensitive_jwt),
    ('_sensitive_url', _main_sensitive_url),
    ('_sensitive', _main_sensitive),
    ('_emitted_sensitive', _main_emitted_sensitive),
    ('_emitted_json_sensitive', _main_emitted_json_sensitive),
)


class SensitiveScreenEquivalenceTest(unittest.TestCase):
    def test_corpus_answers_match_expected(self):
        for expected, corpus in ((True, POSITIVE), (False, NEGATIVE)):
            for text in corpus:
                with self.subTest(expected=expected, text=ascii(text[:40])):
                    self.assertIs(_main_emitted_sensitive(text), expected)
                    self.assertIs(excerpts._emitted_sensitive(text), expected)

    def test_every_screen_matches_main_line_with_boundaries(self):
        seen = {name: set() for name, _ in SCREENS}
        for item in POSITIVE + NEGATIVE:
            for left in SIDES:
                for right in SIDES:
                    text = left + item + right
                    for name, main in SCREENS:
                        answer = getattr(excerpts, name)(text)
                        expected = main(text)
                        seen[name].add(expected)
                        if answer != expected:
                            self.fail('%s differs from main for %s' % (name, ascii(text[:60])))
        # The corpus exercises both answers of every screen.
        for name, answers in seen.items():
            self.assertEqual(answers, {True, False}, name)

    def test_escaped_pass_still_applies_to_non_ascii_text(self):
        # Non-ASCII text keeps the escaped second pass: both answers follow main.
        for item in POSITIVE + NEGATIVE:
            for text in (item + '\u00e9', '\u00e9' + item,
                         item.replace('a', '\u00e9') + '\u00e9'):
                with self.subTest(text=ascii(text[:40])):
                    self.assertFalse(text.isascii())
                    self.assertIs(excerpts._emitted_sensitive(text),
                                  _main_emitted_sensitive(text))


if __name__ == '__main__':
    unittest.main()

"""#4380: the faster emitted-text screen gives the main-line answer for every input.

test_output_excerpts._emitted_sensitive skips the escaped second pass for ASCII
text, and test_output_excerpts._sensitive_jwt / _sensitive_url pre-check
cheaply, and test_output_excerpts._sensitive / _emitted_json_sensitive skip
the credential pattern search for ASCII text holding no literal start of an
alternative. This module pins their answers against a verbatim copy of the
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

# One main-line match per literal start of the credential pattern alternatives
# (test_output_excerpts._sensitive pre-check). Synthetic fixtures only.
# synthetic-fixture: screen-tool test
START_MATCHES = (
    '-----BEGIN ' + 'PRIVATE' + ' KEY-----',
    'AK' + 'IA' + 'SYNTHETIC0TEST16',
    'AS' + 'IA' + 'SYNTHETIC0TEST16',
    'sk' + '-' + 'b' * 16,
    'gh' + 'p_' + 'b' * 20,
    'gh' + 'o_' + 'b' * 20,
    'gh' + 'u_' + 'b' * 20,
    'gh' + 's_' + 'b' * 20,
    'gh' + 'r_' + 'b' * 20,
    'github' + '_pat_' + 'b' * 20,
    'xox' + 'p-' + 'b' * 20,
    'bear' + 'er' + ' ' + 'SYNTHETICVALUE',
    'bas' + 'ic' + ' ' + 'SYNTHETICVALUE',
    'api' + '_key' + '=' + 'SYNTHETICVALUE',
    'api' + '-key' + '=' + 'SYNTHETICVALUE',
    'api' + 'key' + '=' + 'SYNTHETICVALUE',
    'pass' + 'word' + '=' + 'SYNTHETICVALUE',
    'pass' + 'wd' + '=' + 'SYNTHETICVALUE',
    'to' + 'ken' + '=' + 'SYNTHETICVALUE',
    'sec' + 'ret' + '=' + 'SYNTHETICVALUE',
    'access' + '_token' + '=' + 'SYNTHETICVALUE',
    'client' + '-secret' + '=' + 'SYNTHETICVALUE',
    'aws_secret' + '_access_key' + '=' + 'SYNTHETICVALUE',
)
# Text holding a start word with no credential match: False on main.
# synthetic-fixture: screen-tool test
START_WORDS_ONLY = (
    '-----BEGIN ' + 'CERTIFICATE-----',
    'akia',
    'asia minor',
    'sk' + '-short',
    'ghp' + '_short',
    'github' + '_pat_short',
    'xox' + 'b-short',
    'bearer',
    'basic',
    'api_key is documented',
    'pass' + 'word = None',
    'to' + 'ken: null',
    'the secret garden',
    'set the passwd later',
    'x' + 'to' + 'ken=1',
)
# Non-ASCII text whose letters fold to a start word under IGNORECASE
# (K to k, \u017f to s, \u0131 and \u0130 to i): True on main.
# synthetic-fixture: screen-tool test
FOLDED_STARTS = (
    'to' + '\u212a' + 'en' + '=' + 'SYNTHETICVALUE',
    'pa' + '\u017f\u017f' + 'word' + ': ' + 'SYNTHETICVALUE',
    'ap' + '\u0131' + '_key' + '=' + 'SYNTHETICVALUE',
    'bas' + '\u0130' + 'c' + ' ' + 'SYNTHETICVALUE',
    'A' + '\u212a' + 'IA' + 'SYNTHETIC0TEST16',
    '\u017f' + 'k-' + 'b' * 16,
)
# Only the JSON twin finds this one: the TAB escape spells the start word.
# synthetic-fixture: screen-tool test
JSON_ONLY = '\t' + 'oken' + '=' + 'SYNTHETICVALUE'


def _mixed(text):
    return ''.join(c.upper() if i % 2 else c.lower() for i, c in enumerate(text))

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

    def test_literal_starts_match_main_in_every_case(self):
        for item in START_MATCHES:
            for text in (item, item.upper(), item.lower(), _mixed(item)):
                with self.subTest(text=ascii(text[:40])):
                    self.assertTrue(text.isascii())
                    for name, main in SCREENS[2:]:
                        self.assertIs(main(text), True, name)
                        self.assertIs(getattr(excerpts, name)(text), True, name)

    def test_start_words_without_match_match_main(self):
        for item in START_WORDS_ONLY:
            for text in (item, item.upper(), _mixed(item), ' ' + item + '\n'):
                with self.subTest(text=ascii(text[:40])):
                    for name, main in SCREENS:
                        self.assertIs(main(text), False, name)
                        self.assertIs(getattr(excerpts, name)(text), False, name)

    def test_non_ascii_folded_starts_keep_full_search(self):
        for item in FOLDED_STARTS:
            for text in (item, ' ' + item + '\n', item + '\u00e9'):
                with self.subTest(text=ascii(text[:40])):
                    self.assertFalse(text.isascii())
                    for name, main in SCREENS[2:]:
                        self.assertIs(main(text), True, name)
                        self.assertIs(getattr(excerpts, name)(text), True, name)

    def test_json_twin_pre_check_reads_the_escaped_payload(self):
        self.assertIs(_main_emitted_sensitive(JSON_ONLY), False)
        self.assertIs(excerpts._emitted_sensitive(JSON_ONLY), False)
        self.assertIs(_main_emitted_json_sensitive(JSON_ONLY), True)
        self.assertIs(excerpts._emitted_json_sensitive(JSON_ONLY), True)


if __name__ == '__main__':
    unittest.main()

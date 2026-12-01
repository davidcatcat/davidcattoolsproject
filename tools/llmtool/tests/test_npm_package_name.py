"""Tests for llmtool/npm_package_name.py.

Exercises the single pure function ``validate_package_name`` with
invented names only. No file access, no network, no registry lookup;
the rejection flows are checked through the fixed error codes, which
carry no part of the rejected value.
"""

import unittest

from llmtool import npm_package_name


class ValidatePackageNameTest(unittest.TestCase):
    MAX_LENGTH = 214

    def assertValid(self, value, scope, name):
        self.assertEqual(
            npm_package_name.validate_package_name(value), (scope, name),
            value)

    def assertRefuses(self, value, code):
        with self.assertRaises(npm_package_name.ValidationError) as ctx:
            npm_package_name.validate_package_name(value)
        error = ctx.exception
        self.assertEqual(error.code, code)
        self.assertEqual(str(error), code)
        # The fixed code shows nothing of the value.
        if isinstance(value, str) and value:
            self.assertNotIn(value, str(error))

    def test_bare_names_are_valid(self):
        cases = (
            ('a', None, 'a'),
            ('kqxw-zvbl', None, 'kqxw-zvbl'),
            ('tool1', None, 'tool1'),
            ('a_b.c-d', None, 'a_b.c-d'),
            ('a' * self.MAX_LENGTH, None, 'a' * self.MAX_LENGTH),
        )
        for value, scope, name in cases:
            self.assertValid(value, scope, name)

    def test_scoped_names_are_valid(self):
        cases = (
            ('@acme/lib', 'acme', 'lib'),
            ('@acme-2/lib_x', 'acme-2', 'lib_x'),
            ('@a/b', 'a', 'b'),
            ('@' + 'a' * 209 + '/' + 'a' * 3,
             'a' * 209, 'a' * 3),
        )
        for value, scope, name in cases:
            self.assertValid(value, scope, name)

    def test_empty_is_refused_as_too_short(self):
        self.assertRefuses('', npm_package_name.CODE_TOO_SHORT)

    def test_overlong_names_are_refused_as_too_long(self):
        self.assertRefuses('a' * (self.MAX_LENGTH + 1),
                           npm_package_name.CODE_TOO_LONG)
        self.assertRefuses('@' + 'a' * self.MAX_LENGTH + '/b',
                           npm_package_name.CODE_TOO_LONG)

    def test_uppercase_is_refused_as_malformed(self):
        for value in ('KqXw-Zvbl', 'Kqxw-Zvbl', 'KQXW-ZVBL',
                      '@acme/Lib', '@Acme/lib', '@acme/libX'):
            self.assertRefuses(value, npm_package_name.CODE_MALFORMED)

    def test_leading_dot_or_underscore_is_refused_as_malformed(self):
        for value in ('.hidden', '_hidden', '@.acme/lib', '@_acme/lib',
                      '@acme/.lib', '@acme/_lib'):
            self.assertRefuses(value, npm_package_name.CODE_MALFORMED)

    def test_bad_characters_are_refused_as_malformed(self):
        for value in ('tool!', 'tool~', 'tool@', 'lib/extra', '@/lib',
                      'a@b', 'a@@b', 'a b', 'tab\there', 'line\nbreak',
                      'trail. ', ' lead', '+plus', 'tool?', 'a;b'):
            self.assertRefuses(value, npm_package_name.CODE_MALFORMED)

    def test_malformed_scopes_are_refused_as_malformed(self):
        for value in ('@acme', '@acme/', '@acme/lib/', '@/lib',
                      '@@acme/lib', 'lib@acme', 'acme/lib',
                      '@acme@lib', '@a b/lib', '@acme/'):
            self.assertRefuses(value, npm_package_name.CODE_MALFORMED)

    def test_non_string_values_are_refused(self):
        for value in (None, 12345, b'kqxw-zvbl', ['kqxw-zvbl'],
                      {'name': 'kqxw-zvbl'}):
            self.assertRefuses(value, npm_package_name.CODE_NOT_A_STRING)

    def test_refusal_codes_are_fixed_and_value_free(self):
        values = ('', 'x!', 'x' * 215, 'UPPER', '@acme/Lib', 'bad name',
                  None, 7)
        for value in values:
            with self.assertRaises(npm_package_name.ValidationError):
                npm_package_name.validate_package_name(value)
        self.assertEqual(
            npm_package_name.CODE_NOT_A_STRING,
            'npm_package_name_not_a_string')
        self.assertEqual(npm_package_name.CODE_TOO_SHORT,
                         'npm_package_name_too_short')
        self.assertEqual(npm_package_name.CODE_TOO_LONG,
                         'npm_package_name_too_long')
        self.assertEqual(npm_package_name.CODE_MALFORMED,
                         'npm_package_name_malformed')

    def test_codes_never_embed_rejected_values(self):
        rejected = ('weird!name', 'weird!name2', '@weird/acme!', 'UPPER')
        for value in rejected:
            with self.assertRaises(
                    npm_package_name.ValidationError) as ctx:
                npm_package_name.validate_package_name(value)
            message = str(ctx.exception)
            self.assertNotIn(value, message)
            self.assertNotIn('weird', message)
            self.assertNotIn('UPPER', message)


if __name__ == '__main__':
    unittest.main()

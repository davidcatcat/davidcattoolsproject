"""Tests for ``llmtool.origin_slug.slug_from_origin`` (issue 2793).

One function under test, one test class. All owner and repository names
are made up. The function is pure, so the tests exercise it directly with
no I/O, mocks or network: accepted origins yield the slug, rebuilding the
same form from the slug gives back exactly the input, and every other
form is refused with the one fixed code that shows no value. A returned
slug always passes the trust.py repository slug rule.
"""

import unittest

from llmtool.origin_slug import OriginSlugError, slug_from_origin
from llmtool.trust import _SLUG as TRUST_SLUG


class OriginSlugTest(unittest.TestCase):
    # (prefix, made-up owner/name slug) for the two accepted forms.
    ACCEPTED = (
        ('git@github.com:', 'alpha/beta'),
        ('https://github.com/', 'alpha/beta'),
        ('git@github.com:', 'acme-9/Repo_Name.with-dots'),
        ('https://github.com/', 'a' * 39 + '/' + 'b' * 100),
        ('git@github.com:', 'alpha/.git'),
    )

    # Everything else is refused: missing .git, another host, extra path
    # parts, a query string, whitespace, owner or name outside the stated
    # limits, and a name of a single or double dot.
    REFUSED = (
        'git@github.com:alpha/beta',
        'https://github.com/alpha/beta',
        'git@github.example.com:alpha/beta.git',
        'https://gitlab.com/alpha/beta.git',
        'https://github.com/alpha/beta.git/extra',
        'git@github.com:alpha/beta/extra.git',
        'https://github.com/alpha/beta.git?x=1',
        'git@github.com:alpha/beta.git#fragment',
        ' git@github.com:alpha/beta.git',
        'git@github.com:alpha/beta.git ',
        'git@github.com:alpha/b eta.git',
        'git@github.com:/beta.git',
        'git@github.com:' + 'a' * 40 + '/beta.git',
        'git@github.com:under_score/beta.git',
        'git@github.com:-alpha/beta.git',
        'https://github.com/-alpha/beta.git',
        'git@github.com:alpha/' + 'b' * 101 + '.git',
        'git@github.com:alpha/..git',
        'https://github.com/alpha/...git',
        None,
    )

    def test_accepted_forms_yield_the_slug(self):
        for prefix, slug in self.ACCEPTED:
            origin = prefix + slug + '.git'
            self.assertEqual(slug_from_origin(origin), slug, origin)

    def test_rebuilding_the_same_form_from_the_slug_gives_back_the_input(self):
        for prefix, slug in self.ACCEPTED:
            origin = prefix + slug + '.git'
            rebuilt = prefix + slug_from_origin(origin) + '.git'
            self.assertEqual(rebuilt, origin, repr(origin))

    def test_hyphen_leading_owner_is_refused_in_both_forms(self):
        for prefix in ('git@github.com:', 'https://github.com/'):
            origin = prefix + '-alpha/beta.git'
            with self.assertRaises(OriginSlugError, msg=origin):
                slug_from_origin(origin)

    def test_every_returned_slug_passes_the_trust_repository_rule(self):
        for prefix, slug in self.ACCEPTED:
            result = slug_from_origin(prefix + slug + '.git')
            self.assertIsNotNone(TRUST_SLUG.fullmatch(result), result)
            self.assertNotIn(result.split('/', 1)[1], ('.', '..'), result)

    def test_every_other_form_refuses_with_the_fixed_code_showing_no_value(self):
        for origin in self.REFUSED:
            with self.assertRaises(OriginSlugError, msg=repr(origin)):
                slug_from_origin(origin)
        # And each refusal carries exactly the fixed code, never the input.
        for origin in self.REFUSED:
            try:
                slug_from_origin(origin)
            except OriginSlugError as exc:
                self.assertEqual(exc.args, (OriginSlugError.CODE,),
                                 repr(origin))
                self.assertEqual(str(exc), OriginSlugError.CODE, repr(origin))
                self.assertNotIn(str(origin), str(exc), repr(origin))
            else:
                self.fail('accepted an origin that must be refused: %r'
                          % (origin,))


if __name__ == '__main__':
    unittest.main()

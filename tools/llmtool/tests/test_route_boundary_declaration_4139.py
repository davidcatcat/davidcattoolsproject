"""#4139: check route boundary declarations and their digest."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import unittest

from llmtool import route_boundary_declaration as rbd

DECLARATION = {
    'writes_confined': True,
    'reads_confined': True,
    'git_protected': True,
    'network_confined': True,
    'mechanism': 'sandboxed workspace with read-only mounts',
}


def _canonical(declaration):
    return hashlib.sha256(
        json.dumps(declaration, sort_keys=True, separators=(',', ':'),
                   ensure_ascii=False).encode('utf-8')
    ).hexdigest()


class BoundaryDeclarationTests(unittest.TestCase):
    def refused(self, value, absent=None):
        with self.assertRaises(rbd.BoundaryDeclarationError) as caught:
            rbd.check_boundary_declaration(value)
        self.assertEqual(caught.exception.code, rbd.INVALID)
        self.assertEqual(str(caught.exception), rbd.INVALID)
        if absent:
            self.assertNotIn(absent, str(caught.exception))

    def test_valid_declaration_is_returned_with_its_digest(self):
        checked = rbd.check_boundary_declaration(DECLARATION)
        self.assertEqual(checked.declaration, DECLARATION)
        self.assertRegex(checked.digest, r'\A[0-9a-f]{64}\Z')
        self.assertEqual(checked.digest, _canonical(DECLARATION))

    def test_digest_is_stable_and_covers_a_point_and_the_mechanism(self):
        first = rbd.check_boundary_declaration(DECLARATION)
        reordered = {key: DECLARATION[key] for key in reversed(list(DECLARATION))}
        self.assertEqual(
            rbd.check_boundary_declaration(reordered).digest, first.digest)
        changed_point = dict(DECLARATION, network_confined=False)
        self.assertNotEqual(
            rbd.check_boundary_declaration(changed_point).digest, first.digest)
        changed_mechanism = dict(
            DECLARATION,
            mechanism='sandboxed workspace with read-only mounts and no network')
        self.assertNotEqual(
            rbd.check_boundary_declaration(changed_mechanism).digest, first.digest)

    def test_false_point_is_accepted_and_kept_false(self):
        declaration = dict(DECLARATION, git_protected=False)
        checked = rbd.check_boundary_declaration(declaration)
        self.assertIs(checked.declaration['git_protected'], False)
        self.assertEqual(checked.declaration, declaration)
        self.assertEqual(checked.digest, _canonical(declaration))

    def test_each_unacceptable_declaration_is_refused_without_leaking_it(self):
        missing = dict(DECLARATION)
        del missing['git_protected']
        unknown = dict(DECLARATION)
        unknown['unknown_extra'] = 'unknown-value-sentinel'
        cases = [
            ('not a mapping', ['not-a-mapping-sentinel'],
             'not-a-mapping-sentinel'),
            ('missing entry', missing, missing['mechanism']),
            ('unknown entry', unknown, 'unknown-value-sentinel'),
            ('point is a number', dict(DECLARATION, writes_confined=12345),
             '12345'),
            ('point is text', dict(DECLARATION, writes_confined='true'),
             'true'),
            ('mechanism is not text', dict(DECLARATION, mechanism=424242),
             '424242'),
            ('mechanism is empty', dict(DECLARATION, mechanism=''), None),
            ('mechanism is too long', dict(DECLARATION, mechanism='x' * 201),
             'x' * 201),
            ('mechanism holds a control character',
             dict(DECLARATION, mechanism='sandbox\x00mechanism'),
             'sandbox\x00mechanism'),
        ]
        for name, value, absent in cases:
            with self.subTest(name):
                self.refused(value, absent)

    def refused_evidence(self, place, route):
        with self.assertRaises(rbd.BoundaryDeclarationError) as caught:
            rbd.evidence_for_place_and_route(DECLARATION, place, route)
        self.assertEqual(caught.exception.code, rbd.INVALID)
        self.assertEqual(str(caught.exception), rbd.INVALID)
        text = str(caught.exception)
        for name in (place, route):
            rendered = str(name)
            if rendered:
                self.assertNotIn(rendered, text)

    def _assert_evidence(self, evidence, declaration, place, route):
        self.assertEqual(
            evidence,
            {
                'place': place,
                'route': route,
                'kind': 'route',
                'digest': _canonical(declaration),
                'writes_confined': declaration['writes_confined'],
                'reads_confined': declaration['reads_confined'],
                'git_protected': declaration['git_protected'],
                'network_confined': declaration['network_confined'],
                'probe_verified': False,
            })
        self.assertIs(evidence['probe_verified'], False)

    def test_evidence_for_a_valid_declaration_and_names(self):
        evidence = rbd.evidence_for_place_and_route(
            DECLARATION, 'place-one', 'route-one')
        self.assertEqual(len(evidence), 9)
        self._assert_evidence(evidence, DECLARATION, 'place-one', 'route-one')

    def test_evidence_keeps_a_point_stated_false_false(self):
        declaration = dict(DECLARATION, network_confined=False)
        evidence = rbd.evidence_for_place_and_route(
            declaration, 'place-one', 'route-one')
        self.assertIs(evidence['network_confined'], False)
        self.assertIs(evidence['writes_confined'], True)
        self._assert_evidence(evidence, declaration, 'place-one', 'route-one')

    def test_bad_place_and_route_are_refused_without_leaking_them(self):
        good_place = 'place-one'
        good_route = 'route-one'
        long_text = 'p' * 33
        cases = [
            ('empty place', '', good_route),
            ('upper-case place', 'Place-one', good_route),
            ('33-character place', long_text, good_route),
            ('place that is not a text', 12345, good_route),
            ('empty route', good_place, ''),
            ('upper-case route', good_place, 'Route-one'),
            ('33-character route', good_place, long_text),
            ('route that is not a text', good_place, 12345),
        ]
        for name, place, route in cases:
            with self.subTest(name):
                self.refused_evidence(place, route)

    def test_bad_declaration_is_refused_as_the_check_refuses_it(self):
        missing = dict(DECLARATION)
        del missing['git_protected']
        with self.assertRaises(rbd.BoundaryDeclarationError) as caught:
            rbd.evidence_for_place_and_route(missing, 'place-one', 'route-one')
        self.assertEqual(caught.exception.code, rbd.INVALID)
        self.assertEqual(str(caught.exception), rbd.INVALID)

    def test_module_is_standalone_and_not_used_by_another_module(self):
        module = Path(rbd.__file__).resolve()
        source = module.read_text(encoding='utf-8')
        self.assertNotIn('deployment_setting', source)
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(
                        alias.name == 'llmtool' or
                        alias.name.startswith('llmtool.'))
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                self.assertNotEqual((node.module or '').split('.')[0], 'llmtool')
        users = [
            path.name for path in module.parent.glob('*.py')
            if path.resolve() != module and
            'route_boundary_declaration' in path.read_text(encoding='utf-8')
        ]
        self.assertEqual(users, [])


if __name__ == '__main__':
    unittest.main()

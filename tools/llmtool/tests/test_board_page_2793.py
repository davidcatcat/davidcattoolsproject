"""Tests for the read-only browser board page and its npm packaging (#2793)."""

from __future__ import annotations

from html.parser import HTMLParser
import importlib.util
from pathlib import Path
import re
import tempfile
import unittest


TOOLS_DIR = Path(__file__).resolve().parents[1]
BOARD_WEB_DIR = TOOLS_DIR / 'llmtool' / 'board_web'
BUILD_TREE_PATH = TOOLS_DIR / 'npm' / 'build_tree.py'
BOARD_FILES = ('board.css', 'board.html', 'board.js')
CARD_FIELDS = (
    'id',
    'title',
    'column',
    'step',
    'since',
    'updated_at',
    'developer',
    'model',
    'project',
    'pr',
    'repairs',
    'note',
)


def _load_build_tree():
    spec = importlib.util.spec_from_file_location('npm_build_tree_board_2793', BUILD_TREE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _BoardHtmlInspector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.in_script = False
        self.inline_script_chunks = []
        self.style_tags = 0

    def handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        attr_map = {name.lower(): value for name, value in attrs}
        self.tags.append((tag_lower, attr_map))
        if tag_lower == 'script':
            self.in_script = True
        elif tag_lower == 'style':
            self.style_tags += 1

    def handle_endtag(self, tag):
        if tag.lower() == 'script':
            self.in_script = False

    def handle_data(self, data):
        if self.in_script and data.strip():
            self.inline_script_chunks.append(data.strip())


class BoardPageTests(unittest.TestCase):
    def _read_board_file(self, name):
        path = BOARD_WEB_DIR / name
        self.assertTrue(path.is_file(), f'missing board file: {path}')
        return path.read_text(encoding='utf-8')

    def test_board_files_contain_no_web_address(self):
        web_address_re = re.compile(r'(?:https?|wss?|ftp)://|mailto:|//[^\s*]', re.IGNORECASE)
        for name in BOARD_FILES:
            with self.subTest(file=name):
                text = self._read_board_file(name)
                self.assertIsNone(web_address_re.search(text), f'web address found in {name}')
                self.assertNotIn('url(', text.lower(), f'external url() found in {name}')

    def test_board_html_has_no_inline_script_style_or_event_attribute(self):
        html_text = self._read_board_file('board.html')
        inspector = _BoardHtmlInspector()
        inspector.feed(html_text)
        inspector.close()

        self.assertEqual(inspector.style_tags, 0)
        self.assertEqual(inspector.inline_script_chunks, [])

        script_srcs = []
        stylesheet_hrefs = []
        for tag, attrs in inspector.tags:
            self.assertNotIn('style', attrs, f'inline style attribute on <{tag}>')
            for attr_name in attrs:
                self.assertFalse(
                    attr_name.startswith('on'),
                    f'inline event attribute {attr_name!r} on <{tag}>',
                )
            if tag == 'script':
                self.assertIn('src', attrs)
                script_srcs.append(attrs['src'])
            elif tag == 'link' and attrs.get('rel') == 'stylesheet':
                stylesheet_hrefs.append(attrs.get('href'))

        self.assertEqual(script_srcs, ['board.js'])
        self.assertEqual(stylesheet_hrefs, ['board.css'])

    def test_board_js_uses_no_markup_writing_functions(self):
        js_text = self._read_board_file('board.js')
        forbidden = (
            'innerHTML',
            'outerHTML',
            'insertAdjacentHTML',
            'document.write',
            'document.writeln',
            'createContextualFragment',
            'eval(',
            'new Function',
            'Function(',
        )
        for token in forbidden:
            self.assertNotIn(token, js_text, f'forbidden markup/eval token {token!r} in board.js')
        self.assertIn('textContent', js_text)
        self.assertIn('createElement', js_text)

    def test_board_js_uses_every_card_field(self):
        js_text = self._read_board_file('board.js')
        for field in CARD_FIELDS:
            with self.subTest(field=field):
                self.assertRegex(js_text, rf'\.{re.escape(field)}\b')
        for doc_field in ('schema_version', 'generated_at', 'problem', 'columns', 'cards'):
            with self.subTest(doc_field=doc_field):
                self.assertIn(doc_field, js_text)
        self.assertIn('board.json', js_text)

    def test_built_tree_from_repository_holds_three_board_files(self):
        build_tree_mod = _load_build_tree()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'tree'
            written = build_tree_mod.build_tree(TOOLS_DIR, out)
            for name in BOARD_FILES:
                rel = f'python/llmtool/board_web/{name}'
                self.assertIn(rel, written)
                built_file = out / rel
                self.assertTrue(built_file.is_file(), built_file)
                self.assertEqual(
                    built_file.read_bytes(),
                    (BOARD_WEB_DIR / name).read_bytes(),
                )

    def test_board_js_handles_diff_focus_projects_timeout_and_attention_step(self):
        js_text = self._read_board_file('board.js')
        # Point 1: incremental update, in-place pressed/step-time update, focus & scroll preservation
        self.assertIn('computeBoardSignature', js_text)
        self.assertIn('lastBoardSignature', js_text)
        self.assertIn("setAttribute('aria-pressed'", js_text)
        self.assertIn('formatDuration(entry.since)', js_text)
        self.assertIn('preventScroll: true', js_text)
        self.assertIn('scrollTop', js_text)
        self.assertIn('focusCardById', js_text)
        # Point 2: project list options replaced only when changed
        self.assertIn('lastProjectsKey', js_text)
        # Point 3: 15s request timeout using AbortController
        self.assertIn('15000', js_text)
        self.assertIn('AbortController', js_text)
        self.assertIn('.abort()', js_text)
        # Point 4: attention column cards show step code
        self.assertIn("=== 'attention'", js_text)
        self.assertIn('card-step-code', js_text)


if __name__ == '__main__':
    unittest.main()

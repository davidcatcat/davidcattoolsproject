"""#3363: prompt composition in tools/llmtool/llmtool/prompts.py is pinned directly.

The ask path of ``messages_for``, the ``skill_context`` composition rule and
the ``chat_messages`` invariants are checked with fully synthetic text and a
stub skill object: no skill file is loaded, no provider is contacted and the
test reads no configuration. Production code is not modified.
"""

import unittest

from llmtool.prompts import ASK, COMMON, chat_messages, messages_for, skill_context

HEADER_MARKER = 'Selected skill: '


class StubSkill:
    """Minimal stand-in for a loaded skill: name, version and instructions."""

    def __init__(self, name, version, instructions):
        self.name = name
        self.version = version
        self.instructions = instructions


class SkillContextTest(unittest.TestCase):
    BASE = 'base context line'

    def test_none_skill_returns_base_unchanged(self):
        context = skill_context(self.BASE)
        self.assertEqual(context, self.BASE)
        self.assertEqual(skill_context('', None), '')

    def test_stub_skill_composes_header_then_instructions(self):
        skill = StubSkill(
            name='example-skill',
            version=1,
            instructions='Example skill instructions line.\n')
        context = skill_context(self.BASE, skill)
        self.assertEqual(
            context,
            self.BASE + '\n\nSelected skill: example-skill (version 1)\n'
            + 'Example skill instructions line.\n')

    def test_skill_header_exactly_once_when_instruction_mentions_header(self):
        # The instructions themselves mention the marker; the composition adds
        # exactly one occurrence.
        skill = StubSkill(
            name='example-skill',
            version=2,
            instructions='Always print ' + HEADER_MARKER + 'first.\n')
        context = skill_context(self.BASE, skill)
        self.assertEqual(
            context,
            self.BASE + '\n\nSelected skill: example-skill (version 2)\n'
            + 'Always print Selected skill: first.\n')
        self.assertEqual(context.count('Selected skill:'), 2)

    def test_skill_version_is_stringified(self):
        skill = StubSkill(
            name='example-skill', version='9.7', instructions='instructions')
        self.assertIn(
            'Selected skill: example-skill (version 9.7)\ninstructions',
            skill_context(self.BASE, skill))


class AskMessagesForTest(unittest.TestCase):
    def test_ask_gives_exactly_two_messages(self):
        messages = messages_for('ask', 'plain question')
        self.assertEqual(
            messages,
            [{'role': 'system', 'content': COMMON + '\n' + ASK},
             {'role': 'user', 'content': 'plain question'}])

    def test_ask_user_text_is_passed_through_unchanged(self):
        text = '  keep these leading and trailing spaces  '
        self.assertEqual(
            messages_for('ask', text)[1],
            {'role': 'user', 'content': text})


class ChatMessagesTest(unittest.TestCase):
    TURN_A = {'role': 'user', 'content': 'first turn text'}
    TURN_B = {'role': 'assistant', 'content': 'second turn text'}

    def test_system_first_turns_kept_in_order_and_copied(self):
        turns = [dict(self.TURN_A), dict(self.TURN_B)]
        skill = StubSkill(name='example-skill', version=1,
                          instructions='skill instructions line')
        messages = chat_messages(turns, skill)
        self.assertEqual(len(messages), 3)
        self.assertEqual(messages[0], {
            'role': 'system',
            'content': skill_context(COMMON, skill)})
        self.assertEqual(messages[1], self.TURN_A)
        self.assertEqual(messages[2], self.TURN_B)

    def test_returned_turns_are_new_dicts(self):
        turns = [dict(self.TURN_A), dict(self.TURN_B)]
        messages = chat_messages(turns)
        self.assertIsNot(messages[1], turns[0])
        self.assertIsNot(messages[2], turns[1])
        messages[1]['content'] = 'mutated'
        messages[1]['extra'] = 'mutated-entry'
        self.assertEqual(turns, [self.TURN_A, self.TURN_B])

    def test_no_skill_text_in_returned_turns(self):
        turns = [dict(self.TURN_A), dict(self.TURN_B)]
        skill = StubSkill(name='example-skill', version=1,
                          instructions='skill instructions line')
        messages = chat_messages(turns, skill)
        for message in messages[1:]:
            self.assertNotIn('Selected skill', message['content'])
            self.assertNotIn('example-skill', message['content'])
            self.assertNotIn('skill instructions line', message['content'])


if __name__ == '__main__':
    unittest.main()

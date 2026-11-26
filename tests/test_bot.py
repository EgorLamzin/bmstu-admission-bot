import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from telegram.error import Forbidden
import bot
from core import Journal


class BotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.patches = [patch.object(bot, 'STATS', {}),
                        patch.object(bot, 'STATS_PATH', root / 'stats.json'),
                        patch.object(bot, 'JOURNAL', Journal(root / 'actions.jsonl')),
                        patch.object(bot, 'PENDING', {}), patch.object(bot, 'ANSWERS', {}),
                        patch.object(bot, 'OPERATOR', 456)]
        for p in self.patches:
            p.start()
        self.context = NS(bot=NS(send_message=AsyncMock()), user_data={})

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.directory.cleanup()

    def update(self, text='', user=123, action=None):
        return NS(effective_chat=NS(id=user, type='private'), effective_user=NS(id=user),
                  message=NS(text=text, reply_text=AsyncMock()),
                  callback_query=NS(data=action, answer=AsyncMock()))

    async def test_exact_csv_answer(self):
        row = bot.DATA.records[0]
        await bot.message(self.update(row['Вопрос']), self.context)
        self.assertEqual(bot.STATS['knowledge_answers'], 1)
        self.assertEqual(self.context.bot.send_message.call_args.args[1], row['Ответ'])
        self.assertFalse(bot.PENDING)

    async def test_operator_round_trip(self):
        await bot.handoff(self.context, 123, 'Вопрос о поступлении')
        key = next(iter(bot.PENDING))
        await bot.reply(self.update(f'/reply {key} Проверенный ответ', user=456), self.context)
        self.assertFalse(bot.PENDING)
        self.assertEqual(bot.STATS['operator_answers'], 1)
        self.assertEqual(next(iter(bot.ANSWERS.values()))['chat'], 123)

    async def test_failed_delivery_never_claims_success(self):
        self.context.bot.send_message.side_effect = [Forbidden('blocked'), None]
        await bot.handoff(self.context, 123, 'Вопрос')
        self.assertFalse(bot.PENDING)
        self.assertNotIn('operator_questions', bot.STATS)
        self.assertIn('Не удалось', self.context.bot.send_message.call_args.args[1])

    async def test_report_is_operator_only(self):
        await bot.command(self.update('/report'), self.context)
        self.assertIn('только оператору', self.context.bot.send_message.call_args.args[1])

    async def test_vote_once_and_only_by_owner(self):
        await bot.answer(self.context, 123, 'Вопрос', 'Ответ', 'bot')
        key = next(iter(bot.ANSWERS))
        await bot.callback(self.update(user=999, action=f'up:{key}'), self.context)
        self.assertNotIn('bot_up', bot.STATS)
        for _ in range(2):
            await bot.callback(self.update(action=f'up:{key}'), self.context)
        self.assertEqual(bot.STATS['bot_up'], 1)

    async def test_back_to_faculties(self):
        await bot.callback(self.update(action='tpl:8'), self.context)
        keyboard = self.context.bot.send_message.call_args.kwargs['reply_markup']
        self.assertEqual(keyboard.inline_keyboard[0][0].callback_data, 'back_faculties')

    async def test_long_message(self):
        await bot.send(self.context, 123, '😀' * 4000)
        self.assertEqual(self.context.bot.send_message.call_count, 3)
        for call in self.context.bot.send_message.call_args_list:
            self.assertLessEqual(len(call.args[1].encode('utf-16-le')) // 2, 3900)

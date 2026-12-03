import tempfile
import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from telegram.error import Forbidden
import bot
from core import Journal, Data


class BotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        shutil.copytree(bot.ROOT / 'data', root / 'data')
        self.patches = [patch.dict(bot.os.environ, {'GIGACHAT_CREDENTIALS': ''}),
                        patch.object(bot, 'STATS', {}),
                        patch.object(bot, 'DATA', Data(root / 'data')),
                        patch.object(bot, 'STATS_PATH', root / 'stats.json'),
                        patch.object(bot, 'JOURNAL', Journal(root / 'actions.jsonl')),
                        patch.object(bot, 'STATE_STORE', bot.StateStore(root / 'runtime')),
                        patch.object(bot, 'PENDING', {}), patch.object(bot, 'ANSWERS', {}),
                        patch.object(bot, 'OPERATOR', 456)]
        for p in self.patches:
            p.start()
        self.context = NS(bot=NS(send_message=AsyncMock(return_value=NS(message_id=701))), user_data={})

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.directory.cleanup()

    def update(self, text='', user=123, action=None, reply_to=None):
        return NS(effective_chat=NS(id=user, type='private'), effective_user=NS(id=user),
                  message=NS(text=text, reply_text=AsyncMock(), reply_to_message=NS(message_id=reply_to) if reply_to else None),
                  callback_query=NS(data=action, answer=AsyncMock(), edit_message_reply_markup=AsyncMock()))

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

    async def test_operator_dislike_has_no_escalation_but_bot_dislike_does(self):
        for source in ('operator', 'bot'):
            await bot.answer(self.context, 123, 'Вопрос', 'Ответ', source)
            key = list(bot.ANSWERS)[-1]
            await bot.callback(self.update(action=f'down:{key}'), self.context)
            call = self.context.bot.send_message.call_args
            buttons = [b.callback_data for row in call.kwargs['reply_markup'].inline_keyboard for b in row]
            self.assertEqual(f'escalate:{key}' in buttons, source == 'bot')
            if source == 'operator':
                self.assertNotIn('передайте', call.args[1])
                self.assertEqual(bot.STATS['operator_down'], 1)
                await bot.callback(self.update(action=f'escalate:{key}'), self.context)
                self.assertFalse(bot.PENDING)

    async def test_greeting_has_no_buttons_but_menu_does(self):
        await bot.command(self.update('/start'), self.context)
        calls = self.context.bot.send_message.call_args_list
        self.assertIsNone(calls[0].kwargs['reply_markup'])
        self.assertIsNotNone(calls[1].kwargs['reply_markup'])

    async def test_both_ratings_remove_vote_buttons(self):
        for kind in ('up', 'down'):
            await bot.answer(self.context, 123, 'Вопрос', 'Ответ', 'bot')
            key = list(bot.ANSWERS)[-1]
            update = self.update(action=f'{kind}:{key}')
            await bot.callback(update, self.context)
            update.callback_query.edit_message_reply_markup.assert_awaited_once()
            markup = update.callback_query.edit_message_reply_markup.call_args.kwargs['reply_markup']
            self.assertEqual([b.text for row in markup.inline_keyboard for b in row], ['← Назад', 'Открыть меню'])

    async def test_operator_success_is_silent_and_still_learns(self):
        await bot.handoff(self.context, 123, 'Вопрос для тихого ответа?')
        update = self.update('Проверенный ответ', user=456, reply_to=701)
        self.context.bot.send_message.reset_mock()
        await bot.message(update, self.context)
        update.message.reply_text.assert_not_awaited()
        self.assertTrue(all(call.args[0] == 123 for call in self.context.bot.send_message.call_args_list))
        self.assertEqual(bot.DATA.exact_answer('Вопрос для тихого ответа?'), 'Проверенный ответ')

    async def test_program_prompt_waits_then_unknown_goes_to_operator(self):
        for mode in ('points', 'program'):
            bot.PENDING.clear()
            await bot.callback(self.update(action='ask:' + mode), self.context)
            call = self.context.bot.send_message.call_args
            self.assertTrue(call.args[1].endswith(':'))
            self.assertIsNone(call.kwargs['reply_markup'])
            self.assertFalse(bot.PENDING)
            await bot.message(self.update('Неизвестная программа'), self.context)
            self.assertEqual(self.context.user_data['mode'], 'question')
            item = next(iter(bot.PENDING.values()))
            prefix = 'Проходные баллы по программе: ' if mode == 'points' else 'Информация о программе: '
            self.assertEqual(item['question'], prefix + 'Неизвестная программа')
            self.assertFalse(item['complaint'])
        self.assertEqual(bot.STATS['operator_questions'], 2)

    async def test_unknown_program_delivery_failure_keeps_mode(self):
        self.context.user_data['mode'] = 'program'
        self.context.bot.send_message.side_effect = [Forbidden('blocked'), None]
        await bot.message(self.update('38.03.05'), self.context)
        self.assertEqual(self.context.user_data['mode'], 'program')
        self.assertFalse(bot.PENDING)
        self.assertNotIn('operator_questions', bot.STATS)

    async def test_program_operator_answer_is_reused_from_csv(self):
        self.context.user_data['mode'] = 'program'
        await bot.message(self.update('38.03.05'), self.context)
        await bot.message(self.update('Информация о бизнес-информатике', user=456, reply_to=701), self.context)
        self.assertFalse(bot.PENDING)
        self.context.user_data['mode'] = 'program'
        await bot.message(self.update('38.03.05'), self.context)
        self.assertEqual(bot.STATS['operator_questions'], 1)
        self.assertEqual(bot.STATS['knowledge_answers'], 1)
        self.assertEqual(self.context.bot.send_message.call_args.args[1], 'Информация о бизнес-информатике')

    async def test_program_points_from_existing_csv(self):
        self.context.user_data['mode'] = 'points'
        await bot.message(self.update('Бизнес-информатика'), self.context)
        text = self.context.bot.send_message.call_args.args[1]
        self.assertIn('ИБМ6', text)
        self.assertIn('ИБМ3', text)
        self.assertNotIn('Инноватика', text)
        self.assertEqual(bot.STATS['knowledge_answers'], 1)

    async def test_native_reply_learns_and_survives_data_reload(self):
        await bot.handoff(self.context, 123, 'Новый вопрос для базы?')
        update = self.update('Ответ с запятой, кавычками "да"\nи новой строкой', user=456, reply_to=701)
        await bot.message(update, self.context)
        text = update.message.text
        self.assertEqual(bot.DATA.exact_answer('Новый вопрос для базы?'), text)
        self.assertEqual(Data(bot.DATA.root).exact_answer('Новый вопрос для базы?'), text)
        self.assertFalse(bot.PENDING)
        self.assertEqual(bot.STATS['operator_answers'], 1)
        await bot.message(update, self.context)
        self.assertEqual(bot.STATS['operator_answers'], 1)

    async def test_foreign_reply_cannot_answer_ticket(self):
        await bot.handoff(self.context, 123, 'Вопрос?')
        await bot.reply(self.update('Поддельный ответ', user=999, reply_to=701), self.context)
        self.assertEqual(len(bot.PENDING), 1)
        self.assertIsNone(bot.DATA.exact_answer('Вопрос?'))

    async def test_complaint_not_learned_and_not_counted_as_question(self):
        self.context.user_data['mode'] = 'complaint'
        await bot.message(self.update('Меню неудобно'), self.context)
        await bot.message(self.update('Учтём', user=456, reply_to=701), self.context)
        self.assertEqual(bot.STATS['complaints'], 1)
        self.assertNotIn('operator_questions', bot.STATS)
        self.assertNotIn('operator_answers', bot.STATS)
        self.assertIsNone(bot.DATA.exact_answer('Меню неудобно'))

    async def test_statistics_count_answers_not_service_messages(self):
        await bot.command(self.update('/start'), self.context)
        await bot.command(self.update('/start'), self.context)
        self.assertEqual(len(bot.STATS['_visitors']), 1)
        self.assertNotIn('appeals', bot.STATS)
        self.assertNotIn('template_answers', bot.STATS)
        await bot.callback(self.update(action='tpl:24'), self.context)
        await bot.callback(self.update(action='menu'), self.context)
        self.assertEqual(bot.STATS['appeals'], 1)
        self.assertEqual(bot.STATS['template_answers'], 1)
        report = bot.stats_report()
        for number in range(1, 13):
            self.assertTrue(any(line.startswith(str(number) + '.') for line in report.splitlines()))
        self.assertIn('5. Ответы, найденные ботом на сайте: 0', report)

    async def test_save_failure_retry_does_not_deliver_twice(self):
        await bot.handoff(self.context, 123, 'Новый вопрос?')
        update = self.update('Ответ', user=456, reply_to=701)
        with patch.object(bot.DATA, 'learn', side_effect=PermissionError):
            await bot.message(update, self.context)
        self.assertEqual(len(bot.PENDING), 1)
        self.assertEqual(bot.STATS['operator_answers'], 1)
        sent = self.context.bot.send_message.call_count
        await bot.message(update, self.context)
        self.assertFalse(bot.PENDING)
        self.assertEqual(self.context.bot.send_message.call_count, sent)
        self.assertEqual(bot.STATS['operator_answers'], 1)

    async def test_failed_complaint_delivery_still_counts_received_complaint(self):
        self.context.user_data['mode'] = 'complaint'
        self.context.bot.send_message.side_effect = [Forbidden('blocked'), None]
        await bot.message(self.update('Ошибка в меню'), self.context)
        self.assertEqual(bot.STATS['complaints'], 1)
        self.assertFalse(bot.PENDING)

    async def test_ai_answer_counts_as_web_and_has_sources(self):
        with patch.dict(bot.os.environ, {'GIGACHAT_CREDENTIALS':'test'}), patch.object(bot.AI_CLIENT, 'answer', new=AsyncMock(return_value=('Ответ с сайта', ['https://bmstu.ru/faculties-and-branches']))):
            await bot.message(self.update('Новый вопрос?'), self.context)
        self.assertEqual(bot.STATS['web_answers'], 1)
        self.assertFalse(bot.PENDING)
        self.assertIn('https://bmstu.ru', self.context.bot.send_message.call_args.args[1])

    async def test_ai_failure_falls_back_to_operator(self):
        with patch.dict(bot.os.environ, {'GIGACHAT_CREDENTIALS':'test'}), patch.object(bot.AI_CLIENT, 'answer', new=AsyncMock(side_effect=TimeoutError)):
            await bot.message(self.update('Новый вопрос?'), self.context)
        self.assertEqual(bot.STATS['operator_questions'], 1)
        self.assertNotIn('web_answers', bot.STATS)

    async def test_program_facts_do_not_stop_ai_description_search(self):
        self.context.user_data['mode'] = 'program'
        with patch.dict(bot.os.environ, {'GIGACHAT_CREDENTIALS':'test'}), patch.object(bot.AI_CLIENT, 'answer', new=AsyncMock(return_value=('Описание программы', ['https://bmstu.ru/bachelor/majors/biznes']))) as ai:
            await bot.message(self.update('Бизнес-информатика'), self.context)
        ai.assert_awaited_once()
        self.assertIn('educationalProgram', ai.call_args.args[2])
        self.assertEqual(bot.STATS['web_answers'],1)
        self.assertNotIn('knowledge_answers', bot.STATS)
        self.assertIn('Описание программы', self.context.bot.send_message.call_args.args[1])

    async def test_ai_like_saves_answer_and_sources_only_once(self):
        question='Уникальный вопрос для ИИ'
        text='Ответ по источнику\nhttps://bmstu.ru/admission'
        await bot.answer(self.context,123,question,text,'bot',learn_on_like=True)
        self.assertIsNone(bot.DATA.exact_answer(question))
        key=next(iter(bot.ANSWERS))
        await bot.callback(self.update(action='up:'+key),self.context)
        self.assertEqual(bot.DATA.exact_answer(question),text)
        self.assertEqual(Data(bot.DATA.root).exact_answer(question),text)
        await bot.callback(self.update(action='up:'+key),self.context)
        self.assertEqual(bot.STATS['bot_up'],1)
        await bot.message(self.update(question),self.context)
        self.assertEqual(bot.STATS['knowledge_answers'],1)

    async def test_ai_dislike_and_foreign_like_do_not_learn(self):
        await bot.answer(self.context,123,'Не сохранять','Ответ','bot',learn_on_like=True)
        key=next(iter(bot.ANSWERS))
        await bot.callback(self.update(user=999,action='up:'+key),self.context)
        await bot.callback(self.update(action='down:'+key),self.context)
        self.assertIsNone(bot.DATA.exact_answer('Не сохранять'))

    async def test_like_save_failure_can_be_retried(self):
        await bot.answer(self.context,123,'Новый ответ ИИ','Ответ','bot',learn_on_like=True)
        key=next(iter(bot.ANSWERS))
        with patch.object(bot.DATA,'learn',side_effect=PermissionError):
            await bot.callback(self.update(action='up:'+key),self.context)
        self.assertFalse(bot.ANSWERS[key]['voted'])
        self.assertNotIn('bot_up',bot.STATS)
        await bot.callback(self.update(action='up:'+key),self.context)
        self.assertEqual(bot.DATA.exact_answer('Новый ответ ИИ'),'Ответ')
        self.assertEqual(bot.STATS['bot_up'],1)

    async def test_one_case_follows_input_operator_answer_and_rating(self):
        import json
        await bot.callback(self.update(action='ask:operator'),self.context)
        await bot.message(self.update('Вопрос о поступлении'),self.context)
        case=next(iter(bot.PENDING.values()))['case_id']
        await bot.message(self.update('Ответ',user=456,reply_to=701),self.context)
        key=next(iter(bot.ANSWERS))
        await bot.callback(self.update(action='up:'+key),self.context)
        rows=[json.loads(line) for line in bot.JOURNAL.path.read_text().splitlines()]
        self.assertEqual({row['case_id'] for row in rows},{case})
        self.assertTrue(all('timestamp' in row and 'activity' in row for row in rows))
        self.assertNotIn('Вопрос о поступлении',bot.JOURNAL.path.read_text())

    async def test_like_does_not_replace_existing_answer(self):
        bot.DATA.learn('Вопрос о базе','Проверенный ответ')
        await bot.answer(self.context,123,'ВОПРОС О БАЗЕ!','Другой ответ','bot',learn_on_like=True)
        key=next(iter(bot.ANSWERS))
        await bot.callback(self.update(action='up:'+key),self.context)
        self.assertEqual(bot.DATA.exact_answer('Вопрос о базе'),'Проверенный ответ')

    async def test_liked_program_answer_reused_without_ai(self):
        question='Информация о программе: Программа для теста'
        await bot.answer(self.context,123,question,'Описание и источник https://bmstu.ru','bot',learn_on_like=True)
        key=next(iter(bot.ANSWERS))
        await bot.callback(self.update(action='up:'+key),self.context)
        self.context.user_data['mode']='program'
        with patch.dict(bot.os.environ, {'GIGACHAT_CREDENTIALS':'test'}), patch.object(bot.AI_CLIENT,'answer',new=AsyncMock()) as ai:
            await bot.message(self.update('Программа для теста'),self.context)
        ai.assert_not_awaited()
        self.assertEqual(bot.STATS['knowledge_answers'],1)

    async def test_binary_search_task_rejected_before_ai_or_operator(self):
        for mode in ('question', 'program'):
            self.context.user_data['mode'] = mode
            with patch.object(bot.AI_CLIENT, 'answer', new=AsyncMock()) as ai:
                await bot.message(self.update('напиши мне алгоритм бинарного поиска на питоне'), self.context)
                ai.assert_not_awaited()
            self.assertFalse(bot.PENDING)
            texts = [call.args[1] for call in self.context.bot.send_message.call_args_list]
            self.assertIn(bot.DATA.text(29), texts)
            self.assertEqual(self.context.user_data['mode'], 'question')

    async def test_semantically_off_topic_never_handed_to_operator(self):
        with patch.dict(bot.os.environ, {'GIGACHAT_CREDENTIALS':'test'}), patch.object(bot.AI_CLIENT, 'answer', new=AsyncMock(side_effect=bot.OffTopic)):
            await bot.message(self.update('Придумай рассказ о море'), self.context)
        self.assertFalse(bot.PENDING)
        self.assertIn(bot.DATA.text(29), [call.args[1] for call in self.context.bot.send_message.call_args_list])

    async def test_programming_curriculum_question_is_allowed(self):
        question='Изучают ли алгоритм бинарного поиска на направлении прикладная математика?'
        with patch.dict(bot.os.environ, {'GIGACHAT_CREDENTIALS':'test'}), patch.object(bot.AI_CLIENT, 'answer', new=AsyncMock(return_value=None)) as ai:
            await bot.message(self.update(question), self.context)
            ai.assert_awaited_once()
        self.assertTrue(bot.PENDING)

    async def test_report_counts_five_categories_not_navigation_or_votes(self):
        from audit import summarize
        await bot.command(self.update('/start'), self.context)
        await bot.callback(self.update(action='faculties'), self.context)
        await bot.callback(self.update(action='menu'), self.context)
        self.assertEqual(summarize(bot.JOURNAL.path)['total'], 0)
        await bot.callback(self.update(action='tpl:3'), self.context)
        await bot.callback(self.update(action='ask:question'), self.context)
        await bot.message(self.update('Как подать документы из другого города?'), self.context)
        # Reply and rating belong to the bot question even after escalation.
        await bot.message(self.update('Подайте документы онлайн.', user=456, reply_to=701), self.context)
        key=next(iter(bot.ANSWERS))
        await bot.callback(self.update(action='up:'+key), self.context)
        for mode, text in [('operator','Как поступить после колледжа?'), ('complaint','Ошибка в меню')]:
            await bot.callback(self.update(action='ask:'+mode), self.context)
            await bot.message(self.update(text), self.context)
        await bot.callback(self.update(action='ask:question'), self.context)
        await bot.message(self.update('напиши алгоритм бинарного поиска'), self.context)
        summary=summarize(bot.JOURNAL.path)
        self.assertEqual(summary['total'],5)
        for category in ('menu','bot','operator','complaint','other'):
            self.assertEqual(summary[category],1)
        self.assertEqual(summary['handed'],3)
        self.assertEqual(summary['answered'],2)
        self.assertEqual(summary['rejected'],1)
        # Separate stats cannot affect the journal report.
        bot.STATS['appeals']=9999
        self.assertEqual(summarize(bot.JOURNAL.path)['total'],5)
        for cmd in ('/report','/stats'):
            await bot.command(self.update(cmd), self.context)
            self.assertEqual(self.context.bot.send_message.call_args.args[1], bot.DATA.text(35))
            await bot.command(self.update(cmd,user=456), self.context)
        self.assertEqual(summarize(bot.JOURNAL.path)['total'],5)

    async def test_bad_program_input_and_retry_are_distinct_cases(self):
        from audit import summarize
        await bot.callback(self.update(action='ask:program'),self.context)
        await bot.message(self.update('   '),self.context)
        await bot.message(self.update('Прикладная математика'),self.context)
        summary=summarize(bot.JOURNAL.path)
        self.assertEqual(summary['other'],1)
        self.assertEqual(summary['bot'],1)
        self.assertEqual(summary['total'],2)

    async def test_fast_faq_does_not_call_ai_or_operator(self):
        for query in ('чему учат на бмт','как поступить по бви'):
            self.context.user_data['mode']='question'
            with patch.object(bot.AI_CLIENT,'answer',new=AsyncMock()) as ai, patch.object(bot.DATA,'exact_answer', return_value=None):
                await bot.message(self.update(query),self.context)
                ai.assert_not_awaited()
            self.assertFalse(bot.PENDING)
        self.assertEqual(bot.STATS['template_answers'],2)

    async def test_advice_clarification_keeps_case_and_uses_preferences(self):
        from audit import summarize
        await bot.message(self.update('какое направление лучше'),self.context)
        self.assertFalse(bot.PENDING)
        self.assertEqual(self.context.user_data['mode'],'advice')
        with patch.dict(bot.os.environ,{'GIGACHAT_CREDENTIALS':'test'}),patch.object(bot.AI_CLIENT,'answer',new=AsyncMock(return_value=('Совет',['https://bmstu.ru']))) as ai:
            await bot.message(self.update('математика и физика'),self.context)
        self.assertIn('Помоги выбрать направление',ai.call_args.args[0])
        self.assertEqual(summarize(bot.JOURNAL.path)['total'],1)

    async def test_timeout_notice_before_handoff(self):
        with patch.dict(bot.os.environ,{'GIGACHAT_CREDENTIALS':'test'}),patch.object(bot.AI_CLIENT,'answer',new=AsyncMock(side_effect=bot.asyncio.TimeoutError)):
            await bot.message(self.update('Какие документы нужны для поступления после колледжа?'),self.context)
        texts=[c.args[1] for c in self.context.bot.send_message.call_args_list]
        self.assertIn(bot.DATA.text(72),texts)
        self.assertTrue(bot.PENDING)

    async def test_jur_department_and_faculty_use_existing_template(self):
        with patch.object(bot.AI_CLIENT, 'answer', new=AsyncMock()) as ai:
            for question in ['Чему учат на кафедре юр', 'Чему учат на факультете ЮР']:
                await bot.message(self.update(question), self.context)
        ai.assert_not_awaited()
        self.assertFalse(bot.PENDING)
        self.assertEqual(bot.STATS['template_answers'], 2)
        self.assertTrue(any('Безопасность в цифровом мире' in call.args[1]
                            for call in self.context.bot.send_message.call_args_list))

    async def test_search_notice_has_no_deadline_promise(self):
        with patch.dict(bot.os.environ, {'GIGACHAT_CREDENTIALS':'test'}), patch.object(
                bot.AI_CLIENT, 'answer', new=AsyncMock(return_value=('Ответ', ['https://bmstu.ru']))):
            await bot.message(self.update('На какое направление лучше идти если я люблю математику и информатику'), self.context)
        self.assertEqual(self.context.bot.send_message.call_args_list[0].args[1],
                         'Ищу информацию. Пожалуйста, подождите.')
        self.assertFalse(bot.PENDING)

    async def test_back_from_other_question_returns_to_input(self):
        await bot.callback(self.update(action='ask:question'), self.context)
        row = bot.DATA.records[0]
        await bot.message(self.update(row['Вопрос']), self.context)
        markup = self.context.bot.send_message.call_args.kwargs['reply_markup']
        self.assertEqual(markup.inline_keyboard[-1][0].callback_data, 'back:question')
        self.assertEqual(markup.inline_keyboard[-1][1].callback_data, 'menu')
        before = bot.STATS['appeals']
        await bot.callback(self.update(action='back:question'), self.context)
        self.assertEqual(self.context.user_data['mode'], 'question')
        self.assertEqual(self.context.bot.send_message.call_args.args[1], bot.DATA.text(25))
        self.assertEqual(bot.STATS['appeals'], before)
        await bot.message(self.update(row['Вопрос']), self.context)
        self.assertFalse(bot.PENDING)

    async def test_answer_back_survives_vote_and_later_menu(self):
        for question, destination, mode, prompt in [
            ('Вопрос', 'back:question', 'question', 25),
            ('Информация о программе: математика', 'back:program', 'program', 20),
            ('Проходные баллы по программе: математика', 'back:points', 'points', 2),
        ]:
            await bot.answer(self.context, 123, question, 'Ответ', 'operator')
            key = list(bot.ANSWERS)[-1]
            await bot.callback(self.update(action='menu'), self.context)
            update = self.update(action=f'down:{key}')
            await bot.callback(update, self.context)
            keyboard = update.callback_query.edit_message_reply_markup.call_args.kwargs['reply_markup']
            self.assertEqual(keyboard.inline_keyboard[0][0].callback_data, destination)
            await bot.callback(self.update(action=destination), self.context)
            self.assertEqual(self.context.user_data['mode'], mode)
            text = self.context.bot.send_message.call_args.args[1]
            self.assertEqual(text.rstrip(':'), bot.DATA.text(prompt).rstrip(':'))
            if mode != 'question':
                self.assertIsNone(self.context.bot.send_message.call_args.kwargs['reply_markup'])

    async def test_all_handoff_origins_survive_operator_reply(self):
        for mode, text, destination in [
            ('operator', 'Вопрос оператору', 'back:operator'),
            ('complaint', 'Жалоба на работу', 'back:complaint'),
            ('question', 'Редкий вопрос о поступлении', 'back:question'),
            ('program', 'Неизвестная программа', 'back:program'),
            ('points', 'Неизвестная программа', 'back:points'),
        ]:
            with self.subTest(mode=mode):
                await bot.callback(self.update(action='ask:' + mode), self.context)
                await bot.message(self.update(text), self.context)
                pending_key = list(bot.PENDING)[-1]
                self.assertEqual(bot.PENDING[pending_key]['back'], destination)
                markup = self.context.bot.send_message.call_args.kwargs['reply_markup']
                self.assertEqual(markup.inline_keyboard[-1][0].callback_data, destination)
                # Move elsewhere before reply; origin must belong to the ticket.
                await bot.callback(self.update(action='menu'), self.context)
                await bot.reply(self.update(f'/reply {pending_key} Ответ оператора', user=456), self.context)
                markup = self.context.bot.send_message.call_args.kwargs['reply_markup']
                self.assertEqual(markup.inline_keyboard[-1][0].callback_data, destination)
                await bot.callback(self.update(action=destination), self.context)
                self.assertEqual(self.context.user_data['mode'], mode)

    async def test_handoff_errors_keep_operator_and_complaint_input(self):
        for mode in ('operator', 'complaint'):
            await bot.callback(self.update(action='ask:' + mode), self.context)
            with patch.object(bot, 'OPERATOR', 0):
                await bot.message(self.update('Вопрос или жалоба'), self.context)
            markup = self.context.bot.send_message.call_args.kwargs['reply_markup']
            self.assertEqual(markup.inline_keyboard[-1][0].callback_data, 'back:' + mode)
        self.context.bot.send_message.side_effect = [Forbidden('blocked'), NS(message_id=701)]
        await bot.handoff(self.context, 123, 'Вопрос', back='back:operator')
        markup = self.context.bot.send_message.call_args.kwargs['reply_markup']
        self.assertEqual(markup.inline_keyboard[-1][0].callback_data, 'back:operator')
        self.context.bot.send_message.side_effect = None
        with patch.object(bot, 'PENDING', {str(i): {} for i in range(1000)}):
            await bot.handoff(self.context, 123, 'Жалоба', complaint=True)
        markup = self.context.bot.send_message.call_args.kwargs['reply_markup']
        self.assertEqual(markup.inline_keyboard[-1][0].callback_data, 'back:complaint')

    async def test_operator_votes_preserve_operator_input(self):
        for vote in ('up', 'down'):
            await bot.answer(self.context, 123, 'Вопрос', 'Ответ', 'operator', back='back:operator')
            key = list(bot.ANSWERS)[-1]
            update = self.update(action=f'{vote}:{key}')
            await bot.callback(update, self.context)
            markup = update.callback_query.edit_message_reply_markup.call_args.kwargs['reply_markup']
            self.assertEqual(markup.inline_keyboard[0][0].callback_data, 'back:operator')
            markup = self.context.bot.send_message.call_args.kwargs['reply_markup']
            self.assertEqual(markup.inline_keyboard[-1][0].callback_data, 'back:operator')

    async def test_escalation_keeps_original_program_input(self):
        await bot.answer(self.context, 123, 'Информация о программе: математика', 'Ответ', 'bot')
        key = list(bot.ANSWERS)[-1]
        await bot.callback(self.update(action=f'escalate:{key}'), self.context)
        self.assertEqual(next(iter(bot.PENDING.values()))['back'], 'back:program')

    async def test_queue_and_reply_work_after_state_reload(self):
        await bot.callback(self.update(action='ask:operator'), self.context)
        await bot.message(self.update('Уточните правила поступления'), self.context)
        pending, answers = bot.STATE_STORE.load()
        with patch.object(bot,'PENDING',pending),patch.object(bot,'ANSWERS',answers):
            await bot.reply(self.update('Ответ после перезапуска',user=456,reply_to=701),self.context)
            self.assertFalse(bot.PENDING)
            self.assertEqual(next(iter(bot.ANSWERS.values()))['back'],'back:operator')
        pending, answers = bot.STATE_STORE.load()
        self.assertFalse(pending)
        self.assertTrue(answers)

    async def test_vote_after_restart_learns_only_once(self):
        await bot.answer(self.context,123,'Уникальный вопрос для перезапуска','Ответ','bot',learn_on_like=True)
        pending, answers = bot.STATE_STORE.load()
        key=next(iter(answers))
        with patch.object(bot,'PENDING',pending),patch.object(bot,'ANSWERS',answers):
            await bot.callback(self.update(action='up:'+key),self.context)
        pending, answers = bot.STATE_STORE.load()
        self.assertTrue(answers[key]['voted'])
        with patch.object(bot,'PENDING',pending),patch.object(bot,'ANSWERS',answers):
            await bot.callback(self.update(action='up:'+key),self.context)
        self.assertEqual(bot.STATS['bot_up'],1)

    async def test_timeout_is_counted_in_report(self):
        from audit import summarize
        with patch.dict(bot.os.environ,{'GIGACHAT_CREDENTIALS':'test'}),patch.object(
                bot.AI_CLIENT,'answer',new=AsyncMock(side_effect=TimeoutError)):
            await bot.message(self.update('Новый вопрос об условиях приёма'),self.context)
        self.assertEqual(summarize(bot.JOURNAL.path)['ai_errors'],1)

    async def test_personal_data_never_reaches_operator_or_ai(self):
        with patch.object(bot.AI_CLIENT,'answer',new=AsyncMock()) as ai:
            await bot.message(self.update('Иванов Иван Иванович, какие условия приёма?'),self.context)
        ai.assert_not_awaited()
        self.assertFalse(bot.PENDING)
        self.assertTrue(all(c.args[0]==123 for c in self.context.bot.send_message.call_args_list))

    async def test_ai_personal_data_answer_is_not_delivered(self):
        with patch.dict(bot.os.environ,{'GIGACHAT_CREDENTIALS':'test'}),patch.object(
                bot.AI_CLIENT,'answer',new=AsyncMock(return_value=('Иванов Иван Иванович',['https://bmstu.ru']))):
            await bot.message(self.update('Новый вопрос о программах обучения'),self.context)
        self.assertFalse(bot.ANSWERS)
        self.assertTrue(bot.PENDING)
        self.assertFalse(any('Иванов Иван Иванович' in c.args[1] for c in self.context.bot.send_message.call_args_list))

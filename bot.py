"""First runnable stage: menus, CSV answers, operator and action journal."""
import json
import os
import secrets
from pathlib import Path

from dotenv import load_dotenv
from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup as Markup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters
from telegram.error import TelegramError
from core import Data, Journal, blocked

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')
DATA = Data(ROOT / 'data')
JOURNAL = Journal(ROOT / 'runtime' / 'actions.jsonl')
OPERATOR = int(os.getenv('OPERATOR_ID', '0'))
PENDING = {}  # Chat IDs and question texts are held in memory only.
ANSWERS = {}
STATS_PATH = ROOT / 'runtime' / 'stats.json'
STATS = json.loads(STATS_PATH.read_text(encoding='utf-8')) if STATS_PATH.exists() else {}
MENU = [
    ('Проходные баллы прошлых лет', 'ask:points'),
    ('Поступление без испытаний (БВИ)', 'tpl:3'),
    ('Платное обучение', 'tpl:4'), ('Целевое обучение', 'tpl:5'),
    ('Пилотный проект', 'tpl:6'), ('Факультеты', 'faculties'),
    ('Информация о программе', 'ask:program'),
    ('Об общежитиях', 'tpl:23'), ('О стипендиях', 'tpl:24'),
    ('Другой вопрос', 'ask:question'), ('Отправить жалобу', 'ask:complaint'),
    ('Задать вопрос оператору', 'ask:operator'),
]


def count(key):
    STATS[key] = STATS.get(key, 0) + 1
    temp = STATS_PATH.with_suffix('.tmp')
    temp.write_text(json.dumps(STATS, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(STATS_PATH)
    JOURNAL.record(key)


def nav(back='menu'):
    return [Button('← Назад', callback_data=back), Button('Открыть меню', callback_data='menu')]


async def send(context, chat_id, text, keyboard=None):
    # Splitting by UTF-16 code units keeps even emoji-heavy text below Telegram limits.
    chunks, chunk, length = [], '', 0
    for char in text:
        size = len(char.encode('utf-16-le')) // 2
        if length + size > 3900:
            chunks.append(chunk)
            chunk, length = '', 0
        chunk += char
        length += size
    chunks.append(chunk)
    for i, part in enumerate(chunks):
        await context.bot.send_message(chat_id, part or '—',
            reply_markup=keyboard if i == len(chunks) - 1 else None)


async def template(context, chat_id, number, keyboard=None):
    await send(context, chat_id, DATA.templates[number], keyboard or Markup([nav()]))
    count('template_messages')


async def menu(context, chat_id):
    context.user_data['mode'] = 'question'
    await template(context, chat_id, 21,
                   Markup([[Button(label, callback_data=action)] for label, action in MENU]))


async def command(update, context):
    if update.effective_chat.type != 'private':
        return
    chat = update.effective_chat.id
    name = update.message.text.split()[0].split('@')[0]
    JOURNAL.record('command_' + name.lstrip('/'))
    if name == '/myid':
        await send(context, chat, f'Ваш Telegram ID: {update.effective_user.id}')
    elif name == '/start':
        await template(context, chat, 1)
        await menu(context, chat)
    elif name == '/menu':
        await menu(context, chat)
    elif name == '/complaint':
        count('appeals')
        context.user_data['mode'] = 'complaint'
        await template(context, chat, 26)
    elif name in ('/report', '/logs'):
        if update.effective_user.id != OPERATOR:
            await send(context, chat, 'Команда доступна только оператору.')
            return
        if name == '/logs':
            from core import verify
            n, head = verify(JOURNAL.path)
            await send(context, chat, f'Записей в журнале: {n}\nПоследний хэш:\n{head}')
        else:
            labels = {'appeals': 'Обращения', 'template_messages': 'Шаблонные сообщения',
                      'knowledge_answers': 'Ответы из CSV', 'operator_questions': 'Вопросы оператору',
                      'operator_answers': 'Ответы оператора', 'complaints': 'Жалобы',
                      'bot_up': 'Лайки боту', 'bot_down': 'Дизлайки боту',
                      'operator_up': 'Лайки оператору', 'operator_down': 'Дизлайки оператору'}
            lines = ['Статистика'] + [f'{v}: {STATS.get(k, 0)}' for k, v in labels.items()]
            for source, label in [('bot', 'Бот'), ('operator', 'Оператор')]:
                good, bad = STATS.get(source + '_up', 0), STATS.get(source + '_down', 0)
                lines.append(f'{label}: ' + (f'{good / (good + bad):.1%} положительных оценок' if good + bad else 'пока нет оценок'))
            lines.append('Уникальные пользователи в этом этапе не учитываются.')
            await send(context, chat, '\n'.join(lines))


async def answer(context, chat, question, text, source):
    key = secrets.token_hex(6)
    ANSWERS[key] = {'chat': chat, 'question': question, 'source': source, 'voted': False}
    if len(ANSWERS) > 1000:
        del ANSWERS[next(iter(ANSWERS))]
    await send(context, chat, text, Markup([
        [Button('👍', callback_data=f'up:{key}'), Button('👎', callback_data=f'down:{key}')], nav()]))


async def handoff(context, chat, question, complaint=False):
    if not OPERATOR:
        await send(context, chat, 'Оператор пока не подключён. Попробуйте позже.', Markup([nav()]))
        return
    if len(PENDING) >= 1000:
        await send(context, chat, 'Очередь заполнена. Попробуйте позже.', Markup([nav()]))
        return
    key = secrets.token_hex(6)
    try:
        await send(context, OPERATOR,
            f'{"Жалоба" if complaint else "Вопрос"} №{key}\n\n{question}\n\n'
            f'Ответ: /reply {key} текст ответа')
    except TelegramError:
        JOURNAL.record('operator_delivery_failed')
        await send(context, chat, 'Не удалось передать обращение оператору. Попробуйте позже.', Markup([nav()]))
        return
    PENDING[key] = {'chat': chat, 'question': question, 'complaint': complaint}
    count('complaints' if complaint else 'operator_questions')
    await template(context, chat, 33 if complaint else 28)


async def reply(update, context):
    if update.effective_chat.type != 'private' or update.effective_user.id != OPERATOR:
        return
    parts = update.message.text.split(maxsplit=2)
    if len(parts) != 3 or parts[1] not in PENDING:
        await update.message.reply_text('Формат: /reply номер текст. Номер должен быть из активного обращения.')
        return
    text = parts[2]
    item = PENDING[parts[1]]
    # Operator replies may contain official links; personal data still need manual review.
    await answer(context, item['chat'], item['question'], text, 'operator')
    del PENDING[parts[1]]
    count('complaint_answers' if item['complaint'] else 'operator_answers')
    await update.message.reply_text('Ответ доставлен.')


async def callback(update, context):
    if update.effective_chat.type != 'private':
        return
    query = update.callback_query
    await query.answer()
    chat, action = update.effective_chat.id, query.data
    JOURNAL.record('button_' + action.split(':')[0])
    if action == 'menu':
        await menu(context, chat)
    elif action in ('faculties', 'back_faculties'):
        if action == 'faculties':
            count('appeals')
        rows = [[Button(DATA.templates[i].split('\n')[0][:60], callback_data=f'tpl:{i}')] for i in range(7, 20)]
        await template(context, chat, 22, Markup(rows + [nav()]))
    elif action.startswith('tpl:'):
        number = int(action.split(':')[1])
        if number not in {*range(3, 20), 23, 24}:
            return
        count('appeals')
        context.user_data['mode'] = 'question'
        await template(context, chat, number, Markup([nav('back_faculties' if 7 <= number <= 19 else 'menu')]))
    elif action.startswith('ask:'):
        mode = action.split(':')[1]
        prompts = {'points': 2, 'program': 20, 'question': 25, 'complaint': 26, 'operator': 27}
        if mode in prompts:
            count('appeals')
            context.user_data['mode'] = mode
            await template(context, chat, prompts[mode])
    elif action.startswith(('up:', 'down:', 'escalate:')):
        kind, key = action.split(':')
        item = ANSWERS.get(key)
        if not item or item['chat'] != chat:
            await send(context, chat, 'Это действие устарело. Задайте вопрос заново.', Markup([nav()]))
            return
        if kind == 'escalate':
            if not item.get('escalated'):
                item['escalated'] = True
                await handoff(context, chat, item['question'])
            return
        if item['voted']:
            return
        item['voted'] = True
        count(item['source'] + '_' + kind)
        if kind == 'up':
            await template(context, chat, 31)
            await menu(context, chat)
        else:
            await template(context, chat, 32, Markup([
                [Button('Переформулировать вопрос', callback_data='ask:question')],
                [Button('Передать вопрос оператору', callback_data=f'escalate:{key}')], nav()]))


async def message(update, context):
    if update.effective_chat.type != 'private':
        return
    chat, text = update.effective_chat.id, update.message.text
    JOURNAL.record('incoming_message')
    if not text or len(text) > 3000 or blocked(text):
        await send(context, chat, 'Пришлите короткий текст вопроса без файлов, ссылок и персональных данных.', Markup([nav()]))
        return
    count('appeals')
    mode = context.user_data.pop('mode', 'question')
    if mode in ('operator', 'complaint'):
        await handoff(context, chat, text, complaint=mode == 'complaint')
        return
    found = DATA.exact_answer(text)
    if found:
        await answer(context, chat, text, found, 'bot')
        count('knowledge_answers')
    else:
        # No semantic guessing in the first stage: an unknown question goes to a human.
        await handoff(context, chat, text)


async def init(app):
    await app.bot.set_my_commands([('start', 'Начать'), ('menu', 'Главное меню'), ('complaint', 'Отправить жалобу')])


async def error(update, context):
    # Do not log Update objects, message text, credentials or chat IDs.
    JOURNAL.record('handler_error_' + type(context.error).__name__)
    if update and update.effective_chat:
        try:
            await send(context, update.effective_chat.id, 'Не удалось выполнить действие. Попробуйте ещё раз.', Markup([nav()]))
        except TelegramError:
            pass


def main():
    token = os.getenv('TELEGRAM_BOT_TOKEN')
    if not token:
        raise SystemExit('Заполните TELEGRAM_BOT_TOKEN в .env. Инструкция — в README.md.')
    app = Application.builder().token(token).concurrent_updates(False).post_init(init).build()
    app.add_handler(CommandHandler(['start', 'menu', 'complaint', 'report', 'logs', 'myid'], command))
    app.add_handler(CommandHandler('reply', reply))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.ALL, message))
    app.add_error_handler(error)
    app.run_polling(allowed_updates=['message', 'callback_query'])


if __name__ == '__main__':
    main()

"""First runnable stage: menus, CSV answers, operator and action journal."""
import asyncio
import json
import os
import secrets
import hashlib
import hmac
import re
from functools import wraps
from audit import CURRENT_CASE, CURRENT_CATEGORY, summarize
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from telegram import InlineKeyboardButton as Button, InlineKeyboardMarkup as Markup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters
from telegram.error import TelegramError
from core import Data, Journal, blocked
from privacy import has_personal_data
from ai_search import AI, OffTopic
from topics import clearly_off_topic
from routing import faq_template, needs_preferences
from state_store import StateStore
from processing import ChatProcessor

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')
DATA = Data(ROOT / 'data')
AI_CLIENT = AI(topic_prompt=DATA.text(62), fallback_template=DATA.text(63), citation_prompt=DATA.text(66), style_prompt=DATA.text(67), recommendation_prompt=DATA.text(74))
JOURNAL = Journal(ROOT / 'runtime' / 'actions.jsonl')
OPERATOR = int(os.getenv('OPERATOR_ID', '0'))
STATE_STORE = StateStore(ROOT / 'runtime')
PENDING, ANSWERS = STATE_STORE.load()
STATS_PATH = ROOT / 'runtime' / 'stats_v2.json'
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


def audited(kind):
    """Bind one anonymous case to a whole handler, restoring nested contexts."""
    def decorate(handler):
        @wraps(handler)
        async def wrapped(update, context):
            if update.effective_chat.type != 'private':
                return await handler(update, context)
            case = None
            category = None
            if kind == 'callback':
                action = update.callback_query.data
                if not action.startswith(('up:', 'down:', 'escalate:')):
                    context.user_data.pop('input_case_id', None)
                if action.startswith(('up:', 'down:', 'escalate:')):
                    item = ANSWERS.get(action.split(':', 1)[1])
                    if item and item['chat'] == update.effective_chat.id:
                        case = item.get('case_id')
                        category = item.get('category')
            if kind in ('message', 'reply'):
                original = getattr(update.message, 'reply_to_message', None)
                if update.effective_user.id == OPERATOR:
                    item = next((p for p in PENDING.values() if original and
                        original.message_id in p.get('operator_messages', [])), None)
                    raw = update.message.text or ''
                    if not item and raw.startswith('/reply '):
                        item = PENDING.get(raw.split(maxsplit=2)[1])
                    if item:
                        case = item.get('case_id')
                        category = item.get('category')
                if not case and not original:
                    case = context.user_data.pop('input_case_id', None)
            case = case or CURRENT_CASE.get() or secrets.token_hex(12)
            token = CURRENT_CASE.set(case)
            category_token = CURRENT_CATEGORY.set(category if category else CURRENT_CATEGORY.get())
            try:
                JOURNAL.record(kind + '_received')
                result = await handler(update, context)
                JOURNAL.record(kind + '_completed')
                return result
            except Exception as exc:
                JOURNAL.record('handler_failed_' + type(exc).__name__)
                raise
            finally:
                CURRENT_CASE.reset(token)
                CURRENT_CATEGORY.reset(category_token)
        return wrapped
    return decorate


def save_state():
    STATE_STORE.save(PENDING, ANSWERS)


def save_stats():
    STATS.setdefault('since', datetime.now(timezone.utc).isoformat())
    temp = STATS_PATH.with_suffix('.tmp')
    temp.write_text(json.dumps(STATS, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(STATS_PATH)


def count(key):
    STATS[key] = STATS.get(key, 0) + 1
    save_stats()
    JOURNAL.record(key)


def visit(user_id):
    # Persistent pseudonyms allow counting repeat visitors without raw Telegram IDs.
    salt = STATS.setdefault('_salt', secrets.token_hex(32))
    key = hmac.new(salt.encode(), str(user_id).encode(), hashlib.sha256).hexdigest()
    visitors = STATS.setdefault('_visitors', [])
    if key not in visitors:
        visitors.append(key)
        save_stats()


def stats_report():
    value = lambda key: STATS.get(key, 0)
    def ratio(source):
        good, bad = value(source + '_up'), value(source + '_down')
        return f'{good / (good + bad):.1%}' if good + bad else DATA.text(51)
    counters = {key: value(key) for key in (
        'appeals', 'template_answers', 'knowledge_answers', 'web_answers',
        'operator_questions', 'operator_answers', 'bot_up', 'bot_down',
        'operator_up', 'operator_down', 'complaints')}
    return DATA.text(53, since=STATS.get('since', DATA.text(52)),
                     users=len(STATS.get('_visitors', [])),
                     bot_ratio=ratio('bot'), operator_ratio=ratio('operator'),
                     pending=value('operator_questions') - value('operator_answers'),
                     **counters)


def report():
    return DATA.text(64, **summarize(JOURNAL.path))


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
    sent = []
    for i, part in enumerate(chunks):
        sent.append(await context.bot.send_message(chat_id, part or '—',
            reply_markup=keyboard if i == len(chunks) - 1 else None))
    JOURNAL.record('message_sent')
    return sent


async def template(context, chat_id, number, keyboard=None, no_buttons=False):
    text = DATA.templates[number]
    if number in (2, 20):
        text = text.rstrip().rstrip(':') + ':'
    await send(context, chat_id, text, None if no_buttons else (keyboard or Markup([nav()])))
    JOURNAL.record('template_' + str(number))
    if number in {*range(3, 20), 23, 24}:
        count('template_answers')


async def menu(context, chat_id):
    context.user_data['mode'] = 'question'
    context.user_data.pop('input_case_id', None)
    await template(context, chat_id, 21,
                   Markup([[Button(label, callback_data=action)] for label, action in MENU]))


@audited('command')
async def command(update, context):
    if update.effective_chat.type != 'private':
        return
    chat = update.effective_chat.id
    name = update.message.text.split()[0].split('@')[0]
    JOURNAL.record('command_' + name.lstrip('/') if name in ('/start','/menu','/complaint','/report','/stats','/myid') else 'unknown_command')
    if name in ('/start', '/menu', '/complaint'):
        visit(update.effective_user.id)
    if name == '/myid':
        await send(context, chat, DATA.text(34, user_id=update.effective_user.id))
    elif name == '/start':
        await template(context, chat, 1, no_buttons=True)
        await menu(context, chat)
    elif name == '/menu':
        await menu(context, chat)
    elif name == '/complaint':
        count('appeals')
        context.user_data['mode'] = 'complaint'
        context.user_data['input_case_id'] = JOURNAL.case_id
        await template(context, chat, 26)
    elif name in ('/report', '/stats'):
        if update.effective_user.id != OPERATOR:
            await send(context, chat, DATA.text(35))
            return
        try:
            text = report() if name == '/report' else stats_report()
        except (ValueError, OSError):
            text = DATA.text(65)
        await send(context, chat, text)


def answer_back(question):
    if question.startswith('Информация о программе: '):
        return 'back:program'
    if question.startswith('Проходные баллы по программе: '):
        return 'back:points'
    return 'back:question'


async def answer(context, chat, question, text, source, learn_on_like=False, back=None):
    key = secrets.token_hex(6)
    ANSWERS[key] = {'chat': chat, 'question': question, 'source': source, 'voted': False,
                    'answer': text, 'back': back or answer_back(question), 'learn_on_like': learn_on_like, 'case_id': JOURNAL.case_id, 'category':CURRENT_CATEGORY.get()}
    if len(ANSWERS) > 1000:
        del ANSWERS[next(iter(ANSWERS))]
    await send(context, chat, text, Markup([
        [Button('👍', callback_data=f'up:{key}'), Button('👎', callback_data=f'down:{key}')], nav(ANSWERS[key]['back'])]))
    save_state()
    JOURNAL.record('answer_delivered_' + source)


async def handoff(context, chat, question, complaint=False, back=None):
    back = back or ('back:complaint' if complaint else answer_back(question))
    if not OPERATOR:
        JOURNAL.record('handoff_unavailable')
        await send(context, chat, DATA.text(37), Markup([nav(back)]))
        return
    if len(PENDING) >= 1000:
        JOURNAL.record('handoff_unavailable')
        await send(context, chat, DATA.text(38), Markup([nav(back)]))
        return
    key = secrets.token_hex(6)
    PENDING[key] = {'case_id': JOURNAL.case_id, 'category': CURRENT_CATEGORY.get(),
                    'chat': chat, 'question': question, 'complaint': complaint, 'back': back,
                    'operator_messages': [], 'delivered': False}
    save_state()  # Ticket exists before the operator can receive it.
    try:
        sent = await send(context, OPERATOR,
            DATA.text(39, kind='Жалоба' if complaint else 'Вопрос', ticket=key, question=question))
    except TelegramError:
        del PENDING[key]
        save_state()
        JOURNAL.record('operator_delivery_failed')
        await send(context, chat, DATA.text(40), Markup([nav(back)]))
        return
    JOURNAL.record('handoff_succeeded')
    PENDING[key]['operator_messages'] = [m.message_id for m in sent]
    save_state()
    if not complaint:
        count('operator_questions')
    await template(context, chat, 33 if complaint else 28, Markup([nav(back)]))
    return True


@audited('reply')
async def reply(update, context):
    if update.effective_chat.type != 'private' or update.effective_user.id != OPERATOR:
        return
    original = getattr(update.message, 'reply_to_message', None)
    raw = update.message.text or ''
    key, text = None, raw
    if original:
        key = next((k for k, item in PENDING.items()
                    if original.message_id in item.get('operator_messages', [])), None)
        if raw.split(maxsplit=1)[0:1] == ['/reply']:
            text = raw.partition(' ')[2]
    elif raw.startswith('/reply'):
        parts = raw.split(maxsplit=2)
        if len(parts) == 3:
            key, text = parts[1:]
    if key not in PENDING:
        await update.message.reply_text(DATA.text(41))
        return
    if not text.strip():
        await update.message.reply_text(DATA.text(42))
        return
    # Preserve official URLs in answers; reject common personal-data patterns.
    without_urls = re.sub(r'https?://[^\s]+', '', text)
    if blocked(without_urls):
        await update.message.reply_text(DATA.text(43))
        return
    item = PENDING[key]
    if not item.get('delivered'):
        if item['complaint']:
            await send(context, item['chat'], text, Markup([nav(item.get('back', 'back:complaint'))]))
        else:
            await answer(context, item['chat'], item['question'], text, 'operator',
                         back=item.get('back', answer_back(item['question'])))
        item['delivered'] = True
        item['answer'] = text
        save_state()
        count('complaint_answers' if item['complaint'] else 'operator_answers')
    if not item['complaint']:
        try:
            DATA.learn(item['question'], item['answer'])
        except (OSError, ValueError):
            JOURNAL.record('knowledge_save_failed')
            await update.message.reply_text(DATA.text(44))
            return
        JOURNAL.record('knowledge_updated')
    del PENDING[key]
    save_state()


@audited('callback')
async def callback(update, context):
    if update.effective_chat.type != 'private':
        return
    query = update.callback_query
    await query.answer()
    chat, action = update.effective_chat.id, query.data
    visit(update.effective_user.id)
    JOURNAL.record('button_received')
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
        JOURNAL.classify('menu')
        context.user_data['mode'] = 'question'
        await template(context, chat, number, Markup([nav('back_faculties' if 7 <= number <= 19 else 'menu')]))
    elif action.startswith(('ask:', 'back:')):
        mode = action.split(':')[1]
        prompts = {'points': 2, 'program': 20, 'question': 25, 'complaint': 26, 'operator': 27}
        if mode in prompts:
            if action.startswith('ask:'):
                count('appeals')
            context.user_data['mode'] = mode
            context.user_data['input_case_id'] = JOURNAL.case_id
            await template(context, chat, prompts[mode], no_buttons=mode in ('points', 'program'))
    elif action.startswith(('up:', 'down:', 'escalate:')):
        kind, key = action.split(':')
        item = ANSWERS.get(key)
        if not item or item['chat'] != chat:
            await send(context, chat, DATA.text(45), Markup([[Button('Открыть меню', callback_data='menu')]]))
            return
        if kind == 'escalate':
            if item['source'] == 'operator':
                return
            if not item.get('escalated'):
                item['escalated'] = bool(await handoff(context, chat, item['question'],
                    back=item.get('back', answer_back(item['question']))))
                save_state()
            return
        if item['voted']:
            return
        if kind == 'up' and item.get('learn_on_like'):
            try:
                # Preserve an existing curated answer; normalize punctuation/case
                # for duplicate detection. Semantic guesses must not merge facts.
                if DATA.exact_answer(item['question']) is None:
                    DATA.learn(item['question'], item['answer'])
                    JOURNAL.record('ai_answer_saved_after_like')
                else:
                    JOURNAL.record('knowledge_duplicate_skipped')
            except (OSError, ValueError):
                JOURNAL.record('ai_answer_save_failed')
                await send(context, chat, DATA.text(61))
                return
        # Edit only the clicked answer; keep its navigation buttons.
        await query.edit_message_reply_markup(reply_markup=Markup([nav(item.get('back', answer_back(item['question'])))]))
        item['voted'] = True
        save_state()
        count(item['source'] + '_' + kind)
        if kind == 'up':
            await template(context, chat, 31, Markup([nav(item.get('back', answer_back(item['question'])))]))
        else:
            rows = [[Button('Переформулировать вопрос', callback_data=item.get('back', answer_back(item['question'])))]]
            if item['source'] != 'operator':
                rows.append([Button('Передать вопрос оператору', callback_data=f'escalate:{key}')])
            rows.append(nav(item.get('back', answer_back(item['question']))))
            await template(context, chat, 54 if item['source'] == 'operator' else 32, Markup(rows))


async def reject_off_topic(context, chat):
    JOURNAL.classify('other')
    JOURNAL.record('off_topic_rejected')
    await send(context, chat, DATA.text(29))
    await menu(context, chat)


async def ai_or_operator(context, chat, question):
    if os.getenv('GIGACHAT_CREDENTIALS'):
        await send(context, chat, DATA.text(73))
        try:
            JOURNAL.record('ai_search_started')
            prompt = DATA.text(57) + '\n' + DATA.text(60)
            if question.startswith('Информация о программе: '):
                prompt += '\n' + DATA.text(59)
            result = await AI_CLIENT.answer(question, DATA.records, prompt)
            JOURNAL.record('ai_search_found' if result else 'ai_search_no_answer')
        except (asyncio.TimeoutError, TimeoutError):
            JOURNAL.record('ai_search_timeout')
            await send(context, chat, DATA.text(72))
            return await handoff(context, chat, question)
        except OffTopic:
            await reject_off_topic(context, chat)
            return True
        except Exception as exc:
            # Never log requests, credentials, provider response bodies or user text.
            JOURNAL.record('ai_error_' + type(exc).__name__)
            result = None
        if result and has_personal_data(result[0]):
            JOURNAL.record('ai_answer_privacy_rejected')
            result = None
        if result:
            text, sources = result
            await answer(context, chat, question,
                         DATA.text(56, answer=text, sources='\n'.join(sources)), 'bot', learn_on_like=True)
            count('web_answers')
            return True
        await send(context, chat, DATA.text(58))
    if not os.getenv('GIGACHAT_CREDENTIALS'):
        JOURNAL.record('ai_unavailable')
    return await handoff(context, chat, question)


@audited('message')
async def message(update, context):
    if update.effective_chat.type != 'private':
        return
    # Operator replies must be handled before the ordinary input/link filter.
    if update.effective_user.id == OPERATOR and getattr(update.message, 'reply_to_message', None):
        await reply(update, context)
        return
    visit(update.effective_user.id)
    chat, text = update.effective_chat.id, update.message.text
    JOURNAL.record('incoming_message')
    mode = context.user_data.get('mode', 'question')
    context.user_data['last_input_mode'] = mode
    if not text or not text.strip() or len(text) > 3000 or blocked(text):
        JOURNAL.classify('other')
        JOURNAL.record('input_rejected')
        await send(context, chat, DATA.text(46),
                   None if mode in ('points', 'program') else Markup([nav('back:' + mode if mode in ('question', 'operator', 'complaint') else 'back:question')]))
        return
    count('appeals')
    if mode != 'complaint' and clearly_off_topic(text):
        await reject_off_topic(context, chat)
        return
    JOURNAL.classify(mode if mode in ('complaint', 'operator') else 'bot')
    if mode in ('points', 'program'):
        # Reuse an explicit learned answer; unrelated facts/scores still do not
        # replace a program description.
        found = DATA.program_answer(text, mode)
        prefix = 'Проходные баллы по программе: ' if mode == 'points' else 'Информация о программе: '
        question = prefix + text
        if found:
            context.user_data['mode'] = 'question'
            await answer(context, chat, question, found, 'bot')
            count('knowledge_answers')
        else:
            # Keep the input mode on delivery failure so the user can retry.
            if await ai_or_operator(context, chat, question):
                context.user_data['mode'] = 'question'
        return
    context.user_data['mode'] = 'question'
    if mode in ('operator', 'complaint'):
        if mode == 'complaint':
            count('complaints')
        await handoff(context, chat, text, complaint=mode == 'complaint', back='back:' + mode)
        return
    if mode == 'advice':
        text = 'Помоги выбрать направление по интересам: ' + text
    found = DATA.exact_answer(text)
    if found:
        await answer(context, chat, text, found, 'bot')
        count('knowledge_answers')
    else:
        template_id = faq_template(text)
        if template_id:
            await answer(context, chat, text, DATA.text(template_id), 'bot')
            count('template_answers')
        elif needs_preferences(text):
            context.user_data['mode'] = 'advice'
            context.user_data['input_case_id'] = JOURNAL.case_id
            JOURNAL.record('preferences_requested')
            await send(context, chat, DATA.text(70), Markup([nav('back:question')]))
        else:
            await ai_or_operator(context, chat, text)


async def init(app):
    JOURNAL.record('bot_started')
    await app.bot.set_my_commands([('start', 'Начать'), ('menu', 'Главное меню'), ('complaint', 'Отправить жалобу')])


async def error(update, context):
    # Do not log Update objects, message text, credentials or chat IDs.
    JOURNAL.record('handler_error_' + type(context.error).__name__)
    if update and update.effective_chat:
        try:
            mode = context.user_data.get('last_input_mode', 'question')
            back = 'back:' + mode if mode in ('question','program','points','operator','complaint') else 'back:question'
            await send(context, update.effective_chat.id, DATA.text(48), Markup([nav(back)]))
        except TelegramError:
            pass


def main():
    token = os.getenv('TELEGRAM_BOT_TOKEN')
    if not token:
        raise SystemExit('Заполните TELEGRAM_BOT_TOKEN в .env. Инструкция — в README.md.')
    app = Application.builder().token(token).concurrent_updates(ChatProcessor()).post_init(init).build()
    app.add_handler(CommandHandler(['start', 'menu', 'complaint', 'report', 'stats', 'myid'], command))
    app.add_handler(CommandHandler('reply', reply))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, message))
    app.add_error_handler(error)
    app.run_polling(allowed_updates=['message', 'callback_query'])


if __name__ == '__main__':
    main()

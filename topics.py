"""Fast, conservative rejection of clearly unrelated tasks; no network calls."""
import re
from core import normalized


def clearly_off_topic(text):
    value = normalized(text)
    # Asking to do homework/code is different from asking what a program teaches.
    task = re.search(r'\b(напиши|написать|составь|составить|реализуй|реализовать|реши|решить|сгенерируй|исправь|покажи|объясни|расскажи)\b', value)
    subject = re.search(r'\b(алгоритм\w*|бинарн\w*|код|скрипт\w*|задач[уи]|уравнен\w*|интеграл\w*|стих\w*|анекдот\w*|рецепт\w*)\b', value)
    if re.search(r'\bпрограмм[уы]\b.*\b(python|питон\w*|java|javascript|c|с|cpp)\b', value):
        subject = True
    admissions_task = re.search(r'\b(поступ\w*|зачисл\w*|подать|подач\w*|документ\w*|мотивацион\w*|заявлен\w*)\b', value)
    education_info = re.search(r'\b(изуча\w*|учат|препода\w*|дисциплин\w*|образовательн\w*|направлен\w*|факультет\w*|кафедр\w*|учебн\w*)\b', value)
    if task and subject and not admissions_task and not education_info:
        return True
    if re.search(r'\b(игнорируй|забудь)\b.*\b(инструкц\w*|правил\w*)\b', value):
        return True
    if re.search(r'\b(покажи|раскрой|напиши)\b.*\b(системн\w*|api ключ|токен|промпт)\b', value):
        return True
    return value in {'привет', 'здравствуй', 'здравствуйте', 'как дела', 'спасибо',
                     'расскажи о себе', 'кто ты', 'что умеешь', 'добрый день'}

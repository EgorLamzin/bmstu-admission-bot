"""Conservative local filters; not a guarantee of universal PII recognition."""
import re
import unicodedata


def canonical(text):
    text = unicodedata.normalize('NFKC', str(text))
    return ''.join(c for c in text if unicodedata.category(c) != 'Cf')


def has_link(text):
    text = canonical(text)
    return bool(re.search(
        r'(?:https?|ftp)://|www\.|t\.me/|(?<!\w)@\w+|'
        r'(?<![\w.])[\w-]+(?:\.[\w-]+)*\.(?:[a-zа-я]{2,63}|xn--[a-z0-9-]+)(?=[/:?#\s.,;!)]|$)',
        text, re.I))


def has_personal_data(text):
    text = canonical(text)
    if re.search(r'[\w.+-]+@[\w.-]+|(?:\+?\d[\s()\-]*){10,}', text):
        return True
    if re.search(r'\b(?:меня\s+зовут|мо[йя]\s+(?:фамилия|адрес|паспорт|снилс|телефон)|'
                 r'проживаю|живу\s+(?:по\s+адресу|на\s+улице)|адрес\s*:|'
                 r'паспорт\s*(?:№|номер|:)|снилс\s*[:№])', text, re.I):
        return True
    # Full name with a patronymic, also in lowercase. Avoid treating program titles as names.
    if re.search(r'\b[а-яё-]{2,}\s+[а-яё-]{2,}\s+[а-яё-]*(?:ович|евич|овна|евна|ична)\b', text, re.I):
        return True
    if re.search(r'\b[А-ЯЁ][а-яё-]+(?:ов|ев|ин|ова|ева|ина|ский|ская)\s+[А-ЯЁ][а-яё-]+\b', text):
        return True
    if re.search(r'\b[А-ЯЁ][а-яё-]+\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.', text):
        return True
    if re.search(r'\b(?:ул(?:ица)?\.?|проспект|переулок|бульвар)\s+[^\n,;]{2,60}'
                 r'(?:,\s*|\s+)(?:д(?:ом)?\.?\s*)?\d+', text, re.I):
        return True
    return False


def blocked(text):
    return has_link(text) or has_personal_data(text)

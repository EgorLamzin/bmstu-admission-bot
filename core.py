"""CSV data and a tamper-evident action journal. No Telegram dependency."""
import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path


def normalized(text):
    return re.sub(r'[^\w]+', ' ', text.casefold().replace('ё', 'е')).strip()


class Data:
    def __init__(self, root):
        self.root = Path(root)
        with (self.root / 'templates.csv').open(encoding='utf-8-sig', newline='') as f:
            self.templates = {int(r['ID']): r['Текст'] for r in csv.DictReader(f)}
        if not set(range(1, 34)) <= self.templates.keys():
            raise ValueError('В templates.csv необходимы ID 1–33')
        with (self.root / 'knowledge.csv').open(encoding='utf-8-sig', newline='') as f:
            self.records = list(csv.DictReader(f))

    def exact_answer(self, question):
        matches = {r['Ответ'] for r in self.records
                   if normalized(r['Вопрос']) == normalized(question)}
        return next(iter(matches)) if len(matches) == 1 else None


def digest(record):
    return hashlib.sha256(json.dumps(record, ensure_ascii=False,
                          sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def verify(path):
    previous = '0' * 64
    count = 0
    if not Path(path).exists():
        return count, previous
    with Path(path).open(encoding='utf-8') as f:
        for count, line in enumerate(f, 1):
            record = json.loads(line)
            actual = record.pop('hash')
            if record['previous_hash'] != previous or digest(record) != actual:
                raise ValueError(f'Нарушена цепочка: строка {count}')
            previous = actual
    return count, previous


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.count, self.previous = verify(self.path)

    def record(self, category):
        record = {'case_id': self.count + 1,
                  'time': datetime.now(timezone.utc).isoformat(),
                  'category': category, 'previous_hash': self.previous}
        value = digest(record)
        with self.path.open('a', encoding='utf-8') as f:
            f.write(json.dumps({**record, 'hash': value}, ensure_ascii=False) + '\n')
        self.count += 1
        self.previous = value


def blocked(text):
    """Reject links and common personal-data patterns before forwarding text."""
    return bool(re.search(
        r'https?://|www\.|t\.me/|[\w.+-]+@[\w.-]+|(?<!\w)@\w+|'
        r'(?:\+?\d[\s()\-]*){10,}|'
        r'\b(?:меня зовут|моя фамилия|мой адрес|мой паспорт|мой снилс)\b',
        text, re.I))

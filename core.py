"""CSV data and a tamper-evident action journal. No Telegram dependency."""
import csv
import hashlib
import json
import re
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def normalized(text):
    return re.sub(r'[^\w]+', ' ', text.casefold().replace('ё', 'е')).strip()


class Data:
    def __init__(self, root):
        self.root = Path(root)
        self.install_templates()
        with (self.root / 'templates.csv').open(encoding='utf-8-sig', newline='') as f:
            self.templates = {int(r['ID']): r['Текст'] for r in csv.DictReader(f)}
        if not set(range(1, 34)) <= self.templates.keys():
            raise ValueError('В templates.csv необходимы ID 1–33')
        with (self.root / 'knowledge.csv').open(encoding='utf-8-sig', newline='') as f:
            self.records = list(csv.DictReader(f))

    def install_templates(self):
        """Merge new IDs once, preserving every existing row and edited text."""
        additions = self.root / 'templates_additions.csv'
        if not additions.exists():
            return
        path = self.root / 'templates.csv'
        with path.open(encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            fields, rows = reader.fieldnames, list(reader)
        ids = {int(row['ID']) for row in rows}
        new = []
        with additions.open(encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                if int(row['ID']) not in ids:
                    new.append({field: row.get(field, '') for field in fields})
                    ids.add(int(row['ID']))
        if not new:
            return
        handle, name = tempfile.mkstemp(dir=self.root, suffix='.tmp')
        try:
            with os.fdopen(handle, 'w', encoding='utf-8-sig', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows + new)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def text(self, number, **values):
        text = self.templates[number]
        return text.format(**values) if values else text

    def exact_answer(self, question):
        matches = {r['Ответ'] for r in self.records
                   if normalized(r['Вопрос']) == normalized(question)}
        return next(iter(matches)) if len(matches) == 1 else None

    def learn(self, question, answer):
        """Reload before updating; atomically replace CSV, then refresh memory."""
        path = self.root / 'knowledge.csv'
        with path.open(encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            fields = reader.fieldnames
            rows = list(reader)
        matches = [r for r in rows if normalized(r['Вопрос']) == normalized(question)]
        if matches:
            for row in matches:
                row['Ответ'] = answer
        else:
            row = {field: '' for field in fields}
            row.update({'ID': str(max((int(r['ID']) for r in rows), default=0) + 1),
                        'Вопрос': question, 'Ответ': answer})
            rows.append(row)
        handle, name = tempfile.mkstemp(dir=self.root, suffix='.tmp')
        try:
            with os.fdopen(handle, 'w', encoding='utf-8-sig', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
        self.records = rows

    def program_answer(self, query, mode):
        """Match explicit program names in existing data, never guess codes."""
        query = normalized(query)
        if not query:
            return None
        # Learned answers for contextual questions take precedence.
        prefix = 'Проходные баллы по программе: ' if mode == 'points' else 'Информация о программе: '
        learned = self.exact_answer(prefix + query)
        if learned:
            return learned
        lines = []
        for row in self.records:
            if 'проходн' not in normalized(row['Вопрос']):
                continue
            for line in row['Ответ'].splitlines():
                title, sep, _ = line.partition(':')
                if sep and query == normalized(title):
                    lines.append(line)
                elif sep and query == normalized(re.sub(r'\([^)]*\)', '', title)):
                    lines.append(line)
        if mode == 'points':
            return '\n'.join(dict.fromkeys(lines)) or None
        if not lines:
            return None
        names = {normalized(re.sub(r'\([^)]*\)', '', line.partition(':')[0])) for line in lines}
        sections = []
        for row in self.records:
            question = normalized(row['Вопрос'])
            if 'проходн' in question:
                continue
            if any(name in question for name in names):
                # For a department-specific request keep only explicitly matching records.
                departments = re.findall(r'ибм\s*\d+', query)
                if departments and not all(d in question for d in departments):
                    continue
                sections.append(row['Вопрос'] + '\n' + row['Ответ'])
        sections.append(self.text(50, points='\n'.join(dict.fromkeys(lines))))
        return self.text(49, sections='\n\n'.join(sections))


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

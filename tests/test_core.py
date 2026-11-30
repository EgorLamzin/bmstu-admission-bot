import json
import tempfile
import unittest
import shutil
import csv
from pathlib import Path
from core import Data, Journal, verify, blocked


class CoreTests(unittest.TestCase):
    def test_original_csv(self):
        data = Data(Path(__file__).resolve().parents[1] / 'data')
        self.assertGreaterEqual(len(data.records), 19)
        self.assertTrue(set(range(1, 34)) <= data.templates.keys())
        record = data.records[0]
        self.assertEqual(data.exact_answer(record['Вопрос'].upper()), record['Ответ'])
        self.assertIsNone(data.exact_answer('Каков смысл жизни?'))
        self.assertIsNone(data.exact_answer('Какие документы нужны?'))

    def test_program_description_is_not_replaced_by_scores(self):
        data = Data(Path(__file__).resolve().parents[1] / 'data')
        self.assertIsNone(data.program_answer('Бизнес-информатика', 'program'))
        self.assertIn('ИБМ6', data.program_answer('Бизнес-информатика', 'points'))

    def test_tampering_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'actions.jsonl'
            journal = Journal(path)
            journal.record('start')
            journal.record('answer')
            self.assertEqual(verify(path)[0], 2)
            path.write_text(path.read_text().replace('start', 'other'))
            with self.assertRaises(ValueError):
                verify(path)

    def test_restart_continues_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'actions.jsonl'
            Journal(path).record('first')
            Journal(path).record('second')
            self.assertEqual(verify(path)[0], 2)
            self.assertEqual(json.loads(path.read_text().splitlines()[1])['sequence'], 2)

    def test_input_filter(self):
        for value in ['https://example.com', 'test@example.com', '+7 (999) 123-45-67', 'меня зовут Егор']:
            self.assertTrue(blocked(value), value)
        self.assertFalse(blocked('Какие проходные баллы были в 2025 году?'))

    def test_learning_updates_existing_question_without_duplicate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'data'
            shutil.copytree(Path(__file__).resolve().parents[1] / 'data', root)
            data = Data(root)
            question, old_id = data.records[0]['Вопрос'], data.records[0]['ID']
            old_count = len(data.records)
            data.learn(question.upper(), 'Исправленный ответ')
            self.assertEqual(len(data.records), old_count)
            self.assertEqual(data.records[0]['ID'], old_id)
            self.assertEqual(Data(root).exact_answer(question), 'Исправленный ответ')

    def test_template_migration_preserves_edits_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'data'
            shutil.copytree(Path(__file__).resolve().parents[1] / 'data', root)
            path = root / 'templates.csv'
            with path.open(encoding='utf-8-sig', newline='') as f:
                rows = [row for row in csv.DictReader(f) if int(row['ID']) <= 33]
            rows[0]['Текст'] = 'Моё приветствие'
            with path.open('w', encoding='utf-8-sig', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=['ID', 'Текст'])
                writer.writeheader()
                writer.writerows(rows)
            knowledge = (root / 'knowledge.csv').read_bytes()
            data = Data(root)
            self.assertEqual(data.templates[1], 'Моё приветствие')
            self.assertIn(53, data.templates)
            after = path.read_bytes()
            Data(root)
            self.assertEqual(path.read_bytes(), after)
            self.assertEqual((root / 'knowledge.csv').read_bytes(), knowledge)


if __name__ == '__main__':
    unittest.main()

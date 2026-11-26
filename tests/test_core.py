import json
import tempfile
import unittest
from pathlib import Path
from core import Data, Journal, verify, blocked


class CoreTests(unittest.TestCase):
    def test_original_csv(self):
        data = Data(Path(__file__).resolve().parents[1] / 'data')
        self.assertEqual(len(data.records), 19)
        self.assertEqual(len(data.templates), 33)
        record = data.records[0]
        self.assertEqual(data.exact_answer(record['Вопрос'].upper()), record['Ответ'])
        self.assertIsNone(data.exact_answer('Каков смысл жизни?'))
        self.assertIsNone(data.exact_answer('Какие документы нужны?'))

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
            self.assertEqual(json.loads(path.read_text().splitlines()[1])['case_id'], 2)

    def test_input_filter(self):
        for value in ['https://example.com', 'test@example.com', '+7 (999) 123-45-67', 'меня зовут Егор']:
            self.assertTrue(blocked(value), value)
        self.assertFalse(blocked('Какие проходные баллы были в 2025 году?'))


if __name__ == '__main__':
    unittest.main()

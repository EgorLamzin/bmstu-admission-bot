import csv
import tempfile
import unittest
import zipfile
from pathlib import Path
from audit import Journal,CURRENT_CASE
from analyze_logs import analyze
from package_project import package
from core import Data

class DeliveryTests(unittest.TestCase):
    def test_analysis_verifies_before_export_and_anonymizes_cases(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);log=root/'actions.jsonl';journal=Journal(log)
            token=CURRENT_CASE.set('internal-service-identifier')
            try:
                journal.record('ai_search_started');journal.record('ai_search_found')
            finally:CURRENT_CASE.reset(token)
            self.assertEqual(analyze(log,root/'out'),2)
            text=(root/'out/events.csv').read_text(encoding='utf-8-sig')
            self.assertNotIn('internal-service-identifier',text)
            self.assertIn('C00001',text)
            log.write_text(log.read_text().replace('ai_search_found','changed'))
            with self.assertRaises(ValueError):analyze(log,root/'invalid')
            self.assertFalse((root/'invalid').exists())
    def test_submission_archive_has_no_operational_files(self):
        with tempfile.TemporaryDirectory() as d:
            path=package(Path(d)/'submission.zip')
            with zipfile.ZipFile(path) as z:
                names=z.namelist()
            self.assertTrue(any(n.endswith('data/knowledge.csv') for n in names))
            self.assertTrue(any(n.endswith('.env.example') for n in names))
            self.assertFalse(any('/runtime/' in n or '/.git/' in n or n.endswith(('.env','.key','.enc','.rar')) for n in names))
    def test_personal_data_cannot_be_learned_directly(self):
        import shutil
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/'data';shutil.copytree(Path(__file__).resolve().parents[1]/'data',root)
            data=Data(root);before=(root/'knowledge.csv').read_bytes()
            with self.assertRaises(ValueError):data.learn('Вопрос','Иванов Иван Иванович')
            self.assertEqual(before,(root/'knowledge.csv').read_bytes())

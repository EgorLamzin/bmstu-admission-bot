import tempfile
import unittest
from pathlib import Path
from state_store import StateStore

class StateTests(unittest.TestCase):
    def test_restart_encryption_and_deletion(self):
        with tempfile.TemporaryDirectory() as d:
            store=StateStore(d)
            pending={'ticket':{'chat':123,'question':'Вопрос тестового пользователя'}}
            answers={'vote':{'chat':123,'voted':True}}
            store.save(pending, answers)
            raw=store.path.read_bytes()
            self.assertNotIn('Вопрос'.encode(),raw)
            self.assertEqual(StateStore(d).load(),(pending,answers))
            store.save({},answers)
            self.assertEqual(StateStore(d).load(),({},answers))
    def test_corruption_and_missing_key_do_not_reset(self):
        with tempfile.TemporaryDirectory() as d:
            store=StateStore(d);store.save({},{});raw=store.path.read_bytes()
            store.path.write_bytes(b'broken')
            with self.assertRaises(ValueError): store.load()
            self.assertEqual(store.path.read_bytes(),b'broken')
            store.path.write_bytes(raw);store.key_path.unlink()
            with self.assertRaises(ValueError): store.load()
            self.assertEqual(store.path.read_bytes(),raw)

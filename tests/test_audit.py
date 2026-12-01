import csv
import json
from pathlib import Path
import tempfile
import unittest
from audit import Journal, CURRENT_CASE, verify, digest, export_csv, ZERO

class AuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.path=self.root/'actions.jsonl'
        journal=Journal(self.path)
        token=CURRENT_CASE.set('example-case')
        try:
            for event in ('received','search_started','answered'):
                journal.record(event)
        finally: CURRENT_CASE.reset(token)
        self.lines=self.path.read_text().splitlines()
        self.head=verify(self.path)[1]
    def tearDown(self): self.tmp.cleanup()
    def test_tampering_deletion_reorder_and_partial_line(self):
        variants=[self.lines[0].replace('received','changed')+'\n'+'\n'.join(self.lines[1:]),
                  '\n'.join([self.lines[0],self.lines[2]]),
                  '\n'.join([self.lines[1],self.lines[0],self.lines[2]]),
                  '\n'.join(self.lines)+'\n{"unfinished":']
        for content in variants:
            self.path.write_text(content)
            with self.assertRaises(ValueError): verify(self.path)
            with self.assertRaises(ValueError): Journal(self.path)
    def test_truncation_detected_with_external_head(self):
        self.path.write_text('\n'.join(self.lines[:2])+'\n')
        with self.assertRaises(ValueError): verify(self.path,self.head)
    def test_append_after_restart_and_csv(self):
        Journal(self.path).record('restarted')
        self.assertEqual(verify(self.path)[0],4)
        dest=self.root/'events.csv'
        export_csv(self.path,dest)
        with dest.open(encoding='utf-8-sig') as f: rows=list(csv.DictReader(f))
        self.assertEqual(rows[1]['case_id'],'example-case')
        self.assertGreaterEqual(float(rows[1]['seconds_since_previous']),0)
    def test_legacy_journal_continues_without_rewriting(self):
        row={'case_id':1,'time':'2026-01-01T00:00:00+00:00','category':'start','previous_hash':ZERO}
        self.path.write_text(json.dumps(dict(row,hash=digest(row)))+'\n')
        before=self.path.read_bytes()
        Journal(self.path).record('new_record')
        self.assertTrue(self.path.read_bytes().startswith(before))
        self.assertEqual(verify(self.path)[0],2)
    def test_changed_file_length_rejected_during_run(self):
        journal=Journal(self.path)
        with self.path.open('a') as f: f.write('\n')
        with self.assertRaises(ValueError): journal.record('next')

    def test_v2_continues_and_categories_are_hash_protected(self):
        from audit import CURRENT_CATEGORY, summarize
        row={'version':2,'sequence':1,'case_id':'old','activity':'incoming_message',
             'timestamp':'2026-01-01T00:00:00+00:00','prev_hash':ZERO}
        self.path.write_text(json.dumps(dict(row,hash=digest(row)))+'\n')
        original=self.path.read_bytes()
        journal=Journal(self.path)
        token=CURRENT_CASE.set('new'); cat=CURRENT_CATEGORY.set(None)
        try:
            journal.classify('bot')
            journal.record('handoff_succeeded')
            journal.record('handoff_succeeded')
            journal.record('answer_delivered_operator')
        finally:
            CURRENT_CASE.reset(token); CURRENT_CATEGORY.reset(cat)
        self.assertTrue(self.path.read_bytes().startswith(original))
        summary=summarize(self.path)
        self.assertEqual((summary['total'],summary['handed'],summary['answered'],summary['legacy_events']),(1,1,1,1))
        self.path.write_text(self.path.read_text().replace('"category": "bot"','"category": "menu"'))
        with self.assertRaises(ValueError): summarize(self.path)

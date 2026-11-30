"""Append-only SHA-256 journal. No message bodies or identities."""
import csv
import hashlib
import json
import os
import secrets
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

CURRENT_CASE = ContextVar('audit_case', default=None)
ZERO = '0' * 64

def digest(record):
    return hashlib.sha256(json.dumps(record, ensure_ascii=False,
        sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()

def records(path):
    previous, sequence = ZERO, 0
    path = Path(path)
    if not path.exists(): return
    with path.open(encoding='utf-8') as f:
        for number, line in enumerate(f, 1):
            try:
                row = json.loads(line)
                if not isinstance(row, dict): raise ValueError('record is not an object')
                claimed = row.pop('hash')
                if 'version' in row:
                    if set(row) != {'version','sequence','case_id','activity','timestamp','prev_hash'}:
                        raise ValueError('incorrect fields')
                    if row['version'] != 2 or row['sequence'] != number:
                        raise ValueError('incorrect sequence/version')
                    if not all(isinstance(row[k],str) and row[k] for k in ('case_id','activity','timestamp')):
                        raise ValueError('incorrect field type')
                    stamp = datetime.fromisoformat(row['timestamp'])
                    if stamp.tzinfo is None: raise ValueError('timestamp lacks timezone')
                    link = row['prev_hash']
                else:
                    # Read old journals without rewriting their hashes.
                    if set(row) != {'case_id','time','category','previous_hash'}:
                        raise ValueError('incorrect legacy fields')
                    link = row['previous_hash']
                if link != previous: raise ValueError('previous hash mismatch')
                if claimed != digest(row): raise ValueError('record hash mismatch')
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(f'Строка {number}: {exc}') from None
            previous, sequence = claimed, number
            yield dict(row, hash=claimed)

def verify(path, expected_head=None):
    count, head = 0, ZERO
    for count, row in enumerate(records(path), 1): head = row['hash']
    if expected_head is not None and head != expected_head:
        raise ValueError('Последний хэш не совпадает с сохранённым: журнал изменён или усечён')
    return count, head

class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.count, self.previous = verify(self.path)
        self._size = self.path.stat().st_size if self.path.exists() else 0

    @property
    def case_id(self):
        return CURRENT_CASE.get() or secrets.token_hex(12)

    def record(self, activity):
        if not isinstance(activity, str) or not activity:
            raise ValueError('activity must be nonempty')
        # Fail closed if another process or manual edit changed file length.
        size = self.path.stat().st_size if self.path.exists() else 0
        if size != self._size: raise ValueError('Журнал изменён во время работы; остановите и проверьте его')
        row = {'version':2, 'sequence':self.count+1, 'case_id':self.case_id,
               'activity':activity, 'timestamp':datetime.now(timezone.utc).isoformat(),
               'prev_hash':self.previous}
        head = digest(row)
        raw = (json.dumps(dict(row, hash=head), ensure_ascii=False) + '\n').encode('utf-8')
        with self.path.open('ab') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        self.count += 1
        self.previous = head
        self._size += len(raw)


def export_csv(path, destination):
    # Verify everything before writing the export; do not export a broken chain.
    if Path(path).resolve() == Path(destination).resolve():
        raise ValueError('CSV не должен перезаписывать журнал')
    checked = list(records(path))
    last = {}
    with Path(destination).open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=['sequence','case_id','activity','timestamp','seconds_since_previous','prev_hash','hash'])
        writer.writeheader()
        for number, row in enumerate(checked, 1):
            case = str(row['case_id'])
            stamp = row.get('timestamp', row.get('time'))
            dt = datetime.fromisoformat(stamp)
            seconds = (dt-last[case]).total_seconds() if case in last else ''
            last[case] = dt
            writer.writerow({'sequence':number,'case_id':case,'activity':row.get('activity',row.get('category')),
                'timestamp':stamp,'seconds_since_previous':seconds,
                'prev_hash':row.get('prev_hash',row.get('previous_hash')),'hash':row['hash']})

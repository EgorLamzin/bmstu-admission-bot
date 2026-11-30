"""Verify a journal independently; optionally check a previously saved head."""
import argparse
import sys
from pathlib import Path
from audit import verify, export_csv

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('path', nargs='?', default=str(Path(__file__).parent / 'runtime' / 'actions.jsonl'))
    parser.add_argument('--expected-head', help='Previously saved last SHA-256, kept separately')
    parser.add_argument('--csv', help='CSV export path, written only after verification')
    args = parser.parse_args()
    try:
        if not Path(args.path).is_file(): raise ValueError('Файл журнала не найден')
        count, head = verify(args.path, args.expected_head)
        if args.csv: export_csv(args.path, args.csv)
        print(f'Цепочка корректна. Записей: {count}. Последний хэш: {head}')
        if args.csv: print(f'CSV: {args.csv}')
    except (ValueError, KeyError, OSError) as exc:
        print(f'Ошибка проверки: {exc}')
        sys.exit(1)

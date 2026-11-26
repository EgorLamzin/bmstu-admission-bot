import sys
from pathlib import Path
from core import verify

if __name__ == '__main__':
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / 'runtime' / 'actions.jsonl'
    try:
        count, head = verify(path)
        print(f'Цепочка корректна. Записей: {count}. Последний хэш: {head}')
    except (ValueError, KeyError) as exc:
        print(f'Ошибка проверки: {exc}')
        sys.exit(1)

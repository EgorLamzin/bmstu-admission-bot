"""Safe demonstration on temporary files; the real journal is never changed."""
from pathlib import Path
from tempfile import TemporaryDirectory
from audit import Journal, CURRENT_CASE, verify

def main():
    with TemporaryDirectory() as directory:
        path=Path(directory)/'demo.jsonl'
        journal=Journal(path)
        token=CURRENT_CASE.set('demo-case')
        try:
            for event in ('question_received','ai_search_started','answer_delivered'):
                journal.record(event)
        finally:
            CURRENT_CASE.reset(token)
        count, head=verify(path)
        print(f'Исходная цепочка: OK, {count} записи')
        original=path.read_text(encoding='utf-8')
        path.write_text(original.replace('ai_search_started','ai_search_changed'),encoding='utf-8')
        try:
            verify(path)
        except ValueError as exc:
            print('Подмена обнаружена:',exc)
        path.write_text('\n'.join(original.splitlines()[:-1])+'\n',encoding='utf-8')
        try:
            verify(path,expected_head=head)
        except ValueError as exc:
            print('Удаление хвоста обнаружено по сохранённому хэшу:',exc)
        print('Рабочий журнал бота не изменялся.')

if __name__=='__main__': main()

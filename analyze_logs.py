import argparse
import csv
from datetime import datetime
from pathlib import Path
from audit import records


def analyze(source, output):
    rows = list(records(source))
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    cases, previous, transitions, events = {}, {}, [], []
    for row in rows:
        raw_case = str(row['case_id'])
        case = cases.setdefault(raw_case, f'C{len(cases)+1:05d}')
        activity = row.get('activity', row.get('category'))
        timestamp = row.get('timestamp', row.get('time'))
        stamp = datetime.fromisoformat(timestamp)
        elapsed = ''
        if case in previous:
            prev, old_stamp = previous[case]
            elapsed = (stamp-old_stamp).total_seconds()
            transitions.append({'case_id':case,'from_activity':prev,'to_activity':activity,
                                'seconds':elapsed,'timestamp':timestamp})
        previous[case] = (activity, stamp)
        events.append({'case_id':case,'activity':activity,'timestamp':timestamp,
                       'category':row.get('category') if row.get('version') == 3 else '',
                       'seconds_since_previous':elapsed})
    for filename, data, fields in [
        ('events.csv',events,['case_id','activity','timestamp','category','seconds_since_previous']),
        ('transitions.csv',transitions,['case_id','from_activity','to_activity','seconds','timestamp'])]:
        with (output/filename).open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(data)
    longest=max(transitions,key=lambda r:r['seconds'],default=None)
    elapsed_ai=[]; started={}
    search_starts = 0
    for event in events:
        if event['activity']=='ai_search_started':
            search_starts += 1
            started[event['case_id']]=event['timestamp']
        elif event['activity'] in ('ai_search_found','ai_search_no_answer','ai_search_timeout','off_topic_rejected') or event['activity'].startswith('ai_error_'):
            start=started.pop(event['case_id'],None)
            if start:
                seconds=(datetime.fromisoformat(event['timestamp'])-datetime.fromisoformat(start)).total_seconds()
                elapsed_ai.append((seconds,event['case_id'],event['activity']))
    paragraphs=['# Анализ журнала', '', f'Проверено записей: {len(rows)}. Связных переходов внутри обращений: {len(transitions)}.',
                'Хэш-цепочка проверена до выгрузки. Идентификаторы обращений заменены локальными метками C00001 и т. д.',
                'Исходный журнал не изменён. Выгрузка не содержит вопросов, ответов или Telegram ID.', '']
    if longest:
        paragraphs += [f"Самый долгий соседний переход: **{longest['from_activity']} → {longest['to_activity']}**, "
                       f"**{longest['seconds']:.3f} с**, обращение {longest['case_id']}.",
                       'Это длительность между событиями, а не обязательно работа процессора: она может включать ожидание пользователя или оператора.', '']
    if elapsed_ai:
        seconds,case,activity=max(elapsed_ai)
        average = sum(duration for duration, _, _ in elapsed_ai) / len(elapsed_ai)
        paragraphs += [f'Самый долгий завершённый поиск ИИ: **{seconds:.3f} с**, {case}, результат `{activity}`.',
                       f'Среднее время поиска ИИ с зарегистрированными началом и концом: **{average:.3f} с**.',
                       'Среднее включает все зарегистрированные исходы: найденный ответ, отсутствие ответа, отказ по теме, ошибки и таймауты. Поиски без события завершения в среднее не входят.',
                       f'Завершённых поисков с началом и концом: {len(elapsed_ai)}. Более 15 секунд: {sum(s>15 for s,_,_ in elapsed_ai)}.',
                       '15 секунд — порог сравнения в этом отчёте, а не определённый по журналу таймаут бота.',
                       'Измерение охватывает поиск и генерацию, но не гарантирует доставку сообщения в Telegram.', '']
    else:
        paragraphs += ['Нет поисков ИИ с зарегистрированными началом и концом; оценить их длительность по этому журналу нельзя.', '']
    paragraphs += [f'Зарегистрировано начал поиска ИИ: {search_starts}. Поисков без зарегистрированного завершения: **{search_starts - len(elapsed_ai)}**.',
                   'Отсутствие завершения в журнале не доказывает зависание: возможны остановка бота или неполный период наблюдения. При повторном начале в том же обращении предыдущий поиск считается оставшимся без завершения.', '']
    paragraphs += ['## Вывод',
        'Результаты относятся только к событиям переданного журнала. Версия кода и настроенный таймаут поиска из этих записей не определяются.',
        'Интервалы между событиями могут включать ожидание человека. Длительности поисков ИИ учитываются отдельно, только при наличии начала и конца.',
        'Для оценки изменений производительности сравнивайте отдельные журналы до и после изменения на сопоставимых запросах.']
    (output/'analysis.md').write_text('\n\n'.join(paragraphs),encoding='utf-8')
    return len(rows)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('journal');parser.add_argument('--output',default='data/analysis')
    args=parser.parse_args();print('Записей обработано:',analyze(args.journal,args.output))

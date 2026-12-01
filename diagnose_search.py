"""Local end-to-end search check. Prints no credentials or tokens."""
import asyncio
import json
import sys
from pathlib import Path
from dotenv import load_dotenv
from core import Data
from ai_search import AI

async def main():
    root = Path(__file__).resolve().parent
    load_dotenv(root / '.env')
    question = ' '.join(sys.argv[1:])
    if not question:
        print('Укажите вопрос в кавычках после diagnose_search.py'); return
    data = Data(root / 'data')
    prompt = data.text(57) + '\n' + data.text(60)
    if question.startswith('Информация о программе: '): prompt += '\n' + data.text(59)
    ai = AI(topic_prompt=data.text(62), fallback_template=data.text(63), citation_prompt=data.text(66), style_prompt=data.text(67), recommendation_prompt=data.text(74))
    try:
        result = await ai.answer(question, data.records, prompt)
        print(result[0] if result else 'Подтверждённого ответа нет.')
        if result: print('\n'.join(result[1]))
    except Exception as exc:
        print('Ошибка:', type(exc).__name__)
    print('Диагностика:', ai.reason)
    print(json.dumps(ai.trace, ensure_ascii=False, indent=2))

if __name__ == '__main__':
    asyncio.run(main())

"""Run locally after configuring .env. Never prints credentials or tokens."""
import asyncio
import os
from pathlib import Path
import httpx
from dotenv import load_dotenv
from ai_search import AI, tls_context

async def main():
    load_dotenv(Path(__file__).resolve().parent / '.env')
    if not os.getenv('GIGACHAT_CREDENTIALS'):
        print('Нет GIGACHAT_CREDENTIALS в .env'); return
    try:
        async with httpx.AsyncClient(verify=tls_context(), timeout=25) as client:
            await AI().chat(client, 'Верни только JSON {"ok":true}', 'Проверка подключения')
        print('GigaChat: подключение успешно.')
    except httpx.HTTPStatusError as exc:
        print('GigaChat: HTTP', exc.response.status_code)
        print('401: проверь ключ; 402/403: доступ или лимит; 404: название модели; 429: повтори позже.')
    except Exception as exc:
        print('Ошибка подключения:', type(exc).__name__)
        print('Проверь интернет и сертификаты: https://developers.sber.ru/docs/ru/gigachat/certificates')
        print('Ключ и содержимое .env никому не отправляй.')

if __name__ == '__main__':
    asyncio.run(main())

"""Different chats run concurrently; each chat keeps its update order."""
import asyncio
from telegram.ext import BaseUpdateProcessor


class ChatProcessor(BaseUpdateProcessor):
    def __init__(self, limit=16):
        super().__init__(limit)
        self._chats = {}

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_process_update(self, update, coroutine):
        chat = getattr(update, 'effective_chat', None)
        key = chat.id if chat else None
        state = self._chats.setdefault(key, [asyncio.Lock(), 0])
        state[1] += 1
        started = False
        try:
            async with state[0]:
                started = True
                await coroutine
        finally:
            if not started:
                coroutine.close()
            state[1] -= 1
            if not state[1]:
                self._chats.pop(key, None)

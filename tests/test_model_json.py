import json
import time
import unittest
import httpx
from ai_search import AI, parse_model_json


class ModelJsonTests(unittest.IsolatedAsyncioTestCase):
    def test_wrappers(self):
        for text in ['{"found":true}', '```JSON\n{"found":true}\n```',
                     'Вот результат:\n{"found":true}\nГотово.']:
            self.assertEqual(parse_model_json(text), {'found': True})

    def test_invalid_or_ambiguous_is_not_guessed(self):
        for text in ['{"answer":"broken', '{"a":1} {"b":2}',
                     '[{"found":true}]', 'null', 'обычный ответ', None]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_model_json(text)

    async def run_chat(self, responses, deadline=None):
        calls = []
        def handler(request):
            calls.append(json.loads(request.content))
            item = responses[min(len(calls)-1, len(responses)-1)]
            if item == 401:
                return httpx.Response(401)
            return httpx.Response(200, json={'choices':[{'message':{'content': item}}]})
        ai = AI()
        ai.token, ai.expires = 'test', time.time()+3600
        if deadline is not None:
            ai.deadline = deadline
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            try:
                result = await ai.chat(client, 'schema', {'question':'БМТ'})
            except ValueError as exc:
                result = exc
        return result, calls, ai.trace

    async def test_invalid_json_retries_same_evidence_once(self):
        result, calls, trace = await self.run_chat(['{"found":', '{"found":true,"sources":["0"]}'])
        self.assertEqual(result['sources'], ['0'])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]['messages'][1], calls[1]['messages'][1])
        self.assertIn('корректный JSON', calls[1]['messages'][0]['content'])
        self.assertEqual([x['status'] for x in trace], ['invalid_json', 'ok'])

    async def test_repeated_bad_output_stops(self):
        result, calls, _ = await self.run_chat(['broken'])
        self.assertIsInstance(result, ValueError)
        self.assertEqual(len(calls), 2)

    async def test_retry_respects_remaining_budget(self):
        result, calls, _ = await self.run_chat(['broken'], time.monotonic()+1)
        self.assertIsInstance(result, ValueError)
        self.assertEqual(len(calls), 1)

    async def test_valid_output_needs_no_retry(self):
        result, calls, _ = await self.run_chat(['{"query":"БМТ"}'])
        self.assertEqual(result, {'query':'БМТ'})
        self.assertEqual(len(calls), 1)

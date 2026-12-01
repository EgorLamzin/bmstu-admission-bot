import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from routing import faq_template, recommendation_query, recommendation_terms
from processing import ChatProcessor
from ai_search import AI


class RoutesTests(unittest.TestCase):
    def test_examples_and_specific_questions(self):
        self.assertEqual(faq_template('чему учат на бмт'),11)
        self.assertEqual(faq_template('Чему учат на кафедре юр'),17)
        self.assertEqual(faq_template('Чему учат на факультете ЮР'),17)
        self.assertIsNone(faq_template('Какие проходные баллы на ЮР?'))
        self.assertEqual(recommendation_terms('На какое направление лучше идти если я люблю математику и информатику'), ['математ','информат'])
        self.assertEqual(faq_template('как поступить по бви?'),68)
        self.assertIsNone(faq_template('Могу ли я поступить по БВИ с дипломом 2024 года?'))
        self.assertIsNone(faq_template('Сколько бюджетных мест на БМТ?'))
        self.assertEqual(recommendation_query('какое направление лучше выбрать если нравится математика и физика'),'математ')


class AsyncRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_cancels_search(self):
        cancelled=asyncio.Event()
        async def slow(*args):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        ai=AI()
        with patch.dict('os.environ',{'GIGACHAT_CREDENTIALS':'test'}), patch('ai_search.SEARCH_TIMEOUT',0.02), patch.object(ai,'_answer',new=slow):
            with self.assertRaises(asyncio.TimeoutError):
                await ai.answer('question',[],'prompt')
        self.assertTrue(cancelled.is_set())
        self.assertEqual(ai.reason,'total_timeout')

    async def test_recommendations_use_loaded_cards_with_one_model_call(self):
        urls=['https://bmstu.ru/bachelor/majors/math','https://bmstu.ru/bachelor/majors/mechanics']
        async def page(client,url):
            if url in urls:
                return {'url':url,'text':'Подтверждённое описание математического моделирования','has_description':True,'links':{}}
            return {'url':url,'text':'catalog','links':{},'programs':[
                {'name':name,'code':str(i),'url':u} for i,(name,u) in enumerate(zip(['Математика','Механика'],urls))]}
        ai=AI(recommendation_prompt='Explain suitability from sources')
        with patch.object(ai,'page',new=AsyncMock(side_effect=page)) as fetch, patch.object(ai,'chat',new=AsyncMock(return_value={'found':True,'answer':'Рассмотрите эти направления.','sources':['0','1']})) as chat:
            result=await ai._answer('какое направление лучше выбрать если нравится математика и физика',[],'prompt')
        self.assertEqual(result[1],urls)
        self.assertEqual(chat.await_count,1)
        self.assertEqual(fetch.await_count,4)
        self.assertIn('Explain suitability',chat.call_args.args[1])
        self.assertEqual(len(chat.call_args.args[2]['sources']),2)

    async def test_parallel_chats_and_order_within_one_chat(self):
        processor=ChatProcessor()
        started=asyncio.Event(); release=asyncio.Event(); other=asyncio.Event(); order=[]
        async def first():
            started.set(); await release.wait(); order.append(1)
        async def second(): order.append(2)
        async def independent(): other.set()
        a=asyncio.create_task(processor.process_update(NS(effective_chat=NS(id=1)),first()))
        await started.wait()
        b=asyncio.create_task(processor.process_update(NS(effective_chat=NS(id=1)),second()))
        c=asyncio.create_task(processor.process_update(NS(effective_chat=NS(id=2)),independent()))
        await asyncio.wait_for(other.wait(),1)
        self.assertEqual(order,[])
        release.set(); await asyncio.gather(a,b,c)
        self.assertEqual(order,[1,2])
        self.assertFalse(processor._chats)

    async def test_parallel_searches_do_not_mix_diagnostics(self):
        ai=AI(); both=asyncio.Event(); started=[]
        async def run(worker, question, records, prompt):
            worker.trace.append({'stage':question})
            started.append(question)
            if len(started)==2: both.set()
            await both.wait()
            self.assertEqual(worker.trace,[{'stage':question}])
            return question,['https://bmstu.ru']
        with patch.dict('os.environ',{'GIGACHAT_CREDENTIALS':'test'}),patch.object(AI,'_answer',new=run):
            results=await asyncio.gather(ai.answer('a',[],'p'),ai.answer('b',[],'p'))
        self.assertEqual([x[0] for x in results],['a','b'])

    async def test_math_and_informatics_rank_joint_interest_first(self):
        names = ['Механика и математическое моделирование', 'Прикладная математика',
                 'Математика и компьютерные науки', 'Прикладная математика и информатика']
        cards = [{'name': name, 'code': str(i), 'url': f'https://bmstu.ru/bachelor/majors/p{i}'}
                 for i, name in enumerate(names)]
        async def page(client, url):
            if '?search=' in url:
                return {'url':url, 'text':'catalog', 'links':{}, 'programs':cards}
            return {'url':url, 'text':'Verified description', 'links':{}, 'has_description':True}
        ai = AI(recommendation_prompt='Compare alternatives')
        with patch.object(ai,'page',new=AsyncMock(side_effect=page)) as fetch, patch.object(
                ai,'chat',new=AsyncMock(return_value={'found':True,'answer':'Рассмотрите программу.', 'sources':['0']})) as chat:
            result = await ai._answer('На какое направление лучше идти если я люблю математику и информатику', [], 'prompt')
        self.assertEqual(result[1], [cards[3]['url']])
        queries = [call.args[1] for call in fetch.call_args_list if '?search=' in call.args[1]]
        from urllib.parse import unquote
        self.assertTrue(any('информат' in unquote(url) for url in queries))
        self.assertTrue(any('математ' in unquote(url) for url in queries))
        self.assertEqual(chat.await_count, 1)

import json
import os
import unittest
from unittest.mock import AsyncMock, patch
import httpx
from ai_search import AI, official

class AITests(unittest.IsolatedAsyncioTestCase):
    def test_only_official_https(self):
        for url in ['https://bmstu.ru/a', 'https://mirror.bmstu.ru/a']:
            self.assertTrue(official(url))
        for url in ['http://bmstu.ru', 'https://bmstu.ru.evil.test', 'https://user@bmstu.ru', 'https://127.0.0.1', 'https://bmstu.ru:8000']:
            self.assertFalse(official(url))

    async def test_redirect_outside_university_is_not_requested(self):
        requests = []
        def handler(request):
            requests.append(str(request.url))
            return httpx.Response(302, headers={'location':'https://example.com'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(ValueError):
                await AI().page(client, 'https://bmstu.ru/a')
        self.assertEqual(len(requests), 1)

    async def test_structured_catalog_and_page_cache(self):
        state={'props':{'initialState':{'bachelorMajors':{'data':{'data':[
            {'slug':'biznes', 'code':'38.03.05', 'name':'Бизнес-информатика'}]}}}}}
        calls=[]
        def handler(request):
            calls.append(request)
            return httpx.Response(200,headers={'content-type':'text/html'},text='<script id="__NEXT_DATA__" type="application/json">'+json.dumps(state)+'</script>')
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ai=AI()
            p=await ai.page(client,'https://bmstu.ru/catalog')
            await ai.page(client,'https://bmstu.ru/catalog')
        self.assertIn('https://bmstu.ru/bachelor/majors/biznes', p['links'])
        self.assertEqual(len(calls),1)

    async def test_answer_cache_invalidates_after_learning(self):
        ai=AI()
        with patch.dict(os.environ, {'GIGACHAT_CREDENTIALS':'test'}), patch.object(ai,'_answer',new=AsyncMock(return_value=('answer',['https://bmstu.ru']))) as run:
            await ai.answer('q', [], 'prompt')
            await ai.answer('q', [], 'prompt')
            self.assertEqual(run.await_count,1)
            await ai.answer('q', [{'Вопрос':'new'}], 'prompt')
            self.assertEqual(run.await_count,2)

    async def test_model_cannot_cite_unretrieved_source(self):
        ai=AI()
        with patch.object(ai,'page',new=AsyncMock(return_value={'url':'https://bmstu.ru','text':'data','links':{}})), patch.object(ai,'chat',new=AsyncMock(side_effect=[{'query':''},{'found':True,'answer':'invented','sources':['99']}])):
            self.assertIsNone(await ai._answer('q',[], 'prompt'))

    async def test_oauth_token_reused(self):
        import time
        calls=[]
        def handler(request):
            calls.append(str(request.url))
            if 'oauth' in str(request.url):
                return httpx.Response(200,json={'access_token':'test-token','expires_at':(time.time()+1800)*1000})
            return httpx.Response(200,json={'choices':[{'message':{'content':'{"ok":true}'}}]})
        with patch.dict(os.environ, {'GIGACHAT_CREDENTIALS':'test'}):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                ai=AI()
                await ai.chat(client,'system','q')
                await ai.chat(client,'system','q')
        self.assertEqual(sum('oauth' in x for x in calls),1)

    async def test_program_exact_catalog_match_opens_description(self):
        card='https://bmstu.ru/bachelor/majors/biznes'
        requested=[]
        async def page(client,url):
            requested.append(url)
            if url==card:
                return {'url':url,'text':'Описание: анализ данных и управление ИТ.', 'links':{},'has_description':True}
            return {'url':url,'text':'Каталог','links':{card:'Бизнес-информатика'},
                    'programs':[{'name':'Бизнес-информатика','code':'38.03.05','url':card}]}
        ai=AI()
        with patch.object(ai,'page',new=page), patch.object(ai,'chat',new=AsyncMock(side_effect=[
            {'found':True,'answer':'Учат анализу данных и управлению ИТ.','sources':['0']}])) as chat:
            result=await ai._answer('Информация о программе: Бизнес-информатика',[], 'prompt')
        self.assertEqual(len(requested), 2)
        self.assertEqual(result[1],[card])
        self.assertEqual(chat.await_count,1)
        self.assertEqual(len(chat.call_args.args[2]['sources']), 1)

    async def test_program_without_description_cannot_return_scores(self):
        ai=AI()
        with patch.object(ai,'page',new=AsyncMock(return_value={'url':'https://bmstu.ru','text':'Баллы 274','links':{}})), patch.object(ai,'chat',new=AsyncMock(return_value={'query':'38.03.05'})) as chat:
            self.assertIsNone(await ai._answer('Информация о программе: 38.03.05',[], 'prompt'))
        self.assertEqual(chat.await_count,0)

    def test_program_typo_word_order_and_ambiguity(self):
        from ai_search import program_match
        math={'name':'Прикладная математика и информатика','code':'01.03.02','url':'https://bmstu.ru/math'}
        info={'name':'Прикладная информатика','code':'09.03.03','url':'https://bmstu.ru/info'}
        self.assertEqual(program_match('прикладная  информатика и математике',[math,info]),math)
        self.assertEqual(program_match('приклодная математика и информатика',[math,info]),math)
        self.assertEqual(program_match('Прикладная информатика',[math,info]),info)
        self.assertIsNone(program_match('информатика',[math,info]))
        self.assertIsNone(program_match('01.03.03',[math,info]))
        other=dict(math,name='Прикладная математика и информатики',url='https://bmstu.ru/other')
        self.assertIsNone(program_match('прикладная информатика и математике',[math,other]))

    async def test_typo_catalog_retry_then_loads_verified_card(self):
        from urllib.parse import unquote
        card='https://bmstu.ru/bachelor/majors/math'
        item={'name':'Прикладная математика и информатика','code':'01.03.02','url':card}
        requested=[]
        async def page(client,url):
            requested.append(url)
            if url==card:
                return {'url':url,'text':'Описание программы','links':{},'has_description':True}
            if unquote(url).endswith('search=прикл'):
                return {'url':url,'text':'Каталог','links':{card:item['name']},'programs':[item]}
            return {'url':url,'text':'Нет совпадений','links':{},'programs':[]}
        ai=AI()
        with patch.object(ai,'page',new=page), patch.object(ai,'chat',new=AsyncMock(side_effect=[
            {'found':True,'answer':'Описание программы','sources':['0']}])):
            result=await ai._answer('Информация о программе: прикладная информатика и математике',[], 'prompt')
        self.assertIn(card,requested)
        self.assertEqual(result[1],[card])

    async def test_curriculum_goes_from_department_page_to_pdf_in_two_model_calls(self):
        url='https://ibm6.bmstu.ru/study/process/'
        pdf='https://ibm6.bmstu.ru/plan.pdf'
        async def page(client,target):
            if target==pdf:
                return {'url':pdf, 'text':'1 семестр. Контактная нагрузка в неделю 28.6 часов.', 'pdf':True,'links':{}}
            return {'url':url,'text':'Учебные планы 2026—2027', 'links':{pdf:'38.03.05 Бизнес-информатика, 1 курс, 2026—2027'}}
        ai=AI()
        with patch.object(ai,'page',new=page), patch.object(ai,'chat',new=AsyncMock(side_effect=[
            {'urls':[pdf]}, {'found':True,'answer':'28.6 часов контактной нагрузки в неделю.','sources':['1']}])) as chat:
            result=await ai._answer('сколько учебных часов в неделю в первом семестре 1 курса направления ибм6 бизнес-информатика в этом году',[],'prompt')
        self.assertEqual(result[1],[pdf])
        self.assertEqual(chat.await_count,2)
        self.assertIn('today',chat.call_args.args[2])

    async def test_download_label_keeps_heading_and_course(self):
        html='<h2>Бизнес-информатика 2026—2027</h2><div>1 курс <a href="/file.pdf">Скачать</a></div>'
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,headers={'content-type':'text/html'},text=html))) as client:
            page=await AI().page(client,'https://ibm6.bmstu.ru/study/process/')
        self.assertIn('1 курс',page['links']['https://ibm6.bmstu.ru/file.pdf'])
        self.assertIn('2026—2027',page['links']['https://ibm6.bmstu.ru/file.pdf'])

    async def test_pdf_content_type_is_supported(self):
        from types import SimpleNamespace
        reader=SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda **kwargs:'Учебный план 2026/2027. 1 семестр. Контактная нагрузка в неделю 28.6 часов.')])
        with patch('ai_search.PdfReader',return_value=reader):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,headers={'content-type':'application/pdf'},content=b'%PDF-test'))) as client:
                page=await AI().page(client,'https://ibm6.bmstu.ru/file.pdf')
        self.assertTrue(page['pdf'])
        self.assertIn('28.6',page['text'])

    async def test_unrelated_semantic_query_never_downloads_pages(self):
        from ai_search import OffTopic
        ai = AI(topic_prompt='classify')
        with patch.object(ai, 'chat', new=AsyncMock(return_value={'on_topic': False, 'query': ''})), patch.object(ai, 'page', new=AsyncMock()) as fetch:
            with self.assertRaises(OffTopic):
                await ai._answer('Придумай рассказ о космосе', [], 'prompt')
            fetch.assert_not_awaited()

    async def test_compact_card_keeps_all_departments_and_fallback_on_api_timeout(self):
        from ai_search import compact_program
        value = {'description':'<p>Математика, моделирование и анализ данных.</p>',
                 'additional':{'name':'Прикладная математика','code':'01.03.04'},
                 'chairs':{'items':[{'code':code, 'about':'History '*10000,
                    'educationalProgram':{'items':[{'name':'Профиль '+code,'description':'<p>Описание профиля</p>'}]}}
                    for code in ('ФН1','ФН2','ФН12')]}}
        card = compact_program(value)
        self.assertLess(len(json.dumps(card)), 3000)
        self.assertEqual(len(card['chairs']['items']), 3)
        url = 'https://bmstu.ru/bachelor/majors/math'
        ai = AI(fallback_template='{name} {code}\n{description}\n{chairs}')
        async def page(client, target):
            if target == url:
                return {'url':url,'text':json.dumps(card),'card':card,'has_description':True,'links':{}}
            return {'url':target,'text':'catalog','links':{url:'Прикладная математика'},
                    'programs':[{'name':'Прикладная математика','code':'01.03.04','url':url}]}
        with patch.object(ai, 'page', new=page), patch.object(ai, 'chat', new=AsyncMock(side_effect=httpx.ReadTimeout('test'))):
            result = await ai._answer('Информация о программе: прикладная математика', [], 'prompt')
        self.assertEqual(result[1], [url])
        self.assertIn('ФН12', result[0])
        self.assertIn('01.03.04', result[0])

    def test_exact_applied_math_is_not_longer_program(self):
        from ai_search import program_match
        items = [{'name':name,'code':code,'url':'https://bmstu.ru/'+code} for name,code in
                 [('Прикладная математика','01.03.04'),('Прикладная математика и информатика','01.03.02')]]
        self.assertEqual(program_match('прикладная математика', items)['code'], '01.03.04')

    async def test_cached_index_opens_card_without_catalog(self):
        import time
        url='https://bmstu.ru/bachelor/majors/math'
        ai=AI()
        ai.pages['catalog']=(time.monotonic(), {'programs':[{'name':'Прикладная математика','code':'01.03.04','url':url}]})
        with patch.object(ai, 'page', new=AsyncMock(return_value={'url':url,'text':'Описание','has_description':True,'links':{}})) as fetch, patch.object(ai, 'chat', new=AsyncMock(return_value={'found':True,'answer':'Описание','sources':['0']})):
            result=await ai._answer('Информация о программе: прикладная математика', [], 'prompt')
        self.assertEqual(fetch.await_count, 1)
        self.assertEqual(fetch.call_args.args[1], url)
        self.assertEqual(result[1], [url])

    def test_citation_formats_only_resolve_retrieved_sources(self):
        from ai_search import resolve_citations
        sources=[{'id':'0','url':'https://bmstu.ru/card'}]
        for ids in ([0], ['0'], ['https://bmstu.ru/card'], [' 0 ',0]):
            self.assertEqual(resolve_citations(ids,sources),['0'])
        for ids in ([],None,['99'],[True],[0.0],['https://evil.test'],['0','99']):
            self.assertIsNone(resolve_citations(ids,sources))

    async def test_military_question_repairs_citations_without_refetching(self):
        url='https://mirror.bmstu.ru/bachelor/majors/biznes-informatika-380305'
        ai=AI(citation_prompt='Regenerate with valid citations')
        page={'url':url,'text':'{"additional":{"name":"Бизнес-информатика","military":true}}','links':{}}
        with patch.object(ai,'page',new=AsyncMock(return_value=page)) as fetch, patch.object(ai,'chat',new=AsyncMock(side_effect=[
            {'query':'Бизнес-информатика'},
            {'found':True,'answer':'Есть военная подготовка.','sources':['99']},
            {'found':True,'answer':'На карточке направления указана военная подготовка.','sources':['0']}
        ])) as chat:
            result=await ai._answer('Есть ли на направлении бизнес информатика военная кафедра?',[],'prompt')
        self.assertEqual(result[1],[url])
        self.assertEqual(fetch.await_count,1)
        self.assertEqual(chat.await_count,3)
        self.assertEqual(ai.reason,'answered_after_citation_retry')
        self.assertEqual(chat.call_args_list[-1].args[2],chat.call_args_list[-2].args[2])

    async def test_repair_is_bounded_and_still_rejects_unknown_sources(self):
        ai=AI(citation_prompt='Repair')
        with patch.object(ai,'page',new=AsyncMock(return_value={'url':'https://bmstu.ru','text':'data','links':{}})), patch.object(ai,'chat',new=AsyncMock(side_effect=[
            {'query':''}, {'found':True,'answer':'answer','sources':[]},
            {'found':True,'answer':'answer','sources':['99']}
        ])) as chat:
            self.assertIsNone(await ai._answer('question',[],'prompt'))
        self.assertEqual(chat.await_count,3)
        self.assertEqual(ai.reason,'invalid_citations')

    async def test_applicant_style_sent_on_first_answer_and_citation_retry(self):
        style='Отвечай абитуриенту без технических полей.'
        ai=AI(citation_prompt='Repair citations',style_prompt=style)
        with patch.object(ai,'page',new=AsyncMock(return_value={'url':'https://bmstu.ru/card','text':'data','links':{}})), patch.object(ai,'chat',new=AsyncMock(side_effect=[
            {'query':''}, {'found':True,'answer':'Да.','sources':[]},
            {'found':True,'answer':'Да, есть военная подготовка.','sources':['0']}
        ])) as chat:
            result=await ai._answer('Есть ли военная подготовка?',[],'Grounded answer')
        self.assertEqual(result[0],'Да, есть военная подготовка.')
        self.assertTrue(chat.call_args_list[1].args[1].endswith(style))
        self.assertTrue(chat.call_args_list[2].args[1].endswith(style))

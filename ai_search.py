"""GigaChat with bounded retrieval of public BMSTU pages; no user IDs sent."""
import asyncio
import copy
import hashlib
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from pypdf import PdfReader
from difflib import SequenceMatcher
import json
import os
import re
import ssl
import time
import uuid
from urllib.parse import urljoin, urlsplit, quote

import httpx
import truststore
from bs4 import BeautifulSoup
from core import normalized
from routing import recommendation_query, recommendation_terms

SEARCH_TIMEOUT = 12.0


def parse_model_json(text):
    """Accept one JSON object, optionally fenced or preceded by an explanation.

    Never repair quotes or invent missing fields: malformed output is retried.
    """
    if not isinstance(text, str):
        raise ValueError('model_content_not_text')
    text = text.strip().lstrip('\ufeff')
    text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text, flags=re.I).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start = text.find('{')
        if start < 0 or text.startswith(('[', '"')):
            raise ValueError('model_json_invalid') from None
        try:
            value, end = json.JSONDecoder().raw_decode(text, start)
        except json.JSONDecodeError:
            raise ValueError('model_json_invalid') from None
        # Do not silently select one object from multiple answers.
        if any(c in text[end:] for c in '{}[]'):
            raise ValueError('model_json_ambiguous')
    if not isinstance(value, dict):
        raise ValueError('model_json_not_object')
    return value


def tls_context():
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if os.getenv('GIGACHAT_CA_BUNDLE'):
        context.load_verify_locations(os.environ['GIGACHAT_CA_BUNDLE'])
    return context


def official(url):
    p = urlsplit(url)
    return (p.scheme == 'https' and not p.username and not p.password
            and p.port in (None, 443) and
            (p.hostname == 'bmstu.ru' or (p.hostname or '').endswith('.bmstu.ru')))


def program_match(query, programs):
    """Order-insensitive typo matching, only against names returned by the site."""
    items = {p['url'].replace('https://mirror.bmstu.ru', 'https://bmstu.ru', 1): p for p in programs}
    exact = [p for p in items.values()
             if normalized(query) in (normalized(p['name']), normalized(p['code']))]
    if len(exact) == 1:
        return exact[0]
    # Numeric codes must never be corrected to a neighbouring program.
    if re.search(r'\d', query):
        return None
    def words(text):
        return sorted(w for w in normalized(text).split() if w not in ('и', 'в', 'по'))
    needle = words(query)
    if not needle:
        return None
    scored = []
    for p in items.values():
        target = words(p['name'])
        # Do not treat a missing subject as a typo (e.g. just "информатика").
        if len(needle) != len(target):
            continue
        score = SequenceMatcher(None, ' '.join(needle), ' '.join(target)).ratio()
        scored.append((score, p))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    if scored and scored[0][0] >= .82 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= .10):
        return scored[0][1]
    return None


def compact_program(value):
    def plain(text, limit=4500):
        return BeautifulSoup(text or '', 'html.parser').get_text(' ', strip=True)[:limit]
    chairs = []
    for item in value.get('chairs', {}).get('items', []):
        profiles = [{k: plain(p.get(k), 2200) for k in ('name', 'code', 'description')}
                    for p in item.get('educationalProgram', {}).get('items', [])]
        chairs.append({k: item.get(k, '') for k in ('title', 'code', 'faculty', 'oldPoints')})
        chairs[-1]['educationalProgram'] = {'items': profiles}
    return {'description': plain(value.get('description')),
            'additional': value.get('additional', {}),
            'courses': value.get('courses', {}), 'chairs': {'items': chairs},
            'price': value.get('price', []), 'points': value.get('points', []),
            'places': value.get('places', [])}


def resolve_citations(values, sources):
    """Accept only known IDs or exact URLs of pages actually retrieved."""
    if not isinstance(values, list) or not values:
        return None
    known = {source['id'] for source in sources}
    urls = {source['url']: source['id'] for source in sources}
    result = []
    for value in values:
        if type(value) is int:
            value = str(value)
        if not isinstance(value, str):
            return None
        value = value.strip()
        if value not in known:
            value = urls.get(value)
        if value not in known:
            return None
        if value not in result:
            result.append(value)
    return result


class OffTopic(ValueError):
    """The request is unrelated to admissions; never escalate it."""


class AI:
    def __init__(self, topic_prompt="", fallback_template="", citation_prompt="", style_prompt="", recommendation_prompt=""):
        self.recommendation_prompt = recommendation_prompt
        self.deadline = float("inf")
        self.style_prompt = style_prompt
        self.citation_prompt = citation_prompt
        self.topic_prompt = topic_prompt
        self.fallback_template = fallback_template
        self.mirror_until = 0
        self.token = None
        self.expires = 0
        self.pages = {}
        self.answers = {}
        self.trace = []
        self.reason = "not_started"

    async def chat(self, client, system, payload):
        started = time.monotonic()
        format_retry = False
        auth_retry = False
        messages = [{'role': 'system', 'content': system},
                    {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]
        for attempt in range(3):
            if time.time() >= self.expires:
                r = await client.post('https://ngw.devices.sberbank.ru:9443/api/v2/oauth',
                    headers={'Authorization': 'Basic ' + os.environ['GIGACHAT_CREDENTIALS'],
                             'RqUID': str(uuid.uuid4())},
                    data={'scope': 'GIGACHAT_API_PERS'})
                r.raise_for_status()
                data = r.json()
                self.token, self.expires = data['access_token'], data['expires_at'] / 1000 - 60
            r = await client.post('https://api.giga.chat/v1/chat/completions',
                headers={'Authorization': 'Bearer ' + self.token},
                json={'model': os.getenv('GIGACHAT_MODEL', 'GigaChat-3-Ultra'),
                      'temperature': 0.1, 'max_tokens': 1600,
                      'messages': messages})
            if r.status_code == 401 and not auth_retry:
                auth_retry = True
                self.expires = 0
                continue
            r.raise_for_status()
            try:
                envelope = r.json()
                text = envelope['choices'][0]['message']['content']
                parsed = parse_model_json(text)
            except (ValueError, KeyError, IndexError, TypeError):
                self.trace.append({'stage': 'model', 'status': 'invalid_json',
                    'seconds': round(time.monotonic() - started, 2)})
                if format_retry:
                    raise ValueError('model_json_invalid_after_retry') from None
                if time.monotonic() + 2 >= getattr(self, 'deadline', float('inf')):
                    raise ValueError('model_json_retry_budget_exhausted') from None
                format_retry = True
                messages[0] = {'role': 'system', 'content': system +
                    '\nВерни только один корректный JSON-объект по заданной схеме. '
                    'Без Markdown и пояснений вне JSON. Используй двойные кавычки, '
                    'экранируй кавычки внутри строк. Не обрывай ответ.'}
                continue
            self.trace.append({'stage': 'model', 'status': 'ok',
                'seconds': round(time.monotonic()-started, 2)})
            return parsed
        raise ValueError('authorization')

    async def page(self, client, url):
        cached = self.pages.get(url)
        if cached and time.monotonic() - cached[0] < 900:
            return cached[1]
        original = url
        if time.monotonic() < self.mirror_until and urlsplit(url).hostname == "bmstu.ru":
            url = url.replace("https://bmstu.ru", "https://mirror.bmstu.ru", 1)
        for _ in range(5):
            if not official(url):
                raise ValueError('untrusted source')
            async with client.stream('GET', url, timeout=12) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers['location'])
                    continue
                if r.status_code in (403, 503) and urlsplit(url).hostname == 'bmstu.ru':
                    self.mirror_until = time.monotonic() + 900
                    url = url.replace('https://bmstu.ru', 'https://mirror.bmstu.ru', 1)
                    continue
                r.raise_for_status()
                kind = r.headers.get('content-type', '').lower()
                if not any(t in kind for t in ('html', 'pdf', 'octet-stream')):
                    raise ValueError('unsupported content type')
                chunks, size = [], 0
                async for chunk in r.aiter_bytes():
                    size += len(chunk)
                    if size > 8_000_000:
                        raise ValueError('page too large')
                    chunks.append(chunk)
            raw = b''.join(chunks)
            if raw.startswith(b'%PDF-'):
                def extract():
                    reader = PdfReader(io.BytesIO(raw))
                    if len(reader.pages) > 30:
                        raise ValueError('pdf page limit')
                    return '\n'.join(f'PAGE {i+1}\n' + p.extract_text(extraction_mode='layout')
                                     for i, p in enumerate(reader.pages))[:60000]
                content = await asyncio.to_thread(extract)
                if len(content.strip()) < 50:
                    raise ValueError('pdf needs OCR')
                result = {'url': url, 'text': content, 'links': {}, 'pdf': True}
                if len(self.pages) >= 64: self.pages.pop(next(iter(self.pages)))
                self.pages[original] = (time.monotonic(), result)
                return result
            if 'html' not in kind:
                raise ValueError('not html or pdf')
            soup = BeautifulSoup(raw, 'html.parser')
            links = {urljoin(url, a['href']): a.get_text(' ', strip=True)[:120]
                     for a in soup.select('a[href]') if official(urljoin(url, a['href']))}
            # Download buttons alone lose course/year context. Preserve headings.
            for a in soup.select('a[href]'):
                target = urljoin(url, a['href'])
                if target not in links: continue
                heading = a.find_previous(['h1', 'h2', 'h3'])
                parent = a.parent.get_text(' ', strip=True)[:160] if a.parent else ''
                links[target] = ((heading.get_text(' ', strip=True) + ' | ') if heading else '') + parent
            node = soup.find(id='__NEXT_DATA__')
            content = ''
            programs = []
            has_description = False
            card = None
            if node:
                state = json.loads(node.string)['props']['initialState']
                # Only relevant slices; avoid menus and staff/contact records.
                path = urlsplit(url).path.rstrip('/')
                if path == '/faculties-and-branches': keys = ('facultiesAndBranches',)
                elif path.startswith('/faculty/'): keys = ('facultyDetails',)
                elif path.startswith('/chair/'): keys = ('chairDetails',)
                elif path == '/bachelor/majors': keys = ('bachelorMajors',)
                elif path.startswith('/bachelor/majors/'): keys = ('bachelorMajorsDetails',)
                else: keys = ('bachelorMajors',)
                for key in keys:
                    value = state.get(key, {}).get('data')
                    if value:
                        if key == 'bachelorMajors':
                            programs = [{'name': item.get('name', ''), 'code': item.get('code', ''),
                                         'url': urljoin(url, '/bachelor/majors/' + item['slug'])}
                                        for item in value.get('data', []) if item.get('slug')]
                        if key == 'bachelorMajorsDetails':
                            card = compact_program(value)
                            has_description = bool(card['description'])
                        def clean(x):
                            if isinstance(x, list): return [clean(v) for v in x]
                            if not isinstance(x, dict): return x
                            result = {}
                            for k, v in x.items():
                                if k in ('members', 'phone', 'email', 'image', 'media', 'video', 'socials'):
                                    continue
                                result[k] = clean(v)
                            for field in ('website_link', 'link_url', 'url', 'plan'):
                                target = x.get(field)
                                if isinstance(target, str):
                                    target = urljoin(url, target)
                                    if target.startswith('http://'):
                                        target = 'https://' + target[7:]
                                    if official(target):
                                        links[target] = str(x.get('title', x.get('name', '')))[:120]
                            slug = x.get('slug', '')
                            if slug and re.fullmatch(r'[a-z0-9-]+', slug):
                                if re.fullmatch(r'\d{2}\.\d{2}\.\d{2}', str(x.get('code', ''))):
                                    links[urljoin(url, '/bachelor/majors/' + slug)] = str(x.get('name', ''))
                                if 'chairs' in x or key == 'facultiesAndBranches':
                                    links[urljoin(url, '/faculty/' + slug)] = str(x.get('title', x.get('name', '')))
                                if re.fullmatch(r'[А-ЯЁ]+\d+', str(x.get('code', ''))) or re.match(r'^[А-ЯЁ]+\d+ ', str(x.get('title', ''))):
                                    links[urljoin(url, '/chair/' + slug)] = str(x.get('title', ''))
                            return result
                        cleaned = clean(value)  # Discover links before reducing the model context.
                        content += json.dumps(card if card is not None else cleaned, ensure_ascii=False) + '\n'
            if not content:
                for n in soup(['script', 'style', 'nav', 'footer', 'header']): n.decompose()
                content = soup.get_text(' ', strip=True)
            result = {'url': url, 'text': content[:35000], 'programs': programs, 'has_description': has_description, 'card': card, 'links': dict(sorted(links.items(), key=lambda item: (not any(part in item[0] for part in ('/faculty/', '/chair/', '/bachelor/majors/')), item[0]))[:100])}
            if len(self.pages) >= 64: self.pages.pop(next(iter(self.pages)))
            self.pages[original] = (time.monotonic(), result)
            return result
        raise ValueError('redirect limit')

    async def answer(self, question, records, prompt):
        # Per-request diagnostics and deadlines; bounded page/answer caches shared.
        worker = copy.copy(self)
        worker.trace = []
        worker.deadline = time.monotonic() + SEARCH_TIMEOUT
        try:
            return await worker._bounded_answer(question, records, prompt)
        finally:
            self.trace, self.reason = worker.trace, worker.reason
            if worker.expires > self.expires:
                self.token, self.expires = worker.token, worker.expires
            self.mirror_until = max(self.mirror_until, worker.mirror_until)

    async def _bounded_answer(self, question, records, prompt):
        if not os.getenv('GIGACHAT_CREDENTIALS'):
            return None
        # Invalidate answers when the knowledge base changes. Cache contains no chat IDs.
        digest = hashlib.sha256(json.dumps([question, records, prompt,
            os.getenv('GIGACHAT_MODEL'), self.style_prompt, self.recommendation_prompt], ensure_ascii=False).encode()).hexdigest()
        cached = self.answers.get(digest)
        if cached and time.monotonic() - cached[0] < 900: return cached[1]
        self.trace, self.reason = [], 'searching'
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(self._answer(question, records, prompt), timeout=SEARCH_TIMEOUT)
            if result and self.reason == 'searching': self.reason = 'answered'
        except OffTopic:
            self.reason = 'off_topic'
            raise
        except asyncio.TimeoutError:
            self.reason = 'total_timeout'
            raise
        except Exception as exc:
            self.reason = 'error_' + type(exc).__name__
            raise
        finally:
            path = Path(__file__).resolve().parent / 'runtime' / 'last_ai_search.json'
            try:
                path.parent.mkdir(exist_ok=True)
                path.write_text(json.dumps({'reason': self.reason, 'seconds': round(time.monotonic()-started, 2),
                    'events': self.trace}, ensure_ascii=False, indent=2), encoding='utf-8')
            except OSError:
                pass
        if result:
            if len(self.answers) >= 128: self.answers.pop(next(iter(self.answers)))
            self.answers[digest] = (time.monotonic(), result)
        return result

    async def _answer(self, question, records, prompt):
        async with httpx.AsyncClient(verify=tls_context(), timeout=20, follow_redirects=False) as client:
            is_program = question.startswith(('Информация о программе: ', 'Проходные баллы по программе: '))
            describing = question.startswith('Информация о программе: ')
            original_query = question.partition(': ')[2] if is_program else ''
            import csv
            seeds = []
            source_file = Path(__file__).resolve().parent / 'data' / 'search_sources.csv'
            if not is_program and source_file.exists():
                with source_file.open(encoding='utf-8-sig', newline='') as f:
                    seeds = [row['url'] for row in csv.DictReader(f)
                             if re.search(row['pattern'], question, re.I) and official(row['url'])]
            curriculum = bool(seeds and re.search(r'час|семестр|нагрузк|учебн.*план', question, re.I))
            recommend = recommendation_query(question) if not is_program else None
            if recommend:
                query = recommend
                prompt += '\n' + self.recommendation_prompt
            elif curriculum:
                query = ''
            elif is_program:
                # Matching official names does not require an LLM planning round.
                query = original_query
            else:
                plan = await self.chat(client,
                    self.topic_prompt or 'Верни JSON {"query":"название направления или код, если есть в вопросе"}. '
                    'Не выдумывай коды. Если направления нет, query пустая строка.', question)
                if plan.get('on_topic') is False:
                    self.reason = 'off_topic'
                    raise OffTopic()
                query = str(plan.get('query', ''))[:150]
            if query:
                terms = recommendation_terms(question) if recommend else [query]
                urls = ['https://bmstu.ru/bachelor/majors?search=' + quote(w) for w in terms]
            else:
                urls = ['https://bmstu.ru/faculties-and-branches']
            if curriculum:
                urls = seeds[:2]
            else:
                urls = seeds[:2] + urls
            if describing:
                known = [p for stamp, page in self.pages.values() if time.monotonic() - stamp < 900
                         for p in page.get('programs', [])]
                exact = [p for p in known if normalized(original_query) in
                         (normalized(p['name']), normalized(p['code']))]
                selected = program_match(original_query, exact)
                if selected:
                    urls = [selected['url']]
            pages, visited = [], set()
            original_query = original_query if is_program else query
            for step in range(5 if not is_program else 3):
                async def fetch(u):
                    started = time.monotonic()
                    try:
                        if recommend:
                            # A slow catalog/card must not consume the whole answer budget.
                            budget = min(7.0, max(0.1, self.deadline - time.monotonic() - 6.0))
                            result = await asyncio.wait_for(self.page(client, u), timeout=budget)
                        else:
                            result = await self.page(client, u)
                        self.trace.append({'stage': 'fetch', 'path': urlsplit(u).hostname + urlsplit(u).path,
                            'seconds': round(time.monotonic()-started, 2), 'status': 'ok'})
                        return result
                    except Exception as exc:
                        self.trace.append({'stage': 'fetch', 'path': urlsplit(u).hostname + urlsplit(u).path,
                            'seconds': round(time.monotonic()-started, 2), 'status': type(exc).__name__})
                        raise
                results = await asyncio.gather(*(fetch(u) for u in urls), return_exceptions=True)
                visited.update(urls)
                pages.extend(r for r in results if isinstance(r, dict))
                if recommend and any(p.get('has_description') for p in pages):
                    break
                if describing and any(p.get('has_description') for p in pages):
                    break
                if curriculum and any(p.get('pdf') for p in pages):
                    break
                programs = [item for p in pages for item in p.get('programs', [])]
                selected = program_match(original_query, programs)
                if recommend and step == 0:
                    # Rank by all interests, not the first catalog's order.
                    interests = recommendation_terms(question)
                    ranked = sorted(programs, key=lambda p: sum(
                        term in normalized(p['name']) for term in interests), reverse=True)
                    candidates = list(dict.fromkeys(p['url'] for p in ranked if official(p['url'])))
                    urls = candidates[:3]
                    if not urls: break
                    continue
                if step == 0 and is_program and not selected and not re.search(r'\d', original_query):
                    # Server search may require literal spelling. Short stems retrieve
                    # candidates; full names are then compared locally, conservatively.
                    terms = list(dict.fromkeys(w[:5] for w in normalized(original_query).split() if len(w) >= 5))[:3]
                    extra_urls = [u for w in terms
                                  if (u := 'https://bmstu.ru/bachelor/majors?search=' + quote(w)) not in visited]
                    extra = await asyncio.gather(*(self.page(client, u) for u in extra_urls), return_exceptions=True)
                    visited.update(extra_urls)
                    pages.extend(p for p in extra if isinstance(p, dict))
                    programs = [item for p in pages for item in p.get('programs', [])]
                    selected = program_match(original_query, programs)
                if step == 0 and is_program and not selected:
                    self.reason = 'program_not_resolved'
                    return None
                allowed = {u for p in pages for u in p['links'] if u not in visited}
                if step == (2 if is_program else 4) or not allowed: break
                if selected and selected['url'] not in visited:
                    urls = [selected['url']]
                    continue
                if time.monotonic() + 6 >= self.deadline:
                    break  # Reserve time for the final answer.
                choice = await self.chat(client,
                    'Выбери до двух ссылок для ответа на вопрос из переданных links. '
                    'Для общего описания нужна карточка программы. Для часов, семестра и нагрузки '
                    'ищи учебные планы нужного года и курса, открывай ссылки Скачать и PDF. '
                    'Если нужный PDF уже загружен и отвечает на вопрос, urls пустой список. '
                    'Верни только JSON {"urls":[...]}. Нельзя придумывать ссылки.',
                    {'question': question, 'today': datetime.now(timezone(timedelta(hours=3))).date().isoformat(),
                     'pages': [{'url':p['url'], 'text':p['text'][:16000], 'links':{u:t for u,t in p['links'].items() if u in allowed}} for p in pages]})
                urls = [u for u in choice.get('urls', []) if isinstance(u, str) and u in allowed][:2]
                if not urls: break
            describing = question.startswith('Информация о программе: ')
            if describing and not any(p.get('has_description') for p in pages):
                self.reason = 'description_not_loaded'
                return None
            if recommend:
                pages = [p for p in pages if p.get('has_description')]
                if not pages:
                    self.reason = 'recommendation_sources_missing'
                    return None
            if describing:
                # Catalogs and other programs are irrelevant once the card is loaded.
                pages = [p for p in pages if p.get('has_description')]
            sources = [{'id': str(i), 'url': p['url'], 'text': p['text']} for i, p in enumerate(pages)]
            fallback = self.program_fallback(pages) if describing else None
            payload = {'question': question,
                       'today': datetime.now(timezone(timedelta(hours=3))).date().isoformat(),
                       'knowledge': [] if describing else records[:100], 'sources': sources}
            for attempt in range(2 if self.citation_prompt else 1):
                if attempt and time.monotonic() + 2 >= self.deadline:
                    self.reason = 'citation_retry_budget_exhausted'
                    return fallback
                try:
                    result = await self.chat(client,
                        (prompt if attempt == 0 else prompt + '\n' + self.citation_prompt)
                        + '\n' + self.style_prompt, payload)
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    if fallback:
                        self.reason = 'program_card_fallback'
                        return fallback
                    raise
                if not isinstance(result, dict) or result.get('found') is not True:
                    self.reason = 'insufficient_evidence'
                    return fallback
                text = result.get('answer')
                if not isinstance(text, str) or not text.strip() or len(text) > 10000:
                    self.reason = 'invalid_answer'
                    return fallback
                ids = resolve_citations(result.get('sources'), sources)
                if ids is None:
                    self.reason = 'invalid_citations'
                    self.trace.append({'stage': 'citations', 'status': 'invalid', 'attempt': attempt + 1})
                    # Regenerate from the same retrieved evidence, not by attaching
                    # arbitrary citations to the previous unsupported answer.
                    continue
                if describing and not any(pages[int(i)].get('has_description') for i in ids):
                    return fallback
                text = re.sub(r'https?://\S+', '', text).strip()
                if not text:
                    self.reason = 'invalid_answer'
                    return fallback
                self.reason = 'answered_after_citation_retry' if attempt else 'answered'
                by_id = {source['id']: source['url'] for source in sources}
                return text, list(dict.fromkeys(by_id[i] for i in ids))
            return fallback

    def program_fallback(self, pages):
        if not self.fallback_template:
            return None
        for page in pages:
            card = page.get('card')
            if not card or not card['description']:
                continue
            info = card['additional']
            chairs = []
            for chair in card['chairs']['items']:
                title = ' '.join(filter(None, [chair.get('code'), chair.get('title')]))
                faculty = (chair.get('faculty') or {}).get('title', '')
                profiles = '; '.join(p['name'] for p in chair['educationalProgram']['items'] if p.get('name'))
                chairs.append(' — '.join(filter(None, [title, faculty, profiles])))
            text = self.fallback_template.format(
                name=info.get('name', ''), code=info.get('code', ''),
                description=card['description'],
                degree=info.get('scienceDegree', ''), period=info.get('studyPeriod', ''),
                courses=', '.join(card['courses'].get('items', [])), chairs='\n'.join(chairs))
            return text, [page['url']]
        return None

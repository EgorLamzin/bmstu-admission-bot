"""Conservative shortcuts for broad FAQs, not individual eligibility."""
import re
from core import normalized


def faq_template(question):
    q = normalized(question)
    if re.fullmatch(r'(?:как|как мне|как можно|что нужно чтобы) поступить (?:по|без экзаменов по) бви(?: в (?:мгту|бауманку))?', q):
        return 68
    if re.fullmatch(r'(?:что такое|расскажи (?:про|о)) бви', q):
        return 68
    match = re.fullmatch(
        r'(?:чему учат|что изучают|что преподают|расскажи) '
        r'(?:(?:на|о|об|про) )?(?:(?:факультете|факультет|кафедре|кафедру) )?'
        r'(иу|ибм|мт|см|бмт|рл|э|рк|фн|л|юр|сгн|гуимц)', q)
    if match:
        return dict(zip(('иу','ибм','мт','см','бмт','рл','э','рк','фн','л','юр','сгн','гуимц'), range(7,20)))[match[1]]
    return None


def needs_preferences(question):
    return normalized(question) in {
        'какое направление лучше', 'какое направление лучше выбрать',
        'какое направление выбрать', 'куда поступить',
        'помоги выбрать направление', 'посоветуй направление',
    }


def recommendation_terms(question):
    q = normalized(question)
    if not re.search(r'выбр\w*|выбор\w*|посовет\w*|порекоменд\w*|подойдет|подойдут|лучше|нравится|люблю|интересуюсь', q):
        return []
    terms = []
    for stem, term in [('математ','математ'),('физик','физик'),('информат','информат'),
                       ('программ','информат'),('медицин','биотех'),('биолог','биотех'),('робот','робот')]:
        if stem in q and term not in terms:
            terms.append(term)
    return terms[:3]


def recommendation_query(question):
    terms = recommendation_terms(question)
    return terms[0] if terms else None

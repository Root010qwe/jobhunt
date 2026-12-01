"""Отбор вакансий: ступень 1 — правила без ИИ, ступень 2 — оценка совпадения моделью пачками.

bucket: fit (≥ 70, показываем сразу), maybe (50–69, свёрнуто), no (скрыто, но ищется).
Фильтр учится: причины «Не то» уходят в промпт как примеры и копятся в feedback для новых правил.
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor

from . import ai, db

FIT, MAYBE = 70, 50

DEFAULT_PROFILE = {  # свой профиль задаётся во вкладке «Профиль и бот» → «Кого ищет бот» (kv search_profile)
    "candidate": ("Начинающий менеджер продукта или проектов в IT, 0–3 года опыта. "
                  "Опишите себя во вкладке «Профиль и бот» — по этому тексту бот оценивает вакансии."),
    "roles": ("менеджер продукта / product manager, product owner, AI/ML product manager, менеджер IT-проектов / технический PM, "
              "администратор IT-проектов (junior), delivery manager"),
    "maybe_roles": "продуктовый аналитик в IT-продукте, scrum-мастер, presale в IT",
    "bad_roles": ("аналитик данных, BI, системный и бизнес-аналитик, финансовый/кредитный/рисковый/портфельный аналитик, 1С, "
                  "маркетинг, продажи, аккаунт-менеджер, ассистент, разработчик, дизайнер, HR"),
    "grade": "junior, junior+, middle-, опыт 0–3 года. Не подходит: senior, lead, head, опыт от 3 лет обязательно",
    "domains_good": ("B2B и SaaS, платформы и инфраструктура, AI/LLM, финтех, телеком, e-commerce и маркетплейсы, "
                     "EdTech, GovTech, медиа и сервисы — цифровые продукты"),
    "domains_bad": ("«продукт» в смысле товара (FMCG, продукты питания, фарма, медицина, косметика, одежда, техника, стройматериалы), "
                    "строительство и девелопмент, производство и машиностроение, недвижимость, event, офлайн-ритейл, "
                    "онлайн-школы трейдинга, аутсорсинг персонала, госслужба без IT"),
    "company": "IT-компания или IT-подразделение крупной компании (банки, телеком, ритейл-tech). Москва или удалёнка",
    "salary_min": 0,
}

# ступень 1: явный мусор по названию (не IT-домен или не та роль) — без модели
STOP_DOMAIN = re.compile(
    r"строит|стройк|ремонт|недвижим|девелоп|отделк|кровл|мебел|террас|сруб|фасад|"
    r"фарм|медицин|стомат|гинек|клиник|косметик|парфюм|одежд|обув|ювелир|кондитер|свеж\w* продукт|напит|табак|алкогол|пищев|"
    r"молочн|бытов\w* техник|садов|освещен|светотех|станк|машиностро|завод|"
    r"туристическ\w* агент|мероприят|ивент|\bevent|полев|промоутер|трейдинг|лейбл|рекламных конструкц|"
    r"\bстм\b|категорийн|ассортимент|бренд-менеджер|trade marketing|закуп|тендер|"
    r"аутсорсинг персонала|подбор персонала|кадров\w* агент|питомц|лакомств|автосалон|дилерск", re.I)
STOP_ROLE = re.compile(
    r"аналитик\w* (данных|bi)|data analyst|data scientist|\bbi\b|бизнес-аналитик|business analyst|системн\w* аналитик|"
    r"(финансов|кредитн|риск|портфельн|процессн|стратегическ|инвестиционн)\w* аналитик|аудитор|бухгалт|\b1с\b|"
    r"маркетолог|маркетинг|по продажам|продаж\b|\bsales\b|аккаунт|account manager|ассистент|assistant|помощник|офис-менеджер|"
    r"разработчик|developer|engineer|инженер|дизайнер|designer|тестиров|\bqa\b|\bhr\b|рекрут|"
    r"senior|\blead\b|\bhead\b|руковод|директор|ведущ|старш|главн|principal|chief|архитект", re.I)
ADMIN_OK = re.compile(r"администратор\s+(it-|ит-|ит |it )?проект|администратор\s+(ит|it)", re.I)


def profile():
    p = db.kv_get("search_profile") or {}
    return {**DEFAULT_PROFILE, **p}


def rule_check(title, company="", meta=""):
    """None — пусть решает модель; строка — причина отсева."""
    t = (title or "").lower()
    if STOP_DOMAIN.search(t):
        return "не IT-домен по названию"
    if STOP_ROLE.search(t) and not ADMIN_OK.search(t):
        return "не та роль или грейд по названию"
    if re.search(r"администратор", t) and not ADMIN_OK.search(t):
        return "не та роль по названию"
    if re.search(r"([3-9] ?[–-] ?\d+ ?(лет|года)|более 6|от 3 (до 6 )?(лет|года)|от 5|от 6|[3-9]\+ ?(лет|years))", (meta or "").lower()):
        return "нужно от 3 лет опыта"
    return None


def bucket(fit):
    return "fit" if fit >= FIT else "maybe" if fit >= MAYBE else "no"


def _feedback_examples(n=20):
    rows = db.q("SELECT verdict, reason, title, company FROM feedback ORDER BY id DESC LIMIT ?", (n,))
    return "\n".join(f"- {'не подходит' if r['verdict'] == 'no' else 'подходит'}: {r['title']} — {r['company']}"
                     + (f" ({r['reason']})" if r["reason"] else "") for r in rows)


SCORE_PROMPT = """Ты отбираешь вакансии для кандидата. Оцени каждую: насколько она подходит под его профиль и цели.

Кандидат: {candidate}
Целевые роли: {roles}
Возможно (ниже по приоритету): {maybe_roles}
Не подходят роли: {bad_roles}
Грейд: {grade}
Хорошие домены: {domains_good}
Плохие домены: {domains_bad}
Компания: {company}
{salary}
{examples}
Шкала fit:
- 85–100: целевая роль, цифровой IT-продукт, грейд подходит, домен из «хороших» или близкий к опыту кандидата.
- 70–84: целевая роль и IT, но домен дальний, грейд на грани или мало данных; администратор IT-проектов.
- 50–69: роль из «возможно», или неясно, IT ли это.
- 0–49: не IT или «продукт» — товар, роль из «не подходят», senior/lead, обязательный опыт от 3 лет, не Москва и не удалёнка.
it_accredited — у работодателя IT-аккредитация (сильный признак IT). industries — отрасли работодателя.
Название «Менеджер проектов» без признаков IT в компании и тексте — не выше 55. Известные IT-компании и IT-подразделения банков,
телекома и ритейла (Сбер, Т-Банк, Альфа, ВТБ, МТС, МегаФон, Ozon, Wildberries, X5, Магнит, Яндекс, VK, Авито, Циан, 2ГИС и т.п.) — IT.

Верни только JSON-массив, по объекту на вакансию, в том же порядке:
[{{"id": 123, "fit": 0-100, "role": "pm|po|ai_pm|project_it|admin_it|product_analyst|scrum|presale|other",
   "domain": "домен 1–3 словами", "why": "почему, до 90 знаков, по-русски", "flags": ["красные флаги, коротко; [] если нет"]}}]

Вакансии:
{items}"""


def _item(v, with_desc):
    d = {"id": v["id"], "title": v["title"], "company": v.get("company") or v.get("brand"), "meta": (v.get("meta") or "")[:160]}
    if v.get("industries"):
        d["industries"] = v["industries"][:160]
    if v.get("employer_id"):
        e = db.one("SELECT it_accredited, industries FROM employers WHERE id=?", (v["employer_id"],))
        if e and e["it_accredited"]:
            d["it_accredited"] = True
        if e and e["industries"] and "industries" not in d:
            d["industries"] = e["industries"][:160]
    if v.get("salary_from") or v.get("salary_to"):
        d["salary"] = f"{v.get('salary_from') or ''}–{v.get('salary_to') or ''}"
    if with_desc and v.get("key_skills") and v["key_skills"] != "[]":
        d["skills"] = ", ".join(json.loads(v["key_skills"]))[:200]
    if v.get("snippet"):
        d["snippet"] = v["snippet"][:300]
    if with_desc and v.get("description"):
        d["text"] = ai.clip(v["description"], 1400)
    return d


def _prompt(batch, with_desc):
    p = profile()
    ex = _feedback_examples()
    sal = f"Зарплата: не ниже {p['salary_min']} ₽ в месяц, если указана." if p.get("salary_min") else ""
    return SCORE_PROMPT.format(**{**p, "salary": sal,
                                  "examples": ("Решения кандидата по похожим вакансиям (учитывай):\n" + ex + "\n") if ex else "",
                                  "items": "\n".join(ai.js(_item(v, with_desc)) for v in batch)})


def parse_items(text):
    """JSON-массив или объекты построчно (модель иногда отвечает JSON Lines)."""
    t = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    try:
        return json.loads(t)
    except ValueError:
        pass
    i, j = t.find("["), t.rfind("]")
    if i >= 0 and j > i:
        try:
            return json.loads(t[i:j + 1])
        except ValueError:
            pass
    out, dec, k = [], json.JSONDecoder(), 0
    while True:
        k = t.find("{", k)
        if k < 0:
            break
        try:
            o, end = dec.raw_decode(t, k)
            if isinstance(o, dict) and "id" in o:
                out.append(o)
            k = end
        except ValueError:
            k += 1
    return out


def _score_batch(batch, with_desc):
    out = parse_items(ai.ask(_prompt(batch, with_desc), task="score"))
    if isinstance(out, dict):
        out = out.get("items") or out.get("vacancies") or next((x for x in out.values() if isinstance(x, list)), [])
    by_id = {int(o["id"]): o for o in out if isinstance(o, dict) and str(o.get("id", "")).isdigit()}
    ts = db.now()
    done = 0
    for v in batch:
        o = by_id.get(v["id"])
        if not o:
            continue
        f = max(0, min(100, int(o.get("fit") or 0)))
        db.run("""UPDATE vacancies SET fit=?, bucket=?, fit_reason=?, fit_flags=?, role_kind=?, domain=?, scored_at=?, scored_with=?
                  WHERE id=?""",
               (f, bucket(f), (o.get("why") or "")[:200], json.dumps(o.get("flags") or [], ensure_ascii=False),
                o.get("role") or "", (o.get("domain") or "")[:60], ts, "desc" if with_desc and v.get("description") else "title", v["id"]))
        done += 1
    return done


def apply_rules(ids=None):
    """Ступень 1 для вакансий без оценки. Отсеянные сразу уходят в «no»."""
    sql = "SELECT id, title, company, meta FROM vacancies WHERE (bucket='' OR bucket IS NULL)"
    rows = db.q(sql) if ids is None else [r for r in db.q(sql) if r["id"] in set(ids)]
    cut = 0
    for v in rows:
        why = rule_check(v["title"], v["company"], v["meta"])
        if why:
            db.run("UPDATE vacancies SET bucket='no', fit=0, rule_reason=?, fit_reason=?, scored_with='rules', scored_at=? WHERE id=?",
                   (why, why, db.now(), v["id"]))
            cut += 1
    return cut


def score(ids=None, with_desc=False, batch_size=None, workers=3, rescore=False, progress=None):
    """Ступень 2. ids=None — все неоценённые живые вакансии."""
    cond = "state IN ('new','saved','seen')"
    if not rescore:
        cond += " AND (bucket='' OR bucket IS NULL)"
    rows = db.q(f"SELECT * FROM vacancies WHERE {cond} ORDER BY id DESC")
    if ids is not None:
        s = set(ids)
        rows = [r for r in rows if r["id"] in s]
    rows = [r for r in rows if r.get("scored_with") != "rules" or rescore]
    if not rows:
        return {"scored": 0, "batches": 0, "errors": []}
    n = batch_size or (12 if with_desc else 30)
    batches = [rows[i:i + n] for i in range(0, len(rows), n)]
    done, errors = 0, []

    def run(b):
        try:
            return _score_batch(b, with_desc)
        except Exception as e:  # noqa: BLE001 — одна пачка не должна ронять остальные
            errors.append(str(e)[:200])
            return 0

    with ThreadPoolExecutor(workers) as ex:
        for k in ex.map(run, batches):
            done += k
            if progress:
                progress(done, len(rows))
    return {"scored": done, "batches": len(batches), "errors": errors[:5]}


def feedback(vid, verdict, reason=""):
    v = db.one("SELECT title, company, brand FROM vacancies WHERE id=?", (vid,))
    if not v:
        return
    db.run("INSERT INTO feedback(vacancy_id,verdict,reason,title,company,at) VALUES(?,?,?,?,?,?)",
           (vid, verdict, reason, v["title"], v["brand"] or v["company"], db.now()))


REASONS = ["не IT", "не та роль", "аналитика данных", "грейд выше", "неинтересный домен", "компания", "зарплата", "город"]


def suggest_rules(min_count=3):
    """Повторяющиеся причины «Не то» → предложения: скрывать компанию / слово в названии."""
    rows = db.q("SELECT reason, title, company FROM feedback WHERE verdict='no'")
    by_company = {}
    for r in rows:
        if r["reason"] == "компания":
            by_company[r["company"]] = by_company.get(r["company"], 0) + 1
    words = {}
    for r in rows:
        for w in set(re.findall(r"[а-яёa-z]{5,}", (r["title"] or "").lower())):
            words[w] = words.get(w, 0) + 1
    common = {"менеджер", "проектов", "проекта", "продукта", "product", "manager", "project", "младший", "junior"}
    return {"companies": [c for c, k in by_company.items() if k >= 1],
            "words": sorted([w for w, k in words.items() if k >= min_count and w not in common], key=lambda w: -words[w])[:10]}

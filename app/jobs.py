"""Одна вакансия — один объект. Ссылки на неё (hh, сайт компании, вручную) — размещения (postings).

Склейка: та же ссылка → номер hh в любом URL → тот же бренд + то же название после нормализации
(+ похожее название, если в ленте компании нет других близких). Отклик привязан к вакансии, а не к ссылке.
"""
import re
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from . import db
from .brands import brand

HH_RE = re.compile(r"(?:^|[/.])hh\.ru/vacancy/(\d+)|vacancyId=(\d+)")
# у части карьерных сайтов в адресе тот же номер, что на hh (career.ozon.ru/vacancy/...-139387097)
HH_TAIL_RE = re.compile(r"[-_/](1[2-5]\d{7})(?:\D|$)")

# сайты компаний по домену → бренд (для вакансий, добавленных по ссылке или расширением)
DOMAIN_BRANDS = {
    "ozon.ru": "Ozon", "cian.ru": "Циан", "magnit.tech": "Магнит", "magnit.ru": "Магнит", "yandex.ru": "Яндекс",
    "vk.company": "VK", "tbank.ru": "Т-Банк", "alfabank.ru": "Альфа-Банк", "sber.ru": "Сбер", "sberbank.ru": "Сбер",
    "mts.ru": "МТС", "megafon.ru": "МегаФон", "x5.tech": "X5", "x5.ru": "X5", "avito.com": "Авито", "avito.ru": "Авито",
    "2gis.ru": "2ГИС", "kaspersky.ru": "Лаборатория Касперского", "kaspersky.com": "Лаборатория Касперского",
    "lamoda.ru": "Lamoda", "rwb.ru": "Wildberries", "wildberries.ru": "Wildberries", "kontur.ru": "Контур",
    "selectel.ru": "Selectel", "croc.ru": "КРОК", "t1.ru": "Т1", "rt.ru": "Ростелеком", "rt-solar.ru": "Солар",
    "ivi.ru": "Иви", "ostrovok.ru": "Островок", "nebius.com": "Nebius", "playrix.com": "Playrix", "winline.ru": "Winline",
    "pariteam.ru": "PARI", "gnivc.ru": "ГНИВЦ", "hh.ru": "HeadHunter", "samokat.ru": "Самокат", "kuper.ru": "Купер",
    "vtb.ru": "ВТБ", "gazprombank.ru": "Газпромбанк", "otpbank.ru": "ОТП Банк", "beeline.ru": "Билайн",
    "sportmaster.ru": "Спортмастер", "1c.ru": "1С", "changellenge.com": "Changellenge",
}
JOB_BOARDS = ("hh.ru", "superjob.ru", "habr.com", "zarplata.ru", "rabota.ru", "getmatch.ru", "geekjob.ru", "linkedin.com")


def norm_url(url):
    s = urlsplit((url or "").strip())
    if not s.netloc:
        return (url or "").split("#")[0].rstrip("/")
    host = s.netloc.lower().replace("www.", "")
    m = HH_RE.search(host + s.path + "?" + s.query)
    if m and host.endswith("hh.ru"):
        return f"https://hh.ru/vacancy/{m.group(1) or m.group(2)}"
    # query оставляем (T1: vacancy-detail?id=123), метки трекинга убираем
    qs = "&".join(p for p in s.query.split("&") if re.match(r"[\w-]*(id|vacancy|job|position|gh_jid)[\w-]*=", p, re.I))
    return f"{s.scheme or 'https'}://{host}{s.path.rstrip('/')}" + (f"?{qs}" if qs else "")


def hh_id(url):
    """Номер вакансии hh в адресе hh или (как у Ozon) в адресе сайта компании."""
    u = url or ""
    m = HH_RE.search(u)
    if m:
        return m.group(1) or m.group(2)
    m = HH_TAIL_RE.search(urlsplit(u).path)
    return m.group(1) if m else ""


def host_of(url):
    return urlsplit(url or "").netloc.lower().replace("www.", "")


def is_board(url):
    h = host_of(url)
    return any(h == b or h.endswith("." + b) for b in JOB_BOARDS)


def brand_by_domain(url):
    h = host_of(url)
    if is_board(url):  # hh.ru в адресе ничего не говорит о работодателе
        return ""
    for d, b in DOMAIN_BRANDS.items():
        if h == d or h.endswith("." + d):
            return b
    return ""


GRADE_RE = re.compile(r"\b(junior\+?|middle\+?|младший|стажер|стажёр|intern|trainee|начинающий специалист)\b", re.I)


def norm_title(title):
    """«Младший менеджер проектов (Москва)» и «Младший менеджер проектов» — одно и то же."""
    t = (title or "").lower().replace("ё", "е")
    t = re.sub(r"^вакансия\s+", "", t)
    t = re.sub(r"\s+в москве.*$|,\s*работа в компании.*$", "", t)
    t = re.sub(r"\((москва|мск|санкт-петербург|спб|удаленно|удалённо|гибрид|офис)[^)]*\)", " ", t)
    t = re.sub(r"[«»\"'`/|()\[\],.:;–—-]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def grade(title):
    m = GRADE_RE.search(title or "")
    g = (m.group(1).lower().replace("ё", "е") if m else "")
    return {"младший": "junior", "стажер": "intern", "trainee": "intern", "начинающий специалист": "junior"}.get(g, g.rstrip("+"))


def same_role(a, b):
    """Похожие названия одной вакансии; разный грейд («Младший» и без него) — разные вакансии."""
    if grade(a) != grade(b):
        return False
    ta, tb = norm_title(a), norm_title(b)
    if ta == tb or similar(ta, tb) >= 0.88:
        return True
    return min(len(ta), len(tb)) >= 12 and (ta in tb or tb in ta)


def similar(a, b):
    return SequenceMatcher(None, a, b).ratio()


def find_vacancy(url="", brand_name="", title="", ext_hh=""):
    """Существующая вакансия для ссылки/названия или None."""
    nu = norm_url(url) if url else ""
    if nu:
        p = db.one("SELECT vacancy_id FROM postings WHERE url=?", (nu,))
        if p:
            return p["vacancy_id"]
        v = db.one("SELECT id FROM vacancies WHERE url=?", (nu,))
        if v:
            return v["id"]
    hid = ext_hh or hh_id(url)
    if hid:
        v = db.one("SELECT id FROM vacancies WHERE hh_id=?", (hid,))
        if v:
            return v["id"]
    if brand_name and title:
        nt = norm_title(title)
        rows = db.q("SELECT id, norm_title, title FROM vacancies WHERE brand=? AND state!='archived'", (brand_name,))
        for r in rows:
            if (r["norm_title"] or norm_title(r["title"])) == nt:
                return r["id"]
        # похожее название: склеиваем, только если кандидат один (иначе «Менеджер продукта (Вклады)» ≠ «(Кредиты)»)
        close = [r for r in rows if grade(r["title"]) == grade(title) and similar(r["norm_title"] or norm_title(r["title"]), nt) >= 0.9]
        if len(close) == 1:
            return close[0]["id"]
    return None


def add_posting(vid, url, source="", title="", company="", ext_id=""):
    nu = norm_url(url)
    if not nu:
        return
    ts = db.now()
    ex = db.one("SELECT id, vacancy_id FROM postings WHERE url=?", (nu,))
    company_site = int(not is_board(nu))
    if ex:
        db.run("UPDATE postings SET last_seen=? WHERE id=?", (ts, ex["id"]))
        if ex["vacancy_id"] != vid:
            return
    else:
        db.run("INSERT INTO postings(vacancy_id,source,url,ext_id,title,company,is_company_site,found_at,last_seen) VALUES(?,?,?,?,?,?,?,?,?)",
               (vid, source, nu, ext_id or hh_id(nu), title, company, company_site, ts, ts))
    v = db.one("SELECT apply_url, hh_id FROM vacancies WHERE id=?", (vid,))
    if v is None:
        return
    if company_site and not v["apply_url"]:
        db.run("UPDATE vacancies SET apply_url=? WHERE id=?", (nu, vid))
    hid = hh_id(nu)
    if hid and not v["hh_id"]:
        db.run("UPDATE vacancies SET hh_id=? WHERE id=?", (hid, vid))


def upsert(item):
    """Вакансия из любого источника. item: source, url, title, company, [meta, score, watch, description, city, ...].
    Возвращает (vacancy_id, создана ли новая)."""
    url = norm_url(item["url"])
    b = item.get("brand") or brand(item.get("company", "")) or brand_by_domain(url)
    vid = find_vacancy(url, b, item.get("title", ""), item.get("hh_id", ""))
    ts = db.now()
    if vid:
        db.run("UPDATE vacancies SET last_seen=? WHERE id=?", (ts, vid))
        for k in ("description", "city", "snippet", "experience"):
            if item.get(k):
                db.run(f"UPDATE vacancies SET {k}=? WHERE id=? AND ({k} IS NULL OR {k}='')", (item[k], vid))
        add_posting(vid, url, item.get("source", ""), item.get("title", ""), item.get("company", ""), item.get("ext_id", ""))
        extra(vid, item)
        return vid, False
    vid = db.run("""INSERT INTO vacancies(source,company,brand,title,url,meta,score,watch,state,found_at,last_seen,
                    description,city,snippet,experience,norm_title,hh_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (item.get("source", ""), item.get("company", "") or b, b, item.get("title", ""), url, item.get("meta", ""),
                  item.get("score", 0), item.get("watch", 0), item.get("state", "new"), ts, ts, item.get("description", ""),
                  item.get("city", ""), item.get("snippet", ""), item.get("experience", ""), norm_title(item.get("title", "")),
                  item.get("hh_id") or hh_id(url)))
    add_posting(vid, url, item.get("source", ""), item.get("title", ""), item.get("company", ""), item.get("ext_id", ""))
    extra(vid, item)
    return vid, True


def extra(vid, item):
    """Доп. поля из источника: зарплата, работодатель, ссылка на сайт компании (у рекламных вакансий hh)."""
    for k in ("salary_from", "salary_to", "employer_id"):
        if item.get(k):
            db.run(f"UPDATE vacancies SET {k}=? WHERE id=? AND ({k} IS NULL OR {k}='')", (item[k], vid))
    if item.get("it_accredited") is not None and item.get("employer_id"):
        db.run("INSERT INTO employers(id,name,it_accredited,fetched_at) VALUES(?,?,?,'') ON CONFLICT(id) DO UPDATE SET it_accredited=excluded.it_accredited",
               (item["employer_id"], item.get("company", ""), int(bool(item["it_accredited"]))))
    if item.get("alt_url") and not is_board(item["alt_url"]):
        add_posting(vid, item["alt_url"], "сайт компании (из hh)", item.get("title", ""), item.get("company", ""))


def merge(keep, drop):
    """Склеить две вакансии: ссылки, черновики, отклики и разбор переходят к keep."""
    if keep == drop:
        return
    k = db.one("SELECT * FROM vacancies WHERE id=?", (keep,))
    d = db.one("SELECT * FROM vacancies WHERE id=?", (drop,))
    if not k or not d:
        return
    db.run("UPDATE postings SET vacancy_id=? WHERE vacancy_id=?", (keep, drop))
    add_posting(keep, d["url"], d["source"], d["title"], d["company"])
    db.run("UPDATE drafts SET vacancy_id=? WHERE vacancy_id=?", (keep, drop))
    db.run("UPDATE applications SET vacancy_id=? WHERE vacancy_id=?", (keep, drop))
    for col in ("description", "analysis", "answers", "key_skills", "industries", "employer_id", "city", "snippet",
                "apply_url", "hh_id", "fit_reason", "role_kind", "domain"):
        if d.get(col) and not k.get(col):
            db.run(f"UPDATE vacancies SET {col}=? WHERE id=?", (d[col], keep))
    order = ["new", "seen", "hidden", "saved", "applied"]
    st = max(k["state"], d["state"], key=lambda s: order.index(s) if s in order else 0)
    db.run("UPDATE vacancies SET state=? WHERE id=?", (st, keep))
    db.run("DELETE FROM vacancies WHERE id=?", (drop,))


def ensure_postings():
    """Старые записи без размещений: завести размещение из url и номер hh."""
    for v in db.q("SELECT id, url, source, title, company, hh_id, norm_title FROM vacancies WHERE id NOT IN (SELECT vacancy_id FROM postings)"):
        if v["url"]:
            try:
                add_posting(v["id"], v["url"], v["source"], v["title"], v["company"])
            except Exception:  # noqa: BLE001 — дубль ссылки у двух старых записей
                pass
        if not v["norm_title"]:
            db.run("UPDATE vacancies SET norm_title=? WHERE id=?", (norm_title(v["title"]), v["id"]))
        if not v["hh_id"] and hh_id(v["url"]):
            db.run("UPDATE vacancies SET hh_id=? WHERE id=?", (hh_id(v["url"]), v["id"]))


def app_for_vacancy(vid):
    """Отклик на вакансию: по vacancy_id или по любой из её ссылок."""
    a = db.one("SELECT * FROM applications WHERE vacancy_id=? ORDER BY (status!='ready') DESC, id DESC LIMIT 1", (vid,))
    if a:
        return a
    urls = [p["url"] for p in db.q("SELECT url FROM postings WHERE vacancy_id=?", (vid,))]
    for u in urls:
        a = db.one("SELECT * FROM applications WHERE link=? ORDER BY (status!='ready') DESC, id DESC LIMIT 1", (u,))
        if a:
            return a
    return None


def vacancy_for_url(url):
    """Вакансия по адресу страницы (в т.ч. страница формы отклика: /vacancy/123/apply, vacancyId=123)."""
    vid = find_vacancy(url)
    if vid:
        return vid
    nu = norm_url(url)
    for p in db.q("SELECT vacancy_id, url FROM postings WHERE ? LIKE url || '%' ORDER BY length(url) DESC LIMIT 1", (nu,)):
        return p["vacancy_id"]
    return None

"""hh.ru: структурированные данные вакансий, работодателей и выдачи со страниц сайта.

API для соискателей (api.hh.ru) закрыт, поэтому читаем публичные страницы. Каждая страница hh
содержит встроенное состояние приложения: <template id="HH-Lux-InitialState"> с JSON
(экранирован HTML-сущностями). Из него и берём поля. Порядок получения страницы:
обычный httpx GET -> при блокировке (403/429/капча/нет состояния) Playwright.
Капчу не обходим: если hh показал проверку и в браузере, возвращаем ошибку.

Без авторизации и куки пользователя. Не чаще ~1 запроса в секунду (общая очередь модуля).
"""
import asyncio
import html as _html
import json
import re
import threading
import time
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

BASE = "https://hh.ru"
TIMEOUT = 20.0
MIN_INTERVAL = 1.0  # секунд между запросами к hh
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}

EXPERIENCE_LABELS = {"noExperience": "Нет опыта", "between1And3": "1–3 года",
                     "between3And6": "3–6 лет", "moreThan6": "Более 6 лет"}
EMPLOYMENT = {"FULL": "Полная", "PART": "Частичная", "PROJECT": "Проект или разовое задание",
              "FLY_IN_FLY_OUT": "Вахта", "SIDE_JOB": "Подработка", "PROBATION": "Стажировка"}
WORK_FORMATS = {"ON_SITE": "На месте работодателя", "REMOTE": "Удалённо", "HYBRID": "Гибрид",
                "FIELD_WORK": "Разъездной"}
LEGACY_SCHEDULE = {"fullDay": "Полный день", "shift": "Сменный график", "flexible": "Гибкий график",
                   "remote": "Удалённая работа", "flyInFlyOut": "Вахтовый метод"}

# ---------------------------------------------------------------- ограничение частоты

_rl_lock = threading.Lock()  # threading, а не asyncio: модуль могут звать из разных event loop
_next_slot = 0.0


async def _throttle():
    """Резервирует слот: последовательные и параллельные вызовы идут не чаще MIN_INTERVAL."""
    global _next_slot
    with _rl_lock:
        now = time.monotonic()
        slot = max(now, _next_slot)
        _next_slot = slot + MIN_INTERVAL
    if slot > now:
        await asyncio.sleep(slot - now)


# ---------------------------------------------------------------- загрузка страниц

class Blocked(Exception):
    """hh показал проверку/капчу или отказал в доступе."""


_STATE_RE = re.compile(r'<template[^>]*id="HH-Lux-InitialState"[^>]*>(.*?)</template>', re.S)


def _state(page_html):
    m = _STATE_RE.search(page_html or "")
    if not m:
        return None
    raw = m.group(1)
    for s in (_html.unescape(raw), raw):
        try:
            return json.loads(s)
        except Exception:  # noqa: BLE001
            continue
    return None


def _looks_blocked(status, final_url, text):
    if status in (403, 429, 503):
        return True
    u = urlparse(str(final_url))
    host = (u.hostname or "").lower()
    if host and host != "hh.ru" and not host.endswith(".hh.ru"):
        return False  # вакансия-реклама увела на сайт работодателя — это не блокировка
    path = u.path.lower()
    if "captcha" in path or "/check" in path:
        return True
    if status == 200 and "HH-Lux-InitialState" not in (text or ""):
        return True  # не страница приложения hh (заглушка, проверка браузера)
    return False


async def _get_httpx(url):
    await _throttle()
    async with httpx.AsyncClient(headers=HEADERS, timeout=TIMEOUT, follow_redirects=True) as c:
        r = await c.get(url)
    return r.status_code, str(r.url), r.text


async def _get_playwright(url, ctx=None):
    await _throttle()
    if ctx is not None:
        return await _pw_page(ctx, url)
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            own = await browser.new_context(locale="ru-RU", user_agent=UA,
                                            viewport={"width": 1366, "height": 900})
            return await _pw_page(own, url)
        finally:
            await browser.close()


async def _pw_page(ctx, url):
    page = await ctx.new_page()
    try:
        resp = await page.goto(url, timeout=TIMEOUT * 1000, wait_until="domcontentloaded")
        status = resp.status if resp else 0
        text = ""
        try:
            text = await resp.text() if resp else ""  # исходный HTML сервера, до гидрации
        except Exception:  # noqa: BLE001
            pass
        if "HH-Lux-InitialState" not in text:
            await page.wait_for_timeout(1500)
            text = await page.content()
        return status, page.url, text
    finally:
        await page.close()


async def _fetch(url, ctx=None, with_final=False):
    """-> (html, status, via[, final_url]). via: 'httpx' | 'playwright'. Raises Blocked."""
    res = None
    try:
        status, final, text = await _get_httpx(url)
        if not _looks_blocked(status, final, text):
            res = (text, status, "httpx", final)
    except httpx.HTTPError:
        pass
    if res is None:
        status, final, text = await _get_playwright(url, ctx)
        if _looks_blocked(status, final, text):
            raise Blocked(f"hh.ru: доступ ограничен ({status}, {final})")
        res = (text, status, "playwright", final)
    return res if with_final else res[:3]


def _is_hh(url):
    host = (urlparse(str(url)).hostname or "").lower()
    return host == "hh.ru" or host.endswith(".hh.ru")


# ---------------------------------------------------------------- HTML -> текст

class _Text(HTMLParser):
    BLOCK = {"p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "tr",
             "table", "blockquote", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.lists = []  # стек: 'ul' | номер для 'ol'
        self.skip = 0

    def _nl(self, n=1):
        """Довести число переводов строки в конце вывода до n (в начале текста — не добавлять)."""
        tail = "".join(self.out[-6:]).rstrip(" ")
        if not "".join(self.out).strip():
            return
        have = len(tail) - len(tail.rstrip("\n"))
        if have < n:
            self.out.append("\n" * (n - have))

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "br":
            self.out.append("\n")
        elif tag in ("ul", "ol"):
            self._nl(1)
            self.lists.append("ul" if tag == "ul" else 0)
        elif tag == "li":
            self._nl(1)
            indent = "\x00" * max(0, len(self.lists) - 1)  # отступ вложенных списков, см. html_to_text
            if self.lists and self.lists[-1] != "ul":
                self.lists[-1] += 1
                self.out.append(f"{indent}{self.lists[-1]}. ")
            else:
                self.out.append(f"{indent}• ")
        elif tag in self.BLOCK:
            self._nl(2 if tag in ("p", "h1", "h2", "h3", "h4", "h5", "h6") else 1)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self._nl(2 if not self.lists else 1)
        elif tag == "li":
            self._nl(1)
        elif tag in self.BLOCK:
            self._nl(2 if tag in ("p", "h1", "h2", "h3", "h4", "h5", "h6") else 1)

    def handle_data(self, data):
        if not self.skip:
            self.out.append(re.sub(r"\s+", " ", data))


def html_to_text(s):
    """HTML описания hh -> plain text: абзацы через пустую строку, пункты списков с «• »."""
    if not s:
        return ""
    try:
        p = _Text()
        p.feed(s)
        p.close()
        text = "".join(p.out)
    except Exception:  # noqa: BLE001
        text = re.sub(r"<[^>]+>", " ", s)
        text = _html.unescape(text)
    text = text.replace("\xa0", " ").replace("​", "")
    lines = []
    for ln in text.split("\n"):
        ln = ln.strip(" \t")
        depth = len(ln) - len(ln.lstrip("\x00"))
        ln = "  " * depth + ln.lstrip("\x00").strip()
        if re.fullmatch(r"\s*(•|\d+\.)", ln):  # пустой пункт
            continue
        lines.append(ln)
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"(:)\n\n(\s*(?:•|\d+\. ))", r"\1\n\2", text)  # «Задачи:» + список — без пустой строки
    return text.strip()


# ---------------------------------------------------------------- утилиты полей

def _g(d, *path, default=None):
    """Безопасный доступ по пути: _g(d, 'a', 'b', 0, 'c')."""
    cur = d
    for k in path:
        try:
            cur = cur[k]
        except (KeyError, IndexError, TypeError):
            return default
        if cur is None:
            return default
    return cur


def _safe(fn, default):
    try:
        v = fn()
        return default if v is None else v
    except Exception:  # noqa: BLE001
        return default


def _flat(v, inner=None):
    """В выдаче списки бывают обёрнуты: [{'workFormatsElement': ['REMOTE']}] -> ['REMOTE']."""
    if v is None:
        return []
    if isinstance(v, list):
        out = []
        for x in v:
            if isinstance(x, dict):
                for kk, vv in x.items():
                    if inner is None or kk == inner:
                        out.extend(vv if isinstance(vv, list) else [vv])
            elif x is not None:
                out.append(x)
        return out
    return [v]


def _salary(comp):
    if not isinstance(comp, dict) or "noCompensation" in comp:
        return None
    frm, to = comp.get("from"), comp.get("to")
    if frm is None and to is None:
        return None
    return {"from": int(frm) if frm is not None else None,
            "to": int(to) if to is not None else None,
            "currency": comp.get("currencyCode") or comp.get("currency") or "",
            "gross": comp.get("gross") if isinstance(comp.get("gross"), bool) else None,
            "mode": comp.get("mode") or ""}  # MONTH | SHIFT | HOUR | FLY_IN_FLY_OUT ...


def _dict_text(state, key, ids, fallback):
    table = {x.get("id"): x.get("text") for x in (_g(state, "vacancyFieldsDictionary", key) or [])
             if isinstance(x, dict)}
    return [(table.get(i) or fallback.get(i) or str(i)).replace("\xa0", " ") for i in ids]


def vacancy_id_from_url(url):
    """ID вакансии hh из ссылки: hh.ru/vacancy/123, spb.hh.ru/vacancy/123, ...?vacancyId=123.
    В ссылках других сайтов число не трогаем."""
    if not url:
        return None
    s = str(url).strip()
    if re.fullmatch(r"\d{5,}", s):
        return s
    try:
        u = urlparse(s if "//" in s else "https://" + s)
    except Exception:  # noqa: BLE001
        return None
    host = (u.hostname or "").lower()
    if not (host == "hh.ru" or host.endswith(".hh.ru") or host in ("headhunter.ru", "hh.kz", "hh.uz")
            or host.endswith(".hh.kz") or host.endswith(".hh.uz")):
        return None
    m = re.search(r"/vacancy/(\d+)", u.path)
    if m:
        return m.group(1)
    q = parse_qs(u.query)
    for k in ("vacancyId", "vacancy_id", "vacancy"):
        v = (q.get(k) or [""])[0]
        if v.isdigit():
            return v
    return None


# ---------------------------------------------------------------- вакансия

def _empty_vacancy(vid):
    return {"id": str(vid), "url": f"{BASE}/vacancy/{vid}", "title": "", "description": "",
            "key_skills": [], "experience": "", "experience_label": "", "salary": None,
            "schedule": "", "employment": "", "work_format": [], "area": "", "address": "",
            "employer": {"id": "", "name": "", "url": "", "site_url": "", "industries": [],
                         "it_accredited": None, "trusted": None},
            "published_at": "", "archived": False, "apply_alternate_url": "",
            "response_letter_required": None, "has_test": None,
            "via": "", "error": ""}


def _ld_json(page_html):
    for m in re.finditer(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', page_html or "", re.S):
        try:
            d = json.loads(m.group(1))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(d, dict) and d.get("@type") == "JobPosting":
            return d
    return {}


def _parse_vacancy(vid, state, page_html):
    out = _empty_vacancy(vid)
    vf = _g(state, "vacancyView", "vacancyFull") or {}
    v = vf.get("vacancy") or {}
    short = _g(state, "applicantVacancyResponseStatuses", str(vid)) or {}
    sv = short.get("shortVacancy") or {}
    comp = v.get("company") or sv.get("company") or {}
    ld = _ld_json(page_html) if not v else {}

    out["title"] = _safe(lambda: v.get("name") or sv.get("name") or ld.get("title") or "", "")
    out["description"] = _safe(lambda: html_to_text(v.get("description") or ld.get("description") or ""), "")
    out["key_skills"] = _safe(lambda: [s if isinstance(s, str) else (s.get("name") or "")
                                       for s in (v.get("keySkills") or [])], [])
    out["experience"] = _safe(lambda: v.get("workExperience") or sv.get("workExperience") or "", "")
    out["experience_label"] = _safe(lambda: _g(state, "vacancyView", "translations", "workExperience")
                                    or EXPERIENCE_LABELS.get(out["experience"], ""), "")
    out["salary"] = _safe(lambda: _salary(v.get("compensation") or sv.get("compensation")), None)

    def schedule():
        days = _dict_text(state, "workScheduleByDays", v.get("workScheduleByDays") or [], {})
        hours = [h.replace("HOURS_", "") for h in (v.get("workingHours") or [])]
        parts = [", ".join(days)] if days else []
        if hours:
            parts.append(", ".join(hours) + " ч")
        if not parts and sv.get("workSchedule"):
            parts.append(LEGACY_SCHEDULE.get(sv["workSchedule"], sv["workSchedule"]))
        return " · ".join(parts)
    out["schedule"] = _safe(schedule, "")
    out["employment"] = _safe(lambda: _dict_text(state, "employmentForm",
                                                 [v.get("employmentForm") or sv.get("employmentForm")],
                                                 EMPLOYMENT)[0] if (v.get("employmentForm") or sv.get("employmentForm")) else "", "")
    out["work_format"] = _safe(lambda: _dict_text(state, "workFormats", v.get("workFormats") or sv.get("workFormats") or [],
                                                  WORK_FORMATS), [])
    out["area"] = _safe(lambda: _g(v, "area", "name") or _g(sv, "area", "name")
                        or _g(ld, "jobLocation", "address", "addressLocality") or "", "")
    out["address"] = _safe(lambda: _g(v, "address", "displayName") or "", "")

    emp = out["employer"]
    emp["id"] = _safe(lambda: str(comp.get("id") or ""), "")
    emp["name"] = _safe(lambda: comp.get("visibleName") or comp.get("name")
                        or _g(ld, "hiringOrganization", "name") or "", "")
    emp["url"] = f"{BASE}/employer/{emp['id']}" if emp["id"] else ""
    emp["site_url"] = _safe(lambda: comp.get("companySiteUrl") or "", "")
    emp["it_accredited"] = _safe(lambda: comp.get("accreditedITEmployer")
                                 if isinstance(comp.get("accreditedITEmployer"), bool) else None, None)
    emp["trusted"] = _safe(lambda: comp.get("trusted") if isinstance(comp.get("trusted"), bool) else None, None)

    out["published_at"] = _safe(lambda: v.get("publicationTimeIso") or sv.get("publicationTimeIso")
                                or ld.get("datePosted") or "", "")
    out["archived"] = _safe(lambda: bool(_g(v, "status", "archived") or _g(sv, "status", "archived")), False)

    def alt_url():
        # «Рекламные» вакансии (HH_ADVERTISING): отклик только на сайте работодателя, ссылка в companyUrl
        for src in (sv, v):
            for k in ("companyUrl", "advertisingCompanyUrl", "responseUrl", "vacancyResponseUrl"):
                u = src.get(k)
                if isinstance(u, str) and u.startswith("http"):
                    return u
        return ""
    out["apply_alternate_url"] = _safe(alt_url, "")
    out["response_letter_required"] = _safe(
        lambda: sv["responseLetterRequired"] if isinstance(sv.get("responseLetterRequired"), bool) else None, None)

    def has_test():
        t = short.get("test")
        if isinstance(t, dict) and isinstance(t.get("hasTests"), bool):
            return t["hasTests"]
        if isinstance(sv.get("userTestPresent"), bool):
            return sv["userTestPresent"]
        return None
    out["has_test"] = _safe(has_test, None)
    return out


async def fetch_vacancy(vacancy_id, ctx=None, *, with_employer=True):
    """Вакансия hh.ru со всеми полями. ctx — опциональный playwright BrowserContext для fallback.
    with_employer: дочитать страницу работодателя ради отраслей (+1 запрос). Вызывающий может
    кэшировать работодателей сам и звать с with_employer=False, подставляя industries из кэша."""
    vid = vacancy_id_from_url(vacancy_id) or str(vacancy_id).strip()
    out = _empty_vacancy(vid)
    try:
        page_html, status, via, final = await _fetch(f"{BASE}/vacancy/{vid}", ctx, with_final=True)
    except Blocked as e:
        out["error"] = str(e)
        return out
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    if status == 404:
        out.update(via=via, error="not_found")
        return out
    if f"/vacancy/{vid}" not in urlparse(final).path:
        # Рекламная вакансия с мгновенным редиректом: hh сразу уводит на лендинг/сайт работодателя.
        # Описания на hh нет; ссылку отдаём как apply_alternate_url (название — из выдачи, если нужно).
        out.update(via=via, error="redirect", apply_alternate_url=final)
        return out
    state = _state(page_html) or {}
    try:
        out = _parse_vacancy(vid, state, page_html)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"parse: {e}"
    out["via"] = via
    if with_employer and out["employer"]["id"]:
        e = await fetch_employer(out["employer"]["id"], ctx)
        if not e.get("error"):
            emp = out["employer"]
            emp["industries"] = e["industries"]
            emp["site_url"] = emp["site_url"] or e["site_url"]
            if emp["it_accredited"] is None:
                emp["it_accredited"] = e["it_accredited"]
            if emp["trusted"] is None:
                emp["trusted"] = e["trusted"]
    return out


# ---------------------------------------------------------------- работодатель

async def fetch_employer(employer_id, ctx=None):
    eid = str(employer_id).strip()
    out = {"id": eid, "url": f"{BASE}/employer/{eid}", "name": "", "site_url": "", "industries": [],
           "it_accredited": None, "trusted": None, "area": "", "size": "", "description": "",
           "open_vacancies": None, "rating": None, "via": "", "error": ""}
    try:
        page_html, status, via = await _fetch(out["url"], ctx)
    except Blocked as e:
        out["error"] = str(e)
        return out
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    out["via"] = via
    if status == 404:
        out["error"] = "not_found"
        return out
    st = _state(page_html) or {}
    info = st.get("employerInfo") or {}
    schema = st.get("employerOrganizationSchema") or {}
    out["name"] = _safe(lambda: info.get("name") or schema.get("name") or "", "")
    out["site_url"] = _safe(lambda: _g(info, "site", "href") or schema.get("siteUrl") or "", "")
    out["industries"] = _safe(lambda: [x.get("trl") for x in (info.get("industries") or [])
                                       if isinstance(x, dict) and x.get("trl")], [])
    out["it_accredited"] = _safe(lambda: info.get("accreditedITEmployer")
                                 if isinstance(info.get("accreditedITEmployer"), bool) else None, None)
    out["trusted"] = _safe(lambda: info.get("isTrusted") if isinstance(info.get("isTrusted"), bool) else None, None)
    out["area"] = _safe(lambda: info.get("address") or "", "")
    out["size"] = _safe(lambda: info.get("sizeCategory") or "", "")
    out["description"] = _safe(lambda: _short(html_to_text(info.get("description") or ""), 1500), "")
    out["open_vacancies"] = _safe(lambda: int(st["activeEmployerVacancyCount"])
                                  if st.get("activeEmployerVacancyCount") is not None else None, None)
    out["rating"] = _safe(lambda: float(_g(schema, "aggregateRating", "ratingValue"))
                          if _g(schema, "aggregateRating", "ratingValue") else None, None)
    if not st:
        out["error"] = "no_state"
    return out


def _short(text, n):
    if len(text) <= n:
        return text
    cut = text[:n]
    pos = max(cut.rfind("\n"), cut.rfind(". "))
    return (cut[:pos + 1] if pos > n * 0.6 else cut).rstrip() + "…"


# ---------------------------------------------------------------- выдача

def search_url(text, area=1, experience=None, page=0, employer_name_only=False):
    params = {"text": text}
    if employer_name_only:
        params["search_field"] = "company_name"
    params["area"] = area
    if experience:
        params["experience"] = experience
    params.update(order_by="publication_time", search_period=30, items_on_page=100, page=page)
    return f"{BASE}/search/vacancy?{urlencode(params)}"


def _serp_item(it):
    comp = it.get("company") or {}
    vid = str(it.get("vacancyId") or "")
    snippet = ""
    sn = it.get("snippet")
    if isinstance(sn, dict):  # на десктопной выдаче hh сейчас пусто, оставлено на случай возврата
        snippet = "\n".join(html_to_text(sn.get(k) or "") for k in ("requirement", "responsibility")
                            if sn.get(k)).strip()
    pub = it.get("publicationTime")
    return {
        "id": vid,
        "url": f"{BASE}/vacancy/{vid}",
        "title": _safe(lambda: it.get("name") or "", ""),
        "company": _safe(lambda: comp.get("visibleName") or comp.get("name") or "", ""),
        "employer_id": _safe(lambda: str(comp.get("id") or ""), ""),
        "salary": _safe(lambda: _salary(it.get("compensation")), None),
        "experience": _safe(lambda: it.get("workExperience") or "", ""),
        "area": _safe(lambda: _g(it, "area", "name") or "", ""),
        "snippet": snippet,
        "published_at": _safe(lambda: (pub.get("$") if isinstance(pub, dict) else pub) or "", ""),
        # бонус: то, что уже есть в выдаче
        "address": _safe(lambda: _g(it, "address", "displayName") or "", ""),
        "work_format": _safe(lambda: [WORK_FORMATS.get(x, x) for x in _flat(it.get("workFormats"))], []),
        "response_letter_required": _safe(lambda: it.get("@responseLetterRequired")
                                          if isinstance(it.get("@responseLetterRequired"), bool) else None, None),
        "has_test": _safe(lambda: it.get("userTestPresent") if isinstance(it.get("userTestPresent"), bool) else None, None),
        "it_accredited": _safe(lambda: comp.get("accreditedITEmployer")
                               if isinstance(comp.get("accreditedITEmployer"), bool) else None, None),
        "trusted": _safe(lambda: comp.get("@trusted") if isinstance(comp.get("@trusted"), bool) else None, None),
        "site_url": _safe(lambda: comp.get("companySiteUrl") or "", ""),
        "tags": _safe(lambda: [t.get("text") for t in (it.get("tags") or []) if t.get("text")], []),
        # рекламные вакансии: отклик на сайте работодателя (иногда страница hh сразу редиректит туда)
        "apply_alternate_url": _safe(lambda: it.get("companyUrl") or it.get("immediateRedirectUrl") or "", ""),
        "is_adv": bool(it.get("@isAdv")),
    }


def _serp_dom(page_html):
    """Запасной разбор выдачи по HTML (если встроенного JSON нет)."""
    out = []
    parts = re.split(r'data-qa="vacancy-serp__vacancy(?:\s[^"]*)?"', page_html or "")[1:]
    for chunk in parts:
        m = re.search(r'<a[^>]*data-qa="serp-item__title"[^>]*href="([^"]+)"|<a[^>]*href="([^"]+)"[^>]*data-qa="serp-item__title"', chunk)
        if not m:
            continue
        href = _html.unescape(m.group(1) or m.group(2))
        vid = vacancy_id_from_url(href if href.startswith("http") else BASE + href)
        if not vid:
            continue
        t = re.search(r'data-qa="serp-item__title-text"[^>]*>(.*?)</', chunk, re.S)
        e = re.search(r'data-qa="vacancy-serp__vacancy-employer-text"[^>]*>(.*?)</span>', chunk, re.S)
        a = re.search(r'data-qa="vacancy-serp__vacancy-address"[^>]*>(.*?)</', chunk, re.S)
        x = re.search(r'data-qa="vacancy-serp__vacancy-work-experience-(\w+)"', chunk)
        clean = lambda s: re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()  # noqa: E731
        out.append({"id": vid, "url": f"{BASE}/vacancy/{vid}", "title": clean(t.group(1)) if t else "",
                    "company": clean(e.group(1)) if e else "", "employer_id": "", "salary": None,
                    "experience": x.group(1) if x else "", "area": clean(a.group(1)) if a else "",
                    "snippet": "", "published_at": ""})
    return out


async def search(text, area=1, experience=None, page=0, employer_name_only=False, ctx=None,
                 include_ads=False):
    """Выдача hh.ru (как crawler.crawl_hh: свежие сначала, за 30 дней, до 100 на страницу).
    include_ads: оставить рекламные вставки (@isAdv), они часто не по запросу."""
    url = search_url(text, area, experience, page, employer_name_only)
    page_html, status, via = await _fetch(url, ctx)
    st = _state(page_html) or {}
    items = _g(st, "vacancySearchResult", "vacancies")
    if isinstance(items, list):
        res = []
        for it in items:
            try:
                r = _serp_item(it)
            except Exception:  # noqa: BLE001
                continue
            if r["id"] and (include_ads or not r["is_adv"]):
                r["via"] = via
                res.append(r)
    else:
        res = [{**r, "via": via + "/dom"} for r in _serp_dom(page_html)]
    seen, uniq = set(), []
    for r in res:
        if r["id"] not in seen:
            seen.add(r["id"])
            uniq.append(r)
    return uniq

"""Бот: обходит hh.ru и карьерные сайты компаний, отбирает свежие вакансии под профиль."""
import asyncio
import json
import re
from pathlib import Path
from urllib.parse import quote, urljoin

from playwright.async_api import async_playwright

from . import connectors, db, fit, hh, jobs
from .brands import brand

SOURCES = Path(__file__).with_name("sources.json")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0 Safari/537.36")

# Ссылки на вакансии + заголовок из карточки
EXTRACT_JS = r"""
(pattern) => {
  const re = new RegExp(pattern, 'i');
  const BTN = /^(откликнуться|подробнее|узнать больше|смотреть|перейти|apply|more|details)$/i;
  const out = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.href.split('#')[0];
    if (!re.test(href) || seen.has(href)) continue;
    // самый длинный «заголовочный» элемент внутри карточки (город тоже бывает в [class*=name])
    let pick = null, best = '';
    for (const el of a.querySelectorAll('h1,h2,h3,h4,h5,[class*="title" i],[class*="name" i],[class*="heading" i]')) {
      const tx = (el.innerText || '').trim();
      if (tx.length > best.length && tx.length < 160) { best = tx; pick = el; }
    }
    let title = (pick ? best : a.innerText || a.getAttribute('title') || '').trim().replace(/\s+/g, ' ');
    let meta = (a.innerText || '').trim().replace(/\s+/g, ' ');
    if (!pick) {
      const card = a.closest('li,article,[class*="card" i],[class*="item" i]');
      if (card && card !== a) meta = card.innerText.trim().replace(/\s+/g, ' ');
    }
    if (title.length < 4 || BTN.test(title)) {  // кнопка или пустая обёртка: ищем заголовок выше по дереву
      let el = a.parentElement;
      for (let i = 0; el && i < 6; i++, el = el.parentElement) {
        const tx = [...el.querySelectorAll('h1,h2,h3,h4,h5,[class*="title" i],[class*="name" i],[class*="heading" i]')]
          .map(h => (h.innerText || '').trim()).find(s => s.length > 4 && s.length < 160 && !BTN.test(s) && !/^(г\.|\d)/.test(s));
        if (tx) { title = tx.replace(/\s+/g, ' '); meta = el.innerText.trim().replace(/\s+/g, ' '); break; }
      }
    }
    title = title.replace(/\s*\(opens in a new tab\).*$/i, '');
    if (title.length < 4 || BTN.test(title) || /^(все вакансии|вакансии)$/i.test(title)) continue;
    seen.add(href);
    out.push({url: href, title: title.slice(0, 200), meta: meta.slice(0, 400)});
  }
  return out;
}
"""

HH_JS = r"""
() => [...document.querySelectorAll('[data-qa="vacancy-serp__vacancy"], [data-qa^="vacancy-serp__vacancy "]')].map(card => {
  const t = card.querySelector('[data-qa="serp-item__title"]');
  const e = card.querySelector('[data-qa="vacancy-serp__vacancy-employer"], [data-qa="vacancy-serp__vacancy-employer-text"]');
  const addr = card.querySelector('[data-qa="vacancy-serp__vacancy-address"]');
  const exp = card.querySelector('[data-qa^="vacancy-serp__vacancy-work-experience"]');
  const pay = card.querySelector('[class*="compensation"]');
  return t ? {url: t.href.split('?')[0], title: t.innerText.trim(), company: e ? e.innerText.trim().replace(/\s+/g,' ') : '',
             meta: [exp && exp.innerText, pay && pay.innerText, addr && addr.innerText].filter(Boolean).join(' · ')} : null;
}).filter(Boolean)
"""


def load_sources():
    config = json.loads(SOURCES.read_text(encoding="utf-8"))
    config.setdefault("connectors", json.loads(
        Path(connectors.__file__).with_name("catalog.json").read_text(encoding="utf-8")))
    return config


def source_health():
    """Last observed result for each configured career feed and browser fallback."""
    config = load_sources()
    sources = {c["name"]: c for c in config.get("companies", [])}
    sources.update({c["name"]: c for c in config.get("connectors", [])})
    if config.get("hh", {}).get("enabled"):
        sources["hh.ru"] = {"type": "hh"}
    return [{"name": name, "type": c.get("type", "browser"),
             "enabled": c.get("enabled", True),
             **(db.kv_get("source_health:" + name) or {"status": "not_run"})}
            for name, c in sources.items()]


def _health(name, **result):
    db.kv_set("source_health:" + name, {"checked_at": db.now(), **result})


def _candidate(item, kw):
    title = item.get("title", "")
    meta = " · ".join(str(x) for x in (item.get("department"), item.get("city"),
                      item.get("raw_experience"), "удалённо" if item.get("remote") else "") if x)
    if not any(_has(title.lower(), w) for w in kw["include"]):
        return None
    if fit.rule_check(title, item.get("company", ""), meta):
        return None
    return {**item, "meta": meta, "experience": item.get("raw_experience", ""),
            "ext_id": item.get("external_id", ""), "watch": 1, "score": 15,
            "snippet": item.get("department", "")}


async def crawl_connector(source, client, kw, sem, log):
    """Read a structured feed and fetch text only for eligible roles."""
    async with sem:
        try:
            items = await connectors.fetch(source, client)
            accepted, detail_errors = [], []
            for item in items:
                candidate = _candidate(item, kw)
                if candidate is None:
                    continue
                if not candidate.get("description"):
                    try:
                        candidate["description"] = await connectors.fetch_detail(source, item, client)
                    except Exception as exc:
                        detail_errors.append(str(exc).splitlines()[0][:160])
                candidate["source"] = source["name"]
                accepted.append(candidate)
            status = "warning" if not items or detail_errors else "ok"
            _health(source["name"], status=status, fetched=len(items), accepted=len(accepted),
                    detail_errors=len(detail_errors), error=detail_errors[0] if detail_errors else
                    ("Источник вернул пустой список" if not items else ""))
            log.append(f"{source['name']}: API {len(items)}, после правил {len(accepted)}")
            return accepted
        except Exception as exc:
            error = str(exc).splitlines()[0][:200]
            _health(source["name"], status="error", error=error, fetched=0, accepted=0)
            log.append(f"{source['name']}: ошибка API {error}")
            return []


def _has(text, word):
    w = word.lower()
    if len(w) <= 3:  # короткие токены (ai, ии, pm, qa) — только целым словом
        return re.search(rf"(?<![a-zа-яё]){re.escape(w)}(?![a-zа-яё])", text) is not None
    return w in text


def score(title, meta, kw):
    t = title.lower()
    m = (meta or "").lower()
    if any(_has(t, w) for w in kw["exclude"]):
        return -1
    if not any(_has(t, w) for w in kw["include"]):
        return -1
    if re.search(r"([3-9] ?[–-] ?\d+ ?(лет|года)|более 6|от 3 (до 6 )?(лет|года)|от 5|от 6|3\+ ?(лет|years)|5\+ ?(лет|years)|[3-9]\+ years)", t + " " + m):
        return -1
    s = 10 + sum(5 for w in kw["boost"] if _has(t, w))
    if re.search(r"без опыта|не требуется|1[–-]3 ?год|стаж", m):
        s += 5
    return s


META_TAIL = re.compile(r"\s+(Полная|Частичная|Проектная|Стажировка|Удал[её]нн|Гибрид|Офис|Москва|Санкт-Петербург|Без опыта|От \d|Нет опыта)\b.*$")


def clean_title(title):
    t = META_TAIL.sub("", title).strip()
    return t if len(t) >= 6 else title


def norm_url(url):
    return jobs.norm_url(url)


def save(found, log):
    """Вакансии из всех источников → одна запись на вакансию, ссылки — размещениями. Возвращает id новых."""
    new_ids = []
    for v in found:
        try:
            vid, created = jobs.upsert(v)
        except Exception as e:  # noqa: BLE001
            log.append(f"сохранение: {str(e)[:100]}")
            continue
        if created:
            new_ids.append(vid)
    mark_applied()
    return new_ids


def fill_brands():
    """Проставить название компании старым записям (и пересчитать после правок в brands.py)."""
    for v in db.q("SELECT id, company, brand FROM vacancies"):
        b = brand(v["company"])
        if b != v["brand"]:
            db.run("UPDATE vacancies SET brand=? WHERE id=?", (b, v["id"]))


def mark_applied():
    """Вакансии, на которые уже есть отклик (по любой из её ссылок), не показываем как новые."""
    links = {jobs.norm_url(a["link"]): a for a in db.q("SELECT id, link, status, vacancy_id FROM applications WHERE link!=''")}
    hh_ids = {jobs.hh_id(l): a for l, a in links.items() if jobs.hh_id(l)}
    for p in db.q("SELECT p.vacancy_id, p.url, v.state FROM postings p JOIN vacancies v ON v.id=p.vacancy_id WHERE v.state IN ('new','saved','seen')"):
        a = links.get(p["url"]) or hh_ids.get(jobs.hh_id(p["url"]) or "-")
        if not a:
            continue
        if not a["vacancy_id"]:
            db.run("UPDATE applications SET vacancy_id=? WHERE id=?", (p["vacancy_id"], a["id"]))
        if a["status"] not in ("ready", "skipped"):
            db.run("UPDATE vacancies SET state='applied' WHERE id=?", (p["vacancy_id"],))


async def crawl_company(ctx, comp, kw, sem, log):
    urls = [comp["url"]] + comp.get("extra", [])
    res, errors, fetched = [], [], 0
    for u in urls:
        async with sem:
            page = await ctx.new_page()
            try:
                await page.goto(u, timeout=40000, wait_until="domcontentloaded")
                await page.wait_for_timeout(4000)
                # подгрузить ленивые списки
                for _ in range(3):
                    await page.mouse.wheel(0, 4000)
                    await page.wait_for_timeout(700)
                items = await page.evaluate(EXTRACT_JS, comp["pattern"])
            except Exception as e:  # noqa: BLE001
                errors.append(str(e).splitlines()[0][:120])
                log.append(f"{comp['name']}: ошибка {errors[-1]}")
                items = []
            finally:
                await page.close()
        fetched += len(items)
        for it in items:
            it["title"] = clean_title(it["title"])
            s = score(it["title"], it["meta"], kw)
            if s >= 0:
                res.append({**it, "source": comp["name"], "company": comp["name"], "score": s + 5, "watch": 1})
    _health(comp["name"], status="warning" if errors or not fetched else "ok", fetched=fetched,
            accepted=len(res), error=errors[0] if errors else ("Источник вернул пустой список" if not fetched else ""))
    log.append(f"{comp['name']}: подходящих {len(res)}")
    return res


EXP_LABEL = {"noExperience": "без опыта", "between1And3": "1–3 года", "between3And6": "3–6 лет", "moreThan6": "от 6 лет"}


def _salary_text(sal):
    if not sal:
        return ""
    a, b = sal.get("from"), sal.get("to")
    rng = f"{a:,}–{b:,}" if a and b else f"от {a:,}" if a else f"до {b:,}" if b else ""
    return (rng.replace(",", " ") + " ₽") if rng else ""


async def crawl_hh(ctx, cfg, kw, watch, sem, log):
    """Выдача hh через встроенный JSON страниц (app/hh.py): без браузера, с id работодателя и IT-аккредитацией."""
    res = []

    async def one(qtext, exp, area, pg, employer=False):
        try:
            async with sem:
                items = await hh.search(qtext, area=area, experience=exp, page=pg, employer_name_only=employer)
        except Exception as e:  # noqa: BLE001
            log.append(f"hh «{qtext}»: ошибка {str(e).splitlines()[0][:100]}")
            return
        for it in items:
            meta = " · ".join(x for x in [EXP_LABEL.get(it.get("experience"), ""), _salary_text(it.get("salary")),
                                          ", ".join(it.get("work_format") or []), it.get("area", "")] if x)
            s = score(it["title"], meta, kw)
            if s < 0:
                continue
            w = int(employer or any(x.lower() in it["company"].lower() for x in watch))
            sal = it.get("salary") or {}
            res.append({"url": it["url"], "title": it["title"], "company": it["company"], "meta": meta, "source": "hh.ru",
                        "score": s + (8 if w else 0), "watch": w, "hh_id": it["id"], "city": it.get("area", ""),
                        "experience": it.get("experience", ""), "employer_id": it.get("employer_id", ""),
                        "it_accredited": it.get("it_accredited"), "salary_from": sal.get("from"), "salary_to": sal.get("to"),
                        "alt_url": it.get("apply_alternate_url", "")})

    jobs_ = [one(qt, exp, area, pg) for qt in cfg["queries"] for exp in cfg["experience"]
             for area in cfg["area"] for pg in range(cfg.get("pages", 1))]
    jobs_ += [one(name, exp, area, 0, employer=True) for name in cfg.get("employers", [])
              for exp in cfg["experience"] for area in cfg["area"]]
    await asyncio.gather(*jobs_)
    uniq = {}
    for r in res:
        uniq.setdefault(r["hh_id"], r)
    log.append(f"hh.ru: подходящих {len(uniq)}")
    return list(uniq.values())


async def crawl(only=None):
    """Career feeds first; browser-only sites and hh are supplementary sources."""
    src = load_sources()
    kw, log, found = src["keywords"], [], []
    run_id = db.run("INSERT INTO runs(started_at) VALUES(?)", (db.now(),))
    new_ids = []
    try:
        configured = {c["name"] for c in src.get("connectors", [])}
        feeds = [c for c in src.get("connectors", []) if c.get("enabled", True)
                 and (not only or c["name"] in only)]
        async with connectors.public_client() as client:
            sem = asyncio.Semaphore(4)
            for result in await asyncio.gather(*(crawl_connector(c, client, kw, sem, log) for c in feeds)):
                found.extend(result)
        # Persist company URLs before hh so company listings become canonical.
        new_ids.extend(save(found, log))
        browser_sources = [c for c in src.get("companies", []) if c["name"] not in configured
                           and c.get("enabled", True) and (not only or c["name"] in only)]
        supplemental = []
        if browser_sources:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch()
                try:
                    ctx = await browser.new_context(locale="ru-RU", user_agent=UA,
                                                    viewport={"width": 1366, "height": 900})
                    sem = asyncio.Semaphore(4)
                    results = await asyncio.gather(*(crawl_company(ctx, c, kw, sem, log)
                                                     for c in browser_sources), return_exceptions=True)
                    for source, result in zip(browser_sources, results):
                        if isinstance(result, Exception):
                            _health(source["name"], status="error", error=str(result)[:200])
                            log.append(f"{source['name']}: {str(result)[:200]}")
                        else:
                            supplemental.extend(result)
                finally:
                    await browser.close()
        if src.get("hh", {}).get("enabled") and (not only or "hh.ru" in only):
            before = len(log)
            result = await crawl_hh(None, src["hh"], kw, src.get("watchlist_hh", []), asyncio.Semaphore(3), log)
            supplemental.extend(result)
            errors = [line for line in log[before:] if "ошибка" in line]
            _health("hh.ru", status="warning" if errors or not result else "ok", fetched=len(result),
                    accepted=len(result), error=errors[0] if errors else "")
        new_ids.extend(save(supplemental, log))
        found.extend(supplemental)
        cut = fit.apply_rules(new_ids)
        from . import enrich
        # Text-based scoring: no title-only recommendation can enter the fit bucket.
        er = await enrich.run(ids=new_ids, limit=80, rescore=False)
        sc = await asyncio.to_thread(fit.score, new_ids, True)
        log.append(f"Отбор: правилами {cut}, дочитано {er.get('enriched', 0)}, оценено {sc['scored']}")
        log.extend(f"Оценка: {error}" for error in sc.get("errors", []))
        return {"found": len(found), "new": len(new_ids), "log": log}
    except Exception as exc:
        log.append(f"Сбой обхода: {str(exc)[:200]}")
        raise
    finally:
        db.run("UPDATE runs SET finished_at=?, found=?, new=?, log=? WHERE id=?",
               (db.now(), len(found), len(new_ids), "\n".join(log), run_id))


DESC_JS = r"""
() => {
  // основной блок описания: самый «текстовый» из кандидатов, без меню, подвала и форм
  const sel = '[data-qa="vacancy-description"], [class*="vacancy-description" i], [class*="description" i], article, main, [class*="vacancy" i], [class*="content" i]';
  let best = null, bestLen = 0;
  for (const el of document.querySelectorAll(sel)) {
    if (el.closest('header, footer, nav, form')) continue;
    const t = (el.innerText || '').trim();
    const len = t.length;
    if (len > 300 && len < 40000 && (len > bestLen * 1.0) && (!best || !el.contains(best) || len < bestLen * 1.6)) { best = el; bestLen = len; }
  }
  const hh = document.querySelector('[data-qa="vacancy-description"]');
  if (hh) { best = hh; }
  const el = best || document.body;
  // страница одноразовая: прячем служебное прямо в ней, чтобы innerText сохранил переносы строк
  el.querySelectorAll('script, style, nav, footer, header, form, button, svg, iframe, [class*="breadcrumb" i]').forEach(n => { n.style.display = 'none'; });
  const h1 = document.querySelector('h1');
  const text = (el.innerText || '').split('\n').map(s => s.replace(/\s+/g, ' ').trim()).filter((s, i, a) => s || (a[i - 1] && a[i - 1].trim()))
    .join('\n').replace(/\n{3,}/g, '\n\n').trim();
  return { title: h1 ? h1.innerText.trim() : document.title, text };
}
"""


async def fetch_vacancy(url, limit=15000):
    """Заголовок и текст вакансии — для карточки в дашборде и для адаптации резюме."""
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        ctx = await browser.new_context(locale="ru-RU", user_agent=UA, ignore_https_errors=True)
        page = await ctx.new_page()
        try:
            await page.goto(url, timeout=45000, wait_until="domcontentloaded")
            await page.wait_for_timeout(3500)
            d = await page.evaluate(DESC_JS)
        finally:
            await browser.close()
    d["text"] = d["text"][:limit]
    return d


async def fetch_text(url, limit=12000):
    return (await fetch_vacancy(url, limit))["text"]


if __name__ == "__main__":
    import sys
    db.init()
    print(json.dumps(asyncio.run(crawl(sys.argv[1:] or None)), ensure_ascii=False, indent=1))

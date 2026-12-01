"""Дочитать вакансию: текст, навыки, зарплату, отрасль работодателя — и переоценить по тексту.

Дорого (сеть + модель), поэтому только для того, что прошло первичную оценку по названию (fit/maybe).
"""
import asyncio
import json
from datetime import datetime, timedelta

from . import crawler, db, fit, hh, jobs


async def employer(eid):
    """Работодатель hh из кэша (отрасли, сайт, IT-аккредитация); раз в 30 дней обновляем."""
    if not eid:
        return None
    e = db.one("SELECT * FROM employers WHERE id=?", (eid,))
    fresh = (datetime.now() - timedelta(days=30)).isoformat()
    if e and e["fetched_at"] and e["fetched_at"] > fresh:
        return e
    try:
        d = await hh.fetch_employer(eid)
    except Exception:  # noqa: BLE001
        return e
    if not d or d.get("error"):
        return e
    db.run("""INSERT INTO employers(id,name,site_url,industries,it_accredited,fetched_at) VALUES(?,?,?,?,?,?)
              ON CONFLICT(id) DO UPDATE SET name=excluded.name, site_url=excluded.site_url, industries=excluded.industries,
              it_accredited=COALESCE(excluded.it_accredited, employers.it_accredited), fetched_at=excluded.fetched_at""",
           (eid, d.get("name", ""), d.get("site_url", ""), ", ".join(d.get("industries") or []),
            None if d.get("it_accredited") is None else int(bool(d["it_accredited"])), db.now()))
    return db.one("SELECT * FROM employers WHERE id=?", (eid,))


async def one(v):
    """Текст и данные одной вакансии. True — что-то дочитали."""
    got = False
    if v.get("hh_id"):
        try:
            d = await hh.fetch_vacancy(v["hh_id"], with_employer=False)
        except Exception:  # noqa: BLE001
            d = None
        if d and not d.get("error"):
            sal = d.get("salary") or {}
            emp = d.get("employer") or {}
            db.run("""UPDATE vacancies SET description=CASE WHEN description='' OR description IS NULL THEN ? ELSE description END,
                      key_skills=?, salary_from=COALESCE(salary_from, ?), salary_to=COALESCE(salary_to, ?),
                      experience=CASE WHEN experience='' THEN ? ELSE experience END,
                      employer_id=CASE WHEN employer_id='' THEN ? ELSE employer_id END,
                      city=CASE WHEN city='' THEN ? ELSE city END WHERE id=?""",
                   (d.get("description", "")[:15000], json.dumps(d.get("key_skills") or [], ensure_ascii=False),
                    sal.get("from"), sal.get("to"), d.get("experience", ""), emp.get("id", ""), d.get("area", ""), v["id"]))
            if d.get("archived"):
                db.run("UPDATE vacancies SET state='archived' WHERE id=? AND state='new'", (v["id"],))
            got = True
        elif d and d.get("error") == "redirect" and d.get("apply_alternate_url"):
            jobs.add_posting(v["id"], d["apply_alternate_url"], "сайт компании (из hh)", v["title"], v["company"])
            got = True
        eid = (d or {}).get("employer", {}).get("id") or v.get("employer_id")
        e = await employer(eid)
        if e and e["industries"]:
            db.run("UPDATE vacancies SET industries=? WHERE id=?", (e["industries"], v["id"]))
    elif not v.get("description") and v.get("url", "").startswith("http"):
        try:
            d = await crawler.fetch_vacancy(v["url"])
            db.run("UPDATE vacancies SET description=? WHERE id=?", (d["text"], v["id"]))
            got = True
        except Exception:  # noqa: BLE001
            pass
    return got


async def run(ids=None, limit=80, rescore=True):
    """Дочитать fit/maybe без текста (или указанные) и переоценить по тексту."""
    if ids is None:
        rows = db.q("""SELECT * FROM vacancies WHERE state IN ('new','saved') AND bucket IN ('fit','maybe')
                       AND scored_with!='desc' ORDER BY fit DESC LIMIT ?""", (limit,))
    else:
        s = set(ids)
        rows = [r for r in db.q("SELECT * FROM vacancies WHERE state IN ('new','saved','seen')") if r["id"] in s]
    done = []
    sem = asyncio.Semaphore(3)

    async def go(v):
        async with sem:
            got = await one(v)
            if got or (v.get("description") or "").strip():  # текст уже есть — сразу на оценку по тексту
                done.append(v["id"])

    await asyncio.gather(*(go(v) for v in rows))
    res = {"enriched": len(done)}
    if rescore and done:
        res.update(await asyncio.to_thread(fit.score, done, True, None, 3, True))
    return res

"""Разовые миграции данных. Каждая запускается один раз (флаг в kv), перед ней — копия базы."""
import json
import re
import shutil
from datetime import datetime

from . import db, jobs
from .brands import brand

JUNK_APP = re.compile(r"^(websocket|вакансия|hh\.ru)$", re.I)
HH_TITLE = re.compile(r"^Вакансия\s+(.+)\s+в\s+[А-ЯЁ][\w-]+,\s*работа в компании\s+(.+)$")


def backup(tag):
    dst = db.DATA / "backups" / f"jobhunt_{tag}_{datetime.now():%Y%m%d_%H%M%S}.db"
    dst.parent.mkdir(exist_ok=True)
    shutil.copy2(db.DB_PATH, dst)
    return dst


def looks_like_domain(s):
    return bool(re.fullmatch(r"[\w.-]+\.(ru|com|tech|company|io|net|org)", (s or "").strip().lower()))


def fix_app_names():
    """Компания «hh.ru» / «career.ozon.ru» и роль «Вакансия X в Москве, работа в компании Y» → нормальные названия."""
    fixed = 0
    for a in db.q("SELECT id, company, role, link FROM applications"):
        comp, role = a["company"] or "", a["role"] or ""
        m = HH_TITLE.match(role)
        if m:
            role, comp2 = m.group(1).strip(), m.group(2).strip()
            comp2 = re.sub(r"\.\s*(Маркетинг|IT|ИТ)$", "", comp2)
            if comp in ("hh.ru", "") or looks_like_domain(comp):
                comp = comp2
        if looks_like_domain(comp):
            v = db.one("SELECT company FROM vacancies WHERE url=? OR (hh_id!='' AND hh_id=?)", (jobs.norm_url(a["link"]), jobs.hh_id(a["link"])))
            comp = (v and v["company"]) or jobs.brand_by_domain(a["link"]) or jobs.brand_by_domain("https://" + comp) or comp
        if (comp, role) != (a["company"], a["role"]):
            db.run("UPDATE applications SET company=?, role=? WHERE id=?", (comp, role, a["id"]))
            fixed += 1
    return fixed


def delete_junk():
    n = 0
    for a in db.q("SELECT id, company, role, link FROM applications"):
        if "websocket" in (a["link"] or "").lower() or JUNK_APP.match((a["role"] or "").strip()):
            db.run("DELETE FROM applications WHERE id=?", (a["id"],))
            n += 1
    return n


def renormalize_urls():
    merged = 0
    for v in db.q("SELECT id, url FROM vacancies"):
        nu = jobs.norm_url(v["url"])
        if nu == v["url"]:
            continue
        other = db.one("SELECT id FROM vacancies WHERE url=? AND id!=?", (nu, v["id"]))
        if other:
            jobs.merge(other["id"], v["id"])
            merged += 1
        else:
            db.run("UPDATE vacancies SET url=? WHERE id=?", (nu, v["id"]))
    for a in db.q("SELECT id, link FROM applications WHERE link!=''"):
        nu = jobs.norm_url(a["link"])
        if nu != a["link"]:
            db.run("UPDATE applications SET link=? WHERE id=?", (nu, a["id"]))
    return merged


def link_apps():
    """Каждый отклик со ссылкой — к вакансии (найти или завести)."""
    linked = created = 0
    for a in db.q("SELECT * FROM applications WHERE link!=''"):
        b = brand(a["company"]) or jobs.brand_by_domain(a["link"])
        vid = a["vacancy_id"] if a["vacancy_id"] and db.one("SELECT id FROM vacancies WHERE id=?", (a["vacancy_id"],)) else None
        vid = vid or jobs.find_vacancy(a["link"], b, a["role"])
        if not vid:
            vid, _ = jobs.upsert({"source": "трекер", "url": a["link"], "title": a["role"], "company": a["company"], "brand": b,
                                  "state": "saved" if a["status"] == "ready" else "applied"})
            created += 1
        else:
            jobs.add_posting(vid, a["link"], "трекер", a["role"], a["company"])
        if a["vacancy_id"] != vid:
            db.run("UPDATE applications SET vacancy_id=? WHERE id=?", (vid, a["id"]))
            linked += 1
    return linked, created


def merge_cross_site():
    """Одна вакансия на hh и на сайте компании: отклик «Готово» на hh + «Подано» на сайте → одна вакансия, один отклик."""
    merged = 0
    apps = db.q("SELECT a.*, v.brand vbrand FROM applications a JOIN vacancies v ON v.id=a.vacancy_id")
    by_brand = {}
    for a in apps:
        b = a["vbrand"] or brand(a["company"]) or jobs.brand_by_domain(a["link"])
        by_brand.setdefault(b, []).append(a)
    for b, lst in by_brand.items():
        if not b or len(lst) < 2:
            continue
        for i, x in enumerate(lst):
            for y in lst[i + 1:]:
                if x["vacancy_id"] == y["vacancy_id"]:
                    continue
                if not jobs.same_role(x["role"], y["role"]):
                    continue
                # разные площадки, одна из них — сайт компании
                if jobs.is_board(x["link"]) == jobs.is_board(y["link"]):
                    continue
                keep, drop = (x, y) if not jobs.is_board(x["link"]) else (y, x)
                jobs.merge(keep["vacancy_id"], drop["vacancy_id"])
                db.run("UPDATE applications SET vacancy_id=? WHERE vacancy_id=?", (keep["vacancy_id"], drop["vacancy_id"]))
                y["vacancy_id"] = x["vacancy_id"] = keep["vacancy_id"]
                merged += 1
    return merged


def dedup_apps():
    """На одну вакансию — один отклик: «Готово» убираем, если уже есть поданный."""
    removed = 0
    for r in db.q("SELECT vacancy_id FROM applications WHERE vacancy_id IS NOT NULL GROUP BY vacancy_id HAVING count(*)>1"):
        lst = db.q("SELECT * FROM applications WHERE vacancy_id=? ORDER BY (status NOT IN ('ready','skipped')) DESC, id DESC", (r["vacancy_id"],))
        keep = lst[0]
        for a in lst[1:]:
            if a["status"] in ("ready", "skipped"):
                if not keep["resume_id"] and a["resume_id"]:
                    db.run("UPDATE applications SET resume_id=?, resume=? WHERE id=?", (a["resume_id"], a["resume"], keep["id"]))
                if not keep["cover_text"] and a["cover_text"]:
                    db.run("UPDATE applications SET cover_text=?, cover_short=? WHERE id=?", (a["cover_text"], a["cover_short"], keep["id"]))
                db.run("DELETE FROM applications WHERE id=?", (a["id"],))
                removed += 1
    return removed


def sync_states():
    for a in db.q("SELECT vacancy_id, status FROM applications WHERE vacancy_id IS NOT NULL"):
        if a["status"] not in ("ready", "skipped"):
            db.run("UPDATE vacancies SET state='applied' WHERE id=?", (a["vacancy_id"],))
        elif a["status"] == "ready":
            db.run("UPDATE vacancies SET state='saved' WHERE id=? AND state IN ('new','seen')", (a["vacancy_id"],))


def run_v2():
    if db.kv_get("migrated_v2"):
        return None
    path = backup("before_v2")
    rep = {"backup": str(path)}
    rep["junk_deleted"] = delete_junk()
    rep["urls_merged"] = renormalize_urls()
    jobs.ensure_postings()
    rep["names_fixed"] = fix_app_names()
    rep["apps_linked"], rep["vacancies_from_apps"] = link_apps()
    rep["cross_site_merged"] = merge_cross_site()
    rep["dup_apps_removed"] = dedup_apps()
    sync_states()
    db.kv_set("migrated_v2", {"at": db.now(), **rep})
    return rep


if __name__ == "__main__":
    db.init()
    print(json.dumps(run_v2(), ensure_ascii=False, indent=1))

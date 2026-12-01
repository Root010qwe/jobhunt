"""JobHunt: трекер откликов + резюме + бот вакансий. Запуск: ./run.sh → http://localhost:8765"""
import asyncio
import json
import logging
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from fastapi.responses import HTMLResponse

from . import ai, crawler, db, fit, jobs, migrate, resume_model as rm, resumes, seed

logging.getLogger("pypdf").setLevel(logging.ERROR)
WEB = db.ROOT / "web"
STATUSES = ["ready", "applied", "screening", "interview", "test", "waiting", "offer", "rejected", "skipped"]
APP_FIELDS = ["company", "role", "track", "status", "link", "resume", "resume_id", "cover", "cover_text", "test",
              "prep_date", "applied_date", "next", "next_at", "notes", "vacancy_id"]

app = FastAPI(title="JobHunt")
from . import kb_api  # noqa: E402 — база знаний о кандидате: /api/kb
app.include_router(kb_api.router)
# расширение браузера ходит с любых сайтов вакансий — API только на localhost
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def _seen_extension(request: Request, call_next):
    """Запрос пришёл из расширения — значит, оно установлено (для онбординга)."""
    if (request.headers.get("origin") or "").startswith("chrome-extension://") and not db.kv_get("extension_seen"):
        db.kv_set("extension_seen", {"at": db.now()})
    return await call_next(request)


@app.post("/api/extension/hello")
async def extension_hello(req: Request):
    d = await req.json() if (await req.body()) else {}
    db.kv_set("extension_seen", {"at": db.now(), "version": d.get("version", "")})
    return {"ok": True}


@app.get("/api/onboarding")
def onboarding():
    """Чек-лист первого запуска: что уже сделано."""
    prof = db.kv_get("profile", {}) or {}
    steps = {
        "profile": bool(prof.get("first_name") and (prof.get("email") or prof.get("phone"))),
        "search": bool(db.kv_get("search_profile")),
        "resume": bool(db.one("SELECT id FROM resumes LIMIT 1")),
        "extension": bool(db.kv_get("extension_seen")),
        "crawl": bool(db.one("SELECT id FROM runs WHERE finished_at IS NOT NULL LIMIT 1")),
        "ai": Path(ai.CLAUDE).exists(),
    }
    return {"steps": steps, "done": sum(steps.values()), "total": len(steps),
            "extension_path": str(db.ROOT / "extension")}

crawl_state = {"running": False, "last": None, "error": None}


def today():
    return date.today().isoformat()


def app_row(a):
    a = dict(a)
    a["history"] = json.loads(a.get("history") or "[]")
    return a


def get_app(aid):
    a = db.one("SELECT * FROM applications WHERE id=?", (aid,))
    if not a:
        raise HTTPException(404, "Отклик не найден")
    return app_row(a)


# ---------- отклики ----------
@app.get("/api/apps")
def list_apps():
    return [app_row(a) for a in db.q("SELECT * FROM applications ORDER BY COALESCE(applied_date, prep_date) DESC, id DESC")]


@app.post("/api/apps")
async def create_app(req: Request):
    d = await req.json()
    if not d.get("company") or not d.get("role"):
        raise HTTPException(400, "Нужны компания и вакансия")
    st = d.get("status") if d.get("status") in STATUSES else "ready"
    hist = [{"s": st, "at": today()}]
    vals = {k: d.get(k) for k in APP_FIELDS if k in d}
    vals.update(status=st, history=json.dumps(hist), created_at=db.now(), updated_at=db.now())
    if st not in ("ready", "skipped") and not vals.get("applied_date"):
        vals["applied_date"] = today()
    cols = ",".join(vals)
    aid = db.run(f"INSERT INTO applications({cols}) VALUES({','.join('?' * len(vals))})", tuple(vals.values()))
    return get_app(aid)


@app.patch("/api/apps/{aid}")
async def patch_app(aid: int, req: Request):
    d = await req.json()
    a = get_app(aid)
    vals = {k: d[k] for k in APP_FIELDS if k in d}
    if "status" in vals and vals["status"] != a["status"]:
        if vals["status"] not in STATUSES:
            raise HTTPException(400, "Неизвестный статус")
        a["history"].append({"s": vals["status"], "at": today()})
        vals["history"] = json.dumps(a["history"], ensure_ascii=False)
        if vals["status"] not in ("ready", "skipped") and not a["applied_date"] and "applied_date" not in d:
            vals["applied_date"] = today()
        if vals["status"] != "ready":
            vals["queue_pos"] = 0
        if a.get("vacancy_id") and vals["status"] != "ready":
            db.run("UPDATE vacancies SET state='applied' WHERE id=?", (a["vacancy_id"],))
    if not vals:
        return a
    vals["updated_at"] = db.now()
    db.run(f"UPDATE applications SET {','.join(k + '=?' for k in vals)} WHERE id=?", (*vals.values(), aid))
    return get_app(aid)


@app.delete("/api/apps/{aid}")
def delete_app(aid: int):
    db.run("DELETE FROM applications WHERE id=?", (aid,))
    return {"ok": True}


# ---------- вакансии от бота ----------
@app.get("/api/vacancies")
def list_vacancies(state: str = "new", q: str = "", watch: int = 0, source: str = "", company: str = "", days: int = 0,
                   bucket: str = "", role: str = ""):
    sql = ("SELECT v.*, (SELECT count(*) FROM postings p WHERE p.vacancy_id=v.id) n_links FROM vacancies v WHERE 1=1")
    args = []
    if state == "active":
        sql += " AND state IN ('new','saved','seen')"
    elif state != "all":
        sql += " AND state=?"
        args.append(state)
    if bucket == "unscored":
        sql += " AND (bucket='' OR bucket IS NULL)"
    elif bucket:
        sql += " AND bucket=?"
        args.append(bucket)
    if role:
        sql += " AND role_kind=?"
        args.append(role)
    if watch:
        sql += " AND watch=1"
    if source == "site":
        sql += " AND apply_url!=''"
    elif source:
        sql += " AND source=?"
        args.append(source)
    if company:
        sql += " AND brand=?"
        args.append(company)
    if days:
        sql += " AND found_at>=?"
        args.append((datetime.now() - timedelta(days=days)).isoformat())
    if q:
        sql += " AND (ulower(title) LIKE ? OR ulower(company) LIKE ? OR ulower(brand) LIKE ? OR ulower(meta) LIKE ?)"
        args += [f"%{q.lower()}%"] * 4
    sql += " ORDER BY COALESCE(fit,-1) DESC, substr(found_at,1,10) DESC, id DESC LIMIT 600"
    return db.q(sql, args)


@app.get("/api/vacancies/stats")
def vacancy_stats():
    return {
        "states": {r["state"]: r["n"] for r in db.q("SELECT state, count(*) n FROM vacancies GROUP BY state")},
        "buckets": {(r["bucket"] or "unscored"): r["n"] for r in db.q("SELECT bucket, count(*) n FROM vacancies WHERE state='new' GROUP BY bucket")},
        "scoring": score_state,
        "sources": db.q("SELECT source, count(*) n FROM vacancies WHERE state='new' GROUP BY source ORDER BY n DESC"),
        "companies": db.q("SELECT brand, count(*) n FROM vacancies WHERE state IN ('new','saved') AND bucket IN ('fit','maybe') AND brand!='' GROUP BY brand ORDER BY n DESC, brand"),
        "today": db.one("SELECT count(*) n FROM vacancies WHERE found_at>=?", (today(),))["n"],
        "last_run": db.one("SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1"),
        "running": crawl_state["running"],
    }


@app.patch("/api/vacancies/{vid}")
async def patch_vacancy(vid: int, req: Request):
    d = await req.json()
    if d.get("state") in ("new", "seen", "hidden", "saved", "applied"):
        db.run("UPDATE vacancies SET state=? WHERE id=?", (d["state"], vid))
        if d["state"] == "hidden":
            fit.feedback(vid, "no", (d.get("reason") or "").strip())
        elif d["state"] == "new":
            db.run("DELETE FROM feedback WHERE vacancy_id=? AND id=(SELECT max(id) FROM feedback WHERE vacancy_id=?)", (vid, vid))
    if d.get("bucket") in ("fit", "maybe", "no"):  # ручная правка оценки — тоже сигнал фильтру
        db.run("UPDATE vacancies SET bucket=? WHERE id=?", (d["bucket"], vid))
        fit.feedback(vid, "yes" if d["bucket"] == "fit" else "no", d.get("reason", ""))
    return db.one("SELECT * FROM vacancies WHERE id=?", (vid,))


@app.get("/api/feedback/reasons")
def feedback_reasons():
    return {"reasons": fit.REASONS, "suggest": fit.suggest_rules()}


score_state = {"running": False, "done": 0, "total": 0, "result": None}


def _score_all(with_desc=False):
    score_state.update(running=True, done=0, total=0, result=None)
    try:
        cut = fit.apply_rules()
        res = fit.score(with_desc=with_desc, progress=lambda d, t: score_state.update(done=d, total=t))
        score_state["result"] = {**res, "rules_cut": cut}
    except Exception as e:  # noqa: BLE001
        score_state["result"] = {"error": str(e)[:200]}
    finally:
        score_state["running"] = False


@app.post("/api/score")
async def start_score(req: Request):
    """Оценить все неоценённые вакансии (правила + модель)."""
    d = await req.json() if (await req.body()) else {}
    if not score_state["running"]:
        asyncio.create_task(asyncio.to_thread(_score_all, bool(d.get("with_desc"))))
    return score_state


@app.get("/api/score")
def get_score():
    return score_state


async def _enrich_task(limit):
    from . import enrich
    score_state.update(running=True, done=0, total=0, result=None, stage="enrich")
    try:
        score_state["result"] = await enrich.run(limit=limit)
    except Exception as e:  # noqa: BLE001
        score_state["result"] = {"error": str(e)[:200]}
    finally:
        score_state.update(running=False, stage="")


@app.post("/api/enrich")
async def start_enrich(req: Request):
    """Дочитать тексты лучших вакансий и переоценить по тексту."""
    d = await req.json() if (await req.body()) else {}
    if not score_state["running"]:
        asyncio.create_task(_enrich_task(int(d.get("limit") or 80)))
    return score_state


@app.post("/api/vacancies/add")
async def add_vacancy(req: Request):
    """Вакансия по ссылке (из дашборда или расширения): склеивается с уже известной или заводится новая."""
    d = await req.json()
    url = (d.get("url") or "").strip()
    if not url.startswith("http"):
        raise HTTPException(400, "Нужна ссылка на страницу вакансии")
    vid = jobs.vacancy_for_url(url)
    title, company, text = d.get("title", ""), d.get("company", ""), d.get("text", "")
    if not vid or not text:
        if not text:
            try:
                fv = await crawler.fetch_vacancy(url)
                text, title = fv["text"], title or fv["title"]
            except Exception as e:  # noqa: BLE001
                if not vid and not title:
                    raise HTTPException(502, "Не удалось открыть страницу: " + str(e).splitlines()[0][:150])
        title = re.sub(r"\s*[|—–-]\s*(вакансия|работа|карьера|career|jobs?).*$", "", title or "", flags=re.I).strip() or "Вакансия"
        company = company or jobs.brand_by_domain(url)
        if not vid:
            vid, _ = jobs.upsert({"source": "вручную", "url": url, "title": title, "company": company, "description": text[:15000],
                                  "watch": 1, "state": "new"})
        else:
            jobs.add_posting(vid, url, "вручную", title, company)
    v = db.one("SELECT * FROM vacancies WHERE id=?", (vid,))
    if text and not v["description"]:
        db.run("UPDATE vacancies SET description=? WHERE id=?", (text[:15000], vid))
    if not v["bucket"]:
        await asyncio.to_thread(fit.score, [vid], True)
    a = jobs.app_for_vacancy(vid)
    return {"vacancy": db.one("SELECT v.*, (SELECT count(*) FROM postings p WHERE p.vacancy_id=v.id) n_links FROM vacancies v WHERE id=?", (vid,)),
            "existing": bool(v and v["found_at"] < db.now()[:16]),
            "app": app_row(a) if a else None}


@app.post("/api/vacancies/{vid}/merge")
async def merge_vacancy(vid: int, req: Request):
    """Ручная склейка: эта вакансия и другая — одна и та же."""
    d = await req.json()
    other = int(d["other"])
    keep, drop = (vid, other) if d.get("keep", "this") == "this" else (other, vid)
    jobs.merge(keep, drop)
    return db.one("SELECT * FROM vacancies WHERE id=?", (keep,))


@app.post("/api/vacancies/{vid}/apply")
async def apply_vacancy(vid: int, req: Request):
    """Одна кнопка: заводит отклик «Готово к подаче» с основным резюме и письмом по шаблону."""
    v = db.one("SELECT * FROM vacancies WHERE id=?", (vid,))
    if not v:
        raise HTTPException(404, "Вакансия не найдена")
    return get_app(_new_app_from_vacancy(v, db.kv_get("profile", {}), resumes.main_resume()))


def best_link(v):
    """Куда идти откликаться: сайт компании, если знаем, иначе исходная ссылка."""
    return v.get("apply_url") or v["url"]


def _new_app_from_vacancy(v, prof, main):
    ex = jobs.app_for_vacancy(v["id"])
    if ex:
        return ex["id"]
    track = "Стажировка" if re.search(r"стаж|intern|trainee", v["title"], re.I) else "Работа"
    aid = db.run("""INSERT INTO applications(company,role,track,status,link,resume,resume_id,cover,cover_text,prep_date,history,vacancy_id,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (v.get("brand") or v["company"], v["title"], track, "ready", best_link(v), main["name"] if main else "", main["id"] if main else None,
                  1, ai.template_letter(prof, v.get("brand") or v["company"], v["title"]), today(),
                  json.dumps([{"s": "ready", "at": today()}]), v["id"], db.now(), db.now()))
    db.run("UPDATE vacancies SET state='saved' WHERE id=?", (v["id"],))
    return aid


bulk_state = {"running": False, "done": 0, "total": 0, "error": None}


async def tailor_many(ids):
    """Массовый отклик с ИИ: под каждую вакансию — своё резюме и письмо, одобряются автоматически."""
    bulk_state.update(running=True, done=0, total=len(ids), error=None)
    for aid in ids:
        try:
            a = get_app(aid)
            if a["status"] == "ready" and a.get("vacancy_id"):
                dr = await make_draft(a["vacancy_id"])
                await approve_draft_core(dr["id"])
        except Exception as e:  # noqa: BLE001
            bulk_state["error"] = str(e)[:200]
        bulk_state["done"] += 1
    bulk_state["running"] = False


@app.post("/api/vacancies/bulk-apply")
async def bulk_apply(req: Request):
    """Массовый отклик: заводит отклики по выбранным вакансиям и ставит их в очередь."""
    d = await req.json()
    ids = [int(x) for x in d.get("ids", [])][:200]
    if not ids:
        raise HTTPException(400, "Не выбрано ни одной вакансии")
    prof = db.kv_get("profile", {})
    main = resumes.main_resume()
    last = db.one("SELECT COALESCE(MAX(queue_pos),0) m FROM applications")["m"]
    created = []
    for vid in ids:
        v = db.one("SELECT * FROM vacancies WHERE id=?", (vid,))
        if not v or v["state"] == "applied":
            continue
        aid = _new_app_from_vacancy(v, prof, main)
        a = get_app(aid)
        if a["status"] != "ready":
            continue
        last += 1
        db.run("UPDATE applications SET queue_pos=? WHERE id=?", (last, aid))
        created.append(aid)
    if d.get("tailor") and created and not bulk_state["running"]:
        asyncio.create_task(tailor_many(created))
    return {"queued": len(created), "first": queue_next(0)}


def queue_list():
    return db.q("SELECT id, company, role, link, queue_pos FROM applications WHERE queue_pos>0 AND status='ready' AND link!='' ORDER BY queue_pos")


def queue_next(after_id):
    rows = queue_list()
    if after_id:
        cur = db.one("SELECT queue_pos FROM applications WHERE id=?", (after_id,))
        pos = cur["queue_pos"] if cur else 0
        rows = [r for r in rows if r["queue_pos"] > pos and r["id"] != after_id]
    return rows[0] if rows else None


@app.get("/api/queue")
def get_queue():
    return {"items": queue_list(), "tailoring": bulk_state}


@app.get("/api/queue/next")
def get_queue_next(after: int = 0):
    return {"next": queue_next(after), "left": len(queue_list())}


@app.post("/api/queue/{aid}/skip")
def queue_skip(aid: int):
    db.run("UPDATE applications SET queue_pos=0 WHERE id=?", (aid,))
    return {"next": queue_next(aid), "left": len(queue_list())}


@app.delete("/api/queue")
def queue_clear():
    db.run("UPDATE applications SET queue_pos=0 WHERE queue_pos>0")
    return {"ok": True}


async def run_crawl(only=None):
    if crawl_state["running"]:
        return
    crawl_state.update(running=True, error=None)
    try:
        crawl_state["last"] = await crawler.crawl(only)
    except Exception as e:  # noqa: BLE001
        crawl_state["error"] = str(e)
    finally:
        crawl_state["running"] = False


@app.post("/api/crawl")
async def start_crawl(req: Request):
    d = await req.json() if (await req.body()) else {}
    if crawl_state["running"]:
        return {"running": True}
    asyncio.create_task(run_crawl(d.get("only")))
    return {"running": True}


@app.get("/api/crawl")
def crawl_status():
    return crawl_state


@app.get("/api/sources")
def get_sources():
    return crawler.load_sources()


@app.put("/api/sources")
async def put_sources(req: Request):
    d = await req.json()
    for c in d.get("companies", []):
        re.compile(c["pattern"])  # проверка регулярок до записи
    crawler.SOURCES.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True}


# ---------- резюме ----------
@app.get("/api/resumes")
def list_resumes():
    rows = db.q("SELECT id,name,kind,file,vacancy_id,is_main,created_at,length(text) chars FROM resumes ORDER BY is_main DESC, kind, id DESC")
    used = {r["resume_id"]: r["n"] for r in db.q("SELECT resume_id, count(*) n FROM applications GROUP BY resume_id")}
    for r in rows:
        r["used"] = used.get(r["id"], 0)
    return rows


@app.get("/api/resumes/{rid}")
def get_resume(rid: int):
    r = db.one("SELECT * FROM resumes WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404)
    return r


@app.patch("/api/resumes/{rid}")
async def patch_resume(rid: int, req: Request):
    d = await req.json()
    if d.get("is_main"):
        db.run("UPDATE resumes SET is_main=0")
        db.run("UPDATE resumes SET is_main=1, kind='base' WHERE id=?", (rid,))
    for k in ("name", "text", "kind"):
        if k in d:
            db.run(f"UPDATE resumes SET {k}=? WHERE id=?", (d[k], rid))
    return get_resume(rid)


@app.delete("/api/resumes/{rid}")
def delete_resume(rid: int):
    db.run("DELETE FROM resumes WHERE id=?", (rid,))
    return {"ok": True}


@app.post("/api/resumes/upload")
async def upload_resume(file: UploadFile = File(...)):
    name = Path(file.filename).name
    if Path(name).suffix.lower() not in (".pdf", ".docx", ".txt", ".md"):
        raise HTTPException(400, "Нужен PDF, DOCX или TXT")
    tmp = db.DATA / "upload_tmp" / name
    tmp.parent.mkdir(exist_ok=True)
    tmp.write_bytes(await file.read())
    rid = resumes.add_file(tmp, kind="base")
    tmp.unlink(missing_ok=True)
    return get_resume(rid)


@app.get("/api/resumes/{rid}/file")
def resume_file(rid: int):
    r = get_resume(rid)
    p = resumes.DIR / r["file"]
    if not r["file"] or not p.exists():
        raise HTTPException(404, "Файла нет")
    return FileResponse(p, filename=p.name)


# ---------- ИИ: адаптация под вакансию ----------
async def vacancy_text(a):
    if a.get("vacancy_id"):
        v = await ensure_description(a["vacancy_id"])
        if v["description"]:
            return v["description"]
    if not a.get("link"):
        return f"{a['role']} в {a['company']}"
    return await crawler.fetch_text(a["link"])


# ---------- карточка вакансии ----------
async def ensure_description(vid, refresh=False):
    v = db.one("SELECT * FROM vacancies WHERE id=?", (vid,))
    if not v:
        raise HTTPException(404, "Вакансия не найдена")
    if (refresh or not v["description"]) and v["url"].startswith("http"):
        try:
            d = await crawler.fetch_vacancy(v["url"])
            db.run("UPDATE vacancies SET description=? WHERE id=?", (d["text"], vid))
            v["description"] = d["text"]
        except Exception as e:  # noqa: BLE001
            v["description"] = ""
            v["fetch_error"] = str(e).splitlines()[0][:200]
    return v


def draft_row(d):
    d = dict(d)
    d["resume"] = json.loads(d["resume"] or "{}")
    d["ats"] = json.loads(d.get("ats") or "{}") if (d.get("ats") or "").startswith("{") else {}
    d.pop("plan", None)
    d["skills"] = json.loads(d.get("skills") or "{}") if (d.get("skills") or "").startswith("{") else {}
    d["match"] = json.loads(d["match"] or "[]")
    return d


@app.get("/api/vacancies/{vid}/detail")
async def vacancy_detail(vid: int, refresh: int = 0):
    v = await ensure_description(vid, bool(refresh))
    drafts = [draft_row(d) for d in db.q("SELECT * FROM drafts WHERE vacancy_id=? AND kind='full' ORDER BY version DESC", (vid,))]
    app_ = jobs.app_for_vacancy(vid)
    v["postings"] = db.q("SELECT source, url, is_company_site, found_at FROM postings WHERE vacancy_id=? ORDER BY is_company_site DESC, id", (vid,))
    v["fit_flags"] = json.loads(v.get("fit_flags") or "[]") if (v.get("fit_flags") or "").startswith("[") else []
    v["analysis"] = json.loads(v.get("analysis") or "[]")
    v["answers"] = json.loads(v.get("answers") or "{}")
    return {"vacancy": v, "drafts": drafts, "app": app_row(app_) if app_ else None}


@app.post("/api/apps/{aid}/vacancy")
def app_vacancy(aid: int):
    """Отклик из трекера → карточка вакансии (заводит запись вакансии, если её не было)."""
    a = get_app(aid)
    if a.get("vacancy_id") and db.one("SELECT id FROM vacancies WHERE id=?", (a["vacancy_id"],)):
        return {"vacancy_id": a["vacancy_id"]}
    if not a.get("link"):
        raise HTTPException(400, "У отклика нет ссылки на вакансию")
    vid = jobs.vacancy_for_url(a["link"])
    if not vid:
        vid, _ = jobs.upsert({"source": "трекер", "url": a["link"], "title": a["role"], "company": a["company"], "watch": 1,
                              "state": "applied" if a["status"] != "ready" else "saved"})
    db.run("UPDATE applications SET vacancy_id=? WHERE id=?", (vid, aid))
    return {"vacancy_id": vid}


def master():
    m = db.kv_get("master_resume")
    if not m:
        raise HTTPException(400, "Сначала соберите мастер-резюме во вкладке «Резюме»")
    return m


def known_facts():
    return db.kv_get("facts", []) or []


def remember_facts(new):
    try:  # ответы на уточнения — во «Входящие» базы знаний, на подтверждение
        from . import kb
        for f in new:
            if f:
                kb.ingest_text(f, source="vacancy_answer")
    except Exception:  # noqa: BLE001
        pass
    facts = known_facts()
    for f in new:
        if f and f not in facts:
            facts.append(f)
    db.kv_set("facts", facts[-60:])


@app.post("/api/vacancies/{vid}/analyze")
async def analyze_vacancy(vid: int):
    """Шаг 1: требования вакансии и вопросы кандидату по пробелам."""
    v = await ensure_description(vid)
    if not v["description"]:
        raise HTTPException(502, "Не удалось прочитать текст вакансии")
    try:
        out = await asyncio.to_thread(ai.analyze, master(), v["description"], v["company"], v["title"], known_facts())
    except (RuntimeError, ValueError) as e:
        raise HTTPException(502, str(e))
    reqs = out.get("requirements") or []
    db.run("UPDATE vacancies SET analysis=? WHERE id=?", (json.dumps(reqs, ensure_ascii=False), vid))
    return {"requirements": reqs, "answers": json.loads(v.get("answers") or "{}")}


@app.get("/api/facts")
def get_facts():
    return {"facts": known_facts()}


@app.put("/api/facts")
async def put_facts(req: Request):
    d = await req.json()
    db.kv_set("facts", [f.strip() for f in d.get("facts", []) if f.strip()])
    return {"facts": known_facts()}


@app.post("/api/apps/{aid}/reopen")
def reopen_app(aid: int):
    """Отклик отмечен «Подано» по ошибке — вернуть в «Готово к подаче»."""
    a = get_app(aid)
    a["history"].append({"s": "ready", "at": today()})
    db.run("UPDATE applications SET status='ready', applied_date='', history=?, updated_at=? WHERE id=?",
           (json.dumps(a["history"], ensure_ascii=False), db.now(), aid))
    if a.get("vacancy_id"):
        db.run("UPDATE vacancies SET state='saved' WHERE id=?", (a["vacancy_id"],))
    return get_app(aid)


def kb_context(text):
    """Факты и правила стиля из базы знаний (если она подключена), иначе — старые факты."""
    try:
        from . import kb
        sel = kb.select(text, k=15, with_legend=True)
        lines = sel.get("lines") if isinstance(sel, dict) else sel
        if isinstance(lines, str):
            lines = [x[2:] if x.startswith("- ") else x for x in lines.splitlines() if x.strip()]
        return list(lines or []), kb.style_rules() or ""
    except Exception:  # noqa: BLE001
        return [], ""


def run_ats(resume, v, letter=""):
    from . import ats
    try:
        skills = json.loads(v.get("key_skills") or "[]") if (v.get("key_skills") or "").startswith("[") else []
        rep = ats.check(resume, v.get("description") or "", skills, letter)
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:200]}
    try:  # сверка с базой знаний: неканонические цифры, «не говорить», запрещённые фразы
        from . import kb
        for p in kb.check_text(rm.plain_text(resume) + "\n" + (letter or "")):
            rep.setdefault("issues", []).append({"kind": "kb_" + p.get("kind", ""), "severity": "high",
                                                 "message": p.get("message", ""), "fix": p.get("suggest", "")})
    except Exception:  # noqa: BLE001
        pass
    return rep


def letter_style(prof, style=""):
    """Правила стиля + одобренные письма + как кандидат правил письма + подпись."""
    sign = ", ".join(x for x in [" ".join(x for x in [prof.get("first_name"), prof.get("last_name")] if x),
                                   prof.get("phone"), prof.get("telegram")] if x)
    examples = db.kv_get("letter_examples", []) or []
    edits = (db.kv_get("letter_edits", []) or [])[-3:]
    if examples:
        style += "\nОбразцы писем, которые кандидат одобрил (пиши в этом стиле, не копируй):\n" + "\n---\n".join(e["text"][:900] for e in examples[-3:])
    if edits:
        style += "\nКак кандидат правил письма (учти направление правок):\n" + "\n".join(
            f"БЫЛО: {ai.clip(e['before'], 400)}\nСТАЛО: {ai.clip(e['after'], 400)}" for e in edits)
    return (style + f"\nПодпись в письме: {sign}.").strip()


def tailor_v2(v, prof, request, prev, facts):
    """Резюме из банка пунктов: модель возвращает только план (что взять, в каком порядке, что переформулировать)."""
    from . import bank
    m = master()
    b = bank.get_bank(m)
    if not any(len(p.get("variants") or []) > 1 for p in b["points"].values()) and not db.kv_get("resume_bank_variants_tried"):
        db.kv_set("resume_bank_variants_tried", db.now())  # варианты формулировок — один раз, дальше из кэша
        try:
            b = bank.build_bank(m, with_variants=True)
            db.kv_set(bank.CACHE_KEY, b)
        except Exception:  # noqa: BLE001
            pass
    kb_facts, style = kb_context(v["description"])
    style = letter_style(prof, style)
    prev_plan = json.loads(prev["plan"]) if prev and prev.get("plan") else None
    if prev_plan and request:
        plan = bank.apply_request(prev_plan, request)
    else:
        plan = bank.tailor_plan(b, m, v["description"], v.get("brand") or v["company"], v["title"],
                                kb_facts or facts, style, request or None, prev_plan)
    res = rm.normalize(bank.assemble(m, b, plan))
    return plan, res, run_ats(res, v, plan.get("letter") or "")


async def make_draft(vid, request="", from_id=None, answers=None):
    v = await ensure_description(vid)
    if not v["description"]:
        raise HTTPException(502, "Не удалось прочитать текст вакансии: " + v.get("fetch_error", "пустая страница"))
    prev = db.one("SELECT * FROM drafts WHERE id=?", (from_id,)) if from_id else None
    prof = db.kv_get("profile", {})
    # ответы на уточнения: новые сохраняем и запоминаем как факты о кандидате
    if answers is not None:
        db.run("UPDATE vacancies SET answers=? WHERE id=?", (json.dumps(answers, ensure_ascii=False), vid))
    else:
        answers = json.loads(v.get("answers") or "{}")
    facts = [f"{a['req']}: {a['text']}" for a in (answers.values() if isinstance(answers, dict) else answers) if a.get("has") and a.get("text")]
    remember_facts(facts)
    all_facts = facts + [f for f in known_facts() if f not in facts]
    plan, ats_rep, res, out = None, None, None, None
    try:
        plan, res, ats_rep = await asyncio.to_thread(tailor_v2, v, prof, request, prev, all_facts)
        out = plan
    except Exception as e:  # noqa: BLE001 — запасной путь: прежняя сборка целиком
        logging.getLogger("uvicorn").warning("tailor_v2: %s", e)
        try:
            out = await asyncio.to_thread(ai.tailor, master(), v["description"], v["company"], v["title"], prof,
                                          request or None, json.loads(prev["resume"]) if prev else None, all_facts)
        except (RuntimeError, ValueError) as e2:
            raise HTTPException(502, str(e2))
        res = rm.normalize(out.get("resume") or {})
        ats_rep = run_ats(res, v, out.get("letter") or "")
    ver = (db.one("SELECT COALESCE(MAX(version),0) m FROM drafts WHERE vacancy_id=?", (vid,))["m"]) + 1
    letter = (out.get("letter") or "").strip()
    did = db.run("""INSERT INTO drafts(vacancy_id,version,request,resume,letter,letter_short,match,changes,model,created_at,plan,ats,letter_orig)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (vid, ver, request or "", json.dumps(res, ensure_ascii=False), letter,
                  (out.get("letter_short") or "").strip(), json.dumps(out.get("match") or [], ensure_ascii=False),
                  out.get("changes") or "", ai.model("tailor"), db.now(),
                  json.dumps(plan, ensure_ascii=False) if plan else "", json.dumps(ats_rep or {}, ensure_ascii=False), letter))
    return draft_row(db.one("SELECT * FROM drafts WHERE id=?", (did,)))


@app.post("/api/vacancies/{vid}/letter")
async def letter_only_draft(vid: int, req: Request):
    """Только сопроводительное письмо, без резюме. skills: all — владею всем; analyze — разобрать навыки;
    data — только по моим данным. answers — ответы на пробелы (для analyze)."""
    d = await req.json() if (await req.body()) else {}
    mode = d.get("skills") if d.get("skills") in ai.SKILL_MODES else "data"
    v = await ensure_description(vid)
    if not v["description"]:
        raise HTTPException(502, "Не удалось прочитать текст вакансии: " + v.get("fetch_error", "пустая страница"))
    prof = db.kv_get("profile", {})
    reqs = json.loads(v.get("analysis") or "[]") if (v.get("analysis") or "").startswith("[") else []
    answers = d.get("answers")  # [{req, text}] — ответы кандидата на пробелы
    if answers:
        facts_new = [f"{a['req']}: {a['text']}" for a in answers if a.get("text")]
        remember_facts(facts_new)
    if mode == "analyze" and not reqs:
        try:
            out = await asyncio.to_thread(ai.analyze, master(), v["description"], v["company"], v["title"], known_facts())
        except (RuntimeError, ValueError) as e:
            raise HTTPException(502, str(e))
        reqs = out.get("requirements") or []
        db.run("UPDATE vacancies SET analysis=? WHERE id=?", (json.dumps(reqs, ensure_ascii=False), vid))
    if mode == "analyze" and not d.get("skip_questions") and not answers:
        gaps = [r for r in reqs if r.get("level") in ("partial", "gap") and r.get("question")]
        if gaps:  # сначала спросим про пробелы, письмо потом
            return {"needs_answers": [{"req": g["req"], "question": g["question"]} for g in gaps], "requirements": reqs}
    kb_facts, style = kb_context(v["description"])
    facts = kb_facts + [f for f in known_facts() if f not in kb_facts]
    try:
        out = await asyncio.to_thread(ai.letter_only, master(), v["description"], v.get("brand") or v["company"], v["title"], prof,
                                      mode, reqs, facts, letter_style(prof, style))
    except (RuntimeError, ValueError) as e:
        raise HTTPException(502, str(e))
    letter = (out.get("letter") or "").strip()
    ver = (db.one("SELECT COALESCE(MAX(version),0) m FROM drafts WHERE vacancy_id=? AND kind='letter'", (vid,))["m"]) + 1
    did = db.run("""INSERT INTO drafts(vacancy_id,version,request,resume,letter,letter_short,match,changes,model,created_at,letter_orig,kind,skills)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (vid, ver, "", "{}", letter, (out.get("letter_short") or "").strip(), "[]",
                  "Режим: " + {"all": "владею всем", "analyze": "разбор навыков", "data": "только по данным"}[mode],
                  ai.model("tailor"), db.now(), letter, "letter", json.dumps({"mode": mode, "claimed": out.get("claimed") or [],
                                                                            "skipped": out.get("skipped") or []}, ensure_ascii=False)))
    return draft_row(db.one("SELECT * FROM drafts WHERE id=?", (did,)))


@app.post("/api/drafts/{did}/letter-to-app")
def letter_to_app(did: int):
    """Письмо из режима «только письмо» — в отклик (резюме не трогаем: уйдёт основное или выбранное)."""
    dr = db.one("SELECT * FROM drafts WHERE id=?", (did,))
    if not dr:
        raise HTTPException(404)
    v = db.one("SELECT * FROM vacancies WHERE id=?", (dr["vacancy_id"],))
    a = jobs.app_for_vacancy(v["id"])
    if a and a["status"] != "ready":
        raise HTTPException(409, "Отклик уже отмечен как отправленный. Если это ошибка — нажмите «Ещё не отправлял».")
    if not a:
        a = get_app(_new_app_from_vacancy(v, db.kv_get("profile", {}), resumes.main_resume()))
        a = db.one("SELECT * FROM applications WHERE id=?", (a["id"],))
    main = resumes.main_resume()
    db.run("""UPDATE applications SET cover=1, cover_text=?, cover_short=?, vacancy_id=?, updated_at=?,
              resume_id=COALESCE(resume_id, ?), resume=CASE WHEN resume_id IS NULL THEN ? ELSE resume END WHERE id=?""",
           (dr["letter"], dr["letter_short"], v["id"], db.now(),
            main["id"] if main else None, main["name"] if main else "", a["id"]))
    db.run("UPDATE vacancies SET state='saved' WHERE id=? AND state IN ('new','seen')", (v["id"],))
    return get_app(a["id"])


@app.post("/api/vacancies/{vid}/draft")
async def new_draft(vid: int, req: Request):
    """Новая версия резюме и письма под вакансию; с from_id и request — правка предыдущей версии."""
    d = await req.json() if (await req.body()) else {}
    return await make_draft(vid, (d.get("request") or "").strip(), d.get("from_id"), d.get("answers"))


@app.get("/api/drafts/{did}/html", response_class=HTMLResponse)
def draft_html(did: int):
    d = db.one("SELECT resume FROM drafts WHERE id=?", (did,))
    if not d:
        raise HTTPException(404)
    return rm.render(json.loads(d["resume"]))


@app.patch("/api/drafts/{did}")
async def patch_draft(did: int, req: Request):
    d = await req.json()
    cur = db.one("SELECT letter, letter_orig FROM drafts WHERE id=?", (did,))
    for k in ("letter", "letter_short"):
        if k in d:
            db.run(f"UPDATE drafts SET {k}=? WHERE id=?", (d[k], did))
    # правка письма — сигнал о стиле: копим «было → стало»
    if cur and d.get("letter") and d["letter"].strip() != (cur["letter_orig"] or cur["letter"] or "").strip():
        edits = db.kv_get("letter_edits", []) or []
        edits = [e for e in edits if e.get("draft") != did] + [{"draft": did, "before": cur["letter_orig"] or cur["letter"], "after": d["letter"], "at": db.now()}]
        db.kv_set("letter_edits", edits[-30:])
    return draft_row(db.one("SELECT * FROM drafts WHERE id=?", (did,)))


async def approve_draft_core(did):
    dr = db.one("SELECT * FROM drafts WHERE id=?", (did,))
    if not dr:
        raise HTTPException(404)
    if dr.get("kind") == "letter":
        raise HTTPException(400, "Это письмо без резюме: нажмите «В отклик», резюме останется основным.")
    v = db.one("SELECT * FROM vacancies WHERE id=?", (dr["vacancy_id"],))
    cur = jobs.app_for_vacancy(v["id"])
    if cur and cur["status"] != "ready":  # сначала проверка, потом PDF и отметка — чтобы версия не числилась выбранной без отклика
        raise HTTPException(409, "Отклик на эту вакансию отмечен как отправленный. Если это ошибка — нажмите «Ещё не отправлял».")
    prof = db.kv_get("profile", {})
    data = json.loads(dr["resume"])
    fname = "_".join(x for x in ["Резюме", resumes.safe_name(prof.get("last_name", "")), resumes.safe_name(prof.get("first_name", "")),
                                  resumes.safe_name(v["company"])[:25], resumes.safe_name(v["title"])[:35]] if x) + f"_v{dr['version']}.pdf"
    doc = rm.render(data)
    await resumes.html_to_pdf(doc, fname)
    if dr["letter"]:  # одобренное письмо — образец стиля для следующих
        ex = [e for e in (db.kv_get("letter_examples", []) or []) if e.get("vacancy_id") != v["id"]]
        db.kv_set("letter_examples", (ex + [{"vacancy_id": v["id"], "role": v["title"], "company": v.get("brand") or v["company"], "text": dr["letter"]}])[-6:])
    rid = dr["resume_id"] or db.run("INSERT INTO resumes(name,kind,file,text,html,vacancy_id,created_at) VALUES(?,?,?,?,?,?,?)",
                                    (Path(fname).stem, "tailored", fname, rm.plain_text(data), doc, v["id"], db.now()))
    db.run("UPDATE resumes SET file=?, text=?, html=? WHERE id=?", (fname, rm.plain_text(data), doc, rid))
    db.run("UPDATE drafts SET approved=(id=?), resume_id=CASE WHEN id=? THEN ? ELSE resume_id END WHERE vacancy_id=?",
           (did, did, rid, v["id"]))
    a = jobs.app_for_vacancy(v["id"])
    track = "Стажировка" if re.search(r"стаж|intern|trainee", v["title"], re.I) else "Работа"
    if a:
        db.run("""UPDATE applications SET resume=?, resume_id=?, cover=1, cover_text=?, cover_short=?, vacancy_id=?,
                  prep_date=COALESCE(NULLIF(prep_date,''),?), updated_at=? WHERE id=?""",
               (Path(fname).stem, rid, dr["letter"], dr["letter_short"], v["id"], today(), db.now(), a["id"]))
        aid = a["id"]
    else:
        aid = db.run("""INSERT INTO applications(company,role,track,status,link,resume,resume_id,cover,cover_text,cover_short,prep_date,history,vacancy_id,created_at,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (v.get("brand") or v["company"], v["title"], track, "ready", best_link(v), Path(fname).stem, rid, 1, dr["letter"], dr["letter_short"],
                      today(), json.dumps([{"s": "ready", "at": today()}]), v["id"], db.now(), db.now()))
        db.run("UPDATE vacancies SET state='saved' WHERE id=? AND state!='applied'", (v["id"],))
    return get_app(aid)


@app.post("/api/drafts/{did}/approve")
async def approve_draft(did: int):
    """Эта версия нравится: PDF, отклик «Готово к подаче» с этим резюме и письмом."""
    return await approve_draft_core(did)


# ---------- «Сегодня»: готовые пакеты откликов ----------
prep_state = {"running": False, "done": 0, "total": 0, "error": None}


def today_candidates(limit=30):
    return db.q("""SELECT v.*, (SELECT count(*) FROM postings p WHERE p.vacancy_id=v.id) n_links,
                   (SELECT max(id) FROM drafts d WHERE d.vacancy_id=v.id) draft_id
                   FROM vacancies v WHERE v.state IN ('new','saved') AND v.bucket='fit'
                   AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.vacancy_id=v.id AND a.status NOT IN ('ready'))
                   ORDER BY (draft_id IS NOT NULL) DESC, v.fit DESC, v.id DESC LIMIT ?""", (limit,))


async def prepare_today(n=8):
    """Для лучших вакансий без черновика — резюме, письмо и ATS-проверка заранее."""
    if prep_state["running"]:
        return
    todo = [v for v in today_candidates(60) if not v["draft_id"] and (v["description"] or "").strip()][:n]
    prep_state.update(running=True, done=0, total=len(todo), error=None)
    try:
        for v in todo:
            try:
                await make_draft(v["id"])
            except Exception as e:  # noqa: BLE001
                prep_state["error"] = str(getattr(e, "detail", e))[:200]
                if "limit" in prep_state["error"].lower():
                    break
            prep_state["done"] += 1
    finally:
        prep_state["running"] = False


@app.get("/api/today")
def today_list():
    out = []
    for v in today_candidates(30):
        d = db.one("SELECT id, version, letter, ats, approved FROM drafts WHERE id=?", (v["draft_id"],)) if v["draft_id"] else None
        ats_ = json.loads(d["ats"]) if d and (d["ats"] or "").startswith("{") else {}
        gaps = [r for r in json.loads(v.get("analysis") or "[]") if r.get("level") == "gap"] if (v.get("analysis") or "").startswith("[") else []
        out.append({"id": v["id"], "title": v["title"], "company": v.get("brand") or v["company"], "fit": v["fit"],
                    "why": v["fit_reason"], "flags": json.loads(v["fit_flags"]) if (v["fit_flags"] or "").startswith("[") else [],
                    "meta": v["meta"], "link": best_link(v), "company_site": bool(v["apply_url"]), "state": v["state"],
                    "draft": {"id": d["id"], "version": d["version"], "letter": d["letter"], "approved": d["approved"],
                              "ats": ats_.get("score"), "ats_summary": ats_.get("summary", "")} if d else None,
                    "gaps": len(gaps)})
    ready = sum(1 for x in out if x["draft"])
    return {"items": out, "ready": ready, "prep": prep_state}


@app.post("/api/today/prepare")
async def today_prepare(req: Request):
    d = await req.json() if (await req.body()) else {}
    if not prep_state["running"]:
        asyncio.create_task(prepare_today(int(d.get("n") or 8)))
    return prep_state


@app.post("/api/today/{vid}/later")
def today_later(vid: int):
    db.run("UPDATE vacancies SET state='seen' WHERE id=? AND state='new'", (vid,))
    return {"ok": True}


# ---------- мастер-резюме ----------
@app.get("/api/master")
def get_master():
    return {"master": db.kv_get("master_resume"), "model": ai.model("tailor")}


@app.get("/api/master/html", response_class=HTMLResponse)
def master_html():
    m = db.kv_get("master_resume")
    return rm.render(m) if m else "<p style='font-family:sans-serif;padding:24px'>Мастер-резюме ещё не собрано.</p>"


@app.post("/api/master/build")
async def master_build(req: Request):
    """Собрать мастер-резюме из загруженного резюме (по умолчанию — основного)."""
    d = await req.json() if (await req.body()) else {}
    r = get_resume(d["resume_id"]) if d.get("resume_id") else resumes.main_resume()
    if not r or not r["text"]:
        raise HTTPException(400, "Загрузите резюме во вкладке «Резюме»")
    try:
        m = rm.normalize(await asyncio.to_thread(ai.master_from_text, r["text"]))
    except (RuntimeError, ValueError) as e:
        raise HTTPException(502, str(e))
    db.kv_set("master_resume", m)
    return {"master": m}


@app.post("/api/master/edit")
async def master_edit(req: Request):
    d = await req.json()
    if not (d.get("request") or "").strip():
        raise HTTPException(400, "Напишите, что поменять")
    try:
        m = rm.normalize(await asyncio.to_thread(ai.edit_resume, master(), d["request"]))
    except (RuntimeError, ValueError) as e:
        raise HTTPException(502, str(e))
    db.kv_set("master_resume", m)
    return {"master": m}


@app.put("/api/master")
async def master_put(req: Request):
    d = await req.json()
    db.kv_set("master_resume", rm.normalize(d))
    return {"master": db.kv_get("master_resume")}


@app.post("/api/master/pdf")
async def master_pdf():
    """PDF из мастер-резюме — становится основным (уходит в отклики без адаптации)."""
    m = master()
    prof = db.kv_get("profile", {})
    fname = "_".join(x for x in ["Резюме", resumes.safe_name(prof.get("last_name", "")), resumes.safe_name(prof.get("first_name", "")), "основное"] if x) + ".pdf"
    doc = rm.render(m)
    await resumes.html_to_pdf(doc, fname)
    ex = db.one("SELECT id FROM resumes WHERE file=?", (fname,))
    rid = ex["id"] if ex else db.run("INSERT INTO resumes(name,kind,file,created_at) VALUES(?,?,?,?)", ("Основное (из мастер-резюме)", "base", fname, db.now()))
    db.run("UPDATE resumes SET text=?, html=?, kind='base' WHERE id=?", (rm.plain_text(m), doc, rid))
    db.run("UPDATE resumes SET is_main=0")
    db.run("UPDATE resumes SET is_main=1 WHERE id=?", (rid,))
    return get_resume(rid)


# ---------- профиль и автозаполнение ----------
@app.get("/api/ai/usage")
def ai_usage(days: int = 30):
    since = (datetime.now() - timedelta(days=days)).isoformat()
    rows = db.q("""SELECT task, model, count(*) calls, sum(input_tokens) tin, sum(output_tokens) tout, sum(cost_usd) cost
                   FROM ai_usage WHERE at>=? GROUP BY task, model ORDER BY cost DESC""", (since,))
    total = db.one("SELECT count(*) calls, coalesce(sum(input_tokens),0) tin, coalesce(sum(output_tokens),0) tout, coalesce(sum(cost_usd),0) cost FROM ai_usage WHERE at>=?", (since,))
    return {"days": days, "total": total, "by_task": rows}


@app.get("/api/profile")
def get_profile():
    return db.kv_get("profile", {})


@app.put("/api/profile")
async def put_profile(req: Request):
    d = await req.json()
    db.kv_set("profile", d)
    return d


@app.get("/api/settings")
def get_settings():
    models = {k: ai.model(k) for k in ai.TASK_MODELS if k != "fix"}
    return {"auto_crawl": db.kv_get("auto_crawl", {"enabled": True, "hours": 6}), "ai": {"models": models}}


@app.put("/api/settings")
async def put_settings(req: Request):
    d = await req.json()
    if "auto_crawl" in d:
        db.kv_set("auto_crawl", d["auto_crawl"])
    if isinstance(d.get("ai", {}).get("models"), dict):
        models = {k: v for k, v in d["ai"]["models"].items() if k in ai.TASK_MODELS and v in ai.MODELS}
        db.kv_set("ai", {"models": models})
    return get_settings()


@app.get("/api/search-profile")
def get_search_profile():
    return fit.profile()


@app.put("/api/search-profile")
async def put_search_profile(req: Request):
    d = await req.json()
    p = {k: str(d[k]).strip() for k in fit.DEFAULT_PROFILE if k in d and k != "salary_min"}
    if "salary_min" in d:
        p["salary_min"] = int(re.sub(r"\D", "", str(d["salary_min"])) or 0)
    db.kv_set("search_profile", {**(db.kv_get("search_profile") or {}), **p})
    return fit.profile()


def _norm(u):
    s = urlsplit(u or "")
    return (s.netloc.replace("www.", "") + s.path).rstrip("/").lower()


ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\d{4,}", re.I)


def _ids(u):
    return set(ID_RE.findall(u or ""))


def find_app_by_url(url):
    """Ищет отклик по адресу страницы: точное совпадение, вложенный путь
    или тот же сайт + тот же номер вакансии (VK: /vacancy/123 → /feedback/123, hh: vacancyId=123)."""
    n = _norm(url)
    if not n:
        return None
    vid = jobs.vacancy_for_url(url)
    if vid:
        a = jobs.app_for_vacancy(vid)
        if a:
            return a
    host = urlsplit(url).netloc.replace("www.", "").lower()
    ids = _ids(url)
    rows = db.q("SELECT * FROM applications WHERE link!='' ORDER BY (status='ready') DESC, id DESC")
    for a in rows:
        la = _norm(a["link"])
        if la and (n == la or n.startswith(la + "/") or (la.startswith(n) and len(n) > 15)):
            return a
    for a in rows:
        lh = urlsplit(a["link"]).netloc.replace("www.", "").lower()
        same_site = lh == host or lh.endswith("." + host) or host.endswith("." + lh)
        if ids and same_site and ids & _ids(urlsplit(a["link"]).path + "?" + urlsplit(a["link"]).query):
            return a
    return None


def _hh_vacancy_id(url):
    m = re.search(r"(?:vacancyId=|hh\.ru/vacancy/)(\d+)", url or "")
    return m.group(1) if m else None


@app.post("/api/questions/answer")
async def answer_questions(req: Request):
    """Расширение прислало вопросы со страницы отклика — отвечаем от лица кандидата."""
    d = await req.json()
    questions = d.get("questions") or []
    if not questions:
        raise HTTPException(400, "На странице не нашлось вопросов")
    # вопросы, на которые ответ лежит в профиле, — без модели
    prof = db.kv_get("profile", {})
    direct, rest = [], []
    for q in questions:
        ans = profile_answer(q, prof)
        (direct if ans is not None else rest).append({**q, "_ans": ans})
    answers = [{"id": q["id"], **q["_ans"]} for q in direct]
    if not rest:
        return {"answers": answers, "notes": "Ответил из профиля, без ИИ — проверьте значения."}
    questions = [{k: v for k, v in q.items() if k != "_ans"} for q in rest]
    url = d.get("url", "")
    # контекст вакансии: из базы, иначе читаем страницу вакансии (для hh — по vacancyId)
    a = find_app_by_url(url) or (find_app_by_url(d.get("ref", "")) if d.get("ref") else None)
    v = None
    if a and a.get("vacancy_id"):
        v = db.one("SELECT * FROM vacancies WHERE id=?", (a["vacancy_id"],))
    hid = _hh_vacancy_id(url) or _hh_vacancy_id(d.get("ref", ""))
    if not v and hid:
        v = db.one("SELECT * FROM vacancies WHERE url LIKE ?", (f"%hh.ru/vacancy/{hid}%",))
    text, company, role = "", d.get("company", ""), d.get("title", "")
    if v:
        v = await ensure_description(v["id"])
        text, company, role = v["description"], v.get("brand") or v["company"], v["title"]
    elif hid:
        try:
            fv = await crawler.fetch_vacancy(f"https://hh.ru/vacancy/{hid}")
            text, role = fv["text"], role or fv["title"]
        except Exception:  # noqa: BLE001
            pass
    text = text or d.get("page_text", "")[:6000]
    try:
        kf, style = kb_context(text or role)
        facts_ = kf + [f for f in known_facts() if f not in kf]
        if style:
            facts_.append("Правила стиля ответов (соблюдать): " + style.replace("\n", " "))
        out = await asyncio.to_thread(ai.answer_questions, master(), facts_, text, company, role,
                                      questions, prof)
    except (RuntimeError, ValueError) as e:
        raise HTTPException(502, str(e))
    out["answers"] = answers + (out.get("answers") or [])
    return out


PROFILE_Q = [  # (регулярка по тексту вопроса, поле профиля, подпись для пометки)
    (r"зарплат|доход|ожидани.{0,15}(оплат|вознагр|зп|з/п)|salary|compensation", "salary", "ожидания по зарплате"),
    (r"(в каком|ваш|какой) город|где (вы )?(живёте|живете|проживаете)|город проживания|местоположение|location", "city", "город"),
    (r"переезд|релокац|relocat", "relocation", "готовность к переезду"),
    (r"гражданств|citizenship", "citizenship", "гражданство"),
    (r"когда (вы )?(готовы|сможете) (выйти|приступить)|дата выхода|срок выхода|notice period|start date", "start_date", "дата выхода"),
    (r"telegram|телеграм", "telegram", "Telegram"),
    (r"ссылк.{0,15}(резюме|портфолио|github|linkedin)", "portfolio", "ссылка"),
]


def profile_answer(q, prof):
    """Анкетный вопрос (зарплата, город, переезд…) — ответ из профиля без ИИ. None — нужен ИИ."""
    if q.get("type") in ("letter",) or len(q.get("question", "")) > 220:
        return None
    text = q.get("question", "").lower()
    for rx, key, label in PROFILE_Q:
        if re.search(rx, text):
            val = (prof.get(key) or "").strip()
            if q.get("type") in ("radio", "checkbox"):
                if not val:
                    return None
                hit = [o for o in q.get("options", []) if val.lower() in o.lower() or o.lower() in val.lower()]
                return {"choice": hit[:1]} if hit else None
            return {"text": val or f"[уточнить: {label}]"}
    return None


@app.get("/api/autofill")
def autofill(url: str = "", app_id: int = 0):
    """Расширение спрашивает: что подставить на этой странице."""
    a = get_app(app_id) if app_id else find_app_by_url(url)
    prof = db.kv_get("profile", {})
    resume = None
    if a and a.get("resume_id"):
        resume = db.one("SELECT id,name,file FROM resumes WHERE id=?", (a["resume_id"],))
    if not resume:
        m = resumes.main_resume()
        resume = {"id": m["id"], "name": m["name"], "file": m["file"]} if m else None
    letter = (a or {}).get("cover_text") or ""
    if not letter and a:
        letter = ai.template_letter(prof, a["company"], a["role"])
    if not letter:
        letter = ai.template_letter(prof, "вашей компании", "эту позицию").replace("«эту позицию»", "эту позицию")
    full = " ".join(x for x in [prof.get("last_name"), prof.get("first_name"), prof.get("middle_name")] if x)
    queue = None
    if a and a.get("queue_pos"):
        items = queue_list()
        ids = [r["id"] for r in items]
        nxt = queue_next(a["id"])
        queue = {"pos": ids.index(a["id"]) + 1 if a["id"] in ids else 0, "total": len(items),
                 "next_url": nxt["link"] if nxt else "", "next_id": nxt["id"] if nxt else 0}
    short = (a or {}).get("cover_short") or ""
    tailored = bool(a and (a.get("cover_short") or db.one("SELECT id FROM drafts WHERE vacancy_id=? AND approved=1", (a.get("vacancy_id") or 0,))))
    return {
        "letter_is_template": not tailored,
        "queue": queue,
        "cover_short": short,
        "app": {k: a[k] for k in ("id", "company", "role", "status")} if a else None,
        "profile": {**prof, "full_name": full},
        "cover_letter": letter,
        "resume": resume and {**resume, "url": f"/api/resumes/{resume['id']}/file"},
    }


@app.post("/api/autofill/submitted")
async def autofill_submitted(req: Request):
    """Расширение заметило отправку формы — отмечаем отклик поданным (или заводим новый)."""
    d = await req.json()
    a = get_app(d["app_id"]) if d.get("app_id") else find_app_by_url(d.get("url", ""))
    if a:
        if a["status"] == "ready":
            hist = json.loads(a["history"]) if isinstance(a["history"], str) else a["history"]
            hist.append({"s": "applied", "at": today()})
            db.run("UPDATE applications SET status='applied', queue_pos=0, applied_date=?, history=?, updated_at=? WHERE id=?",
                   (today(), json.dumps(hist), db.now(), a["id"]))
            if a.get("vacancy_id"):
                db.run("UPDATE vacancies SET state='applied' WHERE id=?", (a["vacancy_id"],))
        return get_app(a["id"])
    if d.get("company") or d.get("title"):
        return await create_app_from(d)
    return JSONResponse({"ok": False})


def clean_page_title(t):
    t = re.sub(r"^Вакансия\s+", "", (t or "").strip())
    t = re.sub(r"\s+в\s+[А-ЯЁ][\w-]+,\s*работа в компании.*$", "", t)
    t = re.sub(r"\s*[|—–]\s*(вакансии|вакансия|работа|карьера|career|jobs?)\b.*$", "", t, flags=re.I)
    return t.strip()[:200]


async def create_app_from(d):
    url = d.get("url", "")
    if re.search(r"websocket|/proxy-webapp/", url, re.I):
        return JSONResponse({"ok": False})
    vid = jobs.vacancy_for_url(url) or (jobs.vacancy_for_url(d["ref"]) if d.get("ref") else None)
    title = clean_page_title(d.get("title")) or "Вакансия"
    company = (d.get("company") or "").strip() or jobs.brand_by_domain(url)
    if vid:
        v = db.one("SELECT * FROM vacancies WHERE id=?", (vid,))
        title, company = v["title"], v.get("brand") or v["company"]
    elif company and not jobs.is_board(url):
        vid, _ = jobs.upsert({"source": "расширение", "url": url, "title": title, "company": company, "state": "applied", "watch": 1})
    main = resumes.main_resume()
    aid = db.run("""INSERT INTO applications(company,role,track,status,link,resume,resume_id,applied_date,prep_date,history,vacancy_id,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (company or urlsplit(url).netloc, title, "Работа", "applied",
                  jobs.norm_url(url), main["name"] if main else "", main["id"] if main else None, today(), today(),
                  json.dumps([{"s": "applied", "at": today()}]), vid, db.now(), db.now()))
    if vid:
        db.run("UPDATE vacancies SET state='applied' WHERE id=?", (vid,))
    return get_app(aid)


# ---------- планировщик ----------
async def scheduler():
    await asyncio.sleep(20)
    while True:
        cfg = db.kv_get("auto_crawl", {"enabled": True, "hours": 6})
        last = db.one("SELECT started_at FROM runs ORDER BY id DESC LIMIT 1")
        due = not last or datetime.fromisoformat(last["started_at"]) < datetime.now() - timedelta(hours=cfg.get("hours", 6))
        if cfg.get("enabled") and due:
            await run_crawl()
            n = (db.kv_get("auto_prepare") or {"n": 8}).get("n", 8)
            if n:
                await prepare_today(n)
        await asyncio.sleep(600)


@app.on_event("startup")
async def startup():
    seed.seed()
    rep_ = migrate.run_v2()
    if rep_:
        logging.getLogger("uvicorn").info("миграция v2: %s", rep_)
    jobs.ensure_postings()
    crawler.fill_brands()
    crawler.mark_applied()
    asyncio.create_task(scheduler())


app.mount("/resume-fonts", StaticFiles(directory=db.ROOT / "app" / "fonts"), name="fonts")
app.mount("/", StaticFiles(directory=WEB, html=True), name="web")

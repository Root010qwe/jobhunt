"""API базы знаний о кандидате: /api/kb/… (факты, входящие, стиль, ответы, импорт, проверка текста)."""
import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from . import kb

router = APIRouter(prefix="/api/kb")
kb.init()


async def _body(req):
    try:
        return await req.json()
    except ValueError:
        return {}


async def _llm(fn, *args):
    """Долгий вызов модели в отдельном потоке; ошибки модели → 502."""
    try:
        return await asyncio.to_thread(fn, *args)
    except (RuntimeError, ValueError) as e:
        raise HTTPException(502, str(e)[:400])


def _fact_or_404(fid):
    f = kb.get_fact(fid)
    if not f:
        raise HTTPException(404, "Факт не найден")
    return f


def _fact_fields(d):
    f = {k: d[k] for k in kb.FACT_FIELDS if k in d}
    if "status" in f and f["status"] not in kb.STATUSES:
        raise HTTPException(400, "Неизвестный статус")
    if "topic" in f and f["topic"] not in kb.TOPICS:
        raise HTTPException(400, "Неизвестная тема")
    if "text" in f and "short" not in f:
        f["short"] = f["text"][:120]
    return f


# ---------- факты ----------
@router.get("/facts")
def list_facts(status: str = "", topic: str = ""):
    return kb.facts(status or None, topic or None)


@router.post("/facts")
async def create_fact(req: Request):
    d = await _body(req)
    if not d.get("title") or not d.get("text"):
        raise HTTPException(400, "Нужны title и text")
    f = {"status": "confirmed", "topic": "other", **_fact_fields(d)}
    return kb.get_fact(kb.save_fact(f, f.get("source") or "manual"))


@router.patch("/facts/{fid}")
async def patch_fact(fid: int, req: Request):
    _fact_or_404(fid)
    kb.save_fact(_fact_fields(await _body(req)), fid=fid)
    return kb.get_fact(fid)


@router.delete("/facts/{fid}")
def remove_fact(fid: int):
    _fact_or_404(fid)
    kb.delete_fact(fid)
    return {"ok": True}


# ---------- входящие ----------
@router.get("/inbox")
def get_inbox():
    return kb.inbox()


@router.post("/inbox/{kind}/{item_id}/accept")
async def accept_item(kind: str, item_id: int, req: Request):
    if kind not in ("fact", "style", "answer"):
        raise HTTPException(400, "kind: fact, style или answer")
    d = await _body(req)
    if kind == "fact":
        _fact_or_404(item_id)
    return kb.accept(kind, item_id, d.get("text"), d.get("status") or "confirmed")


@router.post("/inbox/{kind}/{item_id}/reject")
def reject_item(kind: str, item_id: int):
    if kind not in ("fact", "style", "answer"):
        raise HTTPException(400, "kind: fact, style или answer")
    kb.reject(kind, item_id)
    return {"ok": True}


# ---------- стиль и ответы ----------
@router.get("/style")
def list_style():
    return kb.styles()


@router.patch("/style/{sid}")
async def patch_style(sid: int, req: Request):
    r = kb.update_style(sid, await _body(req))
    if not r:
        raise HTTPException(404, "Правило не найдено")
    return r


@router.get("/answers")
def list_answers():
    return kb.answers()


@router.post("/answers")
async def create_answer(req: Request):
    d = await _body(req)
    if not d.get("question") or not d.get("answer"):
        raise HTTPException(400, "Нужны question и answer")
    aid, _ = kb.add_answer(d["question"], d["answer"], d.get("company", ""), d.get("context", ""))
    return {"id": aid}


# ---------- импорт ----------
@router.post("/import/claude-md")
async def import_claude_md(req: Request):
    d = await _body(req)
    return await _llm(kb.import_claude_md, d.get("path"))


@router.post("/import/facts-v1")
async def import_facts_v1():
    return await _llm(kb.import_facts_v1)


@router.post("/import/thread")
async def import_thread(req: Request):
    d = await _body(req)
    if not d.get("thread_id"):
        raise HTTPException(400, "Нужен thread_id")
    return await _llm(kb.import_thread, d["thread_id"])


# ---------- быстрый факт и пробелы ----------
@router.post("/quick")
async def quick(req: Request):
    d = await _body(req)
    if not d.get("text"):
        raise HTTPException(400, "Нужен text")
    return {"questions": await _llm(kb.quick_fact, d["text"])}


@router.post("/quick/answer")
async def quick_answer(req: Request):
    d = await _body(req)
    if not d.get("text"):
        raise HTTPException(400, "Нужен text")
    return await _llm(kb.quick_answer, d["text"], d.get("answers") or {})


@router.post("/gap")
async def gap(req: Request):
    d = await _body(req)
    if not d.get("requirement"):
        raise HTTPException(400, "Нужен requirement")
    return await _llm(kb.gap_proposal, d["requirement"], d.get("vacancy_title", ""))


@router.post("/gap/accept")
async def gap_accept(req: Request):
    d = await _body(req)
    if not (d.get("legend") or {}).get("text") and not d.get("text"):
        raise HTTPException(400, "Нужна легенда (legend.text)")
    return kb.accept_proposal(d)


# ---------- проверка, подбор, выгрузка ----------
@router.post("/check")
async def check(req: Request):
    return kb.check_text((await _body(req)).get("text") or "")


@router.get("/select")
def select(text: str = "", k: int = 15):
    return kb.select(text, k)


@router.get("/export", response_class=PlainTextResponse)
def export():
    return PlainTextResponse(kb.export_markdown(), media_type="text/markdown; charset=utf-8")

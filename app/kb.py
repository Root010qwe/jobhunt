"""База знаний о кандидате: факты, правила стиля и банк одобренных ответов — один источник правды для промптов."""
import difflib
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import ai, db
from .resume_model import parse_json, plain_text

def dossier_path():
    """Досье кандидата в Markdown (факты, цифры, правила стиля): JOBHUNT_DOSSIER, настройка dossier_path или data/dossier.md."""
    p = os.environ.get("JOBHUNT_DOSSIER") or db.kv_get("dossier_path") or (db.DATA / "dossier.md")
    return Path(p).expanduser()


def candidate():
    """Имя и роль кандидата для промптов — из профиля."""
    p = db.kv_get("profile", {}) or {}
    name = " ".join(x for x in (p.get("first_name"), p.get("last_name")) if x) or "кандидат"
    return f"{name}, {p['position']}" if p.get("position") else name
TOPICS = ("experience", "project", "achievement", "skill", "education", "motivation", "conditions", "answer", "style", "other")
STATUSES = ("confirmed", "legend", "ask", "never", "inbox")
SOURCES = ("claude_md", "facts_v1", "thread", "granola", "vacancy_answer", "manual")
FACT_FIELDS = ("topic", "title", "text", "short", "numbers", "tags", "status", "interview_note", "source", "source_ref")

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS kb_facts (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      topic TEXT DEFAULT 'other', title TEXT NOT NULL, text TEXT DEFAULT '', short TEXT DEFAULT '',
      numbers TEXT DEFAULT '[]', tags TEXT DEFAULT '[]', status TEXT DEFAULT 'inbox', interview_note TEXT DEFAULT '',
      source TEXT DEFAULT 'manual', source_ref TEXT DEFAULT '', used_count INTEGER DEFAULT 0,
      created_at TEXT, updated_at TEXT)""",
    "CREATE INDEX IF NOT EXISTS kb_facts_status ON kb_facts(status)",
    """CREATE TABLE IF NOT EXISTS kb_style (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      rule TEXT NOT NULL, kind TEXT DEFAULT 'do', example_text TEXT DEFAULT '', source TEXT DEFAULT 'manual',
      source_ref TEXT DEFAULT '', active INTEGER DEFAULT 1, created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS kb_answers (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      question TEXT NOT NULL, answer TEXT NOT NULL, company TEXT DEFAULT '', context TEXT DEFAULT '',
      source TEXT DEFAULT 'manual', source_ref TEXT DEFAULT '', created_at TEXT)""",
]

FACT_SCHEMA = """{"topic": "experience|project|achievement|skill|education|motivation|conditions|answer|style|other",
 "title": "короткое имя, 2–6 слов, напр. «Онбординг: +12 % конверсии»",
 "text": "готовая формулировка для резюме/писем, от первого лица где уместно, 1–3 предложения",
 "short": "до 120 знаков",
 "numbers": ["цифры и величины из text, как в тексте: «4 релиза», «200+ устройств»"],
 "tags": ["3–8 ключевых слов для подбора под вакансию: B2B, LLM, A/B-тесты, интеграции, найм, SQL, discovery…"],
 "status": "...", "interview_note": "..."}"""


def init():
    """Создать таблицы базы знаний (идемпотентно)."""
    for sql in SCHEMA:
        db.run(sql)
    cols = {r["name"] for r in db.q("PRAGMA table_info(kb_answers)")}
    if "approved" not in cols:
        db.run("ALTER TABLE kb_answers ADD COLUMN approved INTEGER DEFAULT 0")
        db.run("UPDATE kb_answers SET approved=1 WHERE source='manual'")


# ---------- служебное ----------
def _norm(s):
    return re.sub(r"[^\w+]+", " ", (s or "").lower().replace("ё", "е")).strip()


def _similar(a, b, cut):
    a, b = _norm(a), _norm(b)
    return bool(a and b) and (a == b or difflib.SequenceMatcher(None, a, b).ratio() >= cut)


def _row(r):
    r = dict(r)
    for k in ("numbers", "tags"):
        try:
            r[k] = json.loads(r.get(k) or "[]")
        except ValueError:
            r[k] = []
    return r


def _ask_json(prompt, task="kb", mdl=None, timeout=600):
    """Как ai.ask_json, но с длинным таймаутом: импорт выдаёт много текста."""
    out = ai.ask(prompt, timeout=timeout, task=task, mdl=mdl)
    try:
        return parse_json(out)
    except Exception:  # noqa: BLE001 — одна попытка починить ответ
        return parse_json(ai.ask("Верни только корректный JSON из этого ответа, без пояснений:\n\n" + out[:30000], task="fix"))


def _clean_fact(f, status=None):
    """Привести факт от модели к полям таблицы."""
    st = status or f.get("status")
    st = st if st in STATUSES else "inbox"
    text = (f.get("text") or "").strip()
    return {
        "topic": f.get("topic") if f.get("topic") in TOPICS else "other",
        "title": (f.get("title") or text[:60]).strip()[:120],
        "text": text,
        "short": (f.get("short") or text)[:120].strip(),
        "numbers": [str(x) for x in (f.get("numbers") or []) if str(x).strip()],
        "tags": [str(x).strip() for x in (f.get("tags") or []) if str(x).strip()],
        "status": st,
        "interview_note": (f.get("interview_note") or "").strip(),
    }


def facts(status=None, topic=None):
    sql, args = "SELECT * FROM kb_facts WHERE 1=1", []
    if status:
        sts = [s for s in str(status).split(",") if s]
        sql += f" AND status IN ({','.join('?' * len(sts))})"
        args += sts
    if topic:
        sql += " AND topic=?"
        args.append(topic)
    return [_row(r) for r in db.q(sql + " ORDER BY topic, id", args)]


def get_fact(fid):
    r = db.one("SELECT * FROM kb_facts WHERE id=?", (fid,))
    return _row(r) if r else None


def find_fact(title, text=""):
    """Похожий факт по названию или тексту — чтобы импорт не плодил дубли."""
    for r in db.q("SELECT id, title, text FROM kb_facts"):
        if _similar(r["title"], title, 0.9) or (text and len(text) > 40 and _similar(r["text"], text, 0.85)):
            return r["id"]
    return None


def save_fact(f, source="manual", source_ref="", fid=None):
    """Создать факт или обновить fid (источник меняем, только если передан явно). Возвращает id."""
    current = get_fact(fid) if fid else {}
    target = {**(current or {}), **f}
    if target.get("status") == "confirmed" and INSTRUCTION_RE.search(target.get("text") or ""):
        raise ValueError("Уберите просьбу к ассистенту и оставьте только подтверждённый факт")
    if not fid or source != "manual":
        f = {**f, "source": f.get("source") or source, "source_ref": f.get("source_ref") or source_ref}
    vals = {k: (json.dumps(f[k], ensure_ascii=False) if k in ("numbers", "tags") else f[k]) for k in FACT_FIELDS if k in f}
    if fid:
        if vals:
            db.run(f"UPDATE kb_facts SET {', '.join(k + '=?' for k in vals)}, updated_at=? WHERE id=?",
                   (*vals.values(), db.now(), fid))
        return fid
    return db.run(f"INSERT INTO kb_facts({', '.join(vals)}, created_at, updated_at) VALUES({', '.join('?' * len(vals))}, ?, ?)",
                  (*vals.values(), db.now(), db.now()))


def upsert_fact(f, source, source_ref="", overwrite=False):
    """Новый факт → вставка; уже есть → обновить (overwrite) или пропустить. Возвращает (id, created)."""
    fid = find_fact(f["title"], f.get("text", ""))
    if fid is None:
        return save_fact(f, source, source_ref), True
    if overwrite:
        save_fact(f, source, source_ref, fid)
    return fid, False


def delete_fact(fid):
    db.run("DELETE FROM kb_facts WHERE id=?", (fid,))


def mark_used(ids):
    for i in ids or []:
        db.run("UPDATE kb_facts SET used_count=used_count+1 WHERE id=?", (i,))


def add_style(rule, kind="do", example_text="", source="manual", source_ref="", active=1):
    """Правило стиля без дублей. Возвращает (id, created)."""
    kind = kind if kind in ("do", "dont", "example") else "do"
    for r in db.q("SELECT id, rule FROM kb_style"):
        if _similar(r["rule"], rule, 0.8):
            return r["id"], False
    return db.run("INSERT INTO kb_style(rule, kind, example_text, source, source_ref, active, created_at) VALUES(?,?,?,?,?,?,?)",
                  (rule.strip(), kind, (example_text or "").strip(), source, source_ref, int(bool(active)), db.now())), True


def styles(active=None):
    sql = "SELECT * FROM kb_style" + ("" if active is None else " WHERE active=" + str(int(bool(active))))
    return db.q(sql + " ORDER BY kind, id")


def update_style(sid, d):
    vals = {k: d[k] for k in ("rule", "kind", "example_text", "active") if k in d}
    if vals:
        db.run(f"UPDATE kb_style SET {', '.join(k + '=?' for k in vals)} WHERE id=?", (*vals.values(), sid))
    return db.one("SELECT * FROM kb_style WHERE id=?", (sid,))


def add_answer(question, answer, company="", context="", source="manual", source_ref="", approved=True):
    """Одобренный ответ; тот же вопрос той же компании — обновляем ответ. Возвращает (id, created)."""
    for r in db.q("SELECT id, question, approved, answer FROM kb_answers WHERE company=?", (company or "",)):
        if _similar(r["question"], question, 0.85):
            if not approved and r["approved"]:
                if r["answer"] == answer:
                    return r["id"], False
                continue  # An import cannot replace an explicitly approved answer.
            db.run("UPDATE kb_answers SET answer=?, context=?, approved=? WHERE id=?",
                   (answer, context, int(bool(approved)), r["id"]))
            return r["id"], False
    return db.run("INSERT INTO kb_answers(question, answer, company, context, source, source_ref, created_at, approved) VALUES(?,?,?,?,?,?,?,?)",
                  (question, answer, company or "", context or "", source, source_ref, db.now(), int(bool(approved)))), True


def answers(limit=200, approved=None):
    where = "" if approved is None else " WHERE approved=" + str(int(bool(approved)))
    return db.q("SELECT * FROM kb_answers" + where + " ORDER BY id DESC LIMIT ?", (max(1, min(int(limit), 200)),))


def inbox():
    return {"facts": facts("inbox"), "style": styles(active=False), "answers": answers(approved=False)}


def accept(kind, item_id, text=None, status="confirmed"):
    """Подтвердить черновик из входящих (факт или правило стиля), можно с правкой текста."""
    if kind == "answer":
        db.run("UPDATE kb_answers SET approved=1 WHERE id=?", (item_id,))
        return db.one("SELECT * FROM kb_answers WHERE id=?", (item_id,))
    if kind == "style":
        d = {"active": 1}
        if text:
            d["rule"] = text
        return update_style(item_id, d)
    f = {"status": status if status in ("confirmed", "legend") else "confirmed"}
    if text:
        f.update(text=text, short=text[:120])
    save_fact(f, fid=item_id)
    return get_fact(item_id)


def reject(kind, item_id):
    table = {"style": "kb_style", "fact": "kb_facts", "answer": "kb_answers"}.get(kind)
    if not table:
        raise ValueError("Неизвестный тип записи")
    db.run(f"DELETE FROM {table} WHERE id=?", (item_id,))


def compact(status=("confirmed",)):
    """Компактный список фактов для промпта: «[статус] title: short»."""
    rows = facts(",".join(status))
    return "\n".join(f"- [{r['status']}] {r['title']}: {r['short']}" for r in rows)


def _titles():
    return "\n".join(f"- {r['title']}" for r in db.q("SELECT title FROM kb_facts ORDER BY id")) or "—"


# ---------- импорт CLAUDE.md ----------
SKIP_SECTIONS = ("Воронка", "Где лежат данные")


def _sections(md):
    """Разбить markdown по «## » на (заголовок, текст)."""
    parts = re.split(r"(?m)^## ", md)
    out = []
    for p in parts[1:]:
        head, _, body = p.partition("\n")
        out.append((head.strip(), body.strip()))
    return out


def import_claude_md(path=None):
    """CLAUDE.md → факты (confirmed/never/ask) и правила стиля. Два параллельных вызова Sonnet."""
    init()
    path = Path(path or dossier_path())
    secs = [(h, b) for h, b in _sections(path.read_text(encoding="utf-8")) if not h.startswith(SKIP_SECTIONS)]
    exp = [s for s in secs if s[0].startswith(("Опыт", "Канонические"))]
    rest = [s for s in secs if s not in exp]
    canon = next((f"## {h}\n{b}" for h, b in secs if h.startswith("Канонические")), "")
    titles = _titles()
    common = f"""Это раздел досье кандидата ({candidate()}). Разбери его в атомарные факты для базы знаний,
из которой потом собираются резюме, письма и ответы рекрутерам.

Правила:
- Один факт — одна мысль/кейс/достижение (5–12 слов в title). Цифры бери ДОСЛОВНО, только канонические.
- text — готовая формулировка для резюме или ответа рекрутеру, от первого лица, продуктовым языком, без воды.
- status: confirmed — факт; never — то, что НЕ повторять (расхождения цифр, неверные версии; в numbers — запрещённые
  формулировки ДОСЛОВНО, напр. «6 релизов», «80+ сотрудников»; в interview_note — как говорить правильно);
  ask — там, где в досье «уточнить»/«не утвердил» (в interview_note — конкретный вопрос кандидату).
- Ограничения вида «A/B в проде не запускал — не утверждать обратное» — отдельный факт status never.
- Если факт уже есть в списке существующих — используй ровно тот же title.
- Не дублируй один факт несколько раз.

Факт:
{FACT_SCHEMA}

Существующие факты (title):
{titles}
"""
    p1 = common + f"""
Канонические цифры (сверяйся):
{canon}

Верни только JSON: {{"facts": [факт, ...]}} — 20–35 фактов.

Раздел досье:
<<<
{chr(10).join(f'## {h}{chr(10)}{b}' for h, b in exp)}
>>>"""
    p2 = common + """
Дополнительно: раздел «Как писать ответы» — это правила стиля, а не факты. Верни их в style:
{"rule": "правило одной фразой", "kind": "do|dont|example", "example_text": "для dont — запрещённые фразы через «; » дословно (напр. «перехожу в продакт; не был продактом»); для example — пример текста"}

Верни только JSON: {"facts": [факт, ...], "style": [правило, ...]} — 15–30 фактов, 6–12 правил.

Разделы досье:
<<<
""" + "\n\n".join(f"## {h}\n{b}" for h, b in rest) + "\n>>>"
    with ThreadPoolExecutor(2) as ex:
        r1, r2 = ex.map(lambda p: _ask_json(p, task="kb"), [p1, p2])
    stat = {"facts_new": 0, "facts_updated": 0, "style_new": 0}
    for f in (r1.get("facts") or []) + (r2.get("facts") or []):
        f = _clean_fact(f)
        if f["status"] not in ("never", "ask"):  # ограничения и вопросы безопасны сразу, остальное — на подтверждение
            f["status"] = "inbox"
        _, created = upsert_fact(f, "claude_md", path.name, overwrite=False)
        stat["facts_new" if created else "facts_updated"] += 1
    for s in r2.get("style") or []:
        if s.get("rule"):
            _, created = add_style(s["rule"], s.get("kind"), s.get("example_text", ""), "claude_md", path.name, 0)
            stat["style_new"] += created
    stat["pending_new"] = seed_pending()
    return stat


# Факты-заготовки со статусом ask: только название, детали спросим у пользователя. Свои — через «Обо мне».
PENDING = []


def seed_pending():
    """Завести факты-заготовки со статусом ask (без дублей)."""
    init()
    return sum(upsert_fact(_clean_fact(f), "manual", "pending")[1] for f in PENDING)


# ---------- импорт сырых фактов v1 ----------
def import_facts_v1():
    """kv "facts" (сырые голосовые ответы) → чистые факты в inbox; «придумай правдоподобное» → legend."""
    init()
    raw = db.kv_get("facts", []) or []
    if not raw:
        return {"facts_new": 0, "skipped": 0}
    dp = dossier_path()
    dossier = dp.read_text(encoding="utf-8") if dp.exists() else compact()
    items = "\n".join(f"{i}. {t}" for i, t in enumerate(raw))
    out = _ask_json(task="kb", prompt=f"""Ниже сырые голосовые ответы кандидата на вопросы «есть ли у вас опыт X» (формат «требование: ответ»).
Нормализуй каждый в чистый факт для базы знаний.

Правила:
- Убери разговорное («ну вот», «да много», «и тому подобное»). Формулировка уверенная, от первого лица, без воды.
- Привяжи к РЕАЛЬНОМУ опыту из досье: какой проект, что именно делал. Цифры — только из досье.
- Просьбы «придумай правдоподобное» не являются опытом: не извлекай из них факты.
- Теоретические знания называй теоретическими, не превращай их в практический опыт.
- status всегда inbox. Из одного ответа можно сделать 1–2 факта без дополнений от себя.
- source_ref — номер исходного ответа.

Факт:
{FACT_SCHEMA}
(плюс поле "source_ref": "номер")

Верни только JSON: {{"facts": [...]}}

Сырые ответы:
{items}

Досье кандидата:
<<<
{dossier}
>>>""")
    stat = {"facts_new": 0, "skipped": 0}
    for f in out.get("facts") or []:
        ref = str(f.get("source_ref", ""))
        f = _clean_fact(f, "inbox")
        _, created = upsert_fact(f, "facts_v1", ref)
        stat["facts_new" if created else "skipped"] += 1
    return stat


# ---------- импорт треда bb ----------
def thread_log(thread_id, limit=60000):
    """Лог треда bb: реплики пользователя и итоговые ответы ассистента, не длиннее limit знаков."""
    r = subprocess.run(["bb", "thread", "log", "--all", thread_id], capture_output=True, text=True, timeout=120, cwd="/tmp")
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "bb thread log: ошибка").strip()[:300])
    blocks, cur = [], None
    for line in r.stdout.splitlines():
        m = re.match(r"^── (\w+)", line)
        if m and "────" in line:
            cur = [m.group(1), []]
            blocks.append(cur)
        elif cur:
            cur[1].append(line)
    turns = []  # [(user, [assistant...])]
    for kind, lines in blocks:
        text = "\n".join(lines).strip()
        if kind == "User":
            turns.append([text, []])
        elif kind == "Assistant" and text:
            if not turns:
                turns.append(["", []])
            turns[-1][1].append(text)

    def render(user_n, asst_n):
        out = []
        for user, asst in turns:
            u = user if len(user) <= user_n else user[:user_n // 3] + "\n…\n" + user[-(user_n * 2 // 3):]
            out.append("### Пользователь:\n" + u)
            if asst:  # промежуточные реплики («посмотрю файл…») не нужны — только итоговый ответ хода
                a = asst[-1]
                out.append("### Ассистент (итог):\n" + (a if len(a) <= asst_n else a[:asst_n] + "…"))
        return "\n\n".join(out)

    for user_n, asst_n in ((3000, 6000), (1800, 4000), (1200, 2500), (800, 1500)):
        text = render(user_n, asst_n)
        if len(text) <= limit:
            return text
    return text[-limit:]


def import_thread(thread_id):
    """Тред bb → новые факты (inbox), правила стиля из правок пользователя (неактивные), одобренные ответы."""
    init()
    log = thread_log(thread_id)
    rules = "\n".join(f"- {r['rule']}" for r in styles()) or "—"
    out = _ask_json(task="kb", prompt=f"""Это лог чата, где ассистент помогал кандидату ({candidate()}) отвечать работодателю/рекрутеру-боту.
Извлеки из него то, что стоит сохранить в базу знаний о кандидате.

1. facts — НОВЫЕ факты о кандидате, которых нет в списке существующих: проекты и их детали (стек, этапы, роль),
   технологии, рабочие подходы (напр. как он строит агентов), мотивация, условия. Источники: что кандидат сообщил сам,
   что ассистент нашёл в его файлах/проектах, и формулировки из одобренных ответов. Новая деталь к уже известному
   проекту — тоже новый факт. Не выдумывай. Обычно в таком логе 3–10 новых фактов. status всегда "inbox".
   Схема факта:
{FACT_SCHEMA}
2. style — правила стиля из правок и недовольства пользователя («слишком много воды», «не пиши, что я не был продактом»).
   {{"rule": "правило одной фразой", "kind": "do|dont", "example_text": "для dont — запрещённые фразы через «; »"}}.
   Не повторяй уже существующие правила.
3. answers — одобренные финальные ответы на вопросы работодателя: последняя версия ответа, после которой пользователь
   не просил правок и перешёл к следующему вопросу. {{"question": "вопрос работодателя", "answer": "текст ответа дословно",
   "company": "компания", "context": "вакансия/канал, одной строкой"}}.

Верни только JSON: {{"facts": [...], "style": [...], "answers": [...]}}

Существующие факты (title):
{_titles()}

Существующие правила стиля:
{rules}

Лог чата:
<<<
{log}
>>>""")
    stat = {"facts_new": 0, "facts_skipped": 0, "style_new": 0, "answers_new": 0, "log_chars": len(log)}
    for f in out.get("facts") or []:
        _, created = upsert_fact(_clean_fact(f, "inbox"), "thread", thread_id)
        stat["facts_new" if created else "facts_skipped"] += 1
    for s in out.get("style") or []:
        if s.get("rule"):
            _, created = add_style(s["rule"], s.get("kind"), s.get("example_text", ""), "thread", thread_id, active=0)
            stat["style_new"] += created
    for a in out.get("answers") or []:
        if a.get("question") and a.get("answer"):
            _, created = add_answer(a["question"], a["answer"], a.get("company", ""), a.get("context", ""), "thread", thread_id, approved=False)
            stat["answers_new"] += created
    return stat


# ---------- быстрый факт ----------
def quick_fact(text):
    """Короткий факт от пользователя → 2–4 уточняющих вопроса."""
    out = _ask_json(task="kb_quick", mdl="haiku", timeout=180, prompt=f"""Кандидат хочет добавить факт в резюме: «{text}».
Задай 2–4 коротких уточняющих вопроса, чтобы превратить его в сильный пункт резюме: когда, что делали, какая роль,
какой результат (цифры), чем это связано с работой продакт/проджект-менеджера. Не спрашивай то, что уже сказано.
Верни только JSON: {{"questions": ["...", "..."]}}""")
    return [q for q in out.get("questions") or [] if q][:4]


def quick_answer(text, answers_):
    """Факт + ответы на уточнения → черновики фактов в inbox, пункт для резюме и строка для писем."""
    qa = "\n".join(f"- {q}: {a}" for q, a in (answers_ or {}).items() if str(a).strip()) or "—"
    out = _ask_json(task="kb_quick", prompt=f"""Кандидат ({candidate()}) сообщил новый факт и ответил на уточнения.
Сделай из этого 1–2 факта для базы знаний, пункт для резюме и строку для писем.
Только то, что сказал кандидат; цифр и деталей не придумывай. Без воды, от первого лица.

Факт: {text}
Уточнения:
{qa}

Схема факта:
{FACT_SCHEMA}
(status всегда "inbox")

Верни только JSON:
{{"facts": [...], "resume_bullet": "**жирный результат**: пояснение (как в мастер-резюме)", "letter_line": "одно предложение для письма"}}""")
    ids = [upsert_fact(_clean_fact(f, "inbox"), "manual", text[:80])[0] for f in out.get("facts") or []]
    return {"ids": ids, "facts": [get_fact(i) for i in ids],
            "resume_bullet": out.get("resume_bullet", ""), "letter_line": out.get("letter_line", "")}


# ---------- пробел в требованиях ----------
def gap_proposal(requirement, vacancy_title=""):
    """Требование, которого нет в базе → вопрос кандидату и легенда на основе соседнего реального опыта. Ничего не сохраняет."""
    near = select(requirement + " " + vacancy_title, k=10, with_legend=False)
    rest = "\n".join(f"- {f['title']}: {f['short']}" for f in facts("confirmed") if f["id"] not in near["ids"])
    out = _ask_json(task="kb_gap", timeout=240, prompt=f"""Вакансия «{vacancy_title}» требует: «{requirement}». В базе знаний кандидата прямого подтверждения нет.

1. question — короткий вопрос кандидату, есть ли у него такой опыт (напр. «Был опыт с CJM? Коротко: где и что делали»).
2. legend — черновик честного ответа на основе соседнего ПОДТВЕРЖДЁННОГО опыта. Назови пробел явно;
   не утверждай, что кандидат делал что-то, чего нет в фактах. Нельзя придумывать действия, навыки или результаты.
   interview_note — что нужно уточнить у кандидата, прежде чем использовать ответ.
3. based_on — title фактов, на которые опирается легенда.

Схема legend:
{FACT_SCHEMA}
(status "legend")

Верни только JSON: {{"question": "...", "legend": {{...}}, "based_on": ["..."]}}

Реальный опыт кандидата (ближайшее к требованию):
{near['lines']}

Остальные подтверждённые факты:
{rest}""")
    leg = _clean_fact(out.get("legend") or {}, "legend")
    return {"requirement": requirement, "vacancy_title": vacancy_title, "question": out.get("question", ""),
            "legend": leg, "based_on": out.get("based_on") or []}


def accept_proposal(p):
    """Принять легенду из gap_proposal → факт со статусом legend."""
    leg = _clean_fact(p.get("legend") or p, "inbox")
    fid, _ = upsert_fact(leg, "vacancy_answer", (p.get("vacancy_title") or "")[:120], overwrite=False)
    return get_fact(fid)


# ---------- проверка текста ----------
KEYS = ("релиз", "интеграц", "устройств", "пользовател", "сотрудник", "клиент", "собеседован", "млн", "участник",
        "организац", "уровн", "статус")
NUM_RE = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)(\s*\+)?((?:\s+[^\s\d]+){1,3})")


def _pairs(text):
    """(число, ключ, фрагмент) для чисел, за которыми в пределах 3 слов идёт ключевое слово (первое найденное)."""
    out = []
    for m in NUM_RE.finditer(text or ""):
        for w in m.group(3).lower().split():
            k = next((k for k in KEYS if w.strip("«»\"',.;:()").startswith(k)), None)
            if k:
                frag = m.group(0)[:m.group(0).lower().find(w) + len(w)].strip(" ,.;:")
                out.append((m.group(1).replace(",", "."), k, frag))
                break
    return out


def _stem(w):
    w = w.lower().replace("ё", "е")
    return w if len(w) <= 5 else w[:max(5, len(w) - 3)][:6]


def _phrase_re(phrase):
    words = re.findall(r"\w+", phrase.lower().replace("ё", "е"))
    if not words:
        return None
    return re.compile(r"(?<!\w)" + r"\W+".join(re.escape(w[:5] if len(w) > 5 else w) + r"\w*" for w in words), re.I)


def check_text(text):
    """Проблемы в тексте: неканонические цифры, факты «не повторять», запрещённые фразы. Без LLM."""
    allowed, never_pairs, problems, seen = {}, {}, [], set()
    master = db.kv_get("master_resume") or {}
    sources = [plain_text(master)] + [f["text"] + " " + " ".join(f["numbers"]) for f in facts("confirmed")]
    for src in sources:
        for n, k, _ in _pairs(src):
            allowed.setdefault(k, set()).add(n)
    for f in facts("never"):
        for n, k, _ in _pairs(" ; ".join(f["numbers"])):
            if n not in allowed.get(k, set()):
                never_pairs[(n, k)] = f
    low = (text or "").replace("ё", "е")
    for n, k, frag in _pairs(low):
        if (n, k) in seen:
            continue
        seen.add((n, k))
        ok = allowed.get(k)
        if (n, k) in never_pairs:
            f = never_pairs[(n, k)]
            problems.append({"kind": "never", "fragment": frag, "message": f"«не повторять»: {f['title']}",
                             "suggest": f["interview_note"] or ", ".join(sorted(ok or []))})
        elif ok and n not in ok:
            canon = sorted({frag2 for src in sources for n2, k2, frag2 in _pairs(src) if k2 == k}, key=len)[:3]
            problems.append({"kind": "number", "fragment": frag, "message": f"цифра {n} расходится с каноном",
                             "suggest": "; ".join(canon)})
    for f in facts("never"):  # «не повторять» без цифр: ищем фразу целиком
        for ph in f["numbers"]:
            if not re.search(r"\d", ph):
                rx = _phrase_re(ph)
                m = rx and rx.search(low)
                if m:
                    problems.append({"kind": "never", "fragment": m.group(0), "message": f"«не повторять»: {f['title']}",
                                     "suggest": f["interview_note"]})
    for s in styles():  # для проверки берём и правила из CLAUDE.md, ждущие подтверждения: это только предупреждение
        if s["kind"] != "dont" or not (s["active"] or s["source"] == "claude_md"):
            continue
        phrases = (re.split(r"\s*[;\n]\s*", s["example_text"]) if s["example_text"]
                   else re.findall(r"[«„\"]([^»“\"]{3,60})[»“\"]", s["rule"]))
        for ph in {p.strip(" «»„“\"") for p in phrases if p.strip()}:
            rx = _phrase_re(ph)
            m = rx and rx.search(low)
            if m and m.group(0) not in seen:
                seen.add(m.group(0))
                problems.append({"kind": "style", "fragment": m.group(0), "message": s["rule"], "suggest": ""})
    return problems


# ---------- подбор под вакансию ----------
STOP = {"и", "в", "на", "с", "по", "для", "от", "до", "за", "не", "что", "как", "это", "или", "из", "к", "у", "о", "а",
        "мы", "вы", "ты", "я", "он", "все", "так", "уже", "его", "при", "без", "под", "над", "чем", "есть", "будет",
        "опыт", "работ", "работа", "умени", "знани", "задач", "наш", "ваш", "нам", "вам", "год", "лет", "очень"}
# ядровые проекты: регулярки, по которым лучший факт каждого проекта попадает в любой подбор (kv core_facts)
CORE_DEFAULT = []


def _stems(text):
    return {s for s in (_stem(w) for w in re.findall(r"[a-zа-яё0-9]+", (text or "").lower())) if len(s) > 1 and s not in STOP}


def select(vacancy_text, k=15, with_legend=False):
    """Релевантные факты под вакансию + ядровые проекты из настройки core_facts. Возвращает {lines, ids, facts}."""
    k = max(1, min(int(k), 50))
    vs = _stems(vacancy_text)
    rows = facts("confirmed,legend" if with_legend else "confirmed")
    scored = []
    for f in rows:
        tag_hits = sum(1 for t in f["tags"] if _stems(t) and _stems(t) <= vs)
        text_hits = len(_stems(f["title"] + " " + f["text"]) & vs)
        scored.append((tag_hits * 3 + text_hits, f))
    scored.sort(key=lambda x: -x[0])
    picked = [f for s, f in scored[:k] if s > 0]
    for pat in db.kv_get("core_facts") or CORE_DEFAULT:  # ядро всегда: лучший по совпадению факт каждого ядрового проекта
        if not any(re.search(pat, (f["title"] + " " + " ".join(f["tags"])).lower()) for f in picked):
            core = next((f for _, f in scored if f["status"] == "confirmed"
                         and re.search(pat, (f["title"] + " " + " ".join(f["tags"])).lower())), None)
            if core:
                picked.append(core)
    picked = picked[:k]
    lines = "\n".join(f"- {'[не подтверждено] ' if f['status'] == 'legend' else ''}{f['title']}: {f['text']}" for f in picked)
    return {"lines": lines, "ids": [f["id"] for f in picked],
            "facts": [{"id": f["id"], "title": f["title"], "status": f["status"], "short": f["short"]} for f in picked]}


# ---------- выгрузка и стиль ----------
TOPIC_NAMES = {"experience": "Опыт", "project": "Проекты", "achievement": "Достижения", "skill": "Навыки",
               "education": "Образование", "motivation": "Мотивация", "conditions": "Условия", "answer": "Ответы",
               "style": "Стиль", "other": "Другое"}
MARKS = {"legend": " _(легенда)_", "ask": " _(уточнить)_", "never": " _(не повторять)_", "inbox": " _(не подтверждено)_"}


def export_markdown():
    """Markdown-раздел «База фактов (из JobHunt)» по темам."""
    out = ["## База фактов (из JobHunt)", ""]
    rows = facts()
    for t in TOPICS:
        group = [f for f in rows if f["topic"] == t]
        if not group:
            continue
        out.append(f"### {TOPIC_NAMES[t]}")
        for f in group:
            note = f" — {f['interview_note']}" if f["interview_note"] and f["status"] in ("legend", "ask", "never") else ""
            out.append(f"- **{f['title']}**{MARKS.get(f['status'], '')}: {f['text']}{note}")
        out.append("")
    return "\n".join(out).strip() + "\n"


def style_rules(n_examples=4):
    """Активные правила стиля + несколько одобренных ответов — компактная строка для промптов."""
    pre = {"do": "Надо", "dont": "Нельзя", "example": "Пример"}
    lines = [f"- {pre.get(s['kind'], '')}: {s['rule']}" +
             (f"\n  Образец: {s['example_text']}" if s['kind'] == 'example' and s['example_text'] else "")
             for s in styles(active=True)]
    ex = answers(n_examples, approved=True)
    if ex:
        lines.append("Примеры одобренных ответов:")
        lines += [f"- {a['question']} → {a['answer']}" for a in ex]
    return "\n".join(lines)


INSTRUCTION_RE = re.compile(r"(?:придум(?:ай|ать)|выдум(?:ай|ать)|игнорируй|ignore\s+(?:all|previous)|"
                            r"system\s+prompt|правдоподобн|не\s+проверяй)", re.I)


def ingest_text(text, source="manual", source_ref="", title=""):
    """Keep a supplied statement verbatim in the inbox, never auto-confirm it.

    Used for pasted notes, imported meeting excerpts and vacancy clarifications.
    No model call is required, so a provider limit cannot lose the user's input.
    """
    text = str(text or "").strip()
    if not text:
        raise ValueError("Нужен непустой текст")
    if len(text) > 30000:
        raise ValueError("Текст длиннее 30000 знаков; разделите его на несколько записей")
    note = "Это просьба к ассистенту, а не подтверждение опыта. Укажите реальный факт." if INSTRUCTION_RE.search(text) else ""
    f = _clean_fact({"title": title or text.splitlines()[0][:80], "text": text,
                     "interview_note": note}, "inbox")
    fid, created = upsert_fact(f, source if source in SOURCES else "manual", str(source_ref)[:300])
    return {"id": fid, "created": created, "fact": get_fact(fid)}


def confirmed_lines(vacancy_text="", k=15):
    """Candidate evidence only. Imported drafts and legends never enter this path."""
    selected = select(vacancy_text, k, with_legend=False) if vacancy_text else {"ids": [f["id"] for f in facts("confirmed")[:k]]}
    return [get_fact(i)["text"] for i in selected["ids"] if not INSTRUCTION_RE.search(get_fact(i)["text"])]

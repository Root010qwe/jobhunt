"""Живой прогон app/kb.py на копии базы:

  mkdir -p /tmp/kb_test && cp data/jobhunt.db /tmp/kb_test/ && JOBHUNT_DATA=/tmp/kb_test .venv/bin/python tools/test_kb.py [шаги]

Шаги (по умолчанию все): md v1 thread check select quick gap api
"""
import os
import sys
import time
from pathlib import Path

if not os.environ.get("JOBHUNT_DATA"):
    sys.exit("Задайте JOBHUNT_DATA — тест пишет в базу, боевую трогать нельзя")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import db, kb  # noqa: E402

assert db.DB_PATH.resolve() != (db.ROOT / "data" / "jobhunt.db").resolve(), "это боевая база"
STEPS = sys.argv[1:] or ["md", "v1", "thread", "check", "select", "quick", "gap", "api"]
T0 = time.time()


def step(name, title):
    on = name in STEPS
    if on:
        print(f"\n== {title} ({time.time() - T0:.0f}s)")
    return on


def counts():
    n = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM kb_facts GROUP BY status")}
    st = db.one("SELECT COUNT(*) n, SUM(active) a FROM kb_style")
    return f"факты {n}; правила {st['n']} (активных {st['a'] or 0}); ответы {db.one('SELECT COUNT(*) n FROM kb_answers')['n']}"


kb.init()
kb.init()  # идемпотентно
print("база:", db.DB_PATH, "|", counts())

if step("md", "import_claude_md"):
    print(kb.import_claude_md(), "|", counts())
    for f in kb.facts()[:6]:
        print(f"  [{f['status']}] {f['title']} — {f['short']}")
    for f in kb.facts("never,ask"):
        print(f"  [{f['status']}] {f['title']}: {f['numbers']} | {f['interview_note'][:90]}")

if step("md", "подтверждение (имитация пользователя на копии): факты и правила из CLAUDE.md"):
    for f in kb.facts("inbox"):
        if f["source"] == "claude_md":
            kb.accept("fact", f["id"])
    for s in kb.styles(active=False):
        if s["source"] == "claude_md":
            kb.accept("style", s["id"])
    print(" ", counts())

if step("v1", "import_facts_v1"):
    print(kb.import_facts_v1(), "|", counts())
    for f in kb.facts("legend,inbox"):
        if f["source"] == "facts_v1":
            print(f"  [{f['status']}] {f['title']} — {f['short']}" + (f" | {f['interview_note'][:90]}" if f["interview_note"] else ""))

if step("thread", "import_thread thr_d68cw43vb8"):
    print(kb.import_thread("thr_d68cw43vb8"), "|", counts())
    for f in kb.facts("inbox"):
        if f["source"] == "thread":
            print(f"  факт: {f['title']} — {f['short']}")
    for s in kb.styles(active=False):
        print(f"  стиль ({s['kind']}): {s['rule'][:110]}")
    for a in kb.answers(10):
        print(f"  ответ [{a['company']}] {a['question'][:60]} → {a['answer'][:90]}…")

if step("check", "check_text"):
    probs = kb.check_text("Провёл 6 релизов, 2000+ устройств, 80+ сотрудников, перехожу в продакт")
    for p in probs:
        print(f"  {p['kind']}: «{p['fragment']}» — {p['message'][:80]} → {p['suggest'][:80]}")
    assert 3 <= len(probs) <= 5, f"ожидали 3–4 проблемы, нашли {len(probs)}"
    assert not kb.check_text("4 релиза подряд, 7 интеграций, 200+ устройств, 2000+ пользователей, 60+ сотрудников"), "ложное срабатывание"

if step("select", "select"):
    for name, text in [
        ("AI-продукт", "Менеджер продукта AI-ассистента. LLM, RAG, AI-агенты, промпт-инжиниринг, гипотезы, метрики, A/B, работа с данными и SQL."),
        ("B2B Wi-Fi", "Менеджер продукта Wi-Fi для бизнеса (B2B). Интеграции с оборудованием, корпоративные клиенты, сети, roadmap, работа с подрядчиками, unit-экономика."),
    ]:
        r = kb.select(text, k=8)
        print(f"  {name}: {len(r['ids'])} фактов")
        for f in r["facts"]:
            print(f"    [{f['status']}] {f['title']}")
    print("  style_rules:\n    " + kb.style_rules().replace("\n", "\n    ")[:900])
    md = kb.export_markdown()
    print(f"  export_markdown: {len(md)} знаков, {md.count(chr(10) + '- ')} пунктов")

if step("quick", "quick_fact"):
    for q in kb.quick_fact("победил на хакатоне Альфа-Банка"):
        print("  ?", q)

if step("gap", "gap_proposal"):
    p = kb.gap_proposal("опыт построения CJM", "Менеджер продукта")
    print("  вопрос:", p["question"])
    print("  легенда:", p["legend"]["text"])
    print("  как объяснить:", p["legend"]["interview_note"])
    print("  опора:", p["based_on"])
    assert not db.one("SELECT id FROM kb_facts WHERE source='vacancy_answer'"), "gap_proposal не должен сохранять"

if step("api", "API (TestClient, без LLM)"):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app import kb_api
    app = FastAPI()
    app.include_router(kb_api.router)
    c = TestClient(app)
    f = c.post("/api/kb/facts", json={"title": "Тест: факт", "text": "Тестовый факт", "tags": ["тест"]}).json()
    assert c.patch(f"/api/kb/facts/{f['id']}", json={"status": "inbox"}).json()["status"] == "inbox"
    acc = c.post(f"/api/kb/inbox/fact/{f['id']}/accept", json={"text": "Тестовый факт (правка)", "status": "legend"}).json()
    assert acc["status"] == "legend" and acc["source"] == "manual", acc
    assert c.delete(f"/api/kb/facts/{f['id']}").json()["ok"]
    inb = c.get("/api/kb/inbox").json()
    print(f"  inbox: {len(inb['facts'])} фактов, {len(inb['style'])} правил")
    print("  check:", len(c.post("/api/kb/check", json={"text": "6 релизов"}).json()), "| select:",
          len(c.get("/api/kb/select", params={"text": "IoT B2B"}).json()["ids"]), "| export:",
          c.get("/api/kb/export").headers["content-type"], "| facts:", len(c.get("/api/kb/facts?status=confirmed").json()))

print("\n== итог:", counts())
for r in db.q("SELECT task, model, COUNT(*) n, ROUND(SUM(cost_usd), 3) usd, SUM(input_tokens) tin, SUM(output_tokens) tout "
              "FROM ai_usage WHERE task LIKE 'kb%' OR task='fix' GROUP BY task, model"):
    print(f"  {r['task']}/{r['model']}: {r['n']} вызовов, ${r['usd']}, вход {r['tin']}, выход {r['tout']}")
print(f"готово за {time.time() - T0:.0f}s")

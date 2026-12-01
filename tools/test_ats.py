"""Живой тест банка, компактного плана и ATS на копии jobhunt.db.

JOBHUNT_DATA=/tmp/ats_test .venv/bin/python -B tools/test_ats.py
--reuse-bank продолжает прогон на копии, где банк уже сгенерирован и записан.
"""
import argparse
import json
import os
import sys
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = Path("/tmp/ats_test")
sys.path.insert(0, str(ROOT))


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def local_checks(ats, bank, master):
    base = bank.build_bank(master, with_variants=False)
    assert base == bank.build_bank(deepcopy(master), with_variants=False)
    assert all(len(point["variants"]) == 1 for point in base["points"].values())
    assert bank.numbers("200+ из 2 000, за 3 месяца на n8n") == {"200+", "2000", "3"}
    assert bank.numbers("20+ устройств") != bank.numbers("20 устройств")

    old_master = {"extra": ["**Первый**: 20 задач", "**Второй**: 4 отчёта"]}
    new_master = {"extra": [old_master["extra"][1], "**Новый**: 5 документов"]}
    with patch.object(bank.ai, "ask_json", return_value={"p2": {"tags": ["отчёты"], "variants": [
        {"accent": "project", "text": "**Отчётность**: подготовил 4 отчёта"},
        {"accent": "product", "text": "**Отчётность**: подготовил 7 отчётов"},
    ]}}) as ask:
        cached = bank.build_bank(old_master)
        assert ask.call_args.kwargs["task"] == "bank" and ask.call_count == 1
        with patch.object(bank.db, "kv_get", side_effect=[new_master, cached]), patch.object(bank.db, "kv_set") as save:
            refreshed = bank.get_bank()
        assert ask.call_count == 1
        assert len(refreshed["points"]["p1"]["variants"]) == 2
        assert refreshed["points"]["p1"]["tags"] == ["отчёты"]
        assert len(refreshed["points"]["p2"]["variants"]) == 1
        save.assert_called_once_with(bank.CACHE_KEY, refreshed)

    fixture_plan = {"order": {"extra": ["p2", "p3", "p2"]}, "variant": {"p2": 1},
                    "rewrite": {"p2": "**Отчётность**: 40 отчётов"},
                    "extra_bullets": ["Придуманный факт", "**Подтверждённый**: факт"]}
    with patch.object(bank.ai, "ask_json", return_value=fixture_plan) as ask:
        selected = bank.tailor_plan(cached, old_master, "Вакансия", "Лаборатория", "Менеджер",
                                    ["Подтверждённый: факт"], "Кратко")
        assert ask.call_args.kwargs["task"] == "tailor" and ask.call_count == 1
    assert selected["order"] == {"extra": ["p2"]} and not selected["rewrite"]
    composed = bank.assemble(old_master, cached, selected)
    assert composed["extra"] == ["**Отчётность**: подготовил 4 отчёта"]
    assert composed["initiatives"]["bullets"] == ["**Подтверждённый**: факт"]

    for pid, point in base["points"].items():
        if not bank.numbers(point["variants"][0]["text"]):
            continue
        key = point["location"]["key"]
        plan = {"order": {key: [pid]}, "rewrite": {pid: "Из 9999999 пользователей."}}
        result = bank.assemble(master, base, plan)
        assert "9999999" not in json.dumps(result, ensure_ascii=False)
        break

    fixture = {
        "contacts": ["test@example.org", "+7 (900) 123-45-67"],
        "experience": [{"company": "Тест", "period": "2025–2026", "position": "Менеджер проектов",
                        "bullets": ["4 релиза, 7 интеграций, ~30 участников из 6 организаций.",
                                    "200+ устройств и 2 000+ пользователей, 25+ статусов.",
                                    "Запустил MVP за 3 месяца, найм за 2 недели, бюджет 60 млн.",
                                    "5 клиентов, 70+ собеседований, 60+ сотрудников, своя команда 13."]}],
        "education": [{"org": "Вуз", "period": "2020–2024", "degree": "Бакалавр"}],
        "skills": [{"group": "Управление", "items": "A/B-тестирование, SQL, риск-менеджмент"}],
    }
    description = "<p>Требования:</p><li>A/B-тесты, риски, моделирование данных.</li><p>Условия:</p>"
    assert "моделирование данных" in ats._keywords(description, [])
    result = ats.check(fixture, description, ["SQL"], letter="Изучаю. Довёл до приёмки 8 интеграций.")
    assert "A/B-тесты" in result["coverage"]["found"]
    assert [issue["kind"] for issue in result["issues"]] == ["phrases", "numbers"], result["issues"]
    assert "интеграции" in result["issues"][1]["message"]
    with patch.object(bank.ai, "ask_json", return_value={"headline": "Новая шапка"}) as ask:
        edited = bank.apply_request({"headline": "Старая", "order": {"extra": ["p1"]}}, "Замени заголовок")
        assert edited["headline"] == "Новая шапка" and edited["order"] == {"extra": ["p1"]}
        assert ask.call_args.kwargs["task"] == "edit" and ask.call_count == 1
    return base


def live_test(db, rm, ats, bank, reuse_bank):
    master = db.kv_get("master_resume")
    assert master, "В копии базы отсутствует master_resume"
    db.init()
    vacancy = db.one("""SELECT id, brand, company, title, description, key_skills FROM vacancies
                         WHERE brand IN ('МегаФон','КРОК','1С','Магнит') AND trim(description) <> ''
                         ORDER BY id DESC LIMIT 1""")
    assert vacancy, "Нет подходящей вакансии с описанием"
    skills = vacancy["key_skills"] or "[]"
    try:
        skills = json.loads(skills)
    except ValueError:
        skills = [skill.strip() for skill in skills.split(",")]
    skills = [skill.get("name") if isinstance(skill, dict) else skill for skill in skills]
    facts = db.kv_get("facts", []) or []

    start = db.one("SELECT coalesce(max(id),0) AS id FROM ai_usage")["id"]
    first_bank = db.one("SELECT min(id) AS id FROM ai_usage WHERE task='bank' AND output_tokens > 0")["id"]
    old = db.one("""SELECT count(*) AS calls, avg(input_tokens) AS input_tokens, avg(output_tokens) AS output_tokens,
                           avg(cost_usd) AS cost_usd FROM ai_usage
                    WHERE task='tailor' AND output_tokens > 0 AND id < ?""", (first_bank or start + 1,))
    assert old["calls"], "Нет исторических измерений task=tailor в копии базы"
    base = local_checks(ats, bank, master)
    print(f"Вакансия {vacancy['id']}: {vacancy['brand']} — {vacancy['title']}")
    print(f"Прежний tailor, среднее: {dump(old)}")
    print("ATS мастера:", dump(ats.check(deepcopy(master), vacancy["description"], skills)), flush=True)

    if reuse_bank:
        enriched = db.kv_get(bank.CACHE_KEY)
        assert enriched and enriched["master_hash"] == base["master_hash"], "Нет подходящего кэша банка"
        usage = db.one("SELECT * FROM ai_usage WHERE task='bank' ORDER BY id DESC LIMIT 1")
    else:
        enriched = bank.build_bank(master, with_variants=True)
        db.kv_set(bank.CACHE_KEY, enriched)
        calls = db.q("SELECT * FROM ai_usage WHERE id > ?", (start,))
        assert [call["task"] for call in calls] == ["bank"], calls
        usage = calls[0]

    assert usage and enriched["sections"] == base["sections"]
    for pid, point in enriched["points"].items():
        original = base["points"][pid]["variants"][0]
        assert original == point["variants"][0]
        assert 1 <= len(point["variants"]) <= 3
        assert all(bank.numbers(v["text"]) == bank.numbers(original["text"]) for v in point["variants"])
    count = sum(len(point["variants"]) - 1 for point in enriched["points"].values())
    print(f"Банк: {len(base['points'])} пунктов, {count} вариантов. Расход: {dump(usage)}", flush=True)

    style = ("Коротко и конкретно. Показывай кейс через было → сделал → результат. "
             "Мотивацию связывай с задачей вакансии, масштабом или метриками.")
    plan = bank.tailor_plan(enriched, master, vacancy["description"], vacancy["company"], vacancy["title"], facts, style)
    calls = db.q("SELECT * FROM ai_usage WHERE id > ? AND task <> 'bank' ORDER BY id", (start,))
    assert [call["task"] for call in calls] == ["tailor"], calls
    usage = calls[0]
    ratio = old["output_tokens"] / max(usage["output_tokens"], 1)
    result = bank.assemble(master, enriched, plan)
    report = ats.check(result, vacancy["description"], skills, letter=plan["letter"])

    (OUTPUT / "tailored.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUTPUT / "tailored.html").write_text(rm.render(result), encoding="utf-8")
    print("План:", dump(plan))
    print(f"Компактный tailor: {dump(usage)}. Снижение output_tokens: {ratio:.2f}×")
    print("ATS версии:", dump(report), flush=True)

    assert plan["order"] and result["skills"]
    assert len(plan["about"]) <= 450
    assert 500 <= len(plan["letter"]) <= 700 and 0 < len(plan["letter_short"]) <= 250, (
        len(plan["letter"]), len(plan["letter_short"])
    )
    permitted = bank.numbers(rm.plain_text(deepcopy(master)) + "\n" + "\n".join(plan["extra_bullets"]))
    extra_numbers = bank.numbers(rm.plain_text(result)) - permitted
    assert not extra_numbers, f"Новые числа в резюме: {extra_numbers}"
    assert not [item for item in report["issues"] if item["kind"] == "numbers"], report["issues"]
    assert usage["output_tokens"] > 0 and ratio >= 3, f"Выходные токены сократились только в {ratio:.2f}×"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reuse-bank", action="store_true")
    args = parser.parse_args()
    directory = os.environ.get("JOBHUNT_DATA")
    if not directory or Path(directory).expanduser().resolve() != OUTPUT.resolve():
        parser.error("Укажите JOBHUNT_DATA=/tmp/ats_test для работы с копией базы")
    path = OUTPUT / "jobhunt.db"
    live = ROOT / "data" / "jobhunt.db"
    if not path.is_file() or (live.exists() and path.samefile(live)):
        parser.error("Поместите отдельную копию jobhunt.db в /tmp/ats_test")

    from app import ats, bank, db, resume_model as rm

    live_test(db, rm, ats, bank, args.reuse_bank)
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

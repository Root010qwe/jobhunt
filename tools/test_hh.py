"""Живой прогон app/hh.py: python tools/test_hh.py [--pw] [-v]

--pw  дополнительно проверить fallback через Playwright (страница вакансии и выдача)
-v    печатать начало описаний
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import hh  # noqa: E402

IDS = ["139387097", "139492812", "139427533", "139122730", "137483810"]
VERBOSE = "-v" in sys.argv


def sal(s):
    if not s:
        return "—"
    return f"{s['from'] or ''}–{s['to'] or ''} {s['currency']} {'gross' if s['gross'] else 'net' if s['gross'] is False else ''} {s.get('mode', '')}".strip()


def check_helpers():
    cases = {
        "https://hh.ru/vacancy/139387097": "139387097",
        "https://spb.hh.ru/vacancy/139387097?query=pm&hhtmFrom=vacancy_search_list": "139387097",
        "hh.ru/vacancy/123456": "123456",
        "https://hh.ru/applicant/vacancy_response?vacancyId=139387097": "139387097",
        "https://career.ozon.ru/vacancy/139387097": None,
        "https://example.com/?vacancyId=139387097": None,
        "https://hh.ru/employer/2180": None,
        "139387097": "139387097",
        "": None,
    }
    bad = [(u, hh.vacancy_id_from_url(u), want) for u, want in cases.items() if hh.vacancy_id_from_url(u) != want]
    print("vacancy_id_from_url:", "ok" if not bad else f"FAIL {bad}")
    t = hh.html_to_text("<p><strong>Задачи:</strong></p> <ul> <li>раз;</li> <li>два</li> </ul><p>Итог<br/>строка</p>")
    want = "Задачи:\n• раз;\n• два\n\nИтог\nстрока"
    t2 = hh.html_to_text("<ol><li>а<ul><li>б</li></ul></li><li>в</li></ol>")
    want2 = "1. а\n  • б\n2. в"
    good = t == want and t2 == want2
    print("html_to_text:", "ok" if good else f"FAIL {t!r} / {t2!r}")
    return not bad and good


async def main():
    ok = check_helpers()
    problems = []
    first_emp = None
    live = 0
    print("\n== fetch_vacancy")
    for vid in IDS:
        t0 = time.monotonic()
        v = await hh.fetch_vacancy(vid)
        dt = time.monotonic() - t0
        e = v["employer"]
        print(f"{vid} [{v['via'] or '-'} {dt:.1f}s] {'АРХИВ ' if v['archived'] else ''}{v['title'][:60]!r} | {e['name']} (id {e['id']})"
              f"{'  ERROR ' + v['error'] if v['error'] else ''}")
        print(f"    desc={len(v['description'])} симв. skills={v['key_skills'][:6]} exp={v['experience']}/{v['experience_label']}"
              f" salary={sal(v['salary'])}")
        print(f"    {v['employment']} · {v['schedule']} · {v['work_format']} · {v['area']} · {v['address'][:50]}")
        print(f"    employer: site={e['site_url'] or '—'} it={e['it_accredited']} trusted={e['trusted']} industries={e['industries']}")
        print(f"    published={v['published_at']} letter_required={v['response_letter_required']} test={v['has_test']}"
              f" alt_apply={v['apply_alternate_url'] or '—'}")
        if VERBOSE:
            print("    | " + v["description"][:400].replace("\n", "\n    | "))
        first_emp = first_emp or e["id"]
        if v["error"]:
            problems.append(f"{vid}: {v['error']}")
            continue
        if not v["archived"]:
            live += 1
        for f in ("title", "description", "experience", "area", "published_at"):
            if not v[f]:
                problems.append(f"{vid}: пустое {f}")
        if not e["industries"]:
            problems.append(f"{vid}: нет отраслей работодателя")

    print("\n== fetch_employer", first_emp)
    t0 = time.monotonic()
    emp = await hh.fetch_employer(first_emp)
    print(f"[{emp['via']} {time.monotonic() - t0:.1f}s] {emp['name']} site={emp['site_url'] or '—'} it={emp['it_accredited']}"
          f" trusted={emp['trusted']} vacancies={emp['open_vacancies']} rating={emp['rating']} size={emp['size']}")
    print(f"    industries={emp['industries']} desc={len(emp['description'])} симв.: {emp['description'][:120]!r}")
    if emp["error"] or not emp["name"] or not emp["industries"]:
        problems.append(f"employer {first_emp}: {emp['error'] or 'пустые поля'}")

    print("\n== search «менеджер продукта», between1And3")
    t0 = time.monotonic()
    res = await hh.search("менеджер продукта", experience="between1And3")
    dt = time.monotonic() - t0
    with_sal = sum(1 for r in res if r["salary"])
    with_snip = sum(1 for r in res if r["snippet"])
    print(f"[{res[0]['via'] if res else '-'} {dt:.1f}s] {len(res)} вакансий, с зарплатой {with_sal}, со сниппетом {with_snip}")
    for r in res[:6]:
        print(f"    {r['id']} {r['title'][:50]!r} | {r['company'][:30]} ({r['employer_id']}) | {sal(r['salary'])}"
              f" | {r['experience']} | {r['area']} | {r['published_at'][:16]}")
    if not res:
        problems.append("search: пусто")
    elif not with_sal:
        problems.append("search: ни у одной вакансии нет зарплаты")

    # В тестовом списке зарплаты не указаны — берём вакансию с зарплатой из выдачи
    paid = next((r for r in res if r["salary"]), None)
    if paid:
        t0 = time.monotonic()
        v = await hh.fetch_vacancy(paid["id"], with_employer=False)
        print(f"\n== fetch_vacancy с зарплатой {paid['id']} [{v['via']} {time.monotonic() - t0:.1f}s]: {v['title'][:50]!r}"
              f" salary={sal(v['salary'])} (в выдаче {sal(paid['salary'])}) skills={len(v['key_skills'])} desc={len(v['description'])}")
        if not v["salary"]:
            problems.append(f"{paid['id']}: salary не распарсилась на странице вакансии")

    if live == 0:
        problems.append("нет ни одной живой вакансии из списка")

    if "--pw" in sys.argv:
        print("\n== Playwright fallback (принудительно)")
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            b = await p.chromium.launch()
            ctx = await b.new_context(locale="ru-RU", user_agent=hh.UA)
            t0 = time.monotonic()
            st, url, html = await hh._get_playwright(f"{hh.BASE}/vacancy/{IDS[0]}", ctx)
            v = hh._parse_vacancy(IDS[0], hh._state(html) or {}, html)
            print(f"vacancy [{time.monotonic() - t0:.1f}s] status={st} title={v['title']!r} desc={len(v['description'])}"
                  f" skills={len(v['key_skills'])}")
            if not v["description"]:
                problems.append("playwright: пустое описание")
            await b.close()

    print("\nИТОГ:", "OK" if ok and not problems else "ПРОБЛЕМЫ")
    for p_ in problems:
        print("  -", p_)
    return 0 if ok and not problems else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

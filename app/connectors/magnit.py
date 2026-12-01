"""Магнит Tech public vacancy API."""
import re
from urllib.parse import quote

from . import _join, _json, _sections, _vacancy

API = "https://magnit.tech/api/v1/vacancy"
_CITY_RE = re.compile(r"\b(Москва|Краснодар|Санкт-Петербург|Иннополис)\b", re.I)


async def fetch(source, client):
    rows = []
    page = 1
    while True:
        data = await _json(client, API, params={"page": page})
        for job in data["results"]:
            formats = " ".join(entry["name"] for entry in job["work_formats"])
            rows.append(_vacancy(
                source, job["id"], f"https://magnit.tech/vacancies/{job['id']}", job["title"],
                department=(job.get("direction") or {}).get("name"),
                city=job.get("location") or _join(_CITY_RE.findall(formats)),
                remote=bool(re.search("удал[её]н", formats, re.I)) if formats else None,
            ))
        if not data["meta"]["has_more_pages"]:
            return rows
        page += 1


async def fetch_detail(source, item, client):
    data = await _json(client, f"{API}/{quote(item['external_id'], safe='')}")
    return _sections(data["results"], {
        "description": "", "about_product": "О продукте", "tasks": "Задачи",
        "skills": "Требования", "extra_skills": "Будет плюсом", "offer": "Мы предлагаем",
    })

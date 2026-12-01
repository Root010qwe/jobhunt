"""Selectel public vacancy catalog."""
from urllib.parse import quote

from . import _join, _json, _sections, _vacancy

API = "https://api.selectel.ru/proxy/public/employee/api/public/vacancies"


async def fetch(source, client):
    page = 1
    rows = []
    while True:
        data = await _json(client, API, params={"page": page, "per_page": 1000, "brand": "selectel"})
        for job in data["items"]:
            cities = job.get("cities") or [job.get("city") or {}]
            tag = job.get("tag") or {}
            rows.append(_vacancy(
                source, job["id"], f"https://selectel.ru/careers/all/vacancy/{job['id']}/",
                job["title"], department=tag.get("description"),
                city=_join(city.get("name") for city in cities),
                remote=job.get("is_remote_available"), posted_at=job.get("published_at"),
            ))
        if page >= data["page_count"]:
            return rows
        page += 1


async def fetch_detail(source, item, client):
    job = await _json(client, f"{API}/{quote(item['external_id'], safe='')}")
    return _sections(job, {"short_desc": "", "detailed_desc": "", "conditions": "Условия"})

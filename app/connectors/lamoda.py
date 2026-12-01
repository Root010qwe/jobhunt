"""Lamoda career catalog."""
from urllib.parse import quote

from . import _json, _sections, _vacancy

BASE = "https://job.lamoda.ru"
API = BASE + "/api/hr/vacancies"


async def fetch(source, client):
    start = 0
    rows = []
    while True:
        data = await _json(client, API + "/compact", params={
            "pagination[start]": start, "pagination[limit]": 100,
        })
        jobs = data["data"]
        for job in jobs:
            rows.append(_vacancy(
                source, job["id"], f"{BASE}/vacancies/{job['slug']}", job["name"],
                department=(job.get("department") or job.get("direction") or {}).get("name"),
                city=(job.get("location") or {}).get("name"),
                posted_at=job.get("externalPublicationDate"),
            ))
        start += len(jobs)
        if not jobs or start >= data["meta"]["total"]:
            return rows


async def fetch_detail(source, item, client):
    data = await _json(client, f"{API}/{quote(item['external_id'], safe='')}")
    return _sections(data["data"]["attributes"], {
        "introduction": "", "duties": "Обязанности", "requirements": "Требования",
        "conditions": "Условия", "common": "",
    })

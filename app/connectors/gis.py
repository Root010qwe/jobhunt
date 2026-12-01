"""2ГИС public vacancy API."""
from urllib.parse import quote

from . import _json, _plain, _vacancy

API = "https://job.2gis.ru/api/v1/vacancies"


async def fetch(source, client):
    rows = []
    page = 1
    while True:
        data = await _json(client, API, params={"page": page})
        for job in data["items"]:
            direction = job["direction"]
            rows.append(_vacancy(
                source, job["id"],
                f"https://job.2gis.ru/vacancies/{direction['slug']}/{job['id']}", job["title"],
                department=direction["name"], city=(job.get("city") or {}).get("name"),
                remote=job.get("isRemote"),
            ))
        if page >= data["totalPages"]:
            return rows
        page += 1


async def fetch_detail(source, item, client):
    job = await _json(client, f"{API}/{quote(item['external_id'], safe='')}")
    return _plain(job.get("description") or job.get("shortDescription"))

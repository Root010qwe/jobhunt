"""МТС. Public vacancy catalog used by job.mts.ru."""
import re
from urllib.parse import quote

from . import _join, _json, _sections, _vacancy

API = "https://job.mts.ru/api/v2/catalog/v1/vacancies"


async def fetch(source, client):
    offset = 0
    rows = []
    while True:
        data = await _json(client, API, params={"limit": 100, "offset": offset})
        for job in data["data"]:
            slug = job["slug"]
            # The old numeric ID remains at the end of the SEO slug.
            public_id = re.search(r"(?:^|-)(\d+)$", slug)
            path = public_id[1] if public_id else quote(job["id"], safe="")
            rows.append(_vacancy(
                source, job["id"], f"https://job.mts.ru/vacancy/{path}",
                job.get("displayTitle") or job["title"],
                city=_join(city["title"] for city in job["cities"]),
                department=_join(role["title"] for role in job["professionalRoles"]),
                remote=job.get("isRemote"),
                raw_experience=(job.get("experience") or {}).get("title"),
                posted_at=job.get("publishedAt"),
            ))
        offset += len(data["data"])
        if not data["data"] or offset >= data["meta"]["pagination"]["total"]:
            return rows


async def fetch_detail(source, item, client):
    data = await _json(client, f"{API}/{quote(item['external_id'], safe='')}")
    job = data["data"]
    return _sections(job, {
        "description": "", "descriptionAboutProject": "О проекте",
        "responsibilities": "Задачи", "requirements": "Требования",
        "conditions": "Условия", "offers": "Мы предлагаем",
    })

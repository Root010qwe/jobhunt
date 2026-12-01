"""МегаФон public vacancy API."""
from datetime import UTC, datetime
from urllib.parse import urlsplit

from . import _join, _json, _sections, _vacancy

API = "https://job.megafon.ru/api/v1/vacancies"


async def fetch(source, client):
    rows = {}
    locations = {}
    page = 1
    while True:
        data = await _json(client, API, params={"page": page})
        for job in data["vacancies"]:
            city = job["city"]
            sector = job["sector"]
            published = job.get("publishedAt")
            job_id = job["id"]
            city_name = "" if city["slug"] == "udalennyj-format" else city["title"]
            remote = True if city["slug"] == "udalennyj-format" else None
            locations.setdefault(job_id, []).append(city_name)
            if job_id in rows:
                if remote:
                    rows[job_id]["remote"] = remote
                continue
            rows[job_id] = _vacancy(
                source, job["id"],
                f"https://job.megafon.ru/vacancy/{city['slug']}/{sector['slug']}/{job['slug']}",
                job["title"], department=sector["title"], remote=remote,
                posted_at=datetime.fromtimestamp(published, UTC).isoformat() if published else "",
            )
        if page >= data["pages"]:
            for job_id, row in rows.items():
                row["city"] = _join(locations[job_id])
            return list(rows.values())
        page += 1


async def fetch_detail(source, item, client):
    _, _, city, _, slug = urlsplit(item["url"]).path.rstrip("/").split("/")
    cities = (await _json(client, "https://job.megafon.ru/api/v1/cities/byPriority"))["cities"]
    city_id = next(entry["id"] for entry in cities if entry["slug"] == city)
    job = await _json(client, f"{API}/{slug}", params={"cityId": city_id})
    return _sections(job, {"description": "Задачи", "requirements": "Требования",
                           "experience": "Опыт работы", "conditions": "Условия"})

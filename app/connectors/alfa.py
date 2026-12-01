"""Альфа-Банк. Public vacancy API and display dictionaries."""
from . import _join, _json, _plain, _sections, _vacancy

BASE = "https://job.alfabank.ru"
API = BASE + "/api/vacancies"


async def _options(client, name):
    data = await _json(client, f"{API}/options", params={"listId": name, "take": 2000})
    return {item["id"]: item["text"] for item in data["optionLists"][name]}


async def fetch(source, client):
    cities = await _options(client, "cities")
    departments = await _options(client, "business_lines")
    experiences = await _options(client, "experiences")
    offset = 0
    rows = []
    while True:
        data = await _json(client, API, params={"skip": offset, "take": 100})
        for job in data["items"]:
            ids = [job.get("cityId"), *job.get("cityIds", [])]
            rows.append(_vacancy(
                source, job["id"], f"{BASE}/vacancies/{job['slug'].lstrip('/')}", job["name"],
                city=_join(cities.get(city_id) for city_id in ids),
                department=departments.get(job.get("businessLineId")),
                description=_plain(job.get("description")) or _sections(job, {
                    "duties": "Обязанности", "requirements": "Требования", "conditions": "Условия",
                }) or _plain(job.get("descriptionText")),
                posted_at=job.get("createdAt"),
                raw_experience=experiences.get(job.get("experienceId")),
            ))
        offset += len(data["items"])
        if not data["items"] or offset >= data["total"]:
            return rows

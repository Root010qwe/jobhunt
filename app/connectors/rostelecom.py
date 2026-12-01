"""Ростелеком public vacancy API."""
from . import _join, _json, _sections, _vacancy

BASE = "https://job.rt.ru"
API = BASE + "/backend/api/vacancies"


async def fetch(source, client):
    page = 0
    rows = []
    while True:
        data = await _json(client, API, params={"searchString": "", "page": page, "size": 100})
        for job in data["vacancies"]:
            rows.append(_vacancy(
                source, job["id"], f"{BASE}/vacancy/{job['id']}", job["name"],
                department=_join(direction["name"] for direction in job["directions"]),
                city=(job.get("city") or {}).get("name"),
                description=_sections(job, {
                    "whatWeToDo": "Задачи", "whatWeExpect": "Требования", "whatWeOffer": "Условия",
                }),
            ))
        page += 1
        if page >= data["totalPages"]:
            return rows

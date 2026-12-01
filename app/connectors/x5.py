"""X5 Tech public vacancy API."""
from urllib.parse import quote

from . import _json, _sections, _vacancy

API = "https://x5.tech/api/v1/public/career-sites/x5-tech-careers/vacancies"


async def fetch(source, client):
    rows = []
    page = 1
    while True:
        data = await _json(client, API, params={"page": page})
        for job in data["items"]:
            work_format = job.get("work_format")
            rows.append(_vacancy(
                source, job["id"], f"https://x5.tech/vacancy/{job['id']}", job["name"],
                department=(job.get("category") or {}).get("name"),
                city=job.get("city"), remote=(work_format == "remote" if work_format else None),
                posted_at=job.get("published_at"),
            ))
        if page >= data["pages"]:
            return rows
        page += 1


async def fetch_detail(source, item, client):
    job = await _json(client, f"{API}/{quote(item['external_id'], safe='')}")
    return _sections(job.get("content") or {}, {
        "description": "", "main_responsibilities": "Задачи",
        "professional_skills": "Профессиональные навыки", "experience": "Опыт работы",
        "education": "Образование", "software_skills": "Знание ПО",
        "foreign_language": "Иностранный язык", "personal_qualities": "Личные качества",
        "other_requirements": "Другие требования", "working_conditions": "Условия",
        "business_trips": "Командировки", "character_work": "Характер работы",
    })

"""Сбер. Public candidate API and canonical vacancy redirects."""
from . import _json, _sections, _vacancy

BASE = "https://rabota.sber.ru"
API = BASE + "/public/app-candidate-public-api-gateway/api/v1"
_HEADERS = {"Referer": BASE + "/search/"}


async def fetch(source, client):
    experience = await _json(client, f"{API}/experiences", headers=_HEADERS)
    experiences = {item["id"]: item["value"] for item in experience["data"]}
    schedule = await _json(client, f"{API}/schedules", headers=_HEADERS)
    schedules = {item["id"]: item["value"] for item in schedule["data"]}
    rows = []
    offset = 0
    while True:
        data = (await _json(client, f"{API}/publications",
                            params={"skip": offset, "take": 100}, headers=_HEADERS))["data"]
        jobs = data["vacancies"]
        for job in jobs:
            schedule_name = schedules.get(job.get("workScheduleId"))
            rows.append(_vacancy(
                source, job["publicationId"], f"{BASE}/search/{job['internalId']}/",
                job["title"], department=job.get("specialization"), city=job.get("city"),
                remote=("удален" in schedule_name.lower().replace("ё", "е")
                        if schedule_name else None),
                description=_sections(job, {
                    "introduction": "", "duties": "Обязанности",
                    "requirements": "Требования", "conditions": "Условия",
                }),
                posted_at=job.get("publicationDate"),
                raw_experience=experiences.get(job.get("experienceId")),
            ))
        offset += len(jobs)
        if not jobs or offset >= data["total"]:
            return rows

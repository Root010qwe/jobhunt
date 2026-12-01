"""Островок. The Next.js page data endpoint used for client navigation."""
import re

from . import _json, _request, _sections, _vacancy

BASE = "https://career.ostrovok.ru"
_BUILD_ID = re.compile(r'"buildId"\s*:\s*"([A-Za-z0-9_-]+)"')


async def fetch(source, client):
    page = await _request(client, BASE + "/vacancy")
    match = _BUILD_ID.search(page.text)
    if not match:
        raise ValueError("Островок vacancy page has no Next.js build ID")
    data = await _json(client, f"{BASE}/_next/data/{match[1]}/vacancy.json")
    return [
        _vacancy(
            source, job["id"], f"{BASE}/vacancy/{job['id']}", job["position"],
            department=(job.get("division") or {}).get("name") or job.get("teamLabel"),
            city=job.get("location"),
            description=_sections(job, {
                "tasks": "Задачи", "requirements": "Требования", "conditions": "Условия",
            }),
        )
        for job in data["pageProps"]["vacancies"]
        if job["approved"] and job["actual"] and not job["hidden"]
    ]

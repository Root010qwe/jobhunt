"""Playrix jobs and sections from the public careers frontend API."""
from . import _join, _json, _plain, _sections, _vacancy

BASE = "https://playrix.com"
API = BASE + "/api/v1/index.php"


async def _get(client, action):
    data = await _json(client, API, method="POST", params={"action": action},
                       json={"action": action, "options": {"lang": "en"}})
    return data["items"]


async def fetch(source, client):
    sections = {section["id"]: section for section in await _get(client, "job/getSectionList")}
    rows = []
    for job in await _get(client, "job/getList"):
        if job["isHidden"]:
            continue
        job_sections = [sections[section_id] for section_id in job["sectionId"]]
        work_format = _plain(job.get("workFormat")).casefold()
        rows.append(_vacancy(
            source, job["id"], f"{BASE}/job/open/{job_sections[0]['code']}/{job['code']}",
            _plain(job["name"]), department=_join(section["name"] for section in job_sections),
            remote=True if work_format.startswith("remote") else None,
            description=_sections(job, {
                "roleAbout": "", "detailText": "", "responsibilities": "Responsibilities",
                "requirements": "Requirements", "preferred": "Preferred qualifications",
                "ourStack": "Stack", "weOffer": "What we offer", "workFormat": "Work format",
            }),
        ))
    return rows

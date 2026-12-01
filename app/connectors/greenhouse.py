"""Greenhouse Job Board API."""
from html import unescape

from . import _board_url, _join, _json, _plain, _vacancy

BASE = "https://boards-api.greenhouse.io/v1/boards/"


async def fetch(source, client):
    url = _board_url(BASE, source["board"], "/jobs")
    data = await _json(client, url, params={"content": "true"})
    rows = []
    for job in data["jobs"]:
        location = (job.get("location") or {}).get("name") or ""
        remote = location.lower() == "remote" or location.lower().startswith("remote -")
        rows.append(_vacancy(
            source, job["id"], job["absolute_url"], job["title"],
            department=_join(d["name"] for d in job.get("departments", [])),
            city="" if remote else location, remote=True if remote else None,
            description=_plain(unescape(job.get("content") or "")),
            posted_at=job.get("first_published"),
        ))
    return rows

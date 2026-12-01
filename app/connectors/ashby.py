"""Ashby public job posting API."""
from . import _board_url, _join, _json, _plain, _vacancy

BASE = "https://api.ashbyhq.com/posting-api/job-board/"


async def fetch(source, client):
    data = await _json(client, _board_url(BASE, source["board"]))
    return [
        _vacancy(
            source, job["id"], job["jobUrl"], job["title"],
            department=job.get("team") or job.get("department"),
            city=_join(
                place for place in [job.get("location"), *[
                    loc.get("location") for loc in job.get("secondaryLocations", [])
                ]] if place and place.lower() != "remote"
            ),
            remote=(job["isRemote"] if job.get("isRemote") is not None else
                    True if job.get("location") == "Remote" else None),
            description=job.get("descriptionPlain") or _plain(job.get("descriptionHtml")),
            posted_at=job.get("publishedAt"),
        )
        for job in data["jobs"] if job.get("isListed", True)
    ]

"""Яндекс. Publication feed with cursor pagination."""
from urllib.parse import urlsplit

from . import _jobposting, _join, _json, _plain, _request, _vacancy

BASE = "https://yandex.ru"
API = BASE + "/jobs/api/jobs/publications"


async def fetch(source, client):
    rows = []
    for query in source.get("queries") or [None]:
        params = {"page_size": 40}
        if query:
            params["text"] = query
        url = API
        seen = set()
        while url not in seen:
            seen.add(url)
            data = await _json(client, url, params=params)
            for job in data["results"]:
                vacancy = job.get("vacancy") or {}
                modes = {mode["slug"] for mode in vacancy.get("work_modes", [])}
                rows.append(_vacancy(
                    source, job["id"], f"{BASE}/jobs/vacancies/{job['publication_slug_url']}",
                    job["title"], department=(job.get("public_service") or {}).get("name"),
                    city=_join(city["name"] for city in vacancy.get("cities", [])),
                    remote=("remote" in modes if modes else None),
                ))
            if not data.get("next"):
                break
            # The feed emits a relative link with a slash before the query.
            next_url = urlsplit(data["next"])
            url = f"{API}?{next_url.query}"
            params = None
        else:
            raise ValueError("Repeated publication cursor")
    return rows


async def fetch_detail(source, item, client):
    path = urlsplit(item["url"]).path
    page = await _request(client, BASE + path)
    posting = _jobposting(page.text)
    return _plain(posting.get("description"))

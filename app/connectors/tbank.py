"""Т-Банк. Public career search and individual descriptions."""
import re
from urllib.parse import quote

from . import _join, _json, _plain, _vacancy

BASE = "https://www.tbank.ru"
API = BASE + "/pfpjobs/papi"
_CATEGORIES = {
    "tcareer_it": ("it", "IT"),
    "tcareer_back_office": ("back-office", "Бэк-офис"),
    "tcareer_work_with_clients": ("service", "Работа с клиентами"),
}
_EXPERIENCE = re.compile(r"^(?:без опыта|с опытом|от \d|до \d|\d.*(?:лет|год))", re.I)
_HEADERS = {"Origin": BASE, "Referer": BASE + "/career/vacancies/"}


async def fetch(source, client):
    data = await _json(client, API + "/getLargeCities", headers=_HEADERS)
    cities = {city["fiasId"]: city for city in data["payload"]}
    offset = 0
    rows = []
    while True:
        data = await _json(client, API + "/getVacancies", method="POST", headers=_HEADERS,
                           json={
                               "filters": {"generatedGraphQL": {
                                   "type": "T_CAREER", "status": "ACTIVE",
                                   "includeInternshipPublications": True,
                               }},
                               "limit": 100, "pagination": {"offset": offset},
                           })
        payload = data["payload"]
        for job in payload["vacancies"]:
            category, department = _CATEGORIES[job["category"]]
            region = job.get("regionId")
            city = cities.get(region) or {}
            city_slug = city.get("cityNameEng") or "moscow"
            tags = job.get("tags") or []
            formats = {tag.lower().replace("ё", "е") for tag in tags}
            remote = None
            if any(tag.startswith("удален") for tag in formats):
                remote = True
            elif formats.intersection({"офис", "гибрид", "разъездной"}):
                remote = False
            path = "/".join(quote(piece, safe="") for piece in
                            (city_slug, job.get("seoSlug") or "_", job["urlSlug"]))
            rows.append(_vacancy(
                source, job["urlSlug"],
                job.get("redirectUrl") or f"{BASE}/career/{category}/vacancy/{path}/",
                job["title"], department=department,
                city=_join(job.get("cities") or [city.get("cityNameRus")])
                or city.get("cityNameRus"), remote=remote,
                raw_experience=_join(tag for tag in tags if _EXPERIENCE.match(tag)),
            ))
        pagination = payload["nextPagination"]
        if pagination["isFinished"]:
            return rows
        if pagination["offset"] <= offset:
            raise ValueError("Т-Банк pagination did not advance")
        offset = pagination["offset"]


async def fetch_detail(source, item, client):
    data = await _json(client, API + "/getVacancyDescription", method="POST", headers=_HEADERS,
                       json={"urlSlug": item["external_id"], "options": {}})
    parts = []
    for block in data["payload"]["description"]:
        content = block["content"]
        if isinstance(content, list):
            content = "\n".join(_plain(row.get("title") or row.get("description"))
                                for row in content)
        text = _plain(content)
        if text:
            title = "" if block["key"] == "shortDescription" else block["title"]
            parts.append(f"{title}\n{text}" if title else text)
    return "\n\n".join(parts)

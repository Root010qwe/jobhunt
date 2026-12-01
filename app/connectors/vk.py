"""VK public vacancy feed. Full text is marked up on the SSR vacancy page."""
from urllib.parse import quote

from . import _DescriptionParser, _json, _vacancy, _request

API = "https://team.vk.company/career/api/v2/vacancies/"


class _VacancyDescription(_DescriptionParser):
    def __init__(self):
        super().__init__()
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "div":
            if self.depth:
                self.depth += 1
            elif dict(attrs).get("itemprop") == "description":
                self.depth = 1
        if self.depth:
            super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if self.depth:
            super().handle_endtag(tag)
            if tag == "div":
                self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            super().handle_data(data)


def _url(external_id):
    return f"https://team.vk.company/vacancy/{quote(str(external_id), safe='')}/"


async def fetch(source, client):
    offset = 0
    rows = []
    while True:
        data = await _json(client, API, params={"limit": 50, "offset": offset})
        for job in data["results"]:
            rows.append(_vacancy(
                source, job["id"], _url(job["id"]), job["title"],
                department=(job.get("group") or job.get("prof_area") or {}).get("name"),
                city=(job.get("town") or {}).get("name"), remote=job.get("remote"),
            ))
        if not data["next"]:
            return rows
        if not data["results"]:
            raise ValueError("VK pagination returned an empty intermediate page")
        offset += len(data["results"])


async def fetch_detail(source, item, client):
    response = await _request(client, _url(item["external_id"]))
    parser = _VacancyDescription()
    parser.feed(response.text)
    parser.close()
    return parser.text()

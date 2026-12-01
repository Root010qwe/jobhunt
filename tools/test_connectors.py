"""Live smoke test for the public career feeds."""
import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.connectors import fetch, public_client

CATALOG = ROOT / "app" / "connectors" / "catalog.json"
STR_FIELDS = {
    "external_id", "url", "title", "company", "department", "city",
    "description", "posted_at", "raw_experience",
}


def validate(rows, company):
    ids = set()
    for row in rows:
        if row.keys() != STR_FIELDS | {"remote"}:
            raise ValueError("unexpected vacancy fields")
        if any(not isinstance(row[key], str) for key in STR_FIELDS):
            raise ValueError("non-string vacancy field")
        if row["remote"] is not None and type(row["remote"]) is not bool:
            raise ValueError("remote must be bool or None")
        if not row["external_id"] or row["external_id"] in ids:
            raise ValueError("missing or repeated external_id")
        ids.add(row["external_id"])
        if row["company"] != company or not row["title"]:
            raise ValueError("missing title or incorrect company")
        url = urlsplit(row["url"])
        if url.scheme != "https" or not url.hostname:
            raise ValueError("expected a public HTTPS vacancy URL")
        if row["posted_at"]:
            datetime.fromisoformat(row["posted_at"])


async def check(source, client, limit):
    async with limit:
        started = perf_counter()
        name = source["name"]
        try:
            rows = await fetch(source, client)
            validate(rows, name)
        except Exception as exc:
            print(f"{name} — ошибка {type(exc).__name__}: {exc} ({perf_counter() - started:.1f} с)",
                  flush=True)
            return False

        lines = [f"{name} — {len(rows)} вакансий ({perf_counter() - started:.1f} с)"]
        for row in rows[:3]:
            lines.append(f"  {row['title']} | {row['city'] or '—'} | {row['url']} "
                         f"| description={len(row['description'])}")
        if not rows:
            lines.append("  Ошибка: каталог вернул пустой список")
        print("\n".join(lines), flush=True)
        return bool(rows)


async def main(sources):
    limit = asyncio.Semaphore(4)
    async with public_client() as client:
        results = await asyncio.gather(*(check(source, client, limit) for source in sources))
    print(f"Источников с вакансиями: {sum(results)}/{len(results)}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("company", nargs="?", help="exact company name from catalog.json")
    args = parser.parse_args()
    sources = json.loads(CATALOG.read_text(encoding="utf-8"))
    if args.company:
        sources = [source for source in sources if source["name"].casefold() == args.company.casefold()]
    if not sources:
        parser.error(f"no sources found for {args.company!r}")
    sys.exit(asyncio.run(main(sources)))

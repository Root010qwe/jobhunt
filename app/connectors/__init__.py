"""Public career-site feeds with a common vacancy schema."""
import asyncio
import json
import re
import ssl
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from weakref import WeakKeyDictionary

import httpx

_TIMEOUT = httpx.Timeout(18)
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}
_request_times = WeakKeyDictionary()


async def _pace(url):
    loop = asyncio.get_running_loop()
    times = _request_times.setdefault(loop, {})
    host = urlsplit(str(url)).hostname
    while (delay := times.get(host, 0) - loop.time()) > 0:
        await asyncio.sleep(delay)
    times[host] = loop.time() + 0.51


def _retry_delay(response):
    retry_after = response.headers.get("Retry-After")
    if not retry_after:
        return 1.0
    if retry_after.isdecimal():
        return float(retry_after)
    try:
        return max(0, (parsedate_to_datetime(retry_after) - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError):
        return 1.0


async def _request(client, url, *, method="GET", params=None, json=None, headers=None):
    request = client.build_request(
        method, url, params=params, json=json, headers=_HEADERS | (headers or {}),
        timeout=_TIMEOUT,
    )
    for _ in range(6):
        # The supplied client may be shared with other services.
        for key in ("authorization", "cookie"):
            request.headers.pop(key, None)
        for attempt in range(3):
            await _pace(request.url)
            response = await client.send(request, auth=None, follow_redirects=False)
            if response.status_code not in {429, 502, 503, 504} or attempt == 2:
                break
            delay = _retry_delay(response)
            if delay > 18:
                break
            await asyncio.sleep(max(delay, attempt + 1))
        if response.next_request is None:
            response.raise_for_status()
            return response
        request = response.next_request
        if request.url.scheme != "https":
            raise httpx.UnsupportedProtocol("Career endpoint redirected outside HTTPS", request=request)
    raise httpx.TooManyRedirects("Too many public API redirects", request=request)


async def _json(client, url, *, headers=None, **kwargs):
    response = await _request(
        client, url, headers={"Accept": "application/json"} | (headers or {}), **kwargs
    )
    return response.json()


class _DescriptionParser(HTMLParser):
    _blocks = {"address", "blockquote", "br", "dd", "div", "dl", "dt", "h1", "h2",
               "h3", "h4", "h5", "h6", "hr", "ol", "p", "section", "table", "tr", "ul"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = None

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden = tag
        if self.hidden:
            return
        if tag in self._blocks:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("\n- ")

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = None
        if not self.hidden and (tag in self._blocks or tag == "li"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def text(self):
        lines = (" ".join(line.split()) for line in "".join(self.parts).splitlines())
        return "\n".join(line for line in lines if line)


def _plain(value):
    if not value:
        return ""
    parser = _DescriptionParser()
    parser.feed(value)
    parser.close()
    return parser.text()


def _sections(record, labels):
    sections = []
    for key, label in labels.items():
        value = record.get(key)
        if isinstance(value, list):
            value = "\n".join(value)
        text = _plain(value)
        if text:
            sections.append(f"{label}\n{text}" if label else text)
    return "\n\n".join(sections)


def _jobposting(html):
    for script in re.finditer(
        r'<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html, flags=re.I | re.S,
    ):
        try:
            data = json.loads(script[1])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            nodes = [data, *(data.get("@graph") or [])]
        elif isinstance(data, list):
            nodes = data
        else:
            continue
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") == "JobPosting":
                return node
    return {}


def _join(values):
    return ", ".join(dict.fromkeys(value.strip() for value in values if value and value.strip()))


def _vacancy(source, external_id, url, title, *, department="", city="", remote=None,
             description="", posted_at="", raw_experience=""):
    return {
        "external_id": str(external_id),
        "url": url,
        "title": title.strip(),
        "company": source["name"],
        "department": (department or "").strip(),
        "city": (city or "").strip(),
        "remote": remote,
        "description": (description or "").strip(),
        "posted_at": posted_at or "",
        "raw_experience": (raw_experience or "").strip(),
    }


def _board_url(base, board, suffix=""):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", board):
        raise ValueError("Invalid career board name")
    return urljoin(base, board + suffix)


# Russian Trusted Root CA published at https://www.gosuslugi.ru/crt.
# SHA-256 (DER): D26D2D0231B7C39F92CC738512BA54103519E4405D68B5BD703E9788CA8ECF31.
_BANK_CA = """-----BEGIN CERTIFICATE-----
MIIFwjCCA6qgAwIBAgICEAAwDQYJKoZIhvcNAQELBQAwcDELMAkGA1UEBhMCUlUx
PzA9BgNVBAoMNlRoZSBNaW5pc3RyeSBvZiBEaWdpdGFsIERldmVsb3BtZW50IGFu
ZCBDb21tdW5pY2F0aW9uczEgMB4GA1UEAwwXUnVzc2lhbiBUcnVzdGVkIFJvb3Qg
Q0EwHhcNMjIwMzAxMjEwNDE1WhcNMzIwMjI3MjEwNDE1WjBwMQswCQYDVQQGEwJS
VTE/MD0GA1UECgw2VGhlIE1pbmlzdHJ5IG9mIERpZ2l0YWwgRGV2ZWxvcG1lbnQg
YW5kIENvbW11bmljYXRpb25zMSAwHgYDVQQDDBdSdXNzaWFuIFRydXN0ZWQgUm9v
dCBDQTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAMfFOZ8pUAL3+r2n
qqE0Zp52selXsKGFYoG0GM5bwz1bSFtCt+AZQMhkWQheI3poZAToYJu69pHLKS6Q
XBiwBC1cvzYmUYKMYZC7jE5YhEU2bSL0mX7NaMxMDmH2/NwuOVRj8OImVa5s1F4U
zn4Kv3PFlDBjjSjXKVY9kmjUBsXQrIHeaqmUIsPIlNWUnimXS0I0abExqkbdrXbX
YwCOXhOO2pDUx3ckmJlCMUGacUTnylyQW2VsJIyIGA8V0xzdaeUXg0VZ6ZmNUr5Y
Ber/EAOLPb8NYpsAhJe2mXjMB/J9HNsoFMBFJ0lLOT/+dQvjbdRZoOT8eqJpWnVD
U+QL/qEZnz57N88OWM3rabJkRNdU/Z7x5SFIM9FrqtN8xewsiBWBI0K6XFuOBOTD
4V08o4TzJ8+Ccq5XlCUW2L48pZNCYuBDfBh7FxkB7qDgGDiaftEkZZfApRg2E+M9
G8wkNKTPLDc4wH0FDTijhgxR3Y4PiS1HL2Zhw7bD3CbslmEGgfnnZojNkJtcLeBH
BLa52/dSwNU4WWLubaYSiAmA9IUMX1/RpfpxOxd4Ykmhz97oFbUaDJFipIggx5sX
ePAlkTdWnv+RWBxlJwMQ25oEHmRguNYf4Zr/Rxr9cS93Y+mdXIZaBEE0KS2iLRqa
OiWBki9IMQU4phqPOBAaG7A+eP8PAgMBAAGjZjBkMB0GA1UdDgQWBBTh0YHlzlpf
BKrS6badZrHF+qwshzAfBgNVHSMEGDAWgBTh0YHlzlpfBKrS6badZrHF+qwshzAS
BgNVHRMBAf8ECDAGAQH/AgEEMA4GA1UdDwEB/wQEAwIBhjANBgkqhkiG9w0BAQsF
AAOCAgEAALIY1wkilt/urfEVM5vKzr6utOeDWCUczmWX/RX4ljpRdgF+5fAIS4vH
tmXkqpSCOVeWUrJV9QvZn6L227ZwuE15cWi8DCDal3Ue90WgAJJZMfTshN4OI8cq
W9E4EG9wglbEtMnObHlms8F3CHmrw3k6KmUkWGoa+/ENmcVl68u/cMRl1JbW2bM+
/3A+SAg2c6iPDlehczKx2oa95QW0SkPPWGuNA/CE8CpyANIhu9XFrj3RQ3EqeRcS
AQQod1RNuHpfETLU/A2gMmvn/w/sx7TB3W5BPs6rprOA37tutPq9u6FTZOcG1Oqj
C/B7yTqgI7rbyvox7DEXoX7rIiEqyNNUguTk/u3SZ4VXE2kmxdmSh3TQvybfbnXV
4JbCZVaqiZraqc7oZMnRoWrXRG3ztbnbes/9qhRGI7PqXqeKJBztxRTEVj8ONs1d
WN5szTwaPIvhkhO3CO5ErU2rVdUr89wKpNXbBODFKRtgxUT70YpmJ46VVaqdAhOZ
D9EUUn4YaeLaS8AjSF/h7UkjOibNc4qVDiPP+rkehFWM66PVnP1Msh93tc+taIfC
EYVMxjh8zNbFuoc7fzvvrFILLe7ifvEIUqSVIC/AzplM/Jxw7buXFeGP1qVCBEHq
391d/9RAfaZ12zkwFsl+IKwE/OZxW8AHa9i1p4GO0YSNuczzEm4=
-----END CERTIFICATE-----
"""


def public_client() -> httpx.AsyncClient:
    """Create an anonymous client with bank TLS trust limited to the two career hosts."""
    bank_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    bank_tls.load_verify_locations(cadata=_BANK_CA)
    return httpx.AsyncClient(
        timeout=_TIMEOUT,
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
        mounts={
            f"https://{host}": httpx.AsyncHTTPTransport(verify=bank_tls)
            for host in ("job.alfabank.ru", "www.tbank.ru")
        },
    )


from . import alfa, ashby, gis, greenhouse, lamoda, magnit, megafon, mts, ostrovok
from . import playrix, rostelecom, sber, selectel, tbank, vk, x5, yandex

TYPES = {
    "greenhouse": greenhouse,
    "ashby": ashby,
    "sber": sber,
    "yandex": yandex,
    "tbank": tbank,
    "alfa": alfa,
    "mts": mts,
    "megafon": megafon,
    "vk": vk,
    "x5": x5,
    "magnit": magnit,
    "gis": gis,
    "lamoda": lamoda,
    "selectel": selectel,
    "rostelecom": rostelecom,
    "ostrovok": ostrovok,
    "playrix": playrix,
}


async def fetch(source: dict, client: httpx.AsyncClient) -> list[dict]:
    """Fetch a source. Network and schema errors propagate to its caller."""
    module = TYPES[source["type"]]
    rows = await module.fetch(source, client)
    return list({row["external_id"]: row for row in rows}.values())


async def fetch_detail(source: dict, item: dict, client: httpx.AsyncClient) -> str:
    """Fetch a full description on demand, or reuse the one included in the list."""
    module = TYPES[source["type"]]
    detail = getattr(module, "fetch_detail", None)
    if detail is not None:
        return await detail(source, item, client)
    return item["description"]

"""Monitor public arXiv metadata over a single paced connection."""

import asyncio
import hashlib
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
from apify import Actor
from defusedxml import ElementTree

API = "https://export.arxiv.org/api/query"
AGENT = "ArxivPaperMonitor/1.0 (https://apify.com/rannyx)"
ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV = "{http://arxiv.org/schemas/atom}"
DEFAULT = ["cs.AI", "cs.LG", "cs.CL", "cs.MA"]
EVENT = "paper-monitored"
PAGE = 50
URL = re.compile(
    r"""(?<![\w./@-])(?:https?://[^\s<>"'{}\\]+|(?:www\.)?(?:github\.com|huggingface\.co|hf\.co)/[^\s<>"'{}\\]+)""",
    re.I,
)


def links(text):
    groups = {"githubUrls": [], "huggingFaceUrls": [], "projectUrls": []}
    for match in URL.finditer(text):
        value = match.group().rstrip(".,;:!?])$")
        if not value.lower().startswith(("http://", "https://")):
            value = "https://" + value
        try:
            parsed = urlsplit(value)
            host = (parsed.hostname or "").removeprefix("www.")
            if (
                parsed.username is not None
                or parsed.port
                or "." not in host
                or not re.fullmatch("[a-z0-9.-]+", host)
            ):
                continue
        except ValueError:
            continue
        parts = parsed.path.strip("/").split("/")
        key = "projectUrls"
        if host == "github.com" and len(parts) >= 2 and all(parts[:2]):
            key = "githubUrls"
        elif host in ("huggingface.co", "hf.co") and parts[0]:
            key = "huggingFaceUrls"
        if value not in groups[key]:
            groups[key].append(value)
    return groups


def clean(text):
    return " ".join((text or "").split())


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Timezone missing in arXiv response")
    return parsed.astimezone(UTC)


def parse(xml):
    root = ElementTree.fromstring(xml)
    if root.tag != ATOM + "feed":
        raise ValueError("Expected Atom feed")
    rows = []
    for entry in root.findall(ATOM + "entry"):
        paper = clean(entry.findtext(ATOM + "id")).split("/abs/")[-1]
        if not re.fullmatch(r"(?:\d{4}\.\d{4,5}|[a-zA-Z.-]+/\d{7})(?:v\d+)?", paper):
            raise ValueError(
                "arXiv error or invalid identifier: "
                + clean(entry.findtext(ATOM + "summary"))[:150]
            )
        categories = list(
            dict.fromkeys(
                c.get("term") for c in entry.findall(ATOM + "category") if c.get("term")
            )
        )
        primary = entry.find(ARXIV + "primary_category")
        first = (
            primary.get("term") if primary is not None else next(iter(categories), None)
        )
        abstract = clean(entry.findtext(ATOM + "summary"))
        comment = clean(entry.findtext(ARXIV + "comment"))
        published = clean(entry.findtext(ATOM + "published"))
        updated = clean(entry.findtext(ATOM + "updated")) or published
        timestamp(published)
        timestamp(updated)
        rows.append(
            dict(
                arxivId=re.sub(r"v\d+$", "", paper),
                versionedId=paper,
                title=clean(entry.findtext(ATOM + "title")),
                abstract=abstract,
                comment=comment,
                authors=[
                    clean(a.text)
                    for a in entry.findall(ATOM + "author/" + ATOM + "name")
                    if clean(a.text)
                ],
                primaryCategory=first,
                secondaryCategories=[c for c in categories if c != first],
                published=published,
                updated=updated,
                pdfUrl="https://arxiv.org/pdf/" + paper,
                abstractUrl="https://arxiv.org/abs/" + paper,
                **links(abstract + " " + comment),
            )
        )
    return rows


def options(data):
    config = dict(
        categories=DEFAULT,
        daysBack=7,
        maxItems=50,
        onlyWithCodeLinks=False,
        sortBy="submittedDate",
        query="",
    )
    config.update(data)
    cats = config["categories"]
    if (
        not isinstance(cats, list)
        or not 1 <= len(cats) <= 20
        or not all(
            isinstance(c, str) and re.fullmatch(r"[a-zA-Z-]{1,24}(?:\.[A-Za-z]{2})?", c)
            for c in cats
        )
    ):
        raise ValueError("Supply 1–20 arXiv categories")
    for key, limit in [("daysBack", 3650), ("maxItems", 1000)]:
        if type(config[key]) is not int or not 1 <= config[key] <= limit:
            raise ValueError(key)
    if type(config["onlyWithCodeLinks"]) is not bool or config["sortBy"] not in (
        "submittedDate",
        "lastUpdatedDate",
        "relevance",
    ):
        raise ValueError("Invalid filter or sort")
    query = config["query"] or config.get("keyword", "")
    if (
        not isinstance(config["query"], str)
        or not isinstance(query, str)
        or len(query) > 150
        or re.search(r'["\\\x00-\x1f]', query)
    ):
        raise ValueError("Use a plain search phrase")
    config["query"] = clean(query)
    return config


def search(config):
    cats = " OR ".join("cat:" + c for c in config["categories"])
    query = config["query"]
    return f'({cats}) AND (ti:"{query}" OR abs:"{query}")' if query else cats


def eligible(row, config, cutoff):
    field = "updated" if config["sortBy"] == "lastUpdatedDate" else "published"
    return (
        timestamp(row[field]) >= cutoff
        and bool(
            set(config["categories"]).intersection(
                [row["primaryCategory"], *row["secondaryCategories"]]
            )
        )
        and any(
            config["query"].casefold() in row[key].casefold()
            for key in ("title", "abstract")
        )
        and bool(
            not config["onlyWithCodeLinks"]
            or row["githubUrls"]
            or row["huggingFaceUrls"]
        )
    )


async def fetch(client, params, sleep=asyncio.sleep):
    for attempt in range(4):
        delay = 3 * 2**attempt
        try:
            response = await client.get(API, params=params)
            if (
                response.status_code not in (408, 429, 500, 502, 503, 504)
                or attempt == 3
            ):
                response.raise_for_status()
                return parse(response.content)
            retry = response.headers.get("Retry-After", "")
            if retry.isdecimal():
                delay = max(delay, int(retry))
        except httpx.TransportError:
            if attempt == 3:
                raise
        await sleep(delay)


async def emit(actor, row):
    if actor.is_at_home():
        manager = actor.get_charging_manager()
        if manager.get_pricing_info().is_pay_per_event:
            if manager.calculate_max_event_charge_count_within_limit(EVENT) == 0:
                return False
            # Proposed price $0.003 per paper. Pricing is managed separately by Apify.
            identity = actor.configuration.actor_run_id + ":" + row["arxivId"]
            result = await actor.charge(
                EVENT, idempotency_key=hashlib.sha256(identity.encode()).hexdigest()
            )
            if result.charged_count != 1:
                return False
    await actor.push_data(row)
    return True


async def monitor(client, actor, config, now, sleep=asyncio.sleep):
    cutoff = now - timedelta(days=config["daysBack"])
    seen = set()
    for start in range(0, 5000, PAGE):
        if start:
            await sleep(3.1)
        rows = await fetch(
            client,
            dict(
                search_query=search(config),
                start=start,
                max_results=PAGE,
                sortBy=config["sortBy"],
                sortOrder="descending",
            ),
            sleep,
        )
        for row in rows:
            key = row["arxivId"]
            if key in seen or not eligible(row, config, cutoff):
                continue
            if not await emit(actor, row):
                return len(seen)
            seen.add(key)
            if len(seen) >= config["maxItems"]:
                return len(seen)
        if len(rows) < PAGE:
            break
        if config["sortBy"] != "relevance":
            field = "updated" if config["sortBy"] == "lastUpdatedDate" else "published"
            if timestamp(rows[-1][field]) < cutoff:
                break
    else:
        actor.log.warning("Reached scan limit of 5000 candidate papers")
    return len(seen)


async def main():
    async with Actor:
        config = options(await Actor.get_input() or {})
        async with httpx.AsyncClient(
            headers={"User-Agent": AGENT}, timeout=45
        ) as client:
            count = await monitor(client, Actor, config, datetime.now(UTC))
            Actor.log.info("Saved %d unique papers", count)


if __name__ == "__main__":
    asyncio.run(main())

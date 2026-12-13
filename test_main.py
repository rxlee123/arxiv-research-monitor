import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from defusedxml.common import EntitiesForbidden
import main as m

NOW = datetime(2026, 1, 10, tzinfo=UTC)
ENTRY = """<entry><id>http://arxiv.org/abs/2601.12345v2</id><title>Agent   Systems</title>
<author><name>Alice</name></author><author><name>Bob</name></author>
<summary>Deep\n learning &amp; https://github.com/a/b.</summary>
<published>2026-01-02T00:00:00Z</published><updated>2026-01-09T00:00:00Z</updated>
<category term="cs.LG"/><category term="cs.CL"/><category term="cs.CL"/>
<a:primary_category term="cs.LG"/><a:comment>See https://hf.co/a/b and https://example.org</a:comment></entry>"""


def feed(entries=ENTRY):
    return f'<feed xmlns="http://www.w3.org/2005/Atom" xmlns:a="http://arxiv.org/schemas/atom">{entries}</feed>'


ROW = m.parse(feed())[0]


@pytest.mark.parametrize(
    "field,expected",
    {
        "title": "Agent Systems",
        "authors": ["Alice", "Bob"],
        "arxivId": "2601.12345",
        "versionedId": "2601.12345v2",
        "primaryCategory": "cs.LG",
        "secondaryCategories": ["cs.CL"],
        "githubUrls": ["https://github.com/a/b"],
        "huggingFaceUrls": ["https://hf.co/a/b"],
        "projectUrls": ["https://example.org"],
        "published": "2026-01-02T00:00:00Z",
        "updated": "2026-01-09T00:00:00Z",
        "pdfUrl": "https://arxiv.org/pdf/2601.12345v2",
        "abstractUrl": "https://arxiv.org/abs/2601.12345v2",
        "abstract": "Deep learning & https://github.com/a/b.",
        "comment": "See https://hf.co/a/b and https://example.org",
    }.items(),
)
def test_fields(field, expected):
    assert ROW[field] == expected


@pytest.mark.parametrize(
    "identifier", ["math/0301234v1", "hep-th/9901001", "2405.0001", "2405.12345v10"]
)
def test_ids(identifier):
    assert (
        m.parse(feed(ENTRY.replace("2601.12345v2", identifier)))[0]["arxivId"]
        == identifier.split("v")[0]
    )


def test_empty():
    assert m.parse(feed("")) == []


def test_optional():
    item = m.parse(feed(ENTRY.split("<a:primary_category")[0] + "</entry>"))[0]
    assert item["primaryCategory"] == "cs.LG" and item["comment"] == ""


@pytest.mark.parametrize(
    "bad",
    [
        "<html/>",
        feed("<entry/>"),
        feed(ENTRY.replace("2601.12345v2", "../abc")),
        feed(ENTRY.replace("00:00:00Z", "00:00:00")),
    ],
)
def test_invalid(bad):
    with pytest.raises(ValueError):
        m.parse(bad)


def test_entity():
    with pytest.raises(EntitiesForbidden):
        m.parse('<!DOCTYPE feed [<!ENTITY x "unsafe">]><feed>&x;</feed>')


@pytest.mark.parametrize(
    "url,key",
    [
        ("https://github.com/foo/bar", "githubUrls"),
        ("HTTP://GitHub.com/foo/BAR", "githubUrls"),
        ("github.com/team/repo", "githubUrls"),
        ("www.github.com/team/repo", "githubUrls"),
        ("https://github.com/a/b/tree/main", "githubUrls"),
        ("https://github.com/org", "projectUrls"),
        ("https://huggingface.co/spaces/foo/bar", "huggingFaceUrls"),
        ("hf.co/a/b", "huggingFaceUrls"),
        ("huggingface.co/datasets/user/data", "huggingFaceUrls"),
        ("https://team.github.io/model", "projectUrls"),
        ("https://github.com.fake.org/a/b", "projectUrls"),
        ("http://example.org/p?q=1", "projectUrls"),
    ],
)
def test_links(url, key):
    out = m.links(f"({url}), {url}.")
    assert out[key] == [url if "://" in url else "https://" + url]
    assert sum(map(len, out.values())) == 1


@pytest.mark.parametrize(
    "text",
    [
        "n/a",
        "ftp://github.com/u/r",
        "https://github.com@bad.org/u/r",
        "https://[bad",
        "user@github.com/a/b",
        "notgithub.com/a/b",
    ],
)
def test_ignored(text):
    assert not any(m.links(text).values())


@pytest.mark.parametrize(
    "key,value",
    [
        ("categories", []),
        ("categories", ["invalid cat"]),
        ("categories", "cs.AI"),
        ("categories", [1]),
        ("categories", ["cat:cs.AI"]),
        ("categories", ["cs.AI"] * 21),
        ("daysBack", 0),
        ("daysBack", True),
        ("daysBack", 3651),
        ("maxItems", -1),
        ("maxItems", 1001),
        ("maxItems", 1.5),
        ("sortBy", "published"),
        ("onlyWithCodeLinks", 1),
        ("query", 'a"b'),
        ("query", "z" * 151),
        ("query", None),
        ("query", "a\nb"),
    ],
)
def test_invalid_options(key, value):
    with pytest.raises(ValueError):
        m.options({key: value})


@pytest.mark.parametrize(
    "config,expected",
    [
        ({}, True),
        ({"query": "AGENT"}, True),
        ({"keyword": "deep LEARNING"}, True),
        ({"query": "noise"}, False),
        ({"categories": ["cs.AI"]}, False),
        ({"categories": ["cs.CL"]}, True),
        ({"categories": ["cs.LG"]}, True),
        ({"onlyWithCodeLinks": True}, True),
    ],
)
def test_match(config, expected):
    assert m.eligible(ROW, m.options(config), m.timestamp(ROW["published"])) is expected


@pytest.mark.parametrize(
    "sort,expected",
    [("submittedDate", False), ("lastUpdatedDate", True), ("relevance", False)],
)
def test_window(sort, expected):
    assert (
        m.eligible(
            ROW, m.options({"sortBy": sort}), m.timestamp("2026-01-08T12:00:00+02:00")
        )
        is expected
    )


def test_projects_excluded():
    assert not m.eligible(
        dict(ROW, githubUrls=[], huggingFaceUrls=[]),
        m.options({"onlyWithCodeLinks": True}),
        m.timestamp(ROW["published"]),
    )


def test_api_query():
    assert (
        m.search(
            m.options({"categories": ["cs.AI", "cs.CL"], "query": "deep learning"})
        )
        == '(cat:cs.AI OR cat:cs.CL) AND (ti:"deep learning" OR abs:"deep learning")'
    )


def response(status, headers=None):
    return httpx.Response(
        status,
        headers=headers,
        content=feed().encode(),
        request=httpx.Request("GET", m.API),
    )


@pytest.mark.parametrize(
    "error",
    [
        408,
        429,
        500,
        502,
        503,
        504,
        httpx.ReadTimeout("timeout"),
        httpx.ConnectError("offline"),
    ],
)
def test_retries(error):
    sleep = AsyncMock()
    client = AsyncMock()
    client.get.side_effect = [
        response(error) if isinstance(error, int) else error,
        response(200),
    ]
    assert asyncio.run(m.fetch(client, {}, sleep)) == [ROW]
    sleep.assert_awaited_once_with(3)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_permanent(status):
    client = AsyncMock()
    client.get.return_value = response(status)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(m.fetch(client, {}))
    assert client.get.await_count == 1


def test_retry_after_and_exhaustion():
    sleep = AsyncMock()
    client = AsyncMock()
    client.get.side_effect = [
        response(429, {"Retry-After": "9"}),
        response(502),
        response(503),
        response(504),
    ]
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(m.fetch(client, {}, sleep))
    assert [c.args[0] for c in sleep.await_args_list] == [9, 6, 12]


def fake(home=True, ppe=True, limit=2, charged=1):
    actor = Mock()
    actor.is_at_home.return_value = home
    actor.configuration.actor_run_id = "run"
    manager = actor.get_charging_manager.return_value
    manager.get_pricing_info.return_value.is_pay_per_event = ppe
    manager.calculate_max_event_charge_count_within_limit.return_value = limit
    actor.charge = AsyncMock(return_value=Mock(charged_count=charged))
    actor.push_data = AsyncMock()
    return actor


@pytest.mark.parametrize("home,ppe", [(False, True), (False, False), (True, False)])
def test_bypass(home, ppe):
    actor = fake(home, ppe)
    assert asyncio.run(m.emit(actor, ROW))
    actor.charge.assert_not_awaited()
    actor.push_data.assert_awaited_once_with(ROW)
    if not home:
        actor.get_charging_manager.assert_not_called()


@pytest.mark.parametrize(
    "limit,charged,ok", [(0, 0, False), (1, 0, False), (1, 1, True), (None, 1, True)]
)
def test_ppe(limit, charged, ok):
    actor = fake(limit=limit, charged=charged)
    assert asyncio.run(m.emit(actor, ROW)) is ok
    assert actor.charge.await_count == int(limit != 0)
    assert actor.push_data.await_count == int(ok)


def test_keys():
    actor = fake()
    for row in [ROW, ROW, dict(ROW, arxivId="other")]:
        asyncio.run(m.emit(actor, row))
    actor.configuration.actor_run_id = "next"
    asyncio.run(m.emit(actor, ROW))
    keys = [c.kwargs["idempotency_key"] for c in actor.charge.await_args_list]
    assert keys[0] == keys[1] and len(set(keys)) == 3
    assert all(c.args == ("paper-monitored",) for c in actor.charge.await_args_list)


def test_pages(monkeypatch):
    monkeypatch.setattr(m, "PAGE", 2)
    actor = fake()
    client = AsyncMock()
    sleep = AsyncMock()
    client.get.side_effect = [
        httpx.Response(
            200,
            content=feed(ENTRY + ENTRY.replace("v2", "v1")).encode(),
            request=httpx.Request("GET", m.API),
        ),
        httpx.Response(
            200,
            content=feed(ENTRY.replace("12345", "12346")).encode(),
            request=httpx.Request("GET", m.API),
        ),
    ]
    assert (
        asyncio.run(
            m.monitor(
                client, actor, m.options({"daysBack": 8, "maxItems": 2}), NOW, sleep
            )
        )
        == 2
    )
    assert actor.push_data.await_count == actor.charge.await_count == 2
    sleep.assert_awaited_once_with(3.1)
    assert [c.kwargs["params"]["start"] for c in client.get.await_args_list] == [0, 2]
    assert all(c.args == (m.API,) for c in client.get.await_args_list)


@pytest.mark.parametrize("limit,days,count", [(0, 8, 0), (1, 7, 0), (1, 8, 1)])
def test_stop(limit, days, count):
    client = AsyncMock()
    client.get.return_value = response(200)
    assert (
        asyncio.run(
            m.monitor(
                client,
                fake(limit=limit),
                m.options({"daysBack": days, "maxItems": 1}),
                NOW,
            )
        )
        == count
    )
    assert client.get.await_count == 1


def schema(name):
    return json.loads((Path(__file__).parent / ".actor" / name).read_text())


def test_dataset_contract():
    fields = schema("dataset_schema.json")["fields"]["properties"]
    assert fields.keys() == ROW.keys()
    for key, value in ROW.items():
        assert ("array" if isinstance(value, list) else "string") in fields[key]["type"]


def test_output():
    out = schema("output_schema.json")
    assert out["actorOutputSchemaVersion"] == 1
    assert out["properties"]["papers"]["template"].startswith(
        "{{links.apiDefaultDatasetUrl}}/items"
    )


def test_manifest():
    manifest = schema("actor.json")
    assert len(manifest["title"]) <= 63
    assert schema(manifest["output"]) and schema(manifest["storages"]["dataset"])
    for key, field in schema(manifest["input"])["properties"].items():
        assert field.get("default", "") == m.options({})[key]

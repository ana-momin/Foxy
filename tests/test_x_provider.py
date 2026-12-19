"""Paid discovery must preserve the free fallback and post age cutoff."""

import datetime as dt

import httpx

from app.providers import x_provider as x


def test_blipbird_discovery(monkeypatch):
    monkeypatch.setattr(x.settings, "x_provider", "blipbird")
    monkeypatch.setattr(x.settings, "blipbird_api_key", "new")
    monkeypatch.setattr(x.settings, "twitterapi_key", "legacy")

    def handle(request):
        assert request.url.host == "api.blipbird.com"
        assert request.url.path == "/twitter/tweet/advanced_search"
        assert request.headers["x-api-key"] == "new"
        assert dict(request.url.params) == {"query": "YC", "queryType": "Latest"}
        return httpx.Response(200, json={"tweets": [
            {"id": "42", "author": {"userName": "founder"}, "text": "YC",
             "createdAt": "Sat Dec 19 13:00:00 +0000 2026"},
            {"id": "43"},
        ]})

    monkeypatch.setattr(x, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(x.websearch, "search", lambda *a, **kw: [])
    post, = x.get_provider().search("YC", limit=1)
    assert post.url == "https://x.com/founder/status/42"
    assert post.created_at == dt.datetime(2026, 12, 19, 13, tzinfo=dt.timezone.utc)


def test_missing_key_and_service_failure_use_free_discovery(monkeypatch):
    monkeypatch.setattr(x.settings, "x_provider", "blipbird")
    monkeypatch.setattr(x.settings, "twitterapi_key", "legacy")
    monkeypatch.setattr(x.settings, "blipbird_api_key", "")
    assert isinstance(x.get_provider(), x.FreeXProvider)
    monkeypatch.setattr(x.settings, "blipbird_api_key", "new")
    seen = []
    transport = httpx.MockTransport(lambda req: seen.append(req.url.host) or httpx.Response(402))
    monkeypatch.setattr(x, "client", lambda **kw: httpx.Client(transport=transport, **kw))
    monkeypatch.setattr(x.websearch, "search", lambda query, limit: seen.append(query) or [])
    assert x.get_provider().search("YC") == []
    assert seen == ["api.blipbird.com", "site:x.com YC"]
    monkeypatch.setattr(x.settings, "x_provider", "free")
    assert isinstance(x.get_provider(), x.FreeXProvider)

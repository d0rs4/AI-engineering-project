import io
import json
import urllib.error

import pytest

from news_digest.evidence import term_hits
from news_digest.models import SearchParams
from news_digest.providers.base import ProviderError
from news_digest.providers.newsapi import NewsApiProvider, split_content


def test_newsapi_parse_cleans_and_drops_junk(sample_raw):
    articles, total = NewsApiProvider("").parse(sample_raw)
    assert total == 17                      # totalResults as reported by the API
    assert len(articles) == 14              # Google News bundle, [Removed], duplicate title dropped
    titles = [a.title for a in articles]
    assert len(set(titles)) == len(titles) and "[Removed]" not in titles
    assert all(a.source != "Google News" for a in articles)

    a = articles[0]
    assert a.id.startswith("newsapi:") and len(a.native_id) == 16
    assert a.title and a.url and a.published_at.endswith("Z") and a.source
    assert "[+" not in a.body and a.body.endswith("…")
    assert a.full_length_chars > len(a.body)
    assert a.raw["title"] == a.title

    ev = next(x for x in articles if x.title.startswith("Electric car sales"))
    assert "<b>" not in ev.description and ev.author == ""          # HTML stripped, null author


def test_same_url_gives_same_id(sample_raw):
    first, _ = NewsApiProvider("").parse(sample_raw)
    second, _ = NewsApiProvider("").parse(sample_raw)
    assert [a.id for a in first] == [a.id for a in second]


@pytest.mark.parametrize("content,expected", [
    ("Some text here… [+2257 chars]", ("Some text here…", 2257)),
    ("Short text [+12 chars]", ("Short text…", 12)),
    ("No marker", ("No marker", 0)),
    (None, ("", 0)),
])
def test_split_content(content, expected):
    assert split_content(content) == expected


def test_public_url_maps_params_without_key():
    p = NewsApiProvider("SECRET123")
    url = p.public_url(SearchParams(query='Tesla AND "new model"', from_date="2026-12-01",
                                    search_in="title,description", language="en",
                                    exclude_domains="biztoc.com", page_size=500))
    assert "SECRET123" not in url and "apiKey" not in url
    assert "searchIn=title%2Cdescription" in url and "language=en" in url
    assert "from=2026-12-01" in url and "excludeDomains=biztoc.com" in url
    assert "pageSize=100" in url and "sortBy=relevancy" in url
    assert "domains=" not in url.replace("excludeDomains", "")      # empty params left out


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_search_sends_key_in_header(monkeypatch, sample_raw):
    seen = {}

    def fake_urlopen(req, timeout):
        seen["url"], seen["headers"] = req.full_url, dict(req.header_items())
        return _Resp(json.dumps(sample_raw).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    result = NewsApiProvider("SECRET123").search(SearchParams(query="Voltara"))
    assert seen["headers"]["X-api-key"] == "SECRET123"
    assert "SECRET123" not in seen["url"] and "SECRET123" not in result.request_url
    assert len(result.articles) == 14 and result.raw == sample_raw


def test_search_error_codes(monkeypatch):
    def fake_urlopen(req, timeout):
        body = json.dumps({"status": "error", "code": "rateLimited", "message": "slow down"})
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many", {}, io.BytesIO(body.encode()))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(ProviderError) as e:
        NewsApiProvider("k").search(SearchParams(query="x"))
    assert e.value.code == "rateLimited" and e.value.fatal and e.value.status_code == 429


def test_missing_key():
    with pytest.raises(ProviderError, match="NEWS_API_KEY"):
        NewsApiProvider("").check_config()


def test_term_hits():
    text = "Voltara Motors shares ended 2% lower. Smaller brands were hit hardest."
    assert term_hits(text, ["share", "Voltara", "missing"]) == {"share": 1, "Voltara": 1, "missing": 0}


def test_unreachable_is_retried_once_then_fatal(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        raise urllib.error.URLError("Name or service not known")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("news_digest.providers.newsapi.RETRY_WAIT_S", 0)
    monkeypatch.setattr("news_digest.providers.newsapi.MIN_INTERVAL_S", 0)
    with pytest.raises(ProviderError) as e:
        NewsApiProvider("k").search(SearchParams(query="x"))
    assert len(calls) == 2 and e.value.fatal and e.value.code == "unreachable"


def test_unreachable_then_ok(monkeypatch, sample_raw):
    calls = []

    def fake_urlopen(req, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError("timed out")
        return _Resp(json.dumps(sample_raw).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("news_digest.providers.newsapi.RETRY_WAIT_S", 0)
    monkeypatch.setattr("news_digest.providers.newsapi.MIN_INTERVAL_S", 0)
    assert len(NewsApiProvider("k").search(SearchParams(query="x")).articles) == 14

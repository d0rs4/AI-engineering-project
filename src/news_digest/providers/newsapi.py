"""NewsAPI.org `/v2/everything` (https://newsapi.org/docs/endpoints/everything).

Free Developer plan: 100 requests/day, articles delayed 24 h, search up to one
month back, `content` truncated to ~200 characters, development use only.
See docs/news-rest-api-everything-doc.md.

The response format was checked against real responses (docs/news-api-example/,
2026-12-17):
{
  "status": "ok", "totalResults": 39,
  "articles": [{
      "source": {"id": null, "name": "BBC News"}, "author": "..." | null,
      "title": "...", "description": "..." | null, "url": "https://...",
      "urlToImage": "...", "publishedAt": "2026-12-15T10:00:00Z",
      "content": "first ~200 chars… [+2257 chars]" | null
  }]
}
Error: HTTP 4xx/5xx with {"status": "error", "code": "rateLimited", "message": "..."}.

Cleaning done in `parse` (seen in real responses):
  * Google News items bundle several stories (HTML list as description, consent
    page as url): skipped.
  * Items whose title is "[Removed]" (withdrawn by the publisher): skipped.
  * Duplicate titles within one response: only the first is kept.
  * The "… [+N chars]" marker is cut from `content` and N kept as `full_length_chars`.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from ..models import SORT_OPTIONS, Article, SearchParams, SearchResult
from .base import NewsProvider, ProviderError

BASE_URL = "https://newsapi.org/v2/everything"
MAX_PAGE_SIZE = 100
MAX_RESULTS = 100            # free plan: only the first 100 results can be fetched
MIN_INTERVAL_S = 1.0         # no documented per-second limit; be polite anyway
RETRY_WAIT_S = 3.0           # one retry when the endpoint cannot be reached at all
SKIP_SOURCE_IDS = {"google-news"}

#: error codes after which further requests are pointless today
FATAL_CODES = {"apiKeyDisabled", "apiKeyExhausted", "apiKeyInvalid", "apiKeyMissing", "rateLimited"}


class NewsApiProvider(NewsProvider):
    name = "newsapi"
    remote = True
    max_results = MAX_RESULTS

    def __init__(self, api_key: str, timeout: float = 20.0):
        self.api_key = api_key
        self.timeout = timeout
        self._last_call = 0.0

    def check_config(self) -> None:
        if not self.api_key:
            raise ProviderError("NEWS_API_KEY is not set (put it in .env).", fatal=True)

    def build_params(self, params: SearchParams) -> dict[str, str]:
        q: dict[str, str] = {
            "q": params.query,
            "sortBy": params.sort_by if params.sort_by in SORT_OPTIONS else "relevancy",
            "pageSize": str(max(1, min(params.page_size, MAX_PAGE_SIZE))),
            "page": str(max(1, params.page)),
        }
        optional = {"searchIn": params.search_in, "from": params.from_date, "to": params.to_date,
                    "domains": params.domains, "excludeDomains": params.exclude_domains,
                    "language": params.language}
        q.update({k: v for k, v in optional.items() if v})
        return q

    def public_url(self, params: SearchParams) -> str:
        """Request URL. The key goes in a header, so the URL is safe to store and log."""
        return f"{BASE_URL}?{urllib.parse.urlencode(self.build_params(params))}"

    def search(self, params: SearchParams) -> SearchResult:
        self.check_config()
        url = self.public_url(params)

        req = urllib.request.Request(url, headers={
            "X-Api-Key": self.api_key,
            "User-Agent": "news-digest-student-project/0.2",
        })
        for attempt in (1, 2):
            wait = MIN_INTERVAL_S - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    status = resp.status
                    body = resp.read().decode("utf-8")
                break
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                code, message = _error_fields(detail)
                raise ProviderError(_error_message(e.code, code, message), e.code, url,
                                    code=code, fatal=code in FATAL_CODES or e.code == 429) from e
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                # no HTTP response at all (DNS, connection refused, timeout): retry once,
                # then treat the news source as unreachable for the rest of the run
                if attempt == 1:
                    time.sleep(RETRY_WAIT_S)
                    continue
                raise ProviderError(f"NewsAPI cannot be reached: {e}", None, url,
                                    code="unreachable", fatal=True) from e

        try:
            raw = json.loads(body)
        except json.JSONDecodeError as e:
            raise ProviderError("Response was not JSON", status, url) from e
        if raw.get("status") != "ok":
            code, message = raw.get("code"), raw.get("message", "unknown error")
            raise ProviderError(_error_message(status, code, message), status, url,
                                code=code, fatal=code in FATAL_CODES)

        articles, total = self.parse(raw)
        return SearchResult(articles=articles, total=total, raw=raw, request_url=url,
                            status_code=status)

    def parse(self, raw: dict[str, Any]) -> tuple[list[Article], int]:
        articles: list[Article] = []
        seen_titles: set[str] = set()
        for item in raw.get("articles", []):
            source = item.get("source") or {}
            title = _clean(item.get("title"))
            url = (item.get("url") or "").strip()
            title_key = title.lower()
            if (not title or not url or title == "[Removed]"
                    or source.get("id") in SKIP_SOURCE_IDS or title_key in seen_titles):
                continue
            seen_titles.add(title_key)
            body, remaining = split_content(item.get("content"))
            native_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
            articles.append(Article(
                id=f"{self.name}:{native_id}",
                provider=self.name,
                native_id=native_id,
                title=title,
                url=url,
                published_at=item.get("publishedAt") or "",
                source=_clean(source.get("name")),
                description=_clean(item.get("description")),
                body=body,
                author=_clean(item.get("author")),
                full_length_chars=len(body) + remaining if remaining else len(body),
                raw=item,
            ))
        return articles, int(raw.get("totalResults", len(articles)))


_TAG_RE = re.compile(r"<[^>]+>")
_MARKER_RE = re.compile(r"\s*(?:…|\.\.\.)?\s*\[\+(\d+) chars\]\s*$")


def _clean(text: str | None) -> str:
    """Plain text: strips HTML tags and entities, collapses whitespace."""
    return " ".join(html.unescape(_TAG_RE.sub(" ", text or "")).split())


def split_content(content: str | None) -> tuple[str, int]:
    """'first 200 chars… [+2257 chars]' -> ('first 200 chars…', 2257)."""
    text = content or ""
    m = _MARKER_RE.search(text)
    remaining = int(m.group(1)) if m else 0
    if m:
        text = text[: m.start()].rstrip() + "…"
    return _clean(text), remaining


def _error_fields(body: str) -> tuple[str | None, str]:
    try:
        data = json.loads(body)
        return data.get("code"), data.get("message", "")
    except (json.JSONDecodeError, AttributeError):
        return None, body[:300]


def _error_message(http_status: int | None, code: str | None, message: str) -> str:
    hints = {
        "apiKeyInvalid": "the API key is wrong (check NEWS_API_KEY).",
        "apiKeyMissing": "the API key was not sent.",
        "apiKeyDisabled": "the API key has been disabled.",
        "apiKeyExhausted": "the daily request quota is used up.",
        "rateLimited": "rate limited: too many requests, back off.",
        "maximumResultsReached": "the free plan only returns the first 100 results.",
    }
    hint = hints.get(code or "", "")
    return f"NewsAPI error {http_status} {code or ''}: {hint or message}".replace("  ", " ")

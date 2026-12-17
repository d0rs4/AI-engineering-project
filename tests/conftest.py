import json
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from news_digest.config import Settings  # noqa: E402
from news_digest.models import SearchParams, SearchResult  # noqa: E402
from news_digest.providers.base import NewsProvider, ProviderError  # noqa: E402
from news_digest.providers.newsapi import NewsApiProvider  # noqa: E402
from news_digest.storage import Storage  # noqa: E402

SAMPLE = ROOT / "samples" / "synthetic_newsapi_corpus.json"


@pytest.fixture
def sample_raw() -> dict:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(db_path=tmp_path / "news.sqlite3", log_dir=tmp_path / "logs",
                    results_dir=tmp_path / "results", news_mode="offline")


@pytest.fixture
def storage(settings) -> Storage:
    s = Storage(settings.db_path)
    yield s
    s.close()


@pytest.fixture
def loaded_storage(storage, sample_raw) -> Storage:
    articles, _ = NewsApiProvider("").parse(sample_raw)
    storage.upsert_articles(articles)
    return storage


class FakeNewsApi(NewsProvider):
    """Behaves like the NewsAPI provider but answers from the sample file."""
    name = "newsapi"
    remote = True
    max_results = 100

    def __init__(self, raw: dict, fail_with: ProviderError | None = None):
        self.raw = raw
        self.fail_with = fail_with
        self.calls: list[SearchParams] = []
        self._parser = NewsApiProvider("")

    def search(self, params: SearchParams) -> SearchResult:
        self.calls.append(params)
        if self.fail_with:
            raise self.fail_with
        articles, total = self.parse(self.raw)
        return SearchResult(articles=articles[: params.page_size], total=total, raw=self.raw,
                            request_url=self._parser.public_url(params))

    def parse(self, raw):
        return self._parser.parse(raw)


@pytest.fixture
def fake_provider(sample_raw) -> FakeNewsApi:
    return FakeNewsApi(sample_raw)


# --------------------------------------------------------------------------- #
# opt-in tests against the real Lehmus model (tests/test_lehmus.py)
# --------------------------------------------------------------------------- #
LEHMUS_CALLS: list[str] = []          # every HTTP request sent to Lehmus in this session


def pytest_addoption(parser):
    parser.addoption("--lehmus", action="store_true",
                     help="also run the tests that call the real Lehmus model (VPN needed)")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--lehmus"):
        return
    skip = pytest.mark.skip(reason="calls Lehmus: run with `pytest --lehmus`")
    for item in items:
        if "lehmus" in item.keywords:
            item.add_marker(skip)


def pytest_terminal_summary(terminalreporter):
    if LEHMUS_CALLS:
        terminalreporter.write_line(f"Lehmus HTTP requests in this test session: {len(LEHMUS_CALLS)}")


@pytest.fixture
def lehmus_client():
    """An Agent Framework client for Lehmus that counts requests and refuses more
    than LEHMUS_TEST_MAX_CALLS (default 40) in one test session. A new client per
    test: each test runs its own event loop, and an HTTP client cannot outlive it."""
    import httpx2
    from agent_framework.openai import OpenAIChatClient
    from openai import AsyncOpenAI

    settings = Settings.from_env()
    if not settings.llm_api_key:
        pytest.skip("LEHMUS_API_KEY is not set")
    host = urlparse(settings.llm_base_url).hostname
    try:
        socket.create_connection((host, 443), timeout=5).close()
    except OSError:
        pytest.skip(f"cannot reach {host}: University VPN not connected?")
    cap = int(os.environ.get("LEHMUS_TEST_MAX_CALLS", "40"))

    async def count(request):
        if len(LEHMUS_CALLS) >= cap:
            raise RuntimeError(f"Lehmus test call cap ({cap}) reached; request refused")
        LEHMUS_CALLS.append(request.url.path)

    http = httpx2.AsyncClient(event_hooks={"request": [count]}, timeout=180)
    oai = AsyncOpenAI(api_key=settings.llm_api_key, base_url=settings.llm_base_url,
                      http_client=http, max_retries=0)
    return OpenAIChatClient(model=settings.llm_model, async_client=oai)


@pytest.fixture
def lehmus_settings(tmp_path) -> Settings:
    """Real model settings from .env, but news from a temporary offline store."""
    s = Settings.from_env()
    s.db_path, s.log_dir, s.results_dir = (tmp_path / "news.sqlite3", tmp_path / "logs",
                                           tmp_path / "results")
    s.news_mode, s.cache_ttl_hours = "offline", 0
    return s

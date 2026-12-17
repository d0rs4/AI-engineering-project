import json
import sys
from pathlib import Path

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

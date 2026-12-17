"""News providers. Register new ones in `PROVIDERS`."""

from __future__ import annotations

from ..config import Settings
from .base import NewsProvider, ProviderError
from .newsapi import NewsApiProvider

PROVIDERS = {
    "newsapi": lambda s: NewsApiProvider(api_key=s.news_api_key),
}


def make_provider(settings: Settings) -> NewsProvider:
    try:
        return PROVIDERS[settings.news_provider](settings)
    except KeyError:
        raise ValueError(f"Unknown news provider {settings.news_provider!r} (NEWS_PROVIDER); "
                         f"available: {', '.join(PROVIDERS)}") from None


__all__ = ["NewsProvider", "ProviderError", "NewsApiProvider", "make_provider", "PROVIDERS"]

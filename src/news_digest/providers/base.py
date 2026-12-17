"""Provider interface.

A provider knows how to (1) call one news API and (2) parse its raw response
into provider-neutral `Article`s. Nothing above the tool layer ever sees
provider-specific data, so swapping NewsAPI for another API means writing
one new class here and registering it in `providers/__init__.py`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..models import Article, SearchParams, SearchResult


class ProviderError(Exception):
    def __init__(self, message: str, status_code: int | None = None, request_url: str = "",
                 code: str | None = None, fatal: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.request_url = request_url
        self.code = code          # provider's error code, e.g. "rateLimited"
        self.fatal = fatal        # True: no point sending more requests today (bad key, quota)


class NewsProvider(ABC):
    name: str = "base"
    #: whether calling `search` spends API quota (False for the local store)
    remote: bool = True
    #: how many results the API lets you page through (None = no limit)
    max_results: int | None = None

    @abstractmethod
    def search(self, params: SearchParams) -> SearchResult:
        """Call the API. Must return the raw response in `SearchResult.raw`."""

    @abstractmethod
    def parse(self, raw: dict[str, Any]) -> tuple[list[Article], int]:
        """Raw response JSON -> (articles, total hits). Used for live responses,
        for cached raw responses and for importing saved JSON files."""

    def check_config(self) -> None:
        """Raise ProviderError if the provider is not usable (e.g. missing key)."""

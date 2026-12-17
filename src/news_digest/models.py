"""Data models.

* `Article` / `SearchParams` / `SearchResult` are the provider-neutral data the
  tools work with. Every news provider is parsed into these.
* `CollectorOutput`, `AnalystOutput`, `ReporterOutput` are the structured
  outputs of the three agents. They are pydantic models because both Google ADK
  (`output_schema`) and Microsoft Agent Framework (`response_format`) accept
  pydantic models for structured output.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- #
# Provider-neutral news data
# --------------------------------------------------------------------------- #
@dataclass
class Article:
    id: str                    # "<provider>:<native id>", unique in the DB
    provider: str
    native_id: str
    title: str
    url: str
    published_at: str          # ISO-8601 (UTC)
    source: str = ""           # publisher name, e.g. "BBC News"
    description: str = ""      # short description / standfirst (plain text)
    body: str = ""             # article text the provider gives (NewsAPI: ~200-char snippet)
    author: str = ""
    full_length_chars: int = 0  # length of the full article, if the provider reports it
    raw: dict[str, Any] = field(default_factory=dict)   # the provider's raw item


SORT_OPTIONS = ("relevancy", "popularity", "publishedAt")
SEARCH_IN_FIELDS = ("title", "description", "content")


@dataclass
class SearchParams:
    query: str
    from_date: str | None = None     # YYYY-MM-DD
    to_date: str | None = None       # YYYY-MM-DD
    search_in: str | None = None     # comma-separated subset of SEARCH_IN_FIELDS; None = all
    domains: str | None = None       # comma-separated domains to restrict to
    exclude_domains: str | None = None
    language: str | None = None      # ISO-639-1, e.g. "en"
    sort_by: str = "relevancy"       # one of SORT_OPTIONS
    page_size: int = 100
    page: int = 1

    def normalized(self) -> dict[str, Any]:
        """Canonical form, used as the cache key for identical requests."""
        def csv(value: str | None) -> str | None:
            items = sorted({v.strip().lower() for v in (value or "").split(",") if v.strip()})
            return ",".join(items) or None

        return {
            "query": " ".join(self.query.lower().split()),
            "from_date": self.from_date or None,
            "to_date": self.to_date or None,
            "search_in": csv(self.search_in),
            "domains": csv(self.domains),
            "exclude_domains": csv(self.exclude_domains),
            "language": (self.language or "").lower() or None,
            "sort_by": self.sort_by,
            "page_size": self.page_size,
            "page": self.page,
        }


@dataclass
class SearchResult:
    articles: list[Article]
    total: int
    raw: dict[str, Any] | None = None   # raw provider response (None for local search)
    request_url: str = ""               # without the API key
    status_code: int = 200


# --------------------------------------------------------------------------- #
# Agent outputs (structured)
# --------------------------------------------------------------------------- #
class CollectorOutput(BaseModel):
    interpreted_topic: str = Field(description="One sentence: what news the user is after.")
    focus_terms: list[str] = Field(
        description="Words/phrases that a relevant article body would contain "
        "(names, synonyms). Used to count term hits for the analyst."
    )
    grading_criteria: list[str] = Field(
        default_factory=list,
        description="Extra requirements from the user's request (time frame, angle, region...).",
    )
    search_notes: str = Field(default="", description="Short note on what was searched and why.")
    searching_possible: bool = Field(
        default=True,
        description="False if the search tool said no more searches are possible in this run "
        "(news source unavailable or all search rounds used).")
    search_problem: str = Field(
        default="", description="The error the search tool reported, if any, in one sentence.")


class ArticleAssessment(BaseModel):
    article_ref: str = Field(description="The short reference of the article, e.g. 'a07'.")
    score: int = Field(ge=0, le=10, description="0 = irrelevant, 10 = exactly what the user wants.")
    reason: str = Field(description="One sentence justification.")


class AnalystOutput(BaseModel):
    assessments: list[ArticleAssessment]
    sufficient: bool = Field(
        description="True if the accepted articles are enough for a good report."
    )
    feedback_for_collector: str = Field(
        default="",
        description="If not sufficient: concrete advice for the next search "
        "(missing angles, better keywords, date range, domains).",
    )


class ReportItem(BaseModel):
    article_ref: str
    summary: str = Field(description="1-3 sentence summary focused on the user's interest.")
    why_it_matters: str = Field(default="", description="One sentence on relevance to the user.")


class ReporterOutput(BaseModel):
    headline: str = Field(description="Short title for the digest.")
    overview: str = Field(description="2-3 sentence overview of the overall situation.")
    items: list[ReportItem]

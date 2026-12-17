"""Tools the agents call.

`search_news` is a plain method with type hints and a docstring: Microsoft
Agent Framework (and Google ADK) turn such callables into function-calling
tools, and the docstring becomes the tool description.

The toolbox is created per pipeline run. It
  * chooses between the live API (with raw storage, response cache and quota
    counter) and the local article store (offline mode),
  * hands out short article references ("a01", "a02"...) instead of long
    provider ids, which LLMs copy much more reliably,
  * remembers which articles were found in the current round. The pipeline uses
    that list, not the collector's own claims, as the set of candidates.
  * logs every call to the run log.
Tools never raise to the agent: errors come back as
{"error": "<explanation>", "error_type": "<type>"} and the agent's prompt says
what to do for each type. The hard limits (searches per round, search rounds,
daily quota, a news source that stopped working) only block API requests; the
decision to stop searching, and to stop the loop, stays with the agents.

error_type values:
  invalid_arguments       fix the arguments and try again
  duplicate_search        same / nearly the same search as an earlier one; not sent
  search_limit_reached    the per-round search limit is used; no more searches this round
  round_limit_reached     all search rounds are used; no more searches in this run
  news_source_unavailable the news API is unreachable, rejected the key, or the daily
                          quota is used up; no more searches in this run
  api_error               a single request failed (e.g. server error); not permanent

The Analyst has no tool: NewsAPI's free plan only gives a title, a
description and a ~200-character snippet, and all of it is already in the
Analyst's message, so there is nothing more to read.
"""

from __future__ import annotations

import json
import re
import threading
from typing import Any, Callable

from .config import Settings
from datetime import date, timedelta

from .evidence import term_hits
from .models import SEARCH_IN_FIELDS, SORT_OPTIONS, Article, SearchParams
from .providers.base import NewsProvider, ProviderError
from .run_log import RunLogger
from .storage import Storage

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class QuotaExceeded(Exception):
    pass




class NewsToolbox:
    def __init__(self, settings: Settings, storage: Storage, provider: NewsProvider,
                 logger: RunLogger | None = None, run_id: str | None = None):
        self.settings = settings
        self.storage = storage
        self.provider = provider
        self.logger = logger
        self.run_id = run_id or (logger.run_id if logger else None)
        self.ref_to_id: dict[str, str] = {}
        self.id_to_ref: dict[str, str] = {}
        self.found_this_round: list[str] = []
        self.queries: list[dict[str, Any]] = []
        self.current_agent: str | None = None
        self.blocked: str | None = None     # set after a fatal API error (bad key, quota)
        self.searches_this_round = 0        # search attempts this round (incl. cache hits, duplicates)
        self.round = 0
        self.past_searches: list[dict[str, Any]] = []   # every search of the run, for duplicate checks
        self.seen_refs: set[str] = set()
        # the agent framework may run several tool calls in parallel threads; searches
        # share one SQLite connection and the quota counter, so run them one at a time
        self._lock = threading.Lock()

    # ------------------------------------------------------------ helpers
    def new_round(self) -> None:
        self.found_this_round = []
        self.searches_this_round = 0
        self.round += 1

    def ref_for(self, article_id: str) -> str:
        if article_id not in self.id_to_ref:
            ref = f"a{len(self.id_to_ref) + 1:02d}"
            self.id_to_ref[article_id] = ref
            self.ref_to_id[ref] = article_id
        return self.id_to_ref[article_id]

    def article(self, ref: str) -> Article | None:
        article_id = self.ref_to_id.get(ref.strip().lower())
        return self.storage.get_article(article_id) if article_id else None

    def candidate_view(self, ref: str, focus_terms: list[str]) -> dict[str, Any]:
        """Everything the provider gives about an article, for the analyst."""
        a = self.article(ref)
        if a is None:
            return {"ref": ref, "error": "unknown reference"}
        view: dict[str, Any] = {
            "ref": ref,
            "title": a.title,
            "source": a.source,
            "published": a.published_at[:10],
            "description": a.description,
            "snippet": a.body,
            "term_hits": term_hits(f"{a.title}\n{a.description}\n{a.body}", focus_terms),
        }
        if a.full_length_chars:
            view["full_article_chars"] = a.full_length_chars
        return view

    def _log(self, event: str, **data: Any) -> None:
        if self.logger:
            self.logger.event(event, agent=self.current_agent, **data)

    def _register(self, articles: list[Article]) -> list[str]:
        refs = []
        for a in articles:
            ref = self.ref_for(a.id)
            refs.append(ref)
            if ref not in self.found_this_round:
                self.found_this_round.append(ref)
        return refs

    def quota_status(self) -> dict[str, int]:
        used = self.storage.requests_today(self.provider.name)
        return {"api_requests_used_today": used, "daily_limit": self.settings.daily_request_limit}

    # ------------------------------------------------------------ fetching
    def _fetch(self, params: SearchParams) -> tuple[list[Article], int, str]:
        """Returns (articles, total, source) where source is local | cache | live."""
        if self.settings.news_mode == "offline" or not self.provider.remote:
            articles, total = self.storage.search_local(params)
            return articles, total, "local"

        cached = self.storage.find_cached_response(
            self.provider.name, params, self.settings.cache_ttl_hours)
        if cached is not None:
            articles, total = self.provider.parse(json.loads(cached["body"]))
            self.storage.upsert_articles(articles, raw_response_id=cached["id"])
            return articles, total, "cache"

        if self.blocked:
            raise QuotaExceeded(self.blocked)
        try:
            self.provider.check_config()  # e.g. missing key: nothing is sent, nothing counted
        except ProviderError as e:
            if e.fatal:
                self.blocked = str(e)
            raise
        used = self.storage.requests_today(self.provider.name)
        limit = self.settings.daily_request_limit
        if used >= limit:
            raise QuotaExceeded(f"Daily API limit reached ({used}/{limit}). "
                                "Switch NEWS_MODE=offline or wait until 00:00 UTC.")
        try:
            result = self.provider.search(params)
        except ProviderError as e:
            self.storage.record_api_request(
                self.provider.name, run_id=self.run_id, request_url=e.request_url,
                status_code=e.status_code, ok=False, result_count=None, error=str(e))
            if e.fatal:
                self.blocked = f"News API unusable for this run: {e}"
            raise
        self.storage.record_api_request(
            self.provider.name, run_id=self.run_id, request_url=result.request_url,
            status_code=result.status_code, ok=True, result_count=len(result.articles))
        raw_id = self.storage.save_raw_response(
            self.provider.name, params, result.request_url, result.status_code,
            json.dumps(result.raw, ensure_ascii=False))
        self.storage.upsert_articles(result.articles, raw_response_id=raw_id)

        used += 1
        if used >= limit * self.settings.warn_at_fraction:
            self._log("warning", message=f"API quota at {used}/{limit} for today")
        return result.articles, result.total, "live"

    # ------------------------------------------------------------ tools
    def search_news(self, query: str, from_date: str = "", to_date: str = "",
                    search_in: str = "", domains: str = "", sort_by: str = "relevancy") -> dict:
        """Search recent news articles (English, about the last 30 days, at least 1 day old).

        Args:
            query: Keywords. Supports AND, OR, NOT, parentheses, "exact phrases",
                +must and -mustnot, e.g. 'Tesla AND (launch OR unveils OR "new model")'.
                Always write AND / OR explicitly between terms.
            from_date: Only articles published on/after this date (YYYY-MM-DD). Optional.
            to_date: Only articles published on/before this date (YYYY-MM-DD). Optional.
            search_in: Where the query must match: "title", "description", "content",
                comma-separated, e.g. "title,description" for focused results.
                Empty (default) = all fields, broader but noisier.
            domains: Only these news sites, comma-separated, e.g. "bbc.co.uk,reuters.com". Optional.
            sort_by: "relevancy" (default), "publishedAt" (newest first) or "popularity".

        Returns:
            {"results": [{"ref", "title", "source", "published", "description"}], "total_hits", ...}
            Use the "ref" values (e.g. "a07") to refer to articles.
        """
        with self._lock:
            return self._search_news(query, from_date, to_date, search_in, domains, sort_by)

    def _search_news(self, query: str, from_date: str, to_date: str, search_in: str,
                     domains: str, sort_by: str) -> dict:
        call = {"query": query, "from_date": from_date, "to_date": to_date,
                "search_in": search_in, "domains": domains, "sort_by": sort_by}
        self._log("tool_call", tool="search_news", arguments=call)
        blocked = self.search_blocked()
        if blocked:
            return self._tool_error("search_news", *blocked)

        error = _validate(query, from_date, to_date, search_in, domains, sort_by)
        if error:
            return self._tool_error("search_news", error + ". Fix the arguments and try again.",
                                    "invalid_arguments")
        # every valid attempt counts, also cache hits and refused duplicates: otherwise a
        # model can loop on free searches
        self.searches_this_round += 1
        duplicate = self._find_duplicate(query, from_date, to_date, search_in, domains)
        if duplicate:
            return self._tool_error("search_news", duplicate, "duplicate_search")
        notes: list[str] = []
        live = self.settings.news_mode == "live" and self.provider.remote
        if live:
            from_date, to_date, note = _clamp_dates(from_date, to_date, self.settings.max_history_days)
            if note:
                notes.append(note)
        params = SearchParams(
            query=query.strip(), from_date=from_date or None, to_date=to_date or None,
            search_in=search_in.replace(" ", "") or None, domains=domains.replace(" ", "") or None,
            exclude_domains=self.settings.exclude_domains or None,
            language=self.settings.news_language or None, sort_by=sort_by,
            page_size=(self.provider.max_results or 100) if live else self.settings.results_per_search)
        try:
            articles, total, source = self._fetch(params)
        except (QuotaExceeded, ProviderError) as e:
            if isinstance(e, QuotaExceeded) or e.fatal:
                self.blocked = self.blocked or str(e)
                return self._tool_error("search_news", *self.search_blocked())
            return self._tool_error(
                "search_news", f"The search failed: {e}. This is not permanent: you may try one "
                "different search, or call submit_search_report with what you have.", "api_error")

        articles = articles[: self.settings.results_per_search]
        refs = self._register(articles)
        new_refs = [r for r in refs if r not in self.seen_refs]
        self.seen_refs.update(refs)
        self.past_searches.append({"round": self.round, "query": query,
                                   "filters": _filters(from_date, to_date, search_in, domains),
                                   "operators": query_operators(query),
                                   "terms": query_terms(query), "refs": refs})
        self.queries.append({**call, "from_date": from_date, "to_date": to_date, "source": source,
                             "returned": len(articles), "total_hits": total})
        result: dict[str, Any] = {
            "query": query,
            "source": source,
            "total_hits": total,
            "returned": len(articles),
            "new_results": len(new_refs),
            "results": [
                {"ref": ref, "title": a.title, "source": a.source,
                 "published": a.published_at[:10], "description": a.description[:200]}
                for ref, a in zip(refs, articles)
            ],
        }
        left = max(self.settings.max_searches_per_round - self.searches_this_round, 0)
        result["searches_left_this_round"] = left
        result["next_step"] = (
            "No searches left in this round: call submit_search_report now." if left == 0 else
            "If these results cover the request, call submit_search_report now. Search again "
            "only for a clearly different angle that is still missing.")
        if source != "local":
            result.update(self.quota_status())
        if not articles:
            notes.append("No results. Try fewer or broader terms, OR between synonyms, "
                         "search_in empty (all fields) or a wider date range.")
        elif not new_refs:
            notes.append("All of these articles were already found by earlier searches. "
                         "Search for a different angle, or stop searching.")
        if notes:
            result["notes"] = notes
        quota = (f"{result['api_requests_used_today']}/{result['daily_limit']}"
                 if "api_requests_used_today" in result else None)
        self._log("tool_result", tool="search_news", source=source, total_hits=total,
                  refs=refs, titles=[a.title for a in articles], notes=notes, quota=quota,
                  new_results=len(new_refs))
        return result

    def search_blocked(self) -> tuple[str, str] | None:
        """(message, error_type) if no search may be sent now, else None. These are the
        hard limits: they only block API requests and explain why; what to do about
        it is the agent's decision."""
        if self.blocked:
            return (f"No search made: the news API cannot be used any more in this run "
                    f"({self.blocked}). No further searches are possible. Stop calling "
                    "search_news and call submit_search_report with searching_possible false "
                    "and this error as search_problem.", "news_source_unavailable")
        if self.round > self.settings.max_rounds:
            return (f"No search made: all {self.settings.max_rounds} search rounds of this run "
                    "are used. No further searches are possible. Stop calling search_news and "
                    "call submit_search_report with searching_possible false.",
                    "round_limit_reached")
        limit = self.settings.max_searches_per_round
        if self.searches_this_round >= limit:
            return (f"No search made: the limit of {limit} searches per round is reached. "
                    "Stop calling search_news in this round and call submit_search_report.",
                    "search_limit_reached")
        return None

    def search_status(self) -> str:
        """Whether another search round is possible, for the analyst (facts only)."""
        if self.blocked:
            return f"Searching is no longer possible: the news API cannot be used ({self.blocked})."
        if self.round >= self.settings.max_rounds:
            return ("Searching is no longer possible: this was the last of "
                    f"{self.settings.max_rounds} search rounds.")
        return (f"Searching is possible: {self.settings.max_rounds - self.round} more search "
                "round(s) left.")

    def submit_search_report(self, interpreted_topic: str, focus_terms: list[str],
                             grading_criteria: list[str] | None = None, search_notes: str = "",
                             searching_possible: bool = True, search_problem: str = "") -> dict:
        """Submit your final answer and end your turn. Call this once, when you are done
        searching (also when searching failed). Do not write the answer as text.

        Args:
            interpreted_topic: One sentence: what news the user wants.
            focus_terms: 3-8 words or short phrases a relevant article would contain.
            grading_criteria: Extra requirements from the request (time frame, angle, region,
                exclusions). Empty list if none.
            search_notes: Short note on what you searched and why.
            searching_possible: false only if search_news returned round_limit_reached or
                news_source_unavailable.
            search_problem: The search tool's error in one sentence, if any; otherwise "".

        Returns:
            {"status": "received"}, or an error to fix.
        """
        call = {"interpreted_topic": interpreted_topic, "focus_terms": focus_terms,
                "grading_criteria": grading_criteria or [], "search_notes": search_notes,
                "searching_possible": searching_possible, "search_problem": search_problem}
        self._log("tool_call", tool="submit_search_report", arguments=call)
        terms = [t for t in (focus_terms or []) if str(t).strip()]
        if not (interpreted_topic or "").strip() or not terms:
            return self._tool_error(
                "submit_search_report", "interpreted_topic and at least one focus term are "
                "required. Call submit_search_report again with them.", "invalid_arguments")
        self._log("tool_result", tool="submit_search_report", status="received")
        return {"status": "received"}

    def round_summary(self, titles: int = 8) -> str:
        """The searches of the current round and what they found, as plain text."""
        lines = []
        for q in self.past_searches:
            if q["round"] != self.round:
                continue
            lines.append(f"- search_news({q['query']!r}) found {len(q['refs'])} articles:")
            for ref in q["refs"][:titles]:
                art = self.article(ref)
                lines.append(f"    {ref} {art.title if art else '?'}")
        return "\n".join(lines) or "(no successful searches this round)"

    def _find_duplicate(self, query: str, from_date: str, to_date: str, search_in: str,
                        domains: str) -> str | None:
        """An error message if this search repeats (or nearly repeats) an earlier one
        of this run with the same filters. The sort order is ignored: with at most
        ~20 results kept, re-sorting the same query mostly finds the same articles."""
        filters = _filters(from_date, to_date, search_in, domains)
        terms, operators = query_terms(query), query_operators(query)
        for past in self.past_searches:
            # other filters or other logic (e.g. AND -> OR to broaden) = a different search
            if (past["filters"] != filters or past["operators"] != operators
                    or not terms or not past["terms"]):
                continue
            overlap = len(terms & past["terms"]) / len(terms | past["terms"])
            if overlap >= self.settings.duplicate_search_overlap:
                kind = "the same search" if overlap == 1 else \
                    f"almost the same search ({overlap:.0%} of the keywords are the same)"
                found = ", ".join(past["refs"][:10]) or "no articles"
                return (f"Not searched: this is {kind} as one made in round {past['round']}: "
                        f"{past['query']!r}, which found {found}. Use clearly different "
                        "keywords, another angle or other dates - or call "
                        "submit_search_report with what you have.")
        return None

    def _tool_error(self, tool: str, message: str, error_type: str = "error") -> dict:
        self._log("tool_result", tool=tool, error=message, error_type=error_type)
        return {"error": message, "error_type": error_type}

    # ------------------------------------------------------------ per agent
    def collector_tools(self) -> list[Callable[..., dict]]:
        return [self.search_news, self.submit_search_report]

    def analyst_tools(self) -> list[Callable[..., dict]]:
        return []


_DOMAIN_RE = re.compile(r"^[a-z0-9.-]+\.[a-z]{2,}$")
_TERM_RE = re.compile(r'"([^"]+)"|([^\s()"]+)')


def query_terms(query: str) -> frozenset[str]:
    """Keywords of a query for duplicate detection: phrases and words, lower case,
    without operators and +/- prefixes. 'Tesla AND (Optimus OR "new car")' ->
    {'tesla', 'optimus', 'new car'}."""
    terms = set()
    for phrase, word in _TERM_RE.findall(query):
        term = " ".join((phrase or word).lower().split()).strip("+-")
        if term and term not in {"and", "or", "not"}:
            terms.add(term)
    return frozenset(terms)


def query_operators(query: str) -> frozenset[str]:
    ops = set(re.findall(r"\b(AND|OR|NOT)\b", query))
    ops |= {"NOT" for _ in re.findall(r'(?:^|[\s(])-(?=["\w])', query)}
    return frozenset(ops)


def _filters(from_date: str, to_date: str, search_in: str, domains: str) -> tuple:
    def csv(v: str) -> tuple:
        return tuple(sorted({x.strip().lower() for x in v.split(",") if x.strip()}))
    return (from_date or "", to_date or "", csv(search_in), csv(domains))


def _validate(query: str, from_date: str, to_date: str, search_in: str, domains: str,
              sort_by: str) -> str | None:
    if not query or not query.strip():
        return "query must not be empty"
    if len(query) > 500:
        return "query is too long (max 500 characters)"
    for name, value in (("from_date", from_date), ("to_date", to_date)):
        if value and not _DATE_RE.match(value):
            return f"{name} must be YYYY-MM-DD, got {value!r}"
    fields = [f.strip() for f in search_in.split(",") if f.strip()]
    if any(f not in SEARCH_IN_FIELDS for f in fields):
        return f"search_in must be a comma-separated subset of {', '.join(SEARCH_IN_FIELDS)}"
    bad = [d for d in (d.strip().lower() for d in domains.split(",")) if d and not _DOMAIN_RE.match(d)]
    if bad:
        return f"domains must be plain domains like bbc.co.uk, got {bad[0]!r}"
    if sort_by not in SORT_OPTIONS:
        return f"sort_by must be one of {', '.join(SORT_OPTIONS)}"
    return None


def _clamp_dates(from_date: str, to_date: str, max_days: int,
                 today: date | None = None) -> tuple[str, str, str]:
    """The free plan cannot search further back than `max_days`: move from_date
    forward instead of letting the API reject the request (which costs quota)."""
    oldest = ((today or date.today()) - timedelta(days=max_days - 1)).isoformat()
    note = ""
    if from_date and from_date < oldest:
        note = f"from_date moved to {oldest}: the news API only covers the last {max_days} days."
        from_date = oldest
    if to_date and to_date < oldest:
        note = f"to_date {to_date} is older than the {max_days}-day limit; searching from {oldest}."
        to_date = ""
    return from_date, to_date, note

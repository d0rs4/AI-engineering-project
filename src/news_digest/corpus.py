"""Managing the local article store: collecting from the live API, importing
saved responses, quota and store statistics. Used by the CLI (main.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from .config import Settings
from .models import SearchParams
from .providers import make_provider
from .run_log import RunLogger, new_run_id
from .storage import Storage
from .tools import NewsToolbox


def search(settings: Settings, query: str, **kwargs: Any) -> dict:
    """Call the `search_news` tool directly (debugging). Logged like an agent run."""
    storage = Storage(settings.db_path)
    run_id = "manual-" + new_run_id()
    with RunLogger(settings.log_dir, run_id) as log:
        toolbox = NewsToolbox(settings, storage, make_provider(settings), log, run_id)
        return toolbox.search_news(query, **kwargs)


def collect(settings: Settings, queries: list[str], pages: int = 1, page_size: int = 100,
            from_date: str | None = None, sort_by: str = "relevancy", search_in: str | None = None,
            echo: Callable[[str], None] = print) -> int:
    """Fetch pages for several queries from the live API into the local store.
    Returns the number of articles in the store afterwards."""
    settings.news_mode = "live"
    storage = Storage(settings.db_path)
    provider = make_provider(settings)
    run_id = "collect-" + new_run_id()
    with RunLogger(settings.log_dir, run_id) as log:
        toolbox = NewsToolbox(settings, storage, provider, log, run_id)
        for query in queries:
            for page in range(1, pages + 1):
                params = SearchParams(query=query, from_date=from_date, page=page,
                                      page_size=page_size, sort_by=sort_by, search_in=search_in,
                                      language=settings.news_language or None,
                                      exclude_domains=settings.exclude_domains or None)
                articles, total, source = toolbox._fetch(params)
                echo(f"[{query!r} p{page}] {source}: {len(articles)} articles (total hits {total})")
                reachable = min(total, provider.max_results or total)
                if page * page_size >= reachable:
                    break
    echo(f"API requests today: {storage.requests_today(provider.name)}/{settings.daily_request_limit}")
    return storage.count_articles()


def import_file(settings: Settings, path: Path) -> tuple[int, int]:
    """Load a saved raw provider response (JSON) into the store, without any API call.
    Returns (imported, total in store)."""
    storage = Storage(settings.db_path)
    provider = make_provider(settings)
    body = path.read_text(encoding="utf-8")
    articles, _ = provider.parse(json.loads(body))
    raw_id = storage.save_raw_response(provider.name, SearchParams(query=f"import:{path.name}"),
                                       request_url=f"file:{path}", status_code=200, body=body)
    storage.upsert_articles(articles, raw_response_id=raw_id)
    return len(articles), storage.count_articles()


def usage_lines(settings: Settings, days: int = 7) -> list[str]:
    storage = Storage(settings.db_path)
    name = settings.news_provider
    used, limit = storage.requests_today(name), settings.daily_request_limit
    lines = [f"{name}: {used}/{limit} requests today (UTC), {max(limit - used, 0)} left"]
    for day, total, failed in storage.request_history(name, days):
        lines.append(f"  {day}  {total:4d} requests  ({failed} failed)")
    return lines


def stats(settings: Settings) -> dict[str, Any]:
    storage = Storage(settings.db_path)
    return {
        "db": str(settings.db_path),
        "articles": storage.count_articles(),
        "raw_responses": storage.conn.execute("SELECT COUNT(*) FROM raw_responses").fetchone()[0],
    }


def requests_today(settings: Settings) -> int:
    if not Path(settings.db_path).exists():
        return 0
    return Storage(settings.db_path).requests_today(settings.news_provider)


def article_count(settings: Settings) -> int:
    if not Path(settings.db_path).exists():
        return 0
    return Storage(settings.db_path).count_articles()

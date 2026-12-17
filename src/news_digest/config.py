"""Runtime configuration, read from environment variables (and a local .env file).

Defaults: offline news search (no API calls) and the Lehmus agent runner.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = PROJECT_ROOT / "src" / "prompts"


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env loader (KEY=VALUE lines). Existing env vars win."""
    path = path or PROJECT_ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


@dataclass
class Settings:
    # --- news source -------------------------------------------------------
    news_mode: str = "offline"            # "offline" = search local DB only, "live" = call the API
    news_provider: str = "newsapi"
    news_api_key: str = ""
    daily_request_limit: int = 100        # NewsAPI free Developer plan: 100 requests/day
    warn_at_fraction: float = 0.8         # warn when 80 % of the daily quota is used
    cache_ttl_hours: float = 6.0          # identical live request within TTL -> reuse stored raw response
    news_language: str = "en"             # ISO-639-1; "" = all languages
    exclude_domains: str = "biztoc.com"   # aggregators that repost other outlets' stories
    max_history_days: int = 30            # free plan: search at most one month back (live mode)
    results_per_search: int = 20          # articles per search shown to the collector / kept as candidates
    max_searches_per_round: int = 3       # hard cap on search_news calls per collector round
    duplicate_search_overlap: float = 0.7  # keyword overlap (Jaccard) at which a search counts as a repeat

    # --- storage -------------------------------------------------------------
    db_path: Path = PROJECT_ROOT / "src" / "cache" / "news.sqlite3"
    log_dir: Path = PROJECT_ROOT / "logs"
    results_dir: Path = PROJECT_ROOT / "results"

    # --- pipeline --------------------------------------------------------------
    max_rounds: int = 3                   # collector <-> analyst feedback rounds (hard cap)
    target_articles: int = 5              # how many articles the reporter gets
    min_score: int = 7                    # analyst score (0-10) that counts as "good"
    max_candidates_per_round: int = 25    # cap on new articles sent to the analyst per round

    # --- agents ------------------------------------------------------------------
    runner: str = "lehmus"                # "lehmus" (MAF agents on Lehmus) or "heuristic" (offline, no LLM)
    llm_api_key: str = ""
    llm_endpoint: str = "https://api.lehmus-ai.oulu.fi/v1"
    llm_model: str = "Qwen3.8-27B"
    llm_temperature: float = 0.2
    llm_max_tool_iterations: int = 8      # model round-trips per agent turn (tool-call loop cap)
    debug_requests: bool = False          # also write every full model request to logs/<run>.requests.jsonl

    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        return cls(
            news_mode=_env("NEWS_MODE", "offline"),
            news_provider=_env("NEWS_PROVIDER", "newsapi"),
            news_api_key=_env("NEWS_API_KEY", ""),
            daily_request_limit=int(_env("NEWS_DAILY_REQUEST_LIMIT", "100")),
            warn_at_fraction=float(_env("NEWS_WARN_AT_FRACTION", "0.8")),
            cache_ttl_hours=float(_env("NEWS_CACHE_TTL_HOURS", "6")),
            news_language=os.environ.get("NEWS_LANGUAGE", "en").strip(),
            exclude_domains=os.environ.get("NEWS_EXCLUDE_DOMAINS", "biztoc.com").strip(),
            max_history_days=int(_env("NEWS_MAX_HISTORY_DAYS", "30")),
            results_per_search=int(_env("NEWS_RESULTS_PER_SEARCH", "20")),
            max_searches_per_round=int(_env("NEWS_MAX_SEARCHES_PER_ROUND", "3")),
            db_path=Path(_env("NEWS_DB_PATH", str(PROJECT_ROOT / "src" / "cache" / "news.sqlite3"))),
            log_dir=Path(_env("LOG_DIR", str(PROJECT_ROOT / "logs"))),
            results_dir=Path(_env("RESULTS_DIR", str(PROJECT_ROOT / "results"))),
            max_rounds=int(_env("PIPELINE_MAX_ROUNDS", "3")),
            target_articles=int(_env("PIPELINE_TARGET_ARTICLES", "5")),
            min_score=int(_env("PIPELINE_MIN_SCORE", "7")),
            max_candidates_per_round=int(_env("PIPELINE_MAX_CANDIDATES", "25")),
            runner=_env("AGENT_RUNNER", "lehmus"),
            llm_api_key=_env("LEHMUS_API_KEY", ""),
            llm_endpoint=_env("LEHMUS_END_POINT", "https://api.lehmus-ai.oulu.fi/v1"),
            llm_model=_env("LEHMUS_MODEL", "Qwen3.8-27B"),
            llm_temperature=float(_env("LEHMUS_TEMPERATURE", "0.2")),
            debug_requests=_env("LOG_DEBUG_REQUESTS", "false").lower() in ("1", "true", "yes"),
        )

    @property
    def llm_base_url(self) -> str:
        """OpenAI-style base URL (".../v1"), also when LEHMUS_END_POINT is the
        full ".../v1/responses" URL as given in the assignment."""
        url = self.llm_endpoint.rstrip("/")
        for suffix in ("/responses", "/chat/completions"):
            if url.endswith(suffix):
                url = url[: -len(suffix)]
        return url

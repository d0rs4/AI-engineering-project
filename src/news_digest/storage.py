"""SQLite storage.

Tables
------
raw_responses  every raw API response body, exactly as received (JSON text)
articles       parsed articles (+ the raw item JSON), one row per article
articles_fts   FTS5 full-text index over title / description / body (offline search)
api_requests   one row per outbound API request -> persistent quota counter
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import Article, SearchParams

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_responses (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    provider      TEXT NOT NULL,
    request_key   TEXT NOT NULL,          -- normalized params as JSON (cache key)
    request_url   TEXT NOT NULL,          -- never contains the API key
    status_code   INTEGER NOT NULL,
    fetched_at    TEXT NOT NULL,
    body          TEXT NOT NULL           -- raw response body
);
CREATE INDEX IF NOT EXISTS idx_raw_key ON raw_responses(provider, request_key, fetched_at);

CREATE TABLE IF NOT EXISTS articles (
    id              TEXT PRIMARY KEY,
    provider        TEXT NOT NULL,
    native_id       TEXT NOT NULL,
    title           TEXT NOT NULL,
    url             TEXT NOT NULL,
    published_at    TEXT NOT NULL,
    source          TEXT,
    description     TEXT,
    body            TEXT,                 -- text the provider gives (NewsAPI: ~200-char snippet)
    author          TEXT,
    full_length_chars INTEGER,
    raw_json        TEXT NOT NULL,
    raw_response_id INTEGER REFERENCES raw_responses(id),
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_articles_pub ON articles(published_at);

CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
    article_id UNINDEXED, title, description, body, tokenize = 'porter unicode61'
);

CREATE TABLE IF NOT EXISTS api_requests (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    provider      TEXT NOT NULL,
    requested_at  TEXT NOT NULL,
    run_id        TEXT,
    request_url   TEXT,
    status_code   INTEGER,
    ok            INTEGER NOT NULL,
    result_count  INTEGER,
    error         TEXT
);
CREATE INDEX IF NOT EXISTS idx_req_day ON api_requests(provider, requested_at);
"""


SCHEMA_VERSION = 2          # bump when the tables change; old DBs must be deleted


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Storage:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the agent framework runs sync tools in a worker
        # thread. Calls are still sequential, never concurrent.
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._check_schema_version()
        self.conn.executescript(SCHEMA)
        self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.conn.commit()

    def _check_schema_version(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        has_tables = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='articles'").fetchone()
        if has_tables and version != SCHEMA_VERSION:
            self.conn.close()
            raise RuntimeError(f"{self.db_path} uses an old database format (version {version}, "
                               f"expected {SCHEMA_VERSION}). It only holds cached data: delete "
                               "it and import/collect again.")

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ raw
    def save_raw_response(self, provider: str, params: SearchParams, request_url: str,
                          status_code: int, body: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO raw_responses(provider, request_key, request_url, status_code, fetched_at, body)"
            " VALUES (?,?,?,?,?,?)",
            (provider, _key(params), request_url, status_code, iso(utcnow()), body),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def find_cached_response(self, provider: str, params: SearchParams,
                             ttl_hours: float) -> sqlite3.Row | None:
        """Latest successful raw response for an identical request within the TTL."""
        if ttl_hours <= 0:
            return None
        cutoff = iso(utcnow() - timedelta(hours=ttl_hours))
        return self.conn.execute(
            "SELECT * FROM raw_responses WHERE provider=? AND request_key=? AND status_code=200"
            " AND fetched_at >= ? ORDER BY fetched_at DESC LIMIT 1",
            (provider, _key(params), cutoff),
        ).fetchone()

    # ------------------------------------------------------------- articles
    def upsert_articles(self, articles: list[Article], raw_response_id: int | None = None) -> None:
        now = iso(utcnow())
        for a in articles:
            self.conn.execute(
                """INSERT INTO articles(id, provider, native_id, title, url, published_at, source,
                       description, body, author, full_length_chars, raw_json, raw_response_id,
                       first_seen_at, last_seen_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                       title=excluded.title, url=excluded.url, published_at=excluded.published_at,
                       source=excluded.source, description=excluded.description,
                       body=CASE WHEN length(excluded.body) > 0 THEN excluded.body ELSE articles.body END,
                       author=excluded.author, full_length_chars=excluded.full_length_chars,
                       raw_json=excluded.raw_json,
                       raw_response_id=COALESCE(excluded.raw_response_id, articles.raw_response_id),
                       last_seen_at=excluded.last_seen_at""",
                (a.id, a.provider, a.native_id, a.title, a.url, a.published_at, a.source,
                 a.description, a.body, a.author, a.full_length_chars,
                 json.dumps(a.raw, ensure_ascii=False),
                 raw_response_id, now, now),
            )
            row = self.conn.execute("SELECT title, description, body FROM articles WHERE id=?",
                                    (a.id,)).fetchone()
            self.conn.execute("DELETE FROM articles_fts WHERE article_id=?", (a.id,))
            self.conn.execute(
                "INSERT INTO articles_fts(article_id, title, description, body) VALUES (?,?,?,?)",
                (a.id, row["title"], row["description"] or "", row["body"] or ""),
            )
        self.conn.commit()

    def get_article(self, article_id: str) -> Article | None:
        row = self.conn.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
        return _row_to_article(row) if row else None

    def count_articles(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0])

    def search_local(self, params: SearchParams) -> tuple[list[Article], int]:
        """Full-text search over the stored corpus (used in offline mode).

        Mirrors the NewsAPI parameters that make sense locally: AND / OR / NOT,
        +word / -word and "quoted phrases", search_in, dates, domains and sort.
        Plain words are first tried with AND; if that finds nothing, retried with
        OR so that LLM keyword variations still return something.
        """
        attempts = [to_fts_query(params.query, implicit="AND"),
                    to_fts_query(params.query, implicit="OR")]
        columns = _fts_columns(params.search_in)
        if columns:
            attempts = [f"{{{columns}}} : ({a})" if a else a for a in attempts]
        for fts in dict.fromkeys(a for a in attempts if a):
            articles, total = self._search_fts(fts, params)
            if total:
                return articles, total
        return [], 0

    def _search_fts(self, fts: str, params: SearchParams) -> tuple[list[Article], int]:
        where = ["articles_fts MATCH ?"]
        args: list[Any] = [fts]
        if params.from_date:
            where.append("a.published_at >= ?")
            args.append(params.from_date)
        if params.to_date:
            where.append("a.published_at < ?")
            args.append(_next_day(params.to_date))
        domains = _csv(params.domains)
        if domains:
            where.append("(" + " OR ".join([_DOMAIN_SQL] * len(domains)) + ")")
            for d in domains:
                args += [f"%://{d}/%", f"%.{d}/%"]
        for d in _csv(params.exclude_domains):
            where.append(f"NOT {_DOMAIN_SQL}")
            args += [f"%://{d}/%", f"%.{d}/%"]
        order = ("a.published_at DESC" if params.sort_by == "publishedAt"
                 else "bm25(articles_fts, 0, 10.0, 4.0, 1.0)")
        base = (f"FROM articles_fts JOIN articles a ON a.id = articles_fts.article_id "
                f"WHERE {' AND '.join(where)}")
        try:
            total = int(self.conn.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0])
            offset = (max(params.page, 1) - 1) * params.page_size
            rows = self.conn.execute(
                f"SELECT a.* {base} ORDER BY {order} LIMIT ? OFFSET ?",
                [*args, params.page_size, offset],
            ).fetchall()
        except sqlite3.OperationalError:
            return [], 0
        return [_row_to_article(r) for r in rows], total

    # ---------------------------------------------------------- api counter
    def record_api_request(self, provider: str, *, run_id: str | None, request_url: str,
                           status_code: int | None, ok: bool, result_count: int | None,
                           error: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO api_requests(provider, requested_at, run_id, request_url, status_code, ok,"
            " result_count, error) VALUES (?,?,?,?,?,?,?,?)",
            (provider, iso(utcnow()), run_id, request_url, status_code, int(ok), result_count, error),
        )
        self.conn.commit()

    def requests_today(self, provider: str) -> int:
        """Requests sent since 00:00 UTC (failed requests count too: they use quota)."""
        day_start = utcnow().strftime("%Y-%m-%dT00:00:00Z")
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM api_requests WHERE provider=? AND requested_at >= ?",
            (provider, day_start),
        ).fetchone()[0])

    def request_history(self, provider: str, days: int = 7) -> list[tuple[str, int, int]]:
        """[(YYYY-MM-DD, total, failed)] for the last `days` days."""
        since = iso(utcnow() - timedelta(days=days))
        rows = self.conn.execute(
            "SELECT substr(requested_at,1,10) d, COUNT(*), SUM(1-ok) FROM api_requests"
            " WHERE provider=? AND requested_at >= ? GROUP BY d ORDER BY d",
            (provider, since),
        ).fetchall()
        return [(r[0], int(r[1]), int(r[2] or 0)) for r in rows]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _key(params: SearchParams) -> str:
    return json.dumps(params.normalized(), sort_keys=True)


_DOMAIN_SQL = "(lower(a.url) LIKE ? OR lower(a.url) LIKE ?)"
_FTS_COLUMNS = {"title": "title", "description": "description", "content": "body"}


def _csv(value: str | None) -> list[str]:
    return [v.strip().lower() for v in (value or "").split(",") if v.strip()]


def _fts_columns(search_in: str | None) -> str:
    """NewsAPI searchIn ("title,description") -> FTS5 column filter ("title description")."""
    cols = [_FTS_COLUMNS[f] for f in _csv(search_in) if f in _FTS_COLUMNS]
    return " ".join(dict.fromkeys(cols)) if cols and len(set(cols)) < 3 else ""


def _next_day(date_str: str) -> str:
    try:
        d = datetime.strptime(date_str[:10], "%Y-%m-%d")
        return (d + timedelta(days=1)).strftime("%Y-%m-%d")
    except ValueError:
        return date_str


def _row_to_article(row: sqlite3.Row) -> Article:
    return Article(
        id=row["id"], provider=row["provider"], native_id=row["native_id"], title=row["title"],
        url=row["url"], published_at=row["published_at"], source=row["source"] or "",
        description=row["description"] or "", body=row["body"] or "", author=row["author"] or "",
        full_length_chars=row["full_length_chars"] or 0, raw=json.loads(row["raw_json"] or "{}"),
    )


_TOKEN_RE = re.compile(r'"([^"]+)"|([()])|([^\s()"]+)')
_OPERATORS = {"AND", "OR", "NOT"}


def to_fts_query(query: str, implicit: str = "AND") -> str:
    """Translate a NewsAPI-style query ('a AND (b OR c)', 'NOT z', '+must', '-not',
    '"a phrase"') into a safe FTS5 query. Punctuation is stripped so an LLM-written query
    cannot cause an FTS syntax error; unbalanced parentheses are dropped."""
    parts: list[str] = []
    # +word = must appear (same as AND), -word = must not appear (same as NOT)
    query = re.sub(r'(^|[\s(])\+(?=["\w])', r"\1", query)
    query = re.sub(r'(^|[\s(])-(?=["\w])', r"\1NOT ", query)
    for phrase, paren, word in _TOKEN_RE.findall(query):
        if phrase:
            words = re.findall(r"\w+", phrase)
            if words:
                parts.append('"' + " ".join(words) + '"')
        elif paren:
            parts.append(paren)
        elif word.upper() in _OPERATORS and word.isupper():
            parts.append(word)
        else:
            parts.extend('"' + w + '"' for w in re.findall(r"\w+", word))

    if not _balanced(parts):
        parts = [p for p in parts if p not in "()"]

    # rebuild, inserting the implicit operator between adjacent operands
    out: list[str] = []
    for p in parts:
        prev = out[-1] if out else None
        if p in _OPERATORS:
            if prev is None or prev == "(":
                if p == "NOT":
                    out.append("NOT")         # leading NOT, fixed below
                continue
            if prev in _OPERATORS:
                if p == "NOT":                # "a AND NOT b" -> "a NOT b"
                    out[-1] = "NOT"
                continue
            out.append(p)
        elif p == ")":
            while out and out[-1] in _OPERATORS:
                out.pop()
            if out and out[-1] == "(":
                out.pop()                     # empty group
            else:
                out.append(")")
        else:                                 # operand or "("
            if prev is not None and prev not in _OPERATORS and prev != "(":
                out.append(implicit)
            out.append(p)
    while out and out[-1] in _OPERATORS | {"("}:
        out.pop()
    # FTS5 NOT is binary: a leading "NOT x" cannot be expressed, so drop it
    if out and out[0] == "NOT":
        out = out[2:] if len(out) > 1 and out[1] != "(" else []
        while out and out[0] in _OPERATORS:
            out.pop(0)
    result = " ".join(out)
    return result if _balanced(result.split()) else result.replace("(", "").replace(")", "")


def _balanced(tokens: list[str]) -> bool:
    depth = 0
    for t in tokens:
        depth += t == "("
        depth -= t == ")"
        if depth < 0:
            return False
    return depth == 0

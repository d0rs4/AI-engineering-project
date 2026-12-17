# The local news database

The system keeps everything it gets from the news API in one SQLite file. It
serves three purposes:

1. **Raw storage**: every API response is kept exactly as it was received.
2. **Offline search**: the articles can be searched locally, so development
   runs (`NEWS_MODE=offline`) need no API requests.
3. **Request counter**: every request sent to the API is recorded, so the
   daily limit (100 requests on the NewsAPI free plan) is tracked across runs.

| | |
|---|---|
| File | `src/cache/news.sqlite3` (change with `NEWS_DB_PATH` in `.env`) |
| Created | automatically, the first time the program needs it |
| Code | `src/news_digest/storage.py` (`Storage` class, schema in `SCHEMA`) |
| In git | **no**: the file is git-ignored. It holds news content that the NewsAPI terms do not allow to be published |
| Deleted automatically | never. Nothing expires; the file only grows |

## Tables at a glance

```mermaid
erDiagram
    raw_responses ||--o{ articles : "articles parsed from it"
    articles ||--|| articles_fts : "search index entry"
    api_requests }o..o| raw_responses : "same request (no stored link)"

    raw_responses {
        int id PK
        text provider
        text request_key
        text request_url
        int status_code
        text fetched_at
        text body
    }
    articles {
        text id PK
        text title
        text url
        text published_at
        text source
        text description
        text body
        int raw_response_id FK
    }
    articles_fts {
        text article_id
        text title
        text description
        text body
    }
    api_requests {
        int id PK
        text requested_at
        text run_id
        int status_code
        int ok
        int result_count
    }
```

| Table | One row per | Written when |
|---|---|---|
| `raw_responses` | API response (or imported file) | a live search succeeds; `main.py import <file>` |
| `articles` | unique article | the articles of a response are parsed |
| `articles_fts` | article | together with `articles` (search index) |
| `api_requests` | request sent to the API | after every live request, successful or not |

All timestamps are text in ISO 8601, UTC, e.g. `2026-12-17T14:17:01Z`.

---

## `raw_responses`: the API responses, unchanged

Every successful live search stores the complete response body here before
anything else happens. If the parser has a bug, or more fields are needed
later, the original data is still available.

| Column | Meaning |
|---|---|
| `id` | Running number |
| `provider` | Which news API, e.g. `newsapi` |
| `request_key` | The search parameters in a fixed, normalised form (JSON; lower case, sorted). Two searches with the same key are the same search. Used by the response cache |
| `request_url` | The URL that was requested. **Never contains the API key**: the key is sent in a header |
| `status_code` | HTTP status, `200` for stored responses |
| `fetched_at` | When the response arrived (UTC) |
| `body` | The full response as received (JSON text), up to 100 articles |

Example `request_key`:

```json
{"exclude_domains": "biztoc.com", "language": "en", "page": 1, "page_size": 100,
 "query": "voltara and (shares or stock)", "search_in": "description,title",
 "sort_by": "relevancy", "from_date": null, "to_date": null, "domains": null}
```

**Response cache.** Before a live request, the tool looks for a stored
response with the same `provider` and `request_key` that is younger than
`NEWS_CACHE_TTL_HOURS`. If one exists, its body is parsed again and no request
is sent (and nothing is counted). Only exactly identical searches match.

Imported files (`main.py import file.json`) are stored here too, with
`request_url` = `file:<path>` and `request_key` = `{"query": "import:<file name>", ...}`.

---

## `articles`: one row per article

The parsed articles from all responses, in a provider-neutral form. This is
what the agents see (through the tools), what offline search returns and where
the digest takes titles and links from.

| Column | Meaning |
|---|---|
| `id` | Unique id: `<provider>:<native_id>`, e.g. `newsapi:3f1c9a0d2b7e4c55` |
| `provider` | `newsapi` |
| `native_id` | NewsAPI has no article ids, so this is the first 16 hex characters of the SHA-1 of the article URL. The same URL always gets the same id |
| `title` | Headline (HTML removed) |
| `url` | Link to the original article |
| `published_at` | Publication time (UTC) |
| `source` | Publisher name, e.g. `BBC News` |
| `description` | Short description (HTML removed) |
| `body` | The article text the API gives. **NewsAPI free plan: only the first ~200 characters**, ending with `…` |
| `author` | Author, empty if unknown (often) |
| `full_length_chars` | Length of the whole article, from NewsAPI's `[+N chars]` marker. Shows how much of the article the system never sees |
| `raw_json` | This article's item from the raw response, unchanged |
| `raw_response_id` | The `raw_responses.id` it was (last) seen in |
| `first_seen_at` | When the article was first stored |
| `last_seen_at` | When a search last returned it |

**Updates.** When a later search returns an article that is already stored
(same URL), the row is updated, not duplicated: the fields are refreshed and
`last_seen_at` changes, `first_seen_at` stays. A stored `body` is never
replaced by an empty one.

**What is not stored.** Items the parser drops: Google News bundles,
`[Removed]` items and duplicate titles within one response. They remain
visible in the raw response body only.

---

## `articles_fts`: the full-text search index

A SQLite FTS5 index over `title`, `description` and `body`, kept in sync with
`articles` (one entry per article, replaced whenever the article is updated).
Offline search (`NEWS_MODE=offline`) runs on this index.

| Column | Meaning |
|---|---|
| `article_id` | `articles.id` (not searchable itself) |
| `title`, `description`, `body` | Copies of the article's text, searchable |

- The tokenizer `porter unicode61` matches word forms: `shares` also finds `share`.
- The agents' NewsAPI-style queries are translated to FTS5: `AND` / `OR` /
  `NOT`, parentheses, `"exact phrases"`, `+must`, `-mustnot`.
  `search_in=title,description` limits the match to those columns.
- Results are ranked by `bm25`, with title matches weighted 10×, description
  4× and body 1×; `sort_by=publishedAt` sorts newest first instead.
- If an AND query finds nothing, the search is retried with OR between the
  words, so slightly different wording still finds something.

---

## `api_requests`: the request counter

One row per request **actually sent** to the news API. This is how the
system knows how much of the daily quota is used, across runs and restarts.

| Column | Meaning |
|---|---|
| `id` | Running number |
| `provider` | `newsapi` |
| `requested_at` | When the request was sent (UTC) |
| `run_id` | The run that made it (same id as in `logs/` and `results/`), `collect-…` / `manual-…` for CLI commands |
| `request_url` | The URL (no API key) |
| `status_code` | HTTP status, empty if no response arrived (network error) |
| `ok` | `1` = success, `0` = failed |
| `result_count` | Number of articles returned (successful requests) |
| `error` | Error message (failed requests) |

- **"Requests today"** = rows with `requested_at` since 00:00 UTC. The search
  tool refuses further requests at `NEWS_DAILY_REQUEST_LIMIT` and logs a
  warning at 80 %.
- **Failed requests count**, because they count against the API quota too.
- **Not counted**: offline searches, cache hits, and searches the tool refused
  (duplicates, per-round or round limit, missing key): no request was sent.
- Requests made outside this program (e.g. by hand with `curl`) are not known.

There is no stored link to `raw_responses`, but a successful request and its
response have the same URL and nearly the same time.

---

## Schema version

The database stores its format version in SQLite's `PRAGMA user_version`
(currently **2**, the NewsAPI format). A database in an older format is
refused at start-up with a message; it only holds cached data, so delete it and
import or collect again.

## Looking inside

```bash
.venv/bin/python main.py stats      # number of articles and stored responses
.venv/bin/python main.py usage      # requests today and in the last 7 days
```

With the `sqlite3` command-line tool (or any SQLite browser):

```sql
-- newest articles
SELECT published_at, source, title FROM articles ORDER BY published_at DESC LIMIT 10;

-- requests per day
SELECT substr(requested_at, 1, 10) AS day, COUNT(*) AS requests, SUM(1 - ok) AS failed
FROM api_requests GROUP BY day ORDER BY day;

-- which searches have been made (and are in the cache)
SELECT fetched_at, json_extract(request_key, '$.query') FROM raw_responses ORDER BY fetched_at;

-- full-text search, as offline mode does
SELECT a.title FROM articles_fts JOIN articles a ON a.id = articles_fts.article_id
WHERE articles_fts MATCH '"tesla" AND "cybercab"';
```

## Resetting

Deleting `src/cache/news.sqlite3` removes **all** stored articles and
responses **and resets the request counter to zero**, although the API's own
count for the day does not change. Keep that in mind before deleting it in the
middle of a day with many live runs.

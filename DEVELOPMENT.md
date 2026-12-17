# Development notes

How the code is organised, how to develop without spending API quota, and
what is still missing. See `README.md` for the project idea,
`docs/decisions.md` for why things are the way they are, and
`docs/database.md` for the SQLite tables.

## Status (2026-12-17)

| Part | State |
|---|---|
| Workflow (Microsoft Agent Framework) + feedback loop | Done. Tested offline (heuristic runner, MAF agents on a fake model) and once end to end on Lehmus (2026-12-16, synthetic data, 6 requests) |
| News source: NewsAPI.org (`providers/newsapi.py`) | Done. Parser checked against 3 real responses (`docs/news-api-example/`); `search()` tested with a mocked HTTP layer, **not yet called live through the code** |
| Tool `search_news` | Done, tested (live mode with a fake provider) |
| Storage (raw responses, articles, request counter) | Done, tested |
| Agent conversation logs | Done |
| Agent prompts | Second version (NewsAPI, snippets only) in `src/prompts/` |

## Quick start

```bash
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py import samples/synthetic_newsapi_corpus.json   # fictional test articles

# offline, no LLM (heuristic stand-in agents)
.venv/bin/python main.py --runner heuristic run "How are Voltara Motors shares doing?"
# real agents on Lehmus (University VPN), still searching only the local store
.venv/bin/python main.py run "How are Voltara Motors shares doing?"
# live news (uses NewsAPI quota)
.venv/bin/python main.py --mode live run "What has Tesla launched or announced recently?"

.venv/bin/python -m pytest -q                                   # no network, no LLM (Lehmus tests skipped)
.venv/bin/python -m pytest --lehmus tests/test_lehmus.py -v      # + behaviour tests on the real Lehmus model
```

`tests/test_lehmus.py` (opt-in with `--lehmus`, VPN needed, ~20 Lehmus requests,
capped at `LEHMUS_TEST_MAX_CALLS`=40, no NewsAPI requests) runs each agent on
the fictional sample corpus, where the right answers are known:

| Test | Checks |
|---|---|
| Collector searches and submits | at least one search, answer via `submit_search_report` (no fallbacks), focus terms cover company + shares, the share-price articles were found |
| Collector, news source unavailable | stops searching after the error, submits `searching_possible: false` |
| Analyst, obvious cases | every candidate scored, no invented refs, share-price articles ≥ 7, off-topic ≤ 3, snippet-only match ≥ 5 |
| Analyst, searching impossible | ends the loop (`sufficient: true`) |
| Reporter | one item per article, no numbers that are not in the article texts |
| Whole pipeline | digest produced, the Analyst ended the loop, share-price articles in the digest, off-topic not |

LLM output varies, so these check behaviour that must always hold, not wording.
First run (2026-12-17): 6/6 passed, 18 Lehmus requests.

`samples/synthetic_newsapi_corpus.json` is **made-up data** (fictional
companies, outlets and places) in the NewsAPI response format, plus three junk
items the parser must drop. Saved real responses can be imported the same way
(`main.py import docs/news-api-example/tesla-search.json`); they are git-ignored.

## News source: NewsAPI.org

Chosen after checking the terms of several sources (see `docs/`): the Guardian
bans AI processing (clause 6(g)) and requires deletion within 24 h; Yle has no
article API and forbids storing; Hacker News and dev.to are forums, not news.
NewsAPI's terms (last updated 2020-04-30) do not mention AI or storage.

Endpoint: `GET /v2/everything` (see `docs/news-rest-api-everything-doc.md`).
The key is sent in the `X-Api-Key` header, never in the URL.

### Limitations (free Developer plan), to mention in the report

| Limitation | Effect on the system |
|---|---|
| Only title, description and the first ~200 characters of `content` | The Analyst grades and the Reporter summarises from short text only. An article that covers the topic deep in its body can be missed or under-scored. Summaries are short; the digest links to the full articles |
| 100 requests per day, every page counts | Hard limits in the tool: `NEWS_MAX_SEARCHES_PER_ROUND` (3) and `NEWS_DAILY_REQUEST_LIMIT` (100), warning at 80 %, response cache. A `run` makes at most 3 searches × 3 rounds = **9 requests** (15 with `--rounds 5`) |
| Only the first 100 results of a search can be fetched | The Collector must write precise queries; the tool keeps the top `NEWS_RESULTS_PER_SEARCH` (20) as candidates |
| Articles are delayed by 24 hours; search goes back one month | No breaking news. Older `from_date` values are moved forward automatically (live mode) |
| "Development and testing in a development environment only" | Fine for running the course project locally; not for a deployed service |
| Terms forbid publicly releasing data / republishing copyrighted material | `src/cache/`, `results/` and `docs/news-api-example/*.json` are git-ignored |

### Data quality and cleaning (seen in real responses)

Done in `NewsApiProvider.parse`:
- **Google News** items bundle several stories (HTML list as description,
  consent page as URL): dropped.
- `"[Removed]"` items: dropped.
- **Duplicate titles** within a response: only the first is kept.
- The `… [+N chars]` marker is cut from `content`; N is kept as
  `full_length_chars`. HTML is stripped from all text fields.

Through default parameters (`.env`):
- `language=en` (`NEWS_LANGUAGE`): without it, half the results are in other languages.
- `excludeDomains=biztoc.com` (`NEWS_EXCLUDE_DOMAINS`): an aggregator that made up
  28 of 99 results in a broad search.

Query style matters most: a broad `q=tesla` sorted by date returned 100
articles from a single day, only 34 with "tesla" in the title. The focused
`Tesla AND (launch OR unveils OR announces OR release OR "new model")` with
`searchIn=title,description` and `sortBy=relevancy` returned 39 articles over
the whole month, mostly on topic (README example).

## Layout

```
main.py                       CLI only: argument parsing + checks (keys, dates, empty store...)
src/prompts/*.md              system prompts of the three agents
src/news_digest/
  agents.py                   MAF agents on Lehmus + the workflow (executors, conditional edges)
  tools.py                    NewsToolbox: the search_news tool, candidate views, quota/cache
  specs.py                    AgentSpec (name, prompt, output model), AgentRunner interface, JSON parsing
  messages.py                 per-turn messages sent to each agent
  report.py                   article selection, markdown rendering, saving to results/
  corpus.py                   collect / import / usage / stats (used by the CLI)
  config.py                   settings from .env
  models.py                   Article/SearchParams + pydantic outputs of each agent
  evidence.py                 focus-term hit counts
  storage.py                  SQLite: raw responses, articles + FTS index, request counter
  run_log.py                  JSONL agent conversation log per run
  providers/                  one class per news API (newsapi.py)
  runners/heuristic.py        offline stand-in for the LLM agents (no LLM)
tests/                        pytest, no network (fake news provider, fake model client)
samples/                      synthetic NewsAPI-format corpus
```

Generated at runtime (all git-ignored): `src/cache/news.sqlite3`,
`logs/<run_id>.jsonl`, `results/<run_id>.md` + `.json`.

## Orchestration

```mermaid
flowchart TB
    U[User request] --> C[Collector]
    C -- search_news --> T[(NewsAPI / local store)]
    C --> A[Analyst]
    A -- "not sufficient + feedback<br/>(max 3 rounds)" --> C
    A -- "sufficient, or 5 articles scored >= 7" --> R[Reporter]
    R --> O[Digest: results/run_id.md]
```

Pattern: **sequential pipeline with an evaluator–optimizer (feedback) loop**,
built as a Microsoft Agent Framework `Workflow` (`agents.py::build_workflow`):
three executors (`collector`, `analyst`, `reporter`), an edge collector → analyst,
and two conditional edges out of the analyst: back to the collector while
`stop_reason` is empty, to the reporter once it is set. A `DigestState`
message carries the state along the edges. Each executor works on a deep copy,
because MAF evaluates edge conditions after the next executor may already have
changed a shared object, which made both edges fire in a prototype.

Each round:

1. **Collector** gets the request, today's date, the Analyst's feedback and the
   searches already made. It calls `search_news` 1–2 times and returns
   `CollectorOutput` (interpreted topic, focus terms, grading criteria).
2. The pipeline takes the articles **the tool actually returned** this round
   (not what the LLM claims), drops ones already scored, and builds a
   candidate view for each: title, source, date, description, snippet and
   focus-term hit counts.
3. **Analyst** scores each new candidate from 0 to 10 and returns
   `sufficient` + `feedback_for_collector`. It has no tool: everything the
   news source gives about an article is already in its message.
4. **Only the Analyst ends the loop** (`sufficient: true`). Its prompt has the
   rules: the goal is met, searching is no longer possible (search status from
   the tool, or the Collector's `searching_possible: false`), or more searching
   would not help. The code passes on these facts but never counts scores or
   stops the loop itself. The Analyst is called every round, also when there
   are no new candidates.

The **Reporter** gets the top articles (title, description, snippet) and
returns `ReporterOutput`. Titles, sources, links and dates in the final
markdown come from storage, not from the LLM.

Guard rails: unknown or invented refs from the Analyst are ignored and logged.
Short refs (`a01`) are used instead of long provider ids.

**Stop decisions belong to the agents; hard limits only block API requests.**
The search tool never raises: every refusal is a result
`{"error": "<explanation>", "error_type": "<type>"}`, and the Collector prompt
has a rule per type (fix arguments / make a different search / stop and answer
/ answer with `searching_possible: false`):

| `error_type` | Hard limit behind it |
|---|---|
| `invalid_arguments` | argument validation |
| `duplicate_search` | repeat check (≥ 70 % same keywords, same filters and operators) |
| `search_limit_reached` | `NEWS_MAX_SEARCHES_PER_ROUND` (3) per round |
| `round_limit_reached` | no searches after round `PIPELINE_MAX_ROUNDS` (3) |
| `news_source_unavailable` | API unreachable (after one retry), key rejected, `rateLimited`/429, quota exhausted, or `NEWS_DAILY_REQUEST_LIMIT` reached. Blocks every further request in the run |
| `api_error` | one failed request (e.g. HTTP 500); not permanent |

The Analyst's message carries the **search status** from the tool ("searching
is no longer possible: …"), and its prompt says to end the loop then.

The only stop made by code is a **guardrail ceiling**: if the Analyst keeps
asking for more rounds although searching is no longer possible, the run stops
after `max_rounds + 2` rounds (`stop_reason = guardrail_round_ceiling`, logged
as a warning). A correctly behaving Analyst never reaches it. Agent Framework's
own limits (tool calls per turn, workflow supersteps) are backstops below that.

## Modes, quota and caching

| `NEWS_MODE` | Behaviour |
|---|---|
| `offline` (default) | `search_news` searches the local SQLite store (FTS5 over title, description and snippet; supports the same query syntax, `search_in`, dates and domains). **No API calls.** |
| `live` | Calls NewsAPI. Every response is stored raw, articles are indexed, and the request is counted. |

In live mode:
- **Raw storage**: each response body goes to `raw_responses` unchanged, and
  each article's raw JSON goes to `articles.raw_json`.
- **Cache**: an identical (normalised) request within `NEWS_CACHE_TTL_HOURS`
  is served from the stored raw response and doesn't count against the quota.
- **Request counter**: `api_requests` table, persistent across runs. Failed
  requests count too, because they use quota. The tool refuses at
  `NEWS_DAILY_REQUEST_LIMIT` (100) and logs a warning at 80 %. Days are UTC;
  NewsAPI's own reset time is not documented, so keep a margin.
  `python main.py usage` shows the count for today and the last 7 days.
- A 1-second throttle between requests (no per-second limit is documented).
- **Per-round limit**: the tool refuses more than `NEWS_MAX_SEARCHES_PER_ROUND`
  (3) `search_news` calls per Collector round. Every valid call counts, also
  cache hits and refused repeats (otherwise a model can loop on free searches,
  see below). Worst case per `run`: 3 × `max_rounds` requests. Backed up by
  MAF's `max_function_calls` (limit + 2 per agent turn, best effort).
- **Repeat check**: a search with the same dates, `search_in` and domains, the
  same boolean operators and ≥ 70 % the same keywords (Jaccard) as any earlier
  search of the run is refused with an error naming the earlier search and its
  results. The sort order is ignored. Each result also reports `new_results`
  (articles no earlier search found).
- **No final answer**: if the tool-call limit ends the Collector's turn and the
  forced last call returns nothing, MAF returns a placeholder text. The runner
  detects it and makes one extra call without tools (task + summary of the
  searches made, JSON schema enforced) instead of "reformatting" the
  placeholder. If that also fails, the workflow falls back to the previous
  round's topic/focus terms or keywords from the request, so the Analyst never
  grades with empty focus terms.

- **Collector answers with a tool** (`submit_search_report`, arguments =
  `CollectorOutput`). Qwen attached a search to almost every message, even
  after writing "I have enough… I'll stop searching" (5 of 9 runs on
  2026-12-17). Its last tool call now *is* its answer: a MAF function
  middleware (`SubmitEndsTurn`) ends the tool loop once the submission is
  accepted, and the runner reads the answer from the call's arguments. Every
  search result also shows `searches_left_this_round` and a `next_step` hint;
  the search limit is no longer stated as a number in the prompt (it acted as
  a target). A text answer with JSON is still accepted as a fallback.
- **Prose instead of JSON** ("Here is my answer." with no JSON, same run): the
  formatter can only invent content from that, so an answer without any `{`
  also goes to the final-answer call. Broken JSON still goes to the formatter.
- **News source unusable**: the tool returns `news_source_unavailable` for this
  and every later search (nothing more is sent). The Collector answers with
  `searching_possible: false`, the Analyst sees "searching is no longer
  possible" and ends the loop, the Reporter writes the digest from what was
  found, and the digest starts with a warning naming the error.
  `main.py run --mode live` refuses to start when the daily limit is already
  used up (that is a precondition, not a loop decision).
- Qwen kept requesting a refused search after the limit error (run
  `20261217T133325Z-890652`). The tool keeps refusing without API calls; if the
  model goes on, MAF's `max_function_calls` ends the turn and the runner makes
  the final-answer call.

  Seen on Lehmus 2026-12-17 (run `20261217T131505Z-c056de`, round 2): the
  Collector alternated two searches it had already made (cache hits, which did
  not count against the round limit then), hit MAF's limit of 5 calls, the
  forced last call (`tool_choice=none`) came back empty, and the formatter
  turned the placeholder into "could not be processed due to a system error"
  with no focus terms.
- Searches run one at a time (a lock in the toolbox, and
  `allow_concurrent_invocation=False` in MAF), because parallel tool calls
  would share the SQLite connection and race on the quota check.

| Command | NewsAPI requests at most |
|---|---|
| `search` | 1 |
| `collect q1 q2 …` | 1 per query (the free plan returns only the first 100 results) |
| `--mode live run` | 3 × rounds: 9 by default, 15 with `--rounds 5` |
| `import`, `stats`, `usage`, offline `run` | 0 |

Recommended workflow: develop in `offline` mode against a corpus collected
once in live mode, then use `live` only for demos and final runs.

```bash
# build a real corpus (live API, 1 request per query)
.venv/bin/python main.py --mode live collect "Tesla AND (launch OR unveils)" --search-in title,description
.venv/bin/python main.py usage
```

The database format changed with the switch to NewsAPI (`PRAGMA user_version`
2). An older `news.sqlite3` is refused with a message: delete it and import again.

## Agent conversation log

Follow a run live in a second terminal (`main.py run` prints this command):

```bash
tail -F logs/latest.log
```

Files per run:

| File | Content |
|---|---|
| `logs/<run_id>.log` | **Readable, written live**: user request, rounds, every model call (timing, tokens, tool calls), every search with its result titles, each agent's output summarised (topic, scores, feedback, headline), the stop reason. `logs/latest.log` is a symlink to the newest run |
| `logs/<run_id>.jsonl` | The complete machine-readable record (described below) |
| `logs/<run_id>.requests.jsonl` | Only with `run --debug-requests` (or `LOG_DEBUG_REQUESTS=true`): every full request sent to the model (all messages, tool names, options) and each response |

Model calls are logged by a MAF **chat middleware** (`ModelCallLogger` in
`agents.py`) attached to every agent run: it sees each request before it is
sent and the response after. Tool calls are logged by the toolbox itself, so
they also appear with the heuristic runner. The readable lines are produced
from the same events as the JSONL file (`conversation_log.py`), and a
formatting error can never stop a run.

JSONL details:
One file per run: `logs/<run_id>.jsonl`, one JSON event per line:
`run_start, round_start, agent_input (full message), llm_request, llm_response,
llm_error, tool_call, tool_result, llm_message, llm_usage, agent_output, warning,
round_end, selection, run_end`.
A framework runner should also log each raw model message as `llm_message`.
These logs are good material for the report (an example trace).

## Agents: Microsoft Agent Framework on Lehmus

Installed: `agent-framework-core` + `agent-framework-openai` (1.28 / 1.19). The
full `agent-framework` meta package pulls in ~30 integrations we don't need.

`LehmusAgentRunner` (agents.py) creates one MAF `Agent` per spec, with
`OpenAIChatClient`, which is MAF's **Responses API** client, pointed at
`LEHMUS_END_POINT` (a trailing `/responses` is stripped to get the base URL).
- The tools are the toolbox's bound methods. MAF reads their signature and
  docstring, runs the tool-call loop (max `llm_max_tool_iterations` model calls)
  and runs sync tools in a worker thread (so SQLite uses `check_same_thread=False`).
- `store=False` on every call, so it never uses `previous_response_id` (Lehmus returns 501).
- The Collector gets **no** `response_format`, because Lehmus skips tools
  when a schema is forced. Its final text is parsed with
  `parse_structured_output`. If parsing fails, one extra "convert to JSON"
  call is made. The Analyst and Reporter have no tools, so they get
  `response_format=AnalystOutput` / `ReporterOutput` directly.
- Every model message (text, function calls, function results) and the token
  usage are written to the run log as `llm_message` / `llm_usage`.

The model is set by `LEHMUS_MODEL` (default `Qwen3.8-27B`) or `--model`. Check
`GET /v1/models` for what is currently served. Context length: tune
`PIPELINE_MAX_CANDIDATES` and `NEWS_RESULTS_PER_SEARCH`.

### Lehmus capability checks (2026-12-16, Qwen3.8-27B)

| Check | Result |
|---|---|
| `GET /v1/models` | 5 chat models up: Gemma4 31B, Muse Glimmer 30B, Qwen3.8 27B, Qwen3.6-35B-A3B, Qwen3.8-Flash-Next. **gpt-oss-120b is not served** ("not found or not ready") |
| `/v1/responses` function calling | ✅ returns a `function_call` item. Sending `function_call_output` back with the full history works |
| `/v1/responses` `text.format` json_schema | ✅ valid JSON |
| **tools + json_schema in the same request** | ⚠️ the model **skips the tool** and answers with JSON right away |
| `previous_response_id` | ❌ HTTP 501 "not supported". The client must resend the full history (stateless) |
| `/v1/chat/completions` | ✅ also works |
| `output_text` convenience field | missing. Read text from `output[].content[].text` |

Consequences for the runner:
- For tool-using agents (the Collector), **do not set a response format**. Let
  them call tools, then parse their final text with `parse_structured_output`
  (the prompts already ask for JSON). Alternative: a second call without tools
  but with the schema to format the result. The Reporter has no tools, so it can
  use the schema directly.
- Configure the framework as stateless (no `store` / `previous_response_id`).
- In check 1b the model added details that weren't in the tool result, so
  the Reporter's "use only the provided text" rule matters.

## Using another news API

The pipeline, agents and prompts don't depend on the provider. To switch:

1. Add `providers/<name>.py` with a `NewsProvider` subclass: `search()` builds
   and sends the request, `parse()` maps the raw JSON to `Article`s.
2. Register it in `providers/__init__.py` and set `NEWS_PROVIDER=<name>`.
3. Adjust the query syntax notes in the `search_news` docstring and the
   Collector prompt if the API uses different operators.

Check the provider's terms for AI use and storage first (see `docs/`).

## Next steps

1. One live search through the code (`main.py --mode live search "..."`) to
   confirm the provider end to end (1 request).
2. `collect` a small real corpus for 5–10 development topics, then develop offline.
3. Run the agents on Lehmus against it; read the logs in `logs/`.
4. Tune prompts against logged runs, compare models, then do a final live demo run for the report.

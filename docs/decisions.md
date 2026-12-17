# Architecture and development decisions

A log of the decisions made while planning and building the news digest
system, in the order they were made (2026-12-15 … 2026-12-17). Each entry says
what was decided, why, what else was considered, and what it means for the
code. Decisions that were later replaced are kept and marked **superseded**, so
the reasoning stays traceable.

How the system works today is described in `DEVELOPMENT.md`; the database in
`docs/database.md`.

| # | Decision | Status |
|---|---|---|
| 1 | Three agents: Collector → Analyst → Reporter | active |
| 2 | Sequential pipeline with an evaluator–optimizer feedback loop | active |
| 3 | Develop against stored data (offline mode) | active |
| 4 | News source behind a provider interface | active |
| 5 | Raw responses and articles in SQLite, with full-text search | active |
| 6 | Persistent API request counter | active |
| 7 | Separate log of the agent conversation | active, extended by 19 |
| 8 | Grading on body text with evidence passages and `read_article` | superseded by 15 |
| 9 | Short article references; candidates come from the tool, not the LLM | active |
| 10 | LLM: Lehmus, Qwen3.8-27B, stateless calls | active |
| 11 | Framework: Microsoft Agent Framework, workflow in `agents.py`, minimal `main.py` | active |
| 12 | Working and security rules | active |
| 13 | News source: NewsAPI.org (after rejecting the Guardian, HN, dev.to, Yle) | active |
| 14 | Accept snippet-only articles as a documented limitation | active |
| 15 | The Analyst has no tool and grades from snippets | active |
| 16 | NewsAPI request defaults and cleaning, verified with one live request | active |
| 17 | NewsAPI data is never published | active |
| 18 | Hard limits on API requests | active, refined by 20 and 22 |
| 19 | Live, human-readable run log via Agent Framework middleware | active |
| 20 | Refuse repeated and near-duplicate searches | active |
| 21 | Recover from unusable agent answers without inventing content | active |
| 22 | Agents decide every stop; hard limits only block API requests | active |
| 23 | The Collector answers by calling `submit_search_report` | active |
| 24 | Development settings: offline by default, long response cache | active |
| 25 | Testing without network or LLM | active |

---

## 1. Three agents: Collector → Analyst → Reporter

*2026-12-15*

- **Decision.** The user asks for news on a topic. The **Collector** turns the
  request into searches and runs them; the **Analyst** grades the articles
  against the details of the request; the **Reporter** summarises the best five.
- **Why.** The project idea in the README; the assignment requires at least
  three agents, a multi-agent orchestration pattern and at least one tool call.
- **Consequences.** Each agent has its own system prompt (`src/prompts/`), a
  structured output model (`models.py`) and a spec (`specs.py`).

## 2. Sequential pipeline with an evaluator–optimizer feedback loop

*2026-12-15*

- **Decision.** The Analyst can send the Collector back with concrete feedback
  (missing angles, other keywords, dates) for another search round.
- **Why.** One search rarely covers a request well. The loop was first ruled
  out because most free APIs allow ~50 requests a day; with a higher limit it
  became affordable.
- **Alternatives.** A strict one-pass pipeline (cheaper, worse coverage).
- **Consequences.** A loop needs a stop rule and a hard bound (see 18 and 22).

## 3. Develop against stored data (offline mode)

*2026-12-15*

- **Decision.** Fetch real results a few times, store them, and develop
  against the store. `NEWS_MODE=offline` makes `search_news` search the local
  database instead of the API; `live` is for demos and final runs.
- **Why.** Free news APIs have small daily quotas, and agent development needs
  many runs.
- **Alternatives.** Replaying a saved response only for identical queries
  (breaks as soon as the LLM writes a slightly different query), or mocking.
- **Consequences.** Offline search must understand the same query syntax as
  the API (see 5). Offline runs only find topics that were collected before.

## 4. News source behind a provider interface

*2026-12-16*

- **Decision.** The pipeline, agents and prompts work the same whatever the
  news source; only the API call and parsing differ, in one provider class
  (`providers/`).
- **Why.** The news API was not settled when implementation started, and a
  key might not be granted.
- **Consequences.** Switching from the Guardian to NewsAPI (13) needed a new
  provider and prompt updates, not a new pipeline.

## 5. Raw responses and articles in SQLite, with full-text search

*2026-12-16*

- **Decision.** Store every API response unchanged (`raw_responses`), the
  parsed articles (`articles`) and an FTS5 index (`articles_fts`) in
  `src/cache/news.sqlite3`.
- **Why.** Raw storage was a requirement (re-parse later, no data loss). SQLite
  gives offline search, the response cache and the request counter in one file.
- **Alternatives.** JSON files per response (simple, but no search).
- **Consequences.** A query translator from the API's syntax to FTS5. Details
  in `docs/database.md`.

## 6. Persistent API request counter

*2026-12-16*

- **Decision.** Every request sent to the news API is a row in
  `api_requests`; "requests today" is counted from it (UTC days), across runs.
- **Why.** Detect when the daily limit is near, not only within one run.
- **Consequences.** Failed requests count too (they use quota). Requests made
  outside the program (e.g. `curl`) are unknown to it. Deleting the database
  resets the count.

## 7. Separate log of the agent conversation

*2026-12-16*

- **Decision.** One JSONL file per run in `logs/`: every agent input, model
  message, tool call and result, decision and warning.
- **Why.** Required for debugging and as material for the report.
- **Consequences.** Extended with a readable live log in 19.

## 8. Grading on body text with evidence passages and `read_article` (superseded)

*2026-12-16, superseded 2026-12-17 by 15*

- **Decision.** For "Tesla shares", the share price is often only in the body.
  The toolbox counted focus terms in the body and picked the best-matching
  sentences for the Analyst; the Analyst could call `read_article` for the
  full text.
- **Why superseded.** NewsAPI's free plan gives no body text, only a ~200
  character snippet, so there is nothing to extract passages from or to read.

## 9. Short article references; candidates come from the tool, not the LLM

*2026-12-16*

- **Decision.** Articles are referred to as `a01`, `a02`…; the candidates for
  the Analyst are the articles the search tool actually returned, not what the
  Collector claims; assessments for unknown refs are ignored and logged.
  Titles, links and dates in the digest come from the database.
- **Why.** LLMs copy short ids reliably and can invent articles or links.

## 10. LLM: Lehmus, Qwen3.8-27B, stateless calls

*2026-12-16*

- **Decision.** Use the course's Lehmus endpoint (`/v1/responses`, University
  VPN) with `Qwen3.8-27B`. Every call is stateless (`store=False`); tool-using
  agents get no forced JSON schema.
- **Why.** Small capability checks (fewer than 10 calls, with permission):
  `gpt-oss-120b` was not served; function calling and JSON schemas work, but
  **tools plus a forced schema in one request makes the model skip the tool**;
  `previous_response_id` returns HTTP 501.
- **Consequences.** The Collector's answer is parsed from its output (later a
  submit tool, 23); agents without tools get the schema enforced.

## 11. Framework: Microsoft Agent Framework, workflow in `agents.py`, minimal `main.py`

*2026-12-16*

- **Decision.** Microsoft Agent Framework (`agent-framework-core` and
  `agent-framework-openai` only, not the meta package), installed in the
  venv, `requirements.txt` from `pip freeze`. The workflow is an Agent
  Framework `Workflow`: three executors and conditional edges (Analyst →
  Collector or Analyst → Reporter). `main.py` only parses arguments and checks
  preconditions; the agent workflow lives in `src/news_digest/agents.py`, next
  to the tools.
- **Why.** One of the two recommended frameworks; it has an OpenAI Responses
  client that works with Lehmus, workflows with conditional edges, and
  middleware hooks (used in 19 and 23).
- **Alternatives.** Google ADK (used in assignment 3; code from earlier
  assignments may not be reused anyway).
- **Consequences.** Each executor deep-copies the state, because edge
  conditions were evaluated after the next executor had already changed a
  shared object and both edges fired.

## 12. Working and security rules

*2026-12-16, extended 2026-12-17*

- **Decisions.**
  - Keys live only in `.env` (git-ignored). The NewsAPI key is sent in the
    `X-Api-Key` header, so it never appears in URLs, logs or the database.
  - The assistant runs no git commands unless asked to check something, and
    does not edit `docs/assignment.md` or `README.md` unless asked.
  - Live Lehmus and news API calls only with explicit permission during
    development.
  - The repository is public: before the first commit, the Lehmus key in
    `docs/assignment.md` was replaced with `<APIKEY>` and all staged files
    were checked for both keys.
- **Why.** A public repository, a personal API key whose terms forbid sharing,
  and a course key that must stay secret.

## 13. News source: NewsAPI.org

*2026-12-17*

- **Decision.** Use NewsAPI.org's free Developer plan (`/v2/everything`).
- **How we got there.**

  | Candidate | Why not |
  |---|---|
  | The Guardian Open Platform (first choice: 500 requests/day, full text) | Its terms (clause 6(g), added 2024) forbid using the content with AI to generate content, and require deleting content within 24 hours, which conflicts with raw storage |
  | Hacker News (Algolia search) and dev.to | Usable terms, but they are a forum and a blogging platform, not news sites |
  | Yle | No API for news articles; RSS gives headlines only, and its terms forbid copying and storing |
  | Other news APIs (GNews, NewsData.io, Currents…) | Also snippet-only on free plans; NewsAPI was chosen |

  NewsAPI's terms do not mention AI or storage limits; they forbid
  republishing content and building a competing database, and limit the free
  plan to development use.
- **Consequences.** Decisions 14–17.

## 14. Accept snippet-only articles as a documented limitation

*2026-12-17*

- **Decision.** Work with what the free plan gives (title, description, about
  200 characters of content) and describe the limits in the report rather
  than working around them (no scraping of the article pages).
- **Limits.** 100 requests a day; only the first 100 results of a search;
  articles delayed by 24 hours; one month back; development use only.
- **Consequences.** Every digest ends with a note that summaries are based on
  snippets; the full articles are linked.

## 15. The Analyst has no tool and grades from snippets

*2026-12-17*

- **Decision.** Remove `read_article`. The Analyst gets each article's title,
  source, date, description, snippet and focus-term counts in its message, and
  answers with an enforced JSON schema.
- **Why.** There is no more text to read (14). Without tools, the schema can be
  enforced (10). The Collector remains the agent with the tool call.

## 16. NewsAPI request defaults and cleaning, verified with one live request

*2026-12-17*

- **Decision.** Before implementing, one live request verified the planned
  search form (stored as an example in the README and `docs/news-api-example/`).
  Defaults: `language=en`, `excludeDomains=biztoc.com`, `sortBy=relevancy`,
  `pageSize=100` (one request), top 20 kept as candidates. The parser drops
  Google News bundles, `[Removed]` items and duplicate titles, and removes the
  `… [+N chars]` marker.
- **Why.** Two broad test requests showed the problems: mixed languages, an
  aggregator making up 28 of 99 results, duplicates, and `sortBy=publishedAt`
  filling all 100 results from a single day, mostly off-topic. The focused
  search returned 39 results over the whole month, mostly on topic.

## 17. NewsAPI data is never published

*2026-12-17*

- **Decision.** Git-ignore everything that contains NewsAPI content: the
  database, `logs/`, `results/` and `docs/news-api-example/*.json`. Tests use
  a fictional sample corpus in the NewsAPI format.
- **Why.** The terms forbid publicly releasing data and republishing
  copyrighted material; the repository is public.

## 18. Hard limits on API requests

*2026-12-17*

- **Decision.** At most 3 `search_news` calls per Collector round, at most
  3 search rounds, the daily limit (100) enforced by the tool with a warning
  at 80 %, and tool calls run one at a time. A live `run` makes at most 9
  requests; `main.py` refuses a live run when the day's limit is used up.
- **Why.** Before this, nothing limited how many searches a run could make:
  Agent Framework limits model round-trips, not tool calls, and one model reply
  can ask for several searches at once. Parallel tool calls also shared one
  database connection and could race on the quota check.
- **Consequences.** Refined in 20 (every attempt counts) and 22 (limits return
  errors instead of ending turns).

## 19. Live, human-readable run log via Agent Framework middleware

*2026-12-17*

- **Decision.** Besides the JSONL file, each run writes `logs/<run_id>.log`
  line by line (`[collector] -> search_news(...)`, model call timings and
  tokens, scores, decisions); `logs/latest.log` points to the newest run, so
  `tail -F logs/latest.log` follows a run live. Model calls are logged by a
  chat middleware (`ModelCallLogger`); `run --debug-requests` also dumps every
  full request.
- **Why.** A live run printed nothing for minutes. Assignment 3's ADK event
  log was the model for the readable format; the code was written new for
  Agent Framework.

## 20. Refuse repeated and near-duplicate searches

*2026-12-17*

- **Decision.** A search with the same dates, `search_in`, domains and boolean
  operators and at least 70 % the same keywords as any earlier search in the
  run is refused (the sort order is ignored). Every valid search call counts
  against the round limit, also cache hits and refused repeats. Results report
  `new_results`. The Collector prompt prefers `relevancy` and forbids near
  copies.
- **Why.** Logged runs showed the Collector repeating near-identical searches
  (one keyword swapped), each costing a real request, and once alternating two
  cached searches until the framework cut it off. Sorting by date (chosen for
  "released or announced") gave a first round with no article scoring 7.

## 21. Recover from unusable agent answers without inventing content

*2026-12-17*

- **Decision.**
  - If the framework ends a turn without an answer (its placeholder text) or
    the answer has no JSON at all ("Here is my answer."), the runner makes one
    more call **without tools**, with the task and a summary of the searches
    made, and the schema enforced.
  - Only broken JSON goes to the "convert to JSON" formatter.
  - If the Collector still gives no usable answer, the previous round's topic
    and focus terms, or keywords from the request, are used.
- **Why.** The formatter turned a placeholder sentence into an invented answer
  ("could not be processed due to a system error", no focus terms), and later
  "Here is my answer." into a topic about "on-topic material".

## 22. Agents decide every stop; hard limits only block API requests

*2026-12-17*

- **Decision.**
  - **Only the Analyst ends the loop** (`sufficient: true`). The code passes on
    the facts (goal, accepted articles, the Collector's report, a search status
    from the tool) but does not count scores or stop the loop.
  - **Hard limits only prevent API requests.** When one applies, the tool
    returns `{"error": "<explanation>", "error_type": "<type>"}` and the
    Collector prompt has a rule per type: `invalid_arguments`,
    `duplicate_search`, `search_limit_reached`, `round_limit_reached`,
    `news_source_unavailable` (unreachable after one retry, key rejected,
    rate limited, quota used up), `api_error`.
  - The Collector reports `searching_possible` / `search_problem`; the Analyst
    prompt says to end the loop when searching is no longer possible.
- **Replaced.** Briefly, the code itself stopped the loop when 5 articles
  scored 7+, at the round limit, and on a news API failure (by raising an
  exception that ended the Collector's turn). That was reverted: the agents
  must make the decision.
- **Remaining code stop.** A guardrail ceiling (`max_rounds + 2` rounds,
  logged as a warning) in case the Analyst ignores "no more searching is
  possible"; whether to keep it or fail instead is still open.

## 23. The Collector answers by calling `submit_search_report`

*2026-12-17*

- **Decision.** The Collector has a second tool whose arguments are its answer
  (topic, focus terms, criteria, search report). Once a submission is accepted,
  a function middleware (`SubmitEndsTurn`) ends the tool loop. Every search
  result shows `searches_left_this_round` and a `next_step` hint; the prompt
  no longer states the limit as a number.
- **Why.** In 5 of 9 logged runs the Collector wrote "I have enough… I'll stop
  searching" and attached another search in the same message: Qwen on Lehmus
  ends almost every reply with a tool call. Stating the maximum in the prompt
  did not help and acted as a target. With a submit tool, the model's last
  tool call is its answer, and the agent still decides when it is done.
- **Alternatives.** Code runs a search plan written by the Collector (reliable,
  but the agent would no longer call tools or decide).

## 24. Development settings: offline by default, long response cache

*2026-12-17*

- **Decision.** `.env` uses `NEWS_MODE=offline`; live mode is chosen per run
  (`--mode live`). The response cache TTL (`NEWS_CACHE_TTL_HOURS`) is 168 hours
  locally (default 6). New topics are added deliberately with
  `main.py --mode live collect`.
- **Why.** Save the 100 daily requests for real runs. The cache only helps for
  identical searches, so offline mode is the main saving.

## 25. Testing without network or LLM

*2026-12-16, kept up to date*

- **Decision.** `pytest` tests never call NewsAPI or Lehmus: a fake news
  provider answers from the fictional corpus, a fake chat client drives the
  real Agent Framework agents (including reproductions of the failures seen on
  Lehmus), and a heuristic runner (keyword rules, no LLM) runs the whole
  workflow offline.
- **Why.** Fast feedback without quota or VPN, and regressions of the observed
  failures stay fixed.
- **Plus opt-in behaviour tests on the real model** (`pytest --lehmus`): each
  agent on its own with the fictional corpus as fixed news (known right
  answers), then the whole pipeline; request-capped, no NewsAPI requests.

---

## Open questions

- Keep the guardrail ceiling (22), or let the run fail when the Analyst never
  ends the loop?
- Digests can contain several articles about the same event (two Cybercab
  launch stories in run `20261217T140913Z-28b823`). Proposed: the Analyst
  marks same-event articles, or chooses the final five itself.

# AI-engineering-project

Project provides a three agent setup for easier news digestion.
The idea is simple; You want to know the current news on the topic of your choice.
The first agent picks the keywords from your prompt, and starts pulling news.
The second agent parses and grades the news based on additional details on your prompt.
The second agent passes five most valuable news articles to a reporter agent, who summarizes them for you
and presents them in short format.

See [assignment documentation for more details](./docs/assignment.md)

## Pipeline

```mermaid
flowchart TB
    User --> Collector
    Collector -- "search_news (up to 3 per round)" --> News[(NewsAPI / local cache)]
    News -- "results" --> Collector
    Collector -- "submit_search_report (when it has enough)" --> Analyst
    Analyst -- "not enough: feedback" --> Collector
    Analyst -- "enough" --> Reporter
    Reporter --> Result
```

- **Collector** turns your request into news searches (`search_news` tool). It
  searches as many times as it needs within the per-round limit, then submits
  its answer (`submit_search_report`): a short description of what you are
  looking for.
- **Analyst** scores every article found (0–10, with a reason) and decides
  whether the Collector should search again or the results are good enough.
- **Reporter** summarises the best five articles into a digest.

The agents run on [Microsoft Agent Framework](https://github.com/microsoft/agent-framework)
with a model served by the University of Oulu's Lehmus service. News comes
from [NewsAPI.org](https://newsapi.org).

## How to run the project

**Instructions created on Linux, check how to do these on your OS.**

### Requirements

- Python 3.11 or newer
- A **Lehmus API key** and the **University of Oulu VPN** (the agents' model runs on Lehmus)
- A free **NewsAPI key**: register at <https://newsapi.org/register> (one key per person)

### 0. Prerequisites

Get a developer API key from https://newsapi.org/register
* We cannot provide API keys to users
* We cannot provide news articles, since sharing to 3rd parties is against the API TOS

Clone or download this repo to you workspace.
* If downloaded as a zip file, unzip it

### 1. Install

```bash
# Move to the project directory
cd AI-engineering-project

# Create a new python virtual environment and install packages
python3 -m venv .venv

# Activate the venv
source .venv/bin/activate

# Install requirements
pip install -r requirements.txt
```

### 2. Configure

Copy the example environment

```bash
cp .env.example .env
```

Open `.env` and fill in the two keys:

```bash
LEHMUS_API_KEY=<your Lehmus key>
NEWS_API_KEY=<your NewsAPI key>
```

`.env` is git-ignored. Never commit it.

### 3. Run it (live news)

Connect to the University VPN, then:

```bash
python main.py run --mode live "New projects released or announced by tesla"
```

This works on a fresh clone: no local database is needed, it is created on the
first search. The run:

1. searches NewsAPI (**at most 9 requests per run**, out of the free plan's 100 per day),
2. stores every response in the local cache (`src/cache/news.sqlite3`),
3. prints the digest and saves it to `results/<run_id>.md`.

A run takes a few minutes and prints nothing until the end. Follow it live in
a second terminal:

```bash
tail -F logs/latest.log
```

## More examples

`--mode`, `--runner` and `--model` can be given before or after the command name.

### Run without new API requests (cache only)

Once some news is in the local cache, runs can search the cache instead of
NewsAPI. This costs no API quota, and is the default when `NEWS_MODE=offline`
in `.env`:

```bash
python main.py run --mode offline "New projects released or announced by tesla"
```

The Lehmus agents still run (VPN needed). Only topics that were searched live
before can be found.

### Fill the cache for a topic without running the agents

```bash
# 1 API request per query
python main.py --mode live collect 'Nvidia AND (chip OR launch OR unveils)' --search-in title,description
```

### Try the system without any keys

A small set of **fictional** sample articles and a keyword-based stand-in for
the agents (no LLM) let you run the whole workflow without Lehmus, NewsAPI or
the VPN. Useful for checking the setup; the results are not real news.

```bash
python main.py import samples/synthetic_newsapi_corpus.json
python main.py --runner heuristic --mode offline run "How are Voltara Motors shares doing?"
```

### Inspect the cache and the API quota

```bash
python main.py stats             # number of articles and stored responses
python main.py usage             # NewsAPI requests today and in the last 7 days
```

### Call the search tool directly

```bash
# search the local cache (no API request)
python main.py --mode offline search 'Tesla AND (Cybercab OR robotaxi)' --search-in title,description

# search NewsAPI (1 request)
python main.py --mode live search 'Tesla AND (Cybercab OR robotaxi)' --search-in title,description
```

### Run the tests

```bash
python -m pytest -q                                  # offline: no Lehmus, no NewsAPI
python -m pytest --lehmus tests/test_lehmus.py -v    # also test the agents on Lehmus (VPN, ~20 requests)
```

### Run options

```bash
python main.py run --rounds 2 "..."                  # at most 2 search rounds (1-5, default 3)
python main.py run --model <model id> "..."           # another Lehmus model (ids: GET /v1/models)
python main.py run --debug-requests "..."             # also save every full request sent to the model
```

## Output

| Where | What |
|---|---|
| terminal | the digest (markdown) |
| `results/<run_id>.md` | the digest |
| `results/<run_id>.json` | the searches made, the selected articles with scores and reasons |
| `logs/<run_id>.log` | readable log of the agents, written live (`logs/latest.log` = newest run) |
| `logs/<run_id>.jsonl` | complete machine-readable log of the run |
| `src/cache/news.sqlite3` | raw NewsAPI responses, articles, request counter ([docs/database.md](./docs/database.md)) |

None of these are committed: they contain news content that may not be
republished (NewsAPI terms).

## Limitations

The free NewsAPI plan gives only the **title, description and the first ~200
characters** of each article, so the agents grade and summarise from short
snippets; the digest links to the full articles. Articles are delayed by 24
hours and can be searched one month back, and the plan allows 100 requests per
day for development use only.

## Further documentation

- [DEVELOPMENT.md](./DEVELOPMENT.md): code layout, how the agents and limits work, development notes
- [docs/decisions.md](./docs/decisions.md): architecture and development decisions, and why
- [docs/database.md](./docs/database.md): the SQLite tables
- [docs/news-rest-api-everything-doc.md](./docs/news-rest-api-everything-doc.md): the NewsAPI endpoint used

## Example news api

The example responses linked below are saved locally only (git-ignored, see NewsAPI terms).

```bash
curl "https://newsapi.org/v2/everything?q=tesla&from=2026-11-17&sortBy=publishedAt&apiKey=${NEWS_API_KEY}" 
```

[example outcome for tesla](./docs/news-api-example/tesla.json)


```bash
curl "https://newsapi.org/v2/everything?q=tesla&language=en&from=2026-11-17&sortBy=publishedAt&apiKey=${NEWS_API_KEY}" 
```

[Example outcome for tesla with language filter](./docs/news-api-example/tesla-language.json)

Focused search in the form the Collector agent will use: boolean query, matched only in
title and description, English, most relevant first, last month, aggregator excluded.
The API key is sent in a header so it does not end up in URLs or logs.

```bash
curl -G "https://newsapi.org/v2/everything" \
  --data-urlencode 'q=Tesla AND (launch OR unveils OR announces OR release OR "new model")' \
  --data-urlencode 'searchIn=title,description' \
  --data-urlencode 'language=en' \
  --data-urlencode 'sortBy=relevancy' \
  --data-urlencode 'from=2026-11-18' \
  --data-urlencode 'excludeDomains=biztoc.com' \
  --data-urlencode 'pageSize=100' \
  -H "X-Api-Key: ${NEWS_API_KEY}"
```

[Example outcome for the focused search](./docs/news-api-example/tesla-search.json)

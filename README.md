# AI-engineering-project

Project provides a three agent setup for easier news digestion.
The idea is simple; You want to know the current news on the topic of your choice.
The first agent picks the keywords from your prompt, and starts pulling news.
The second agent parses and grades the news based on additional details on your prompt.
The second agent passes five most valuable news articles to aa reporter agent, who summarizes them for you
and presents them in short format.

See [assignment documentation for more details](./docs/assignment.md)

## Pipeline

```mermaid
flowchart TB
    User --> Collector
    Collector --> Analyst
    Analyst --> Reporter
    Reporter --> Result
```


## How to run the project


**Instructions created on Linux, check how to do these on your OS**
```bash
# Create a new pythong virtual environment and install packages
python3 -m venv .venv

# Activate the venv
source .venv/bin/activate

# Install requirements
pip install -r requirements.txt

python main.py run --mode live --debug-requests "New projects released or announced by tesla"
```

## Example news api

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

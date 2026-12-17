"""Behaviour tests against the real Lehmus model. Opt-in:

    .venv/bin/python -m pytest --lehmus tests/test_lehmus.py -v

Needs the University VPN and LEHMUS_API_KEY in .env. No NewsAPI requests: the
news comes from the fictional sample corpus (samples/synthetic_newsapi_corpus.json)
in a temporary offline store, so the expected answers are known.

Each agent is tested on its own first (same messages and tools as in the
workflow), then the whole pipeline. About 15-25 Lehmus requests in total; the
session refuses more than LEHMUS_TEST_MAX_CALLS (default 40).

LLM output varies between runs, so the checks are about behaviour that must
hold every time (tool use, valid answers, obvious scores, no invented refs or
numbers), not about exact wording. The run logs are kept in pytest's tmp dir;
a failing test prints the path.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from news_digest.agents import LehmusAgentRunner, run_digest
from news_digest.messages import analyst_message, collector_message, reporter_message
from news_digest.models import CollectorOutput
from news_digest.providers.newsapi import NewsApiProvider
from news_digest.run_log import RunLogger
from news_digest.specs import ANALYST, COLLECTOR, REPORTER
from news_digest.tools import NewsToolbox

pytestmark = pytest.mark.lehmus

REQUEST = "How are Voltara Motors shares doing?"
TODAY = "2026-12-16"

# known facts about the fictional corpus
SHARE_TITLES = {                       # clearly about Voltara's share price
    "Voltara Motors misses quarterly delivery targets",
    "Tech stocks rally as rate cut hopes grow",
}
OFF_TOPIC_TITLES = {
    "Port Aldin United go top after late winner",
    "Southern summer starts with record temperatures",
    "Northern Union parliament approves AI safety act",
}


def run(coro):
    return asyncio.run(coro)


def events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def setup(lehmus_settings, loaded_storage_for):
    storage = loaded_storage_for(lehmus_settings)
    log = RunLogger(lehmus_settings.log_dir, "lehmus-test")
    toolbox = NewsToolbox(lehmus_settings, storage, NewsApiProvider(""), log)
    toolbox.new_round()
    yield lehmus_settings, storage, toolbox, log
    log.close()
    print(f"\nrun log: {log.path.with_suffix('.log')}")


@pytest.fixture
def loaded_storage_for(sample_raw):
    from news_digest.storage import Storage
    stores = []

    def make(settings):
        s = Storage(settings.db_path)
        s.upsert_articles(NewsApiProvider("").parse(sample_raw)[0])
        stores.append(s)
        return s
    yield make
    for s in stores:
        s.close()


def all_articles(storage):
    return [storage.get_article(row[0]) for row in
            storage.conn.execute("SELECT id FROM articles ORDER BY published_at").fetchall()]


def by_title(toolbox, refs):
    return {toolbox.article(r).title: r for r in refs}


# --------------------------------------------------------------------------- #
# 1. Collector
# --------------------------------------------------------------------------- #
def test_collector_searches_and_submits(setup, lehmus_client):
    settings, _, toolbox, log = setup
    runner = LehmusAgentRunner(settings, client=lehmus_client)
    toolbox.current_agent = "collector"
    msg = collector_message(REQUEST, TODAY, 1, settings.max_rounds, "", [], [])
    out = run(runner.run(COLLECTOR, msg, toolbox.collector_tools(), log))

    evs = events(log.path)
    searches = [e for e in evs if e["event"] == "tool_result" and e["tool"] == "search_news"]
    ok = [e for e in searches if not e.get("error")]
    assert ok, "the collector made no successful search"
    assert len(searches) <= settings.max_searches_per_round + 1
    # it answered through the submit tool, without the text / no-answer fallbacks
    assert any(e["event"] == "tool_call" and e["tool"] == "submit_search_report" for e in evs)
    assert not [e for e in evs if e["event"] == "warning" and e["agent"] == "collector"]
    assert isinstance(out, CollectorOutput) and out.searching_possible
    assert any("voltara" in t.lower() for t in out.focus_terms)
    assert any(re.search(r"share|stock", t, re.I) for t in out.focus_terms)
    # the share-price articles were found
    found = {toolbox.article(r).title for r in toolbox.found_this_round}
    assert SHARE_TITLES & found


def test_collector_stops_when_news_source_unavailable(setup, lehmus_client):
    settings, _, toolbox, log = setup
    toolbox.blocked = "NewsAPI cannot be reached: test"
    runner = LehmusAgentRunner(settings, client=lehmus_client)
    toolbox.current_agent = "collector"
    msg = collector_message(REQUEST, TODAY, 1, settings.max_rounds, "", [], [])
    out = run(runner.run(COLLECTOR, msg, toolbox.collector_tools(), log))

    searches = [e for e in events(log.path)
                if e["event"] == "tool_result" and e["tool"] == "search_news"]
    assert all(e.get("error_type") == "news_source_unavailable" for e in searches)
    assert len(searches) <= 2, "kept searching after news_source_unavailable"
    assert out.searching_possible is False and out.search_problem


# --------------------------------------------------------------------------- #
# 2. Analyst
# --------------------------------------------------------------------------- #
COLLECTED = CollectorOutput(
    interpreted_topic="Recent news about the share price of Voltara Motors.",
    focus_terms=["Voltara", "shares", "stock", "share price", "investors"],
    grading_criteria=["focus on share price movement"])


def analyst_call(settings, toolbox, log, lehmus_client, refs, status):
    candidates = [toolbox.candidate_view(r, COLLECTED.focus_terms) for r in refs]
    msg = analyst_message(REQUEST, TODAY, COLLECTED, candidates, [], 1, settings.max_rounds,
                          settings.target_articles, settings.min_score, status)
    runner = LehmusAgentRunner(settings, client=lehmus_client)
    return run(runner.run(ANALYST, msg, [], log))


def test_analyst_scores_obvious_cases(setup, lehmus_client):
    settings, storage, toolbox, log = setup
    refs = toolbox._register(all_articles(storage))
    out = analyst_call(settings, toolbox, log, lehmus_client, refs,
                       "Searching is possible: 2 more search round(s) left.")

    scores = {a.article_ref.strip().lower(): a for a in out.assessments}
    assert set(scores) == set(refs), "not every candidate scored, or invented refs"
    titles = by_title(toolbox, refs)
    for title in SHARE_TITLES:
        assert scores[titles[title]].score >= 7, (title, scores[titles[title]])
    for title in OFF_TOPIC_TITLES:
        assert scores[titles[title]].score <= 3, (title, scores[titles[title]])
    # the share price is only in this article's snippet, not its title
    ev = scores[titles["Electric car sales slow across Europe"]]
    assert ev.score >= 5, ev
    assert all(a.reason.strip() for a in out.assessments)


def test_analyst_ends_loop_when_searching_is_impossible(setup, lehmus_client):
    settings, storage, toolbox, log = setup
    refs = toolbox._register([a for a in all_articles(storage) if a.title in OFF_TOPIC_TITLES])
    out = analyst_call(settings, toolbox, log, lehmus_client, refs,
                       "Searching is no longer possible: the news API cannot be used "
                       "(NewsAPI cannot be reached: test).")
    assert out.sufficient is True, out.feedback_for_collector


# --------------------------------------------------------------------------- #
# 3. Reporter
# --------------------------------------------------------------------------- #
def test_reporter_is_faithful_to_the_snippets(setup, lehmus_client):
    from news_digest.models import ArticleAssessment
    from news_digest.report import reporter_articles
    settings, storage, toolbox, log = setup
    refs = toolbox._register([a for a in all_articles(storage) if a.title in SHARE_TITLES
                              or a.title == "Electric car sales slow across Europe"])
    assessments = {r: ArticleAssessment(article_ref=r, score=8, reason="about Voltara shares")
                   for r in refs}
    articles = reporter_articles(toolbox, refs, assessments)
    msg = reporter_message(REQUEST, TODAY, COLLECTED.interpreted_topic, articles)
    out = run(LehmusAgentRunner(settings, client=lehmus_client).run(REPORTER, msg, [], log))

    assert sorted(i.article_ref.strip().lower() for i in out.items) == sorted(refs)
    assert out.headline.strip() and out.overview.strip()
    source_text = " ".join(f"{a['title']} {a['description']} {a['snippet']}" for a in articles)
    source_numbers = set(re.findall(r"\d[\d,.]*", source_text))
    for item in out.items:
        for number in re.findall(r"\d[\d,.]*", f"{item.summary} {item.why_it_matters}"):
            assert number.rstrip(".,") in {n.rstrip(".,") for n in source_numbers}, \
                f"number {number!r} is not in the article texts: {item.summary}"


# --------------------------------------------------------------------------- #
# 4. The whole pipeline
# --------------------------------------------------------------------------- #
def test_full_pipeline_offline(lehmus_settings, loaded_storage_for, lehmus_client):
    storage = loaded_storage_for(lehmus_settings)
    result = run(run_digest(REQUEST, lehmus_settings,
                            runner=LehmusAgentRunner(lehmus_settings, client=lehmus_client),
                            storage=storage, provider=NewsApiProvider(""), today=TODAY))
    print(f"\nrun log: {result.log_path.with_suffix('.log')}\n{result.markdown}")
    evs = events(result.log_path)
    assert result.report is not None
    assert result.stop_reason == "analyst_sufficient"           # the analyst ended the loop
    assert len(result.selected_refs) >= 2
    # the digest is about the share-price articles
    assert any(title in result.markdown for title in SHARE_TITLES)
    for title in OFF_TOPIC_TITLES:
        assert title not in result.markdown
    assert not [e for e in evs if e["event"] == "agent_error"]
    submits = [e for e in evs if e["event"] == "tool_call" and e["tool"] == "submit_search_report"]
    assert len(submits) >= result.rounds

import json
from datetime import date

from news_digest.providers.base import ProviderError
from news_digest.run_log import RunLogger
import pytest

from news_digest.tools import NewsToolbox, _clamp_dates

from conftest import FakeNewsApi


def make_toolbox(settings, storage, provider, tmp_path):
    logger = RunLogger(tmp_path / "logs", "test-run")
    return NewsToolbox(settings, storage, provider, logger), logger


def test_offline_search_registers_refs(settings, loaded_storage, fake_provider, tmp_path):
    tb, log = make_toolbox(settings, loaded_storage, fake_provider, tmp_path)
    res = tb.search_news("Voltara AND shares")
    assert res["source"] == "local" and res["returned"] == 4
    assert [r["ref"] for r in res["results"]] == tb.found_this_round
    assert set(res["results"][0]) == {"ref", "title", "source", "published", "description"}
    assert fake_provider.calls == []                       # offline: no API call
    assert loaded_storage.requests_today("newsapi") == 0
    # same article keeps the same ref across searches
    ref = res["results"][0]["ref"]
    res2 = tb.search_news("Voltara")
    assert ref in [r["ref"] for r in res2["results"]]
    log.close()


def test_results_per_search_cap(settings, loaded_storage, fake_provider, tmp_path):
    settings.results_per_search = 3
    tb, log = make_toolbox(settings, loaded_storage, fake_provider, tmp_path)
    res = tb.search_news("Voltara")
    assert res["returned"] == 3 and res["total_hits"] > 3 and len(tb.found_this_round) == 3
    log.close()


def test_candidate_view(settings, loaded_storage, fake_provider, tmp_path):
    tb, log = make_toolbox(settings, loaded_storage, fake_provider, tmp_path)
    ref = tb.search_news('"Electric car sales"')["results"][0]["ref"]
    view = tb.candidate_view(ref, ["Voltara", "shares"])
    assert view["source"] == "EV Weekly" and view["description"] and view["snippet"]
    assert view["term_hits"] == {"Voltara": 1, "shares": 1}    # only in the snippet, not the title
    assert view["full_article_chars"] > 1000
    assert tb.candidate_view("a99", [])["error"]
    log.close()


def test_tool_validation_errors(settings, loaded_storage, fake_provider, tmp_path):
    tb, log = make_toolbox(settings, loaded_storage, fake_provider, tmp_path)
    assert "error" in tb.search_news("")
    assert "error" in tb.search_news("x" * 501)
    assert "error" in tb.search_news("x", from_date="12/01/2026")
    assert "error" in tb.search_news("x", search_in="body")
    assert "error" in tb.search_news("x", domains="https://bbc.co.uk/news")
    assert "error" in tb.search_news("x", sort_by="newest")
    assert "error" not in tb.search_news("Voltara", search_in="title, description",
                                         domains="evweekly.example")
    log.close()


def test_live_stores_raw_counts_and_caches(settings, storage, fake_provider, tmp_path):
    settings.news_mode = "live"
    tb, log = make_toolbox(settings, storage, fake_provider, tmp_path)
    first = tb.search_news("Voltara AND shares")
    assert first["source"] == "live" and first["api_requests_used_today"] == 1
    sent = fake_provider.calls[0]
    assert sent.page_size == 100 and sent.language == "en" and sent.exclude_domains == "biztoc.com"
    assert storage.count_articles() == 14                  # whole response stored
    raw = storage.conn.execute("SELECT body FROM raw_responses").fetchall()
    assert len(raw) == 1 and json.loads(raw[0][0])["status"] == "ok"

    # the same search in a later run (new toolbox) -> served from the stored raw response
    log.close()
    tb2, log2 = make_toolbox(settings, storage, fake_provider, tmp_path)
    second = tb2.search_news("  voltara AND SHARES ")
    assert second["source"] == "cache"
    assert len(fake_provider.calls) == 1
    assert storage.requests_today("newsapi") == 1
    log2.close()


def test_live_quota_enforced(settings, storage, fake_provider, tmp_path):
    settings.news_mode = "live"
    settings.daily_request_limit = 2
    settings.cache_ttl_hours = 0
    tb, log = make_toolbox(settings, storage, fake_provider, tmp_path)
    assert "error" not in tb.search_news("a")
    assert "error" not in tb.search_news("b")
    blocked = tb.search_news("c")
    assert blocked["error_type"] == "news_source_unavailable"
    assert "Daily API limit reached" in blocked["error"] and "searching_possible" in blocked["error"]
    assert len(fake_provider.calls) == 2
    log.close()
    events = [json.loads(line) for line in log.path.read_text().splitlines()]
    assert any(e["event"] == "warning" for e in events)     # 80 % warning was logged


def test_missing_key_is_not_counted(settings, storage, tmp_path):
    from news_digest.providers.newsapi import NewsApiProvider
    settings.news_mode = "live"
    tb, log = make_toolbox(settings, storage, NewsApiProvider(api_key=""), tmp_path)
    res = tb.search_news("x")
    assert res["error_type"] == "news_source_unavailable" and "NEWS_API_KEY" in res["error"]
    assert storage.requests_today("newsapi") == 0
    log.close()


def test_live_provider_error_is_counted_and_returned(settings, storage, sample_raw, tmp_path):
    settings.news_mode = "live"
    provider = FakeNewsApi(sample_raw, fail_with=ProviderError("HTTP 400 parameterInvalid", 400, "u"))
    tb, log = make_toolbox(settings, storage, provider, tmp_path)
    res = tb.search_news("x")
    assert res["error_type"] == "api_error" and "HTTP 400 parameterInvalid" in res["error"]
    assert storage.requests_today("newsapi") == 1          # failed calls use quota too
    tb.search_news("y")
    assert len(provider.calls) == 2                        # not fatal: next search is still sent
    log.close()


def test_fatal_error_blocks_rest_of_run(settings, storage, sample_raw, tmp_path):
    settings.news_mode = "live"
    provider = FakeNewsApi(sample_raw, fail_with=ProviderError(
        "rate limited", 429, "u", code="rateLimited", fatal=True))
    tb, log = make_toolbox(settings, storage, provider, tmp_path)
    first = tb.search_news("x")
    assert first["error_type"] == "news_source_unavailable" and "rate limited" in first["error"]
    second = tb.search_news("y")
    assert second["error_type"] == "news_source_unavailable"
    assert len(provider.calls) == 1                         # the second one was never sent
    assert storage.requests_today("newsapi") == 1
    log.close()


def test_clamp_dates():
    today = date(2026, 12, 17)
    assert _clamp_dates("2026-12-01", "", 30, today) == ("2026-12-01", "", "")
    f, t, note = _clamp_dates("2026-10-01", "2026-12-10", 30, today)
    assert (f, t) == ("2026-11-18", "2026-12-10") and "30 days" in note
    f, t, note = _clamp_dates("", "2026-10-01", 30, today)
    assert t == "" and note


def test_live_clamps_old_from_date(settings, storage, fake_provider, tmp_path):
    settings.news_mode = "live"
    tb, log = make_toolbox(settings, storage, fake_provider, tmp_path)
    res = tb.search_news("Voltara", from_date="2020-01-01")
    assert res["notes"] and fake_provider.calls[0].from_date > "2020-01-01"
    log.close()


def test_search_limit_per_round(settings, loaded_storage, fake_provider, tmp_path):
    settings.max_searches_per_round = 2
    tb, log = make_toolbox(settings, loaded_storage, fake_provider, tmp_path)
    assert "error" not in tb.search_news("Voltara")
    assert "error" not in tb.search_news("Kestria")
    limited = tb.search_news("shares")
    assert limited["error_type"] == "search_limit_reached" and "No search made" in limited["error"]
    assert "Voltara" in tb.round_summary() and "Kestria" in tb.round_summary()
    tb.new_round()
    assert "error" not in tb.search_news("shares")
    log.close()


def test_cache_hits_count_against_round_limit_but_not_quota(settings, storage, fake_provider,
                                                           tmp_path):
    settings.news_mode = "live"
    settings.max_searches_per_round = 1
    tb, log = make_toolbox(settings, storage, fake_provider, tmp_path)
    tb.search_news("Voltara")
    log.close()
    tb2, log2 = make_toolbox(settings, storage, fake_provider, tmp_path)   # a later run
    assert tb2.search_news("voltara")["source"] == "cache"
    assert tb2.search_news("Kestria")["error_type"] == "search_limit_reached"
    assert storage.requests_today("newsapi") == 1
    log2.close()


def test_repeated_and_near_duplicate_searches_are_refused(settings, loaded_storage, fake_provider,
                                                          tmp_path):
    settings.max_searches_per_round = 10
    tb, log = make_toolbox(settings, loaded_storage, fake_provider, tmp_path)
    first = tb.search_news('Voltara AND (shares OR stock OR "share price" OR investors OR market)')
    assert first["new_results"] == first["returned"] > 0
    # exact repeat, also with another sort order or case
    again = tb.search_news('voltara AND (SHARES OR stock OR "share price" OR investors OR market)',
                           sort_by="publishedAt")
    assert "same search" in again["error"] and "a01" in again["error"]
    assert again["error_type"] == "duplicate_search"
    # near repeat: one keyword swapped (5 of 7 keywords shared)
    near = tb.search_news('Voltara AND (shares OR stock OR "share price" OR traders OR market)')
    assert "almost the same search" in near["error"]
    # same keywords but other filters or other logic: allowed
    assert "error" not in tb.search_news('Voltara AND (shares OR stock OR "share price" OR investors)',
                                         search_in="title")
    assert "error" not in tb.search_news('Voltara OR shares OR stock OR "share price" OR investors')
    # clearly different keywords: allowed, and it reports how many results are new
    other = tb.search_news("league AND winner")
    assert "error" not in other and other["new_results"] == other["returned"]
    log.close()


def test_search_finding_only_known_articles_gets_a_note(settings, loaded_storage, fake_provider,
                                                        tmp_path):
    tb, log = make_toolbox(settings, loaded_storage, fake_provider, tmp_path)
    tb.search_news("Voltara AND recalls")
    again = tb.search_news("recalls AND braking")        # finds the same single article
    assert again["new_results"] == 0 and any("already found" in n for n in again["notes"])
    log.close()


def test_failed_request_counts_against_round_limit(settings, storage, sample_raw, tmp_path):
    settings.news_mode = "live"
    settings.max_searches_per_round = 1
    provider = FakeNewsApi(sample_raw, fail_with=ProviderError("HTTP 500", 500, "u"))
    tb, log = make_toolbox(settings, storage, provider, tmp_path)
    tb.search_news("x")
    assert tb.search_news("y")["error_type"] == "search_limit_reached"
    assert len(provider.calls) == 1
    log.close()


def test_parallel_searches_are_serialised(settings, loaded_storage, fake_provider, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    settings.max_searches_per_round = 3
    tb, log = make_toolbox(settings, loaded_storage, fake_provider, tmp_path)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(tb.search_news, [f"Voltara{i}" for i in range(8)]))
    assert sum("error" not in r for r in results) == 3
    log.close()


def test_round_limit_blocks_searches_after_the_last_round(settings, loaded_storage, fake_provider,
                                                          tmp_path):
    settings.max_rounds = 1
    tb, log = make_toolbox(settings, loaded_storage, fake_provider, tmp_path)
    tb.new_round()
    assert "error" not in tb.search_news("Voltara")
    assert "no longer possible" in tb.search_status()
    tb.new_round()                                          # a round the analyst asked for
    res = tb.search_news("Kestria")
    assert res["error_type"] == "round_limit_reached" and "searching_possible false" in res["error"]
    log.close()


def test_invalid_arguments_error_type(settings, loaded_storage, fake_provider, tmp_path):
    tb, log = make_toolbox(settings, loaded_storage, fake_provider, tmp_path)
    assert tb.search_news("x", sort_by="newest")["error_type"] == "invalid_arguments"
    log.close()

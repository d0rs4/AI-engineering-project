import pytest

from news_digest.models import SearchParams
from news_digest.storage import to_fts_query


@pytest.mark.parametrize("query,expected", [
    ("tesla shares", '"tesla" AND "shares"'),
    ("Tesla AND (shares OR stock)", '"Tesla" AND ( "shares" OR "stock" )'),
    ('"share price" AND Tesla', '"share price" AND "Tesla"'),
    ("tesla AND NOT musk", '"tesla" NOT "musk"'),
    ("NOT musk", ""),
    ("NOT musk tesla", '"tesla"'),
    ("tesla AND (shares", '"tesla" AND "shares"'),          # unbalanced -> parens dropped
    ("tesla's Q3: shares*", '"tesla" AND "s" AND "Q3" AND "shares"'),
    ("AND OR", ""),
    ("tesla ()", '"tesla"'),
    ("+tesla -musk", '"tesla" NOT "musk"'),
    ('Tesla AND (launch OR "new model") -recall',
     '"Tesla" AND ( "launch" OR "new model" ) NOT "recall"'),
    ("tesla-style", '"tesla" AND "style"'),               # a hyphen inside a word is not NOT
])
def test_to_fts_query(query, expected):
    assert to_fts_query(query) == expected


def test_or_implicit():
    assert to_fts_query("a b", implicit="OR") == '"a" OR "b"'


def test_search_local_matches_snippet(loaded_storage):
    # "Electric car sales slow across Europe": Voltara shares only in the content snippet
    articles, total = loaded_storage.search_local(SearchParams(query="Voltara AND shares"))
    titles = [a.title for a in articles]
    assert "Electric car sales slow across Europe" in titles
    assert total == len(articles)


def test_search_local_falls_back_to_or(loaded_storage):
    articles, _ = loaded_storage.search_local(SearchParams(query="Voltara nonexistentword"))
    assert articles and all("Voltara" in a.body or "Voltara" in a.title for a in articles)


def test_search_local_filters(loaded_storage):
    params = SearchParams(query="Voltara", from_date="2026-12-09", to_date="2026-12-12",
                          domains="businessreview.example,www.kestriaherald.example")
    articles, _ = loaded_storage.search_local(params)
    assert articles
    for a in articles:
        assert "2026-12-09" <= a.published_at[:10] <= "2026-12-12"
        assert a.source in {"Northern Business Review", "Kestria Herald"}


def test_search_local_domains_match_subdomains_and_exclude(loaded_storage):
    only, _ = loaded_storage.search_local(SearchParams(query="Voltara", domains="kestriaherald.example"))
    assert only and {a.source for a in only} == {"Kestria Herald"}      # www. subdomain matches
    rest, _ = loaded_storage.search_local(SearchParams(query="Voltara",
                                                       exclude_domains="kestriaherald.example"))
    assert rest and "Kestria Herald" not in {a.source for a in rest}


def test_search_local_search_in(loaded_storage):
    # "shares" appears in the snippet of several Voltara articles but in no title
    everywhere, _ = loaded_storage.search_local(SearchParams(query="Voltara AND shares"))
    titles_only, _ = loaded_storage.search_local(
        SearchParams(query="Voltara AND shares", search_in="title"))
    assert everywhere and len(titles_only) < len(everywhere)
    in_title, _ = loaded_storage.search_local(SearchParams(query="recalls", search_in="title"))
    assert [a.title for a in in_title] == ["Voltara Motors recalls 40,000 cars over braking software"]


def test_search_local_newest_order(loaded_storage):
    articles, _ = loaded_storage.search_local(SearchParams(query="Voltara", sort_by="publishedAt"))
    dates = [a.published_at for a in articles]
    assert dates == sorted(dates, reverse=True)


def test_upsert_is_idempotent(loaded_storage, sample_raw):
    from news_digest.providers.newsapi import NewsApiProvider
    before = loaded_storage.count_articles()
    loaded_storage.upsert_articles(NewsApiProvider("").parse(sample_raw)[0])
    assert loaded_storage.count_articles() == before
    # FTS index must not contain duplicates either
    n = loaded_storage.conn.execute("SELECT COUNT(*) FROM articles_fts").fetchone()[0]
    assert n == before


def test_request_counter(storage):
    assert storage.requests_today("newsapi") == 0
    for ok in (True, True, False):
        storage.record_api_request("newsapi", run_id="r", request_url="u", status_code=200,
                                   ok=ok, result_count=1)
    storage.record_api_request("other", run_id="r", request_url="u", status_code=200,
                               ok=True, result_count=1)
    assert storage.requests_today("newsapi") == 3
    (day, total, failed), = storage.request_history("newsapi")
    assert (total, failed) == (3, 1)


def test_counter_persists_across_connections(settings):
    from news_digest.storage import Storage
    s1 = Storage(settings.db_path)
    s1.record_api_request("newsapi", run_id="a", request_url="u", status_code=200, ok=True,
                          result_count=1)
    s1.close()
    s2 = Storage(settings.db_path)
    assert s2.requests_today("newsapi") == 1
    s2.close()


def test_old_database_format_is_rejected(tmp_path):
    import sqlite3

    import pytest

    from news_digest.storage import Storage
    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE articles (id TEXT)")       # old schema, user_version 0
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match="old database format"):
        Storage(path)

import pytest

from main import build_parser


@pytest.mark.parametrize("argv", [
    ["--mode", "live", "run", "q"],
    ["run", "--mode", "live", "q"],
    ["run", "q", "--mode", "live"],
])
def test_global_options_before_or_after_command(argv):
    args = build_parser().parse_args(argv)
    assert args.mode == "live" and args.request == "q"


def test_option_not_given_is_absent():
    args = build_parser().parse_args(["--runner", "heuristic", "stats"])
    assert args.runner == "heuristic" and not hasattr(args, "mode")


def test_live_run_refused_when_daily_limit_used(tmp_path, monkeypatch, capsys):
    import main
    from news_digest.storage import Storage
    db = tmp_path / "n.sqlite3"
    s = Storage(db)
    for _ in range(3):
        s.record_api_request("newsapi", run_id="r", request_url="u", status_code=200, ok=True,
                             result_count=1)
    s.close()
    for k, v in {"NEWS_DB_PATH": str(db), "NEWS_DAILY_REQUEST_LIMIT": "3", "NEWS_API_KEY": "k",
                 "NEWS_PROVIDER": "newsapi", "LOG_DIR": str(tmp_path / "logs")}.items():
        monkeypatch.setenv(k, v)
    assert main.main(["--mode", "live", "--runner", "heuristic", "run", "q"]) == 2
    assert "daily news API limit is used up" in capsys.readouterr().err

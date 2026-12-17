"""News digest multi-agent system: command line interface.

    python main.py run "What has Tesla launched or announced recently?"
    python main.py --runner heuristic run "..."      # offline, no LLM
    python main.py search "Tesla AND shares"         # call the search tool directly
    python main.py --mode live collect "Tesla AND (launch OR unveils)" --search-in title,description
    python main.py import samples/synthetic_newsapi_corpus.json
    python main.py usage | stats

Only argument parsing and checks live here; the work is in src/news_digest/.
Settings come from .env (see .env.example).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from news_digest import corpus  # noqa: E402
from news_digest.config import Settings  # noqa: E402

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class UsageError(Exception):
    pass


# --------------------------------------------------------------------------- #
# checks
# --------------------------------------------------------------------------- #
def require_text(value: str, name: str, max_len: int = 500) -> str:
    value = (value or "").strip()
    if not value:
        raise UsageError(f"{name} must not be empty.")
    if len(value) > max_len:
        raise UsageError(f"{name} is too long ({len(value)} > {max_len} characters).")
    return value


def require_date(value: str | None, name: str) -> None:
    if value and not DATE_RE.match(value):
        raise UsageError(f"{name} must be YYYY-MM-DD, got {value!r}.")


def require_news_source(settings: Settings) -> None:
    if settings.news_mode == "live":
        if settings.news_provider == "newsapi" and not settings.news_api_key:
            raise UsageError("Live mode needs NEWS_API_KEY in .env (or use --mode offline).")
        used = corpus.requests_today(settings)
        if used >= settings.daily_request_limit:
            raise UsageError(f"The daily news API limit is used up ({used}/"
                             f"{settings.daily_request_limit} requests today, UTC). "
                             "Use --mode offline or try again after 00:00 UTC.")
    elif corpus.article_count(settings) == 0:
        raise UsageError("The local article store is empty. Run `python main.py import "
                         "samples/synthetic_newsapi_corpus.json` or `--mode live collect ...` first.")


def require_llm(settings: Settings) -> None:
    if settings.runner == "lehmus":
        if not settings.llm_api_key:
            raise UsageError("LEHMUS_API_KEY is missing from .env (or use --runner heuristic).")
        if not settings.llm_model:
            raise UsageError("LEHMUS_MODEL is not set.")
    elif settings.runner != "heuristic":
        raise UsageError(f"Unknown runner {settings.runner!r}: use lehmus or heuristic.")


def explain_error(e: Exception, settings: Settings) -> str:
    text = f"{type(e).__name__}: {e}"
    if settings.runner == "lehmus" and any(k in text for k in ("Connection", "connect", "Timeout")):
        text += "\nCould not reach Lehmus. Are you connected to the University VPN?"
    if "not found or not ready" in text:
        text += f"\nModel {settings.llm_model!r} is not available on Lehmus right now; set LEHMUS_MODEL."
    return text


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #
def cmd_run(args: argparse.Namespace, settings: Settings) -> int:
    request = require_text(args.request, "Request")
    if args.rounds is not None:
        if not 1 <= args.rounds <= 5:
            raise UsageError("--rounds must be between 1 and 5.")
        settings.max_rounds = args.rounds
    if args.debug_requests:
        settings.debug_requests = True
    require_llm(settings)
    require_news_source(settings)

    print(f"Follow the run live:  tail -F {settings.log_dir / 'latest.log'}", file=sys.stderr)
    from news_digest.agents import run_digest_sync
    result = run_digest_sync(request, settings)
    print(result.markdown)
    if result.search_problem:
        print(f"warning: the news API stopped working during the run ({result.search_problem}); "
              "the digest only uses articles found before that.", file=sys.stderr)
    print(f"Report: {result.report_path}\nAgent log: {result.log_path.with_suffix('.log')} "
          f"(readable), {result.log_path} (JSON)", file=sys.stderr)
    return 0


def cmd_search(args: argparse.Namespace, settings: Settings) -> int:
    query = require_text(args.query, "Query")
    require_date(args.from_date, "--from")
    require_date(args.to_date, "--to")
    require_news_source(settings)
    result = corpus.search(settings, query, from_date=args.from_date or "",
                           to_date=args.to_date or "", search_in=args.search_in or "",
                           domains=args.domains or "", sort_by=args.sort_by)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if "error" not in result else 1


def cmd_collect(args: argparse.Namespace, settings: Settings) -> int:
    queries = [require_text(q, "Query") for q in args.queries]
    require_date(args.from_date, "--from")
    if not 1 <= args.pages <= 10:
        raise UsageError("--pages must be between 1 and 10.")
    settings.news_mode = "live"
    require_news_source(settings)
    total = corpus.collect(settings, queries, pages=args.pages, page_size=args.page_size,
                           from_date=args.from_date, sort_by=args.sort_by,
                           search_in=args.search_in)
    print(f"Articles in store: {total}")
    return 0


def cmd_import(args: argparse.Namespace, settings: Settings) -> int:
    path = Path(args.file)
    if not path.is_file():
        raise UsageError(f"File not found: {path}")
    imported, total = corpus.import_file(settings, path)
    print(f"Imported {imported} articles from {path}. Store now has {total}.")
    return 0


def cmd_usage(args: argparse.Namespace, settings: Settings) -> int:
    print("\n".join(corpus.usage_lines(settings, args.days)))
    return 0


def cmd_stats(args: argparse.Namespace, settings: Settings) -> int:
    for key, value in corpus.stats(settings).items():
        print(f"{key}: {value}")
    return 0


# --------------------------------------------------------------------------- #
# parser
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    # --mode/--runner/--model work before or after the command
    # (`main.py --mode live run ...` and `main.py run --mode live ...`).
    # SUPPRESS: a subcommand that doesn't get the option must not reset it to None.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--mode", choices=["offline", "live"], default=argparse.SUPPRESS,
                        help="override NEWS_MODE")
    common.add_argument("--runner", choices=["lehmus", "heuristic"], default=argparse.SUPPRESS,
                        help="override AGENT_RUNNER")
    common.add_argument("--model", default=argparse.SUPPRESS, help="override LEHMUS_MODEL")

    p = argparse.ArgumentParser(description="Multi-agent news digest", parents=[common])
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=help_text, parents=[common])

    r = add("run", "run the multi-agent workflow")
    r.add_argument("request")
    r.add_argument("--rounds", type=int, help="override PIPELINE_MAX_ROUNDS (1-5)")
    r.add_argument("--debug-requests", action="store_true",
                   help="also write every full model request to logs/<run_id>.requests.jsonl")
    r.set_defaults(func=cmd_run)

    s = add("search", "call the search tool directly")
    s.add_argument("query")
    s.add_argument("--from", dest="from_date")
    s.add_argument("--to", dest="to_date")
    s.add_argument("--search-in", help="title,description,content (default: all)")
    s.add_argument("--domains", help="comma-separated, e.g. bbc.co.uk,reuters.com")
    s.add_argument("--sort-by", default="relevancy", choices=["relevancy", "popularity", "publishedAt"])
    s.set_defaults(func=cmd_search)

    c = add("collect", "fetch from the live API into the local store")
    c.add_argument("queries", nargs="+")
    c.add_argument("--pages", type=int, default=1)
    c.add_argument("--page-size", type=int, default=100, choices=range(1, 101), metavar="1-100")
    c.add_argument("--from", dest="from_date")
    c.add_argument("--search-in", help="title,description,content (default: all)")
    c.add_argument("--sort-by", default="relevancy", choices=["relevancy", "popularity", "publishedAt"])
    c.set_defaults(func=cmd_collect)

    i = add("import", "import a saved raw JSON response")
    i.add_argument("file")
    i.set_defaults(func=cmd_import)

    u = add("usage", "show the API request counter")
    u.add_argument("--days", type=int, default=7)
    u.set_defaults(func=cmd_usage)

    st = add("stats", "show local store statistics")
    st.set_defaults(func=cmd_stats)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings.from_env()
    if getattr(args, "mode", None):
        settings.news_mode = args.mode
    if getattr(args, "runner", None):
        settings.runner = args.runner
    if getattr(args, "model", None):
        settings.llm_model = args.model
    try:
        return args.func(args, settings)
    except UsageError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # noqa: BLE001
        print(f"error: {explain_error(e, settings)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

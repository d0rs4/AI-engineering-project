"""Choosing the final articles, rendering the digest and saving it to results/."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import ArticleAssessment, ReporterOutput
from .tools import NewsToolbox


@dataclass
class DigestResult:
    run_id: str
    user_request: str
    rounds: int
    stop_reason: str
    selected_refs: list[str]
    assessments: dict[str, ArticleAssessment]
    report: ReporterOutput | None
    markdown: str
    queries: list[dict[str, Any]] = field(default_factory=list)
    log_path: Path | None = None
    report_path: Path | None = None
    search_problem: str = ""        # why the news API became unusable during the run, if it did


def select_articles(toolbox: NewsToolbox, assessments: dict[str, ArticleAssessment],
                    target: int, min_score: int) -> list[str]:
    """Top `target` refs by score (ties: newest first). If too few reach
    min_score, fill with the next best that score at least min_score - 3."""

    def published(item: tuple[str, ArticleAssessment]) -> str:
        art = toolbox.article(item[0])
        return art.published_at if art else ""

    ranked = sorted(assessments.items(), key=published, reverse=True)   # newest first
    ranked.sort(key=lambda kv: -kv[1].score)                            # stable: score wins
    good = [r for r, a in ranked if a.score >= min_score]
    fill = [r for r, a in ranked if min_score - 3 <= a.score < min_score]
    return (good + fill)[:target]


def reporter_articles(toolbox: NewsToolbox, refs: list[str],
                      assessments: dict[str, ArticleAssessment]) -> list[dict[str, Any]]:
    out = []
    for ref in refs:
        a = toolbox.article(ref)
        if a is None:
            continue
        out.append({
            "ref": ref, "title": a.title, "published": a.published_at[:10],
            "source": a.source, "analyst_score": assessments[ref].score,
            "analyst_reason": assessments[ref].reason,
            "description": a.description, "snippet": a.body,
        })
    return out


def render_markdown(user_request: str, report: ReporterOutput | None, selected: list[str],
                    toolbox: NewsToolbox, assessments: dict[str, ArticleAssessment],
                    stop_reason: str, rounds: int, search_problem: str = "") -> str:
    """Titles, dates and links come from storage, never from the LLM."""
    lines = [f"> Request: {user_request}", ""]
    if search_problem:
        lines += [f"> ⚠️ **The news API stopped working during the run** ({search_problem}). "
                  "This digest only uses the articles found before that.", ""]
    if report is None:
        lines += ["# No relevant news found", "",
                  "The searches did not return articles relevant enough to report."]
    else:
        lines += [f"# {report.headline}", "", report.overview, ""]
        items = {i.article_ref.strip().lower(): i for i in report.items}
        for n, ref in enumerate(selected, 1):
            a = toolbox.article(ref)
            if a is None:
                continue
            item = items.get(ref)
            lines.append(f"## {n}. {a.title}")
            lines.append(f"*{a.published_at[:10]} · {a.source} · relevance {assessments[ref].score}/10*")
            lines.append("")
            lines.append(item.summary if item else (a.description or "(no summary)"))
            if item and item.why_it_matters:
                lines += ["", f"**Why it matters:** {item.why_it_matters}"]
            lines += ["", f"[Read the article]({a.url})", ""]
    lines += ["---", f"*{rounds} search round(s), stopped: {stop_reason}. Summaries are based on "
                     "article titles, descriptions and short snippets only (free news API plan); "
                     "follow the links for the full stories.*"]
    return "\n".join(lines) + "\n"


def save_result(result: DigestResult, toolbox: NewsToolbox, results_dir: Path) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    md_path = results_dir / f"{result.run_id}.md"
    md_path.write_text(result.markdown, encoding="utf-8")
    (results_dir / f"{result.run_id}.json").write_text(json.dumps({
        "run_id": result.run_id,
        "user_request": result.user_request,
        "rounds": result.rounds,
        "stop_reason": result.stop_reason,
        "queries": result.queries,
        "selected": [{"ref": r, "article_id": toolbox.ref_to_id[r],
                      **result.assessments[r].model_dump()} for r in result.selected_refs],
        "report": result.report.model_dump() if result.report else None,
        "log_path": str(result.log_path) if result.log_path else None,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return md_path

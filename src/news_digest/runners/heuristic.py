"""Offline stand-in for the LLM agents. NOT the real system.

It follows the same contract as a real framework runner: it receives the
spec, the message and the tool callables, calls the tools by name, and returns
the agent's output model. Its "reasoning" is simple keyword logic. Use it to
develop and test the pipeline, storage, logging and the feedback loop without
spending Lehmus or news API calls.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from pydantic import BaseModel

from ..specs import AgentSpec
from ..evidence import split_sentences
from ..models import (AnalystOutput, ArticleAssessment, CollectorOutput, ReporterOutput,
                      ReportItem)
from ..run_log import RunLogger

STOPWORDS = set("""
a about above after again all also an and any are as at be been before being below between
both but by can could did do does doing down during each few for from further give had has
have having he her here hers him his how i if in into is it its just latest me more most my
news no nor not now of off on once only or other our out over own please recent same she
should show so some such tell than that the their them then there these they this those
through to too under until up very want was we were what when where which while who whom
why will with would you your today week month year current currently interested
""".split())


def extract_keywords(text: str, limit: int = 6) -> list[str]:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-']*", text)
    seen: list[str] = []
    for w in words:
        lw = w.lower().strip("'")
        if lw in STOPWORDS or len(lw) < 3 or lw in (s.lower() for s in seen):
            continue
        seen.append(w)
    # capitalised words (names) first
    seen.sort(key=lambda w: (not w[0].isupper(),))
    return seen[:limit]


class HeuristicRunner:
    async def run(self, spec: AgentSpec, message: str, tools: list[Callable[..., Any]],
            logger: RunLogger, context: dict[str, Any] | None = None) -> BaseModel:
        ctx = context or {}
        by_name = {t.__name__: t for t in tools}
        handler = getattr(self, f"_{spec.name}")
        return handler(ctx, by_name, logger)

    # ---------------------------------------------------------------- collector
    def _collector(self, ctx: dict, tools: dict, log: RunLogger) -> CollectorOutput:
        keywords = extract_keywords(ctx.get("user_request", ""))
        round_no = ctx.get("round", 1)
        if round_no == 1:
            queries = [" AND ".join(keywords[:3])]
        elif round_no == 2:
            queries = [" OR ".join(keywords)]
        else:
            queries = keywords[:3]
        done = {q["query"] for q in ctx.get("previous_queries", [])}
        for q in queries:
            if q and q not in done:
                tools["search_news"](query=q)
        return CollectorOutput(
            interpreted_topic="News about " + ", ".join(keywords),
            focus_terms=keywords,
            grading_criteria=[],
            search_notes=f"heuristic round {round_no}: {queries}",
        )

    # ---------------------------------------------------------------- analyst
    def _analyst(self, ctx: dict, tools: dict, log: RunLogger) -> AnalystOutput:
        terms = ctx.get("focus_terms", [])
        assessments = []
        for c in ctx.get("candidates", []):
            hits = c.get("term_hits", {})
            matched = [t for t, n in hits.items() if n > 0]
            coverage = len(matched) / max(len(terms), 1)
            score = round(10 * coverage)
            in_title = sum(1 for t in terms if t.lower() in c.get("title", "").lower())
            score = min(10, score + (1 if in_title else 0))
            assessments.append(ArticleAssessment(
                article_ref=c["ref"], score=score,
                reason=f"matches {len(matched)}/{len(terms)} focus terms ({', '.join(matched) or 'none'})"))
        good = ctx.get("accepted", 0) + sum(1 for a in assessments
                                            if a.score >= ctx.get("min_score", 7))
        # the same rules as the analyst prompt: stop at the goal, or when no more searching
        sufficient = (good >= ctx.get("target", 5)
                      or "no longer possible" in ctx.get("search_status", ""))
        return AnalystOutput(
            assessments=assessments,
            sufficient=sufficient,
            feedback_for_collector="" if sufficient else
            f"Only {good} strong matches this round; broaden the search with OR between terms.",
        )

    # ---------------------------------------------------------------- reporter
    def _reporter(self, ctx: dict, tools: dict, log: RunLogger) -> ReporterOutput:
        items = []
        for a in ctx.get("articles", []):
            sentences = split_sentences(a.get("description", ""))
            items.append(ReportItem(article_ref=a["ref"],
                                    summary=" ".join(sentences[:2]) or a["title"],
                                    why_it_matters=a.get("analyst_reason", "")))
        return ReporterOutput(
            headline=f"Digest: {ctx.get('user_request', '')[:60]}",
            overview=f"{len(items)} articles selected (offline heuristic summary, no LLM used).",
            items=items,
        )

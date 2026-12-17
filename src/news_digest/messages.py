"""Builds the per-turn user messages sent to each agent.

The system prompts (src/prompts/*.md) are static. Everything that changes per
run or per round (the request, today's date, analyst feedback, candidates)
goes into these messages.
"""

from __future__ import annotations

import json
from typing import Any

from .models import CollectorOutput


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def collector_message(user_request: str, today: str, round_no: int, max_rounds: int,
                      feedback: str, previous_queries: list[dict[str, Any]],
                      accepted: list[dict[str, Any]]) -> str:
    parts = [
        f"Today's date: {today}",
        f"Search round: {round_no} of {max_rounds}",
        f"User request:\n{user_request}",
    ]
    if round_no > 1:
        parts.append("Feedback from the analyst on the previous round:\n" + (feedback or "(none)"))
        parts.append("Searches already made (do not repeat them):\n" + _json([
            {k: q[k] for k in ("query", "from_date", "to_date", "search_in", "domains", "sort_by",
                               "total_hits")}
            for q in previous_queries
        ]))
        if accepted:
            parts.append("Articles already accepted by the analyst:\n" + _json(accepted))
    parts.append("Search with the search_news tool, then call submit_search_report with your answer.")
    return "\n\n".join(parts)


def analyst_message(user_request: str, today: str, collector: CollectorOutput,
                    candidates: list[dict[str, Any]], accepted: list[dict[str, Any]],
                    round_no: int, max_rounds: int, target: int, min_score: int,
                    search_status: str) -> str:
    parts = [
        f"Today's date: {today}",
        f"Round: {round_no} of {max_rounds}",
        f"User request:\n{user_request}",
        "Collector's interpretation:\n" + _json({
            "interpreted_topic": collector.interpreted_topic,
            "grading_criteria": collector.grading_criteria,
            "focus_terms": collector.focus_terms,
        }),
        "Collector's search report:\n" + _json({
            "searching_possible": collector.searching_possible,
            "search_problem": collector.search_problem or None,
            "search_notes": collector.search_notes or None,
        }),
        f"Search status (from the search tool): {search_status}",
        f"Goal: {target} articles scoring {min_score} or more.",
        f"Already accepted from earlier rounds ({len(accepted)}):\n" + _json(accepted),
        f"New candidate articles to score ({len(candidates)}):\n" + _json(candidates),
    ]
    parts.append("Score every new candidate, then answer with the JSON object.")
    return "\n\n".join(parts)


def reporter_message(user_request: str, today: str, interpreted_topic: str,
                     articles: list[dict[str, Any]]) -> str:
    return "\n\n".join([
        f"Today's date: {today}",
        f"User request:\n{user_request}",
        f"Topic: {interpreted_topic}",
        f"Selected articles ({len(articles)}), best first:\n" + _json(articles),
        "Write the digest and answer with the JSON object.",
    ])

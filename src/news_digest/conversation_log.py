"""Human-readable live log of a run: logs/<run_id>.log (and logs/latest.log).

Every event the pipeline writes to the JSONL run log is also turned into a few
readable lines here, written and flushed immediately, so a run can be followed
with `tail -F logs/latest.log`:

    13:00:17 [user] New projects released or announced by tesla
    13:00:17 --- round 1 ---
    13:00:18 [collector] model call 1: 2 messages, tools: search_news
    13:00:26 [collector] model answered in 8.1 s (1890 in / 120 out tokens): calls search_news
    13:00:26 [collector] -> search_news({"query": "Tesla AND launch", "search_in": "title,description"})
    13:00:27 [collector] <- search_news: live, 168 hits, 20 returned (API requests today 1/100)

The JSONL file stays the complete, machine-readable record; this file is for people.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

MAX_TEXT = 600          # longest agent text shown on one line
MAX_TITLES = 8          # search result titles shown per search
MAX_REASON = 160        # longest analyst reason shown per article


def _short(text: Any, limit: int = MAX_TEXT) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _args(arguments: dict[str, Any]) -> str:
    shown = {k: v for k, v in (arguments or {}).items() if v not in ("", None)}
    return json.dumps(shown, ensure_ascii=False)


def _tokens(usage: dict[str, Any] | None) -> str:
    if not usage:
        return ""
    i, o = usage.get("input_token_count"), usage.get("output_token_count")
    return f" ({i} in / {o} out tokens)" if i is not None or o is not None else ""


def format_event(rec: dict[str, Any]) -> list[str]:
    """Readable lines for one run-log event ([] = not shown)."""
    ev, agent = rec.get("event"), rec.get("agent") or "workflow"
    who = f"[{agent}]"

    if ev == "run_start":
        return [f"=== run {rec.get('run_id')} | news {rec.get('mode')} ({rec.get('provider')}) | "
                f"agents {rec.get('runner')} {rec.get('model') or ''}".rstrip(),
                f"[user] {_short(rec.get('user_request'))}"]
    if ev == "round_start":
        return [f"--- round {rec.get('round')} ---"]
    if ev == "agent_input":
        return [f"[workflow] -> {agent}: input message, {len(rec.get('message') or '')} characters"]

    if ev == "llm_request":
        tools = ", ".join(rec.get("tools") or []) or "none"
        n = rec.get("n_messages")
        return [f"{who} model call {rec.get('call')}: {n} message{'s' if n != 1 else ''} "
                f"in the request, tools: {tools}"]
    if ev == "llm_response":
        head = f"{who} model answered in {rec.get('seconds', 0):.1f} s{_tokens(rec.get('usage'))}"
        lines = []
        if rec.get("function_calls"):
            lines.append(f"{head}: calls {', '.join(rec['function_calls'])}")
        text = (rec.get("text") or "").strip()
        if text.startswith("{"):                # plain JSON answer: summarised by agent_output
            lines.append(f"{head}: JSON answer ({len(text)} characters)")
        elif text:
            lines.append(f"{head}:" if not lines else f"{who} text:")
            lines.append(f"    {_short(text)}")
        return lines or [head]
    if ev == "llm_error":
        return [f"{who} model call failed after {rec.get('seconds', 0):.1f} s: {_short(rec.get('error'))}"]

    if ev == "tool_call":
        return [f"{who} -> {rec.get('tool')}({_args(rec.get('arguments'))})"]
    if ev == "tool_result":
        if rec.get("error"):
            kind = f" [{rec['error_type']}]" if rec.get("error_type") else ""
            return [f"{who} <- {rec.get('tool')} ERROR{kind}: {_short(rec['error'])}"]
        if rec.get("status"):
            return [f"{who} <- {rec.get('tool')}: {rec['status']}"]
        quota = f" (API requests today {rec['quota']})" if rec.get("quota") else ""
        lines = [f"{who} <- {rec.get('tool')}: {rec.get('source')}, {rec.get('total_hits')} hits, "
                 f"{len(rec.get('refs') or [])} returned{quota}"]
        for ref, title in list(zip(rec.get("refs") or [], rec.get("titles") or []))[:MAX_TITLES]:
            lines.append(f"    {ref} {_short(title, 110)}")
        hidden = len(rec.get("refs") or []) - MAX_TITLES
        if hidden > 0:
            lines.append(f"    … and {hidden} more")
        lines += [f"    note: {n}" for n in rec.get("notes") or []]
        return lines

    if ev == "agent_output":
        return _agent_output(who, agent, rec.get("output") or {})
    if ev == "agent_error":
        return [f"{who} ERROR: {_short(rec.get('error'))}"]
    if ev == "warning":
        extra = f" {rec['refs']}" if rec.get("refs") else ""
        return [f"{who} WARNING: {_short(rec.get('message'))}{extra}"]

    if ev == "round_end":
        if rec.get("note"):
            return [f"[workflow] round {rec.get('round')} done: {rec['note']}"]
        nxt = ("the analyst ends the loop" if rec.get("analyst_sufficient")
               else "the analyst asks for another round")
        lines = [f"[workflow] round {rec.get('round')} done: {rec.get('new_candidates')} new "
                 f"candidates, {rec.get('good_articles')} good articles in total -> {nxt}"]
        if rec.get("search_status"):
            lines.append(f"    {rec['search_status']}")
        return lines
    if ev == "selection":
        scores = rec.get("scores") or {}
        picked = ", ".join(f"{r} ({scores.get(r)})" for r in rec.get("refs") or []) or "nothing"
        return [f"[workflow] loop stopped: {rec.get('stop_reason')}. Selected for the reporter: {picked}"]
    if ev == "run_end":
        if rec.get("error"):
            return [f"=== run FAILED: {_short(rec['error'])}"]
        return [f"=== run finished: {rec.get('rounds')} round(s), {rec.get('stop_reason')}. "
                f"Report: {rec.get('report_path')}"]
    return []                       # llm_message, llm_usage...: only in the JSONL file


def _agent_output(who: str, agent: str, out: dict[str, Any]) -> list[str]:
    if agent == "collector":
        lines = [f"{who} topic: {_short(out.get('interpreted_topic'))}",
                 f"    focus terms: {', '.join(out.get('focus_terms') or [])}"]
        if out.get("searching_possible") is False:
            lines.append(f"    searching possible: NO ({_short(out.get('search_problem'))})")
        if out.get("grading_criteria"):
            lines.append(f"    criteria: {'; '.join(out['grading_criteria'])}")
        return lines
    if agent == "analyst":
        assessments = sorted(out.get("assessments") or [],
                             key=lambda a: (-(a.get("score") or 0), str(a.get("article_ref"))))
        lines = [f"{who} scores, best first ({len(assessments)} articles):" if assessments
                 else f"{who} scores: (no new articles)"]
        for a in assessments:
            lines.append(f"    {a.get('article_ref')} {a.get('score'):>2}  "
                         f"{_short(a.get('reason'), MAX_REASON)}")
        lines.append(f"    sufficient={out.get('sufficient')}")
        if out.get("feedback_for_collector"):
            lines.append(f"    feedback: {_short(out['feedback_for_collector'])}")
        return lines
    if agent == "reporter":
        return [f"{who} digest: {_short(out.get('headline'))} ({len(out.get('items') or [])} items)"]
    return [f"{who} output: {_short(json.dumps(out, ensure_ascii=False))}"]


class ConversationLog:
    """Appends readable lines to a file, flushing after every write."""

    def __init__(self, path: Path, latest_link: Path | None = None):
        self.path = path
        self._fh: TextIO = path.open("a", encoding="utf-8")
        if latest_link is not None:
            _point_link(latest_link, path)

    def write(self, lines: list[str]) -> None:
        if not lines:
            return
        stamp = datetime.now().strftime("%H:%M:%S")
        for line in lines:
            indent = " " * 9 if line.startswith("    ") else f"{stamp} "
            self._fh.write(indent + line + "\n")
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()


def _point_link(link: Path, target: Path) -> None:
    """logs/latest.log -> the current run's log, so `tail -F logs/latest.log` always works."""
    try:
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(target.name)
    except OSError:
        pass                        # e.g. no symlink support: the run's own file still works

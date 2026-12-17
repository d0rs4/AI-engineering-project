"""Text helpers for grading.

NewsAPI's free plan gives only a title, a description and a ~200-character
snippet, so there is no long body to pull passages from. The analyst gets all
of that text plus how often each focus term appears in it.
"""

from __future__ import annotations

import re

_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“‘])")


def _term_pattern(term: str) -> re.Pattern[str]:
    # word-boundary prefix match: "share" matches "shares", "shareholder"
    words = [re.escape(w) for w in term.split()]
    return re.compile(r"\b" + r"\s+".join(words), re.IGNORECASE)


def term_hits(text: str, terms: list[str]) -> dict[str, int]:
    return {t: len(_term_pattern(t).findall(text)) for t in terms if t.strip()}


def split_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    for para in re.split(r"\n\s*\n|\n", text):
        para = " ".join(para.split())
        if para:
            sentences.extend(s.strip() for s in _SENTENCE_RE.split(para) if s.strip())
    return sentences

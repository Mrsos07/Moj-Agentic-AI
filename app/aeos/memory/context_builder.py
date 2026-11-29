"""Context Builder: assemble memory into a prompt block under explicit token budgets.

Sections are given in priority order. Each has its own budget; a line repeated in a later section (same
significant words) is dropped, so the higher-priority copy wins. Lines inside a section are ordered by score.
``must_keep`` lines (the owner's explicit instructions) are never dropped — at worst shortened — and what
doesn't fit is reported as a count instead of being silently cut mid-sentence.
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple


def estimate_tokens(text: str) -> int:
    """Conservative estimate (≈3 characters per token for Arabic/English mixes)."""
    return math.ceil(len(text or "") / 3) if text else 0


def default_budget(name: str, fallback: int) -> int:
    try:
        return max(int(os.getenv(f"MEMORY_CONTEXT_TOKENS_{name.upper()}", str(fallback))), 0)
    except ValueError:
        return fallback


@dataclass
class Line:
    text: str
    score: float = 0.0
    must_keep: bool = False


@dataclass
class Section:
    name: str
    title: str
    budget: int
    lines: List[Line] = field(default_factory=list)

    def add(self, text: str, score: float = 0.0, must_keep: bool = False) -> "Section":
        if text and text.strip():
            self.lines.append(Line(text.strip(), score, must_keep))
        return self


_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def _words(text: str) -> Tuple[frozenset, frozenset]:
    """Significant words plus the numbers in the text: lines that differ in a number are different facts."""
    from app.aeos.employee.persona_templates import normalize_topic_words

    return frozenset(normalize_topic_words(text)), frozenset(_NUMBER.findall(text or ""))


def _duplicate(key: Tuple[frozenset, frozenset], seen: List[Tuple[frozenset, frozenset]], threshold: float) -> bool:
    words, numbers = key
    if not words:
        return False
    return any(numbers == n and s and len(words & s) / min(len(words), len(s)) >= threshold for s, n in seen)


def build(sections: Sequence[Section], header: str = "", total_budget: Optional[int] = None,
          dedup_threshold: float = 0.85, max_line_chars: int = 600) -> Tuple[str, Dict[str, Any]]:
    """Return ``(text, report)``; ``report`` has tokens used and lines kept/dropped per section."""
    total = total_budget if total_budget is not None else default_budget("total", 1500)
    used = estimate_tokens(header)
    seen: List[Tuple[frozenset, frozenset]] = []
    parts: List[str] = [header] if header else []
    report: Dict[str, Any] = {"sections": {}, "budget": total}
    for sec in sections:
        kept, dropped, dupes = [], 0, 0
        sec_used = estimate_tokens(sec.title)
        ordered = sorted(enumerate(sec.lines), key=lambda x: (not x[1].must_keep, -x[1].score, x[0]))
        for _, line in ordered:
            words = _words(line.text)
            if _duplicate(words, seen, dedup_threshold):
                dupes += 1
                continue
            text = line.text if len(line.text) <= max_line_chars else line.text[:max_line_chars - 1] + "…"
            cost = estimate_tokens(text) + 1
            fits = sec_used + cost <= sec.budget and used + sec_used + cost <= total
            if not fits and not line.must_keep:
                dropped += 1
                continue
            if not fits:
                room = max(min(sec.budget - sec_used, total - used - sec_used) * 3, 80)
                text = text if len(text) <= room else text[:room - 1] + "…"
                cost = estimate_tokens(text) + 1
            kept.append(text)
            seen.append(words)
            sec_used += cost
        if dropped:
            kept.append(f"(+{dropped} أقل صلة لم تُعرض لضيق مساحة السياق)")
        if kept:
            parts.append("\n".join(([sec.title] if sec.title else []) + kept))
            used += sec_used
        report["sections"][sec.name] = {"tokens": sec_used if kept else 0, "kept": len(kept) - (1 if dropped else 0),
                                        "dropped": dropped, "duplicates": dupes}
    report["tokens"] = used
    return "\n".join(parts), report

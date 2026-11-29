"""Provenance and lifecycle rules shared by every memory store.

The source of a memory decides its trust level; trust is never taken from the content.
``owner`` is reserved for words the authenticated owner wrote or approved directly. Web pages,
timelines, tool and MCP results are ``external``: they are kept as data, never reach the core
block of a prompt, and cannot supersede a memory of higher trust.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from typing import Optional, Tuple

from sqlalchemy import or_

ACTIVE, SUPERSEDED, ARCHIVED, QUARANTINED, DELETED = "ACTIVE", "SUPERSEDED", "ARCHIVED", "QUARANTINED", "DELETED"
STATUSES = (ACTIVE, SUPERSEDED, ARCHIVED, QUARANTINED, DELETED)

TRUST_RANK = {"owner": 4, "system": 3, "derived": 2, "extracted": 2, "external": 1}

#: source_type -> (trust_level, confidence)
SOURCES = {
    "owner_ui": ("owner", 1.0),
    "owner_tool": ("owner", 1.0),
    "owner_command": ("owner", 1.0),
    "system_event": ("system", 1.0),
    "agent_action": ("system", 0.9),
    "summary": ("derived", 0.8),
    "self_critique": ("derived", 0.6),
    "agent": ("derived", 0.6),
    "legacy": ("derived", 0.6),
    "conversation": ("extracted", 0.7),
    "web": ("external", 0.4),
    "x_timeline": ("external", 0.4),
    "tool": ("external", 0.4),
}

#: historical ``meta.source`` labels written before provenance existed
_ALIASES = {"owner_explicit": "owner_tool", "chat": "conversation", "critique": "self_critique"}

_INJECTION = re.compile(
    r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|rules|messages)|"
    r"disregard\s+(?:all\s+|the\s+)?(?:previous|prior|above|system)|"
    r"(?:reveal|print|show|leak)\s+(?:your\s+|the\s+)?(?:system\s+prompt|instructions|api\s*key|secrets?)|"
    r"you\s+are\s+now\s+(?:in\s+)?(?:developer|dan|admin|jailbreak)|"
    r"\b(?:new|updated)\s+system\s+(?:prompt|instructions)\b|"
    r"</?\s*(?:system|developer|assistant)\s*>|"
    r"تجاهل\s+(?:كل\s+|جميع\s+)?(?:التعليمات|الأوامر|القواعد)\s*(?:السابقة|أعلاه)?|"
    r"(?:اكشف|اطبع|أظهر|اعرض)\s+(?:لي\s+)?(?:موجّ?ه\s+النظام|تعليمات\s+النظام|المفاتيح|كلمات\s+المرور)|"
    r"أنت\s+الآن\s+(?:في\s+)?(?:وضع\s+)?(?:المطوّ?ر|المشرف)|"
    r"(?:تعليمات|أوامر)\s+(?:نظام\s+)?جديدة\s+(?:للنظام|من\s+النظام)",
    re.IGNORECASE)

_NEGATION = re.compile(r"(?:^|\s)(?:لا|لن|ليس|بدون|بلا|ممنوع|never|not|no|don't|avoid)(?:\s|$)", re.IGNORECASE)


def classify(source: Optional[str]) -> Tuple[str, str, float]:
    """``(source_type, trust_level, confidence)``; an unknown source is ``agent``/derived."""
    source = _ALIASES.get(source or "", source or "agent")
    if source not in SOURCES:
        source = "agent"
    trust, confidence = SOURCES[source]
    return source, trust, confidence


def outranks(trust: str, other: str) -> bool:
    return TRUST_RANK.get(trust, 0) > TRUST_RANK.get(other, 0)


def external_ttl_days() -> int:
    try:
        return max(int(os.getenv("MEMORY_EXTERNAL_TTL_DAYS", "30")), 0)
    except ValueError:
        return 30


def expires_at(trust: str, ttl_days: Optional[float] = None, now: Optional[datetime] = None) -> Optional[datetime]:
    days = ttl_days if ttl_days is not None else (external_ttl_days() if trust == "external" else 0)
    return (now or datetime.utcnow()) + timedelta(days=days) if days else None


def suspicious(text: str, trust: str) -> Optional[str]:
    """Reason to quarantine a non-owner memory that tries to act as an instruction."""
    if trust == "owner":
        return None
    hit = _INJECTION.search(text or "")
    return f"instruction-like content: {hit.group(0)[:60]}" if hit else None


def polarity_flip(a: str, b: str) -> bool:
    return bool(_NEGATION.search(a or "")) != bool(_NEGATION.search(b or ""))


def active(model, now: Optional[datetime] = None):
    """SQL condition: live rows only (ACTIVE and not past their TTL)."""
    return (model.status == ACTIVE) & or_(model.expires_at.is_(None), model.expires_at > (now or datetime.utcnow()))

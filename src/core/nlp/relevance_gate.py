"""Relevance, Materiality & Event-Type Gate (Step 1.3).

Two layers:
1. Zero-token deterministic classifier (runs immediately across ALL 29K+ rows in news.db).
2. Optional OpenRouter LLM batch refiner (activates automatically when OPENROUTER_API_KEY is set).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.models import NewsEvent, NewsEventTicker, Source

# Priority-ordered catalyst event patterns (first match wins)
EVENT_RULES: list[tuple[str, float, re.Pattern[str]]] = [
    ("earnings", 0.90, re.compile(
        r"\b(q[1-4]|fy\d{2}|quarterly results|net profit|revenue|ebitda|eps|pat\b|margin|guidance|results|dividend|buyback|bonus issue|stock split)\b",
        re.I,
    )),
    ("mna", 0.92, re.compile(
        r"\b(acquir\w+|acquisition|merger|merge|stake|takeover|demerger|jv\b|joint venture|buyout|divest\w+)\b",
        re.I,
    )),
    ("credit_rating", 0.82, re.compile(
        r"\b(credit rating|crisil|icra|care ratings|moody|fitch|s&p|downgrad\w+|upgrad\w+ rating|outlook)\b",
        re.I,
    )),
    ("regulatory", 0.88, re.compile(
        r"\b(sebi|rbi|cci\b|penalty|fine|show cause|order|investigation|probe|ban\b|license|approval|court|nclt|tax demand|gst|ed\b|cbi|cyberattack|data breach)\b",
        re.I,
    )),
    ("contract_capex", 0.80, re.compile(
        r"\b(contract|order win|loa\b|tender|deal|capex|expansion|plant|invests?|investment|partnership|tie-up|launches?|allotment|raises?\s+(?:rs|₹|\$))\b",
        re.I,
    )),
    ("analyst_call", 0.65, re.compile(
        r"\b(target price|brokerage|jefferies|goldman|morgan stanley|clsa|nomura|nuvama|motilal|kotak|hdfc securities|rating|overweight|underweight|accumulate|reduce|initiate|bullish|bearish)\b",
        re.I,
    )),
    ("governance", 0.72, re.compile(
        r"\b(ceo|cfo|md\b|chairman|resigns?|appoint\w+|board meeting|promoter|pledge|insider|trading window|agm|egm|inter-se transfer|shareholding|block deal|bulk deal)\b",
        re.I,
    )),
    ("macro", 0.50, re.compile(
        r"\b(repo rate|inflation|cpi|gdp|fed\b|fomc|tariff|interest rate|liquidity|budget|rupee|crude|oil price)\b",
        re.I,
    )),
]

# Obvious low-signal roundup / noise patterns
NOISE_WRAP_RE = re.compile(
    r"(stock market live|sensex today|nifty today|stocks to buy today|stocks to watch|"
    r"top \d+ (?:stocks|picks|trading ideas)|gainers and losers|closing bell|opening bell|"
    r"market wrap|sensex (?:sinks|falls|jumps|rises|surges|ends)|nifty (?:drops|slips|rises|ends)|"
    r"how to stand out in|career advice|interview tips|quiz|horoscope)",
    re.I,
)

LISTICLE_RE = re.compile(r"\bstocks in news\b|\bbuzzing stocks\b|\btrade setup\b", re.I)


@dataclass
class GateResult:
    is_relevant: bool
    relevance_score: float
    materiality: float
    event_type: str


def classify_deterministic(
    title: str,
    snippet: str | None,
    source_type: str,
    is_primary_entity: bool,
    match_method: str,
    ticker_count_in_article: int,
) -> GateResult:
    """Zero-token deterministic classifier tuned for financial event studies."""
    t = (title or "").strip()
    txt = f"{t} {snippet or ''}"

    # Official exchange filings & regulators are inherently relevant!
    if source_type in ("official_filing", "regulator") and match_method == "scrip_code":
        ev_type = "filing_general"
        mat = 0.72
        for name, m_score, pat in EVENT_RULES:
            if pat.search(txt):
                ev_type = name
                mat = m_score
                break
        return GateResult(is_relevant=True, relevance_score=0.98, materiality=mat, event_type=ev_type)

    # Reject obvious unrelated Hacker News / general wrap noise
    if NOISE_WRAP_RE.search(t):
        return GateResult(is_relevant=False, relevance_score=0.18, materiality=0.15, event_type="market_wrap_noise")

    if LISTICLE_RE.search(t) and ticker_count_in_article >= 3:
        return GateResult(is_relevant=False, relevance_score=0.35, materiality=0.25, event_type="listicle")

    # Classify catalyst type from title first, then snippet
    ev_type = "general_news"
    mat = 0.45
    for name, m_score, pat in EVENT_RULES:
        if pat.search(t):
            ev_type = name
            mat = m_score
            break
    else:
        for name, m_score, pat in EVENT_RULES:
            if snippet and pat.search(snippet):
                ev_type = name
                mat = m_score * 0.82
                break

    # Relevance drops if only matched in snippet or buried among many stocks
    rel = 0.88 if is_primary_entity else 0.58
    if ticker_count_in_article >= 4:
        rel -= 0.20
    if source_type == "social_tech" and not is_primary_entity:
        rel -= 0.35
    if ev_type == "general_news" and not is_primary_entity:
        rel -= 0.15

    rel = max(0.05, min(1.0, round(rel, 3)))
    mat = max(0.05, min(1.0, round(mat, 3)))
    return GateResult(is_relevant=(rel >= 0.45), relevance_score=rel, materiality=mat, event_type=ev_type)


def run_deterministic_gate(nsession: Session, only_unchecked: bool = False) -> dict[str, int]:
    """Score news_event_tickers rows in news.db using zero LLM tokens."""
    # Count tickers per event_id once
    evt_counts: dict[str, int] = {}
    for ev_id, _t in nsession.execute(select(NewsEventTicker.event_id, NewsEventTicker.id)).all():
        evt_counts[ev_id] = evt_counts.get(ev_id, 0) + 1

    stmt = (
        select(NewsEventTicker, NewsEvent, Source.source_type)
        .join(NewsEvent, NewsEvent.event_id == NewsEventTicker.event_id)
        .join(Source, Source.source_id == NewsEvent.source_id)
    )
    if only_unchecked:
        stmt = stmt.where(NewsEventTicker.is_relevant.is_(None))

    rows = nsession.execute(stmt).all()
    stats = {"total": 0, "relevant": 0, "filtered_noise": 0}
    for link, evt, src_type in rows:
        res = classify_deterministic(
            title=evt.title,
            snippet=evt.snippet,
            source_type=src_type,
            is_primary_entity=bool(link.is_primary),
            match_method=link.match_method,
            ticker_count_in_article=evt_counts.get(evt.event_id, 1),
        )
        link.is_relevant = res.is_relevant
        link.relevance_score = res.relevance_score
        link.materiality = res.materiality
        link.event_type = res.event_type
        stats["total"] += 1
        if res.is_relevant:
            stats["relevant"] += 1
        else:
            stats["filtered_noise"] += 1

    nsession.flush()
    return stats


def run_openrouter_batch_gate(
    nsession: Session,
    max_items: int = 100,
    batch_size: int = 15,
    model: str | None = None,
) -> dict[str, int]:
    """Optional LLM refinement via OpenRouter (activates ONLY when OPENROUTER_API_KEY is set)."""
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        return {"skipped": 1, "checked": 0}

    chosen_model = model or os.environ.get("OPENROUTER_MODEL", "google/gemini-2.0-flash-lite-001")
    rows = nsession.execute(
        select(NewsEventTicker, NewsEvent)
        .join(NewsEvent, NewsEvent.event_id == NewsEventTicker.event_id)
        .where(
            NewsEventTicker.ai_checked.is_(False),
            NewsEvent.timestamp_precision == "exact",
        )
        .order_by(NewsEvent.published_at_utc.desc())
        .limit(max_items)
    ).all()

    checked = 0
    with httpx.Client(timeout=40.0) as client:
        for i in range(0, len(rows), batch_size):
            batch = rows[i : i + batch_size]
            payload_lines = [
                {"id": idx, "ticker": lnk.ticker, "title": evt.title[:200]}
                for idx, (lnk, evt) in enumerate(batch)
            ]
            prompt = (
                "Classify whether each financial headline is materially relevant to the given stock ticker.\n"
                "Return ONLY a JSON array with objects: "
                '{"id": int, "is_relevant": bool, "materiality": float(0-1), '
                '"event_type": "earnings|mna|regulatory|credit_rating|contract_capex|analyst_call|governance|macro|listicle|noise"}.\n'
                f"Items:\n{json.dumps(payload_lines)}"
            )
            resp = client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": chosen_model, "messages": [{"role": "user", "content": prompt}], "temperature": 0},
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"].strip()
            # Strip optional markdown fences
            content = re.sub(r"^```(?:json)?|```$", "", content, flags=re.M).strip()
            parsed = json.loads(content)
            for item in parsed:
                idx = int(item["id"])
                if 0 <= idx < len(batch):
                    lnk, _evt = batch[idx]
                    lnk.is_relevant = bool(item.get("is_relevant", lnk.is_relevant))
                    lnk.materiality = float(item.get("materiality", lnk.materiality or 0.5))
                    lnk.event_type = str(item.get("event_type", lnk.event_type or "general_news"))[:48]
                    lnk.ai_checked = True
                    lnk.ai_model = chosen_model[:64]
                    checked += 1
    nsession.flush()
    return {"skipped": 0, "checked": checked}

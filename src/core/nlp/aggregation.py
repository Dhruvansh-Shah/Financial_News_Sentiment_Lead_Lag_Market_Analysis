"""Time-decayed, buzz-weighted, channel-separated sentiment aggregation.

Strictly avoids:
- Flat unweighted averages (always applies exponential time decay).
- Hardcoded multi-model blends (aggregates one specified model at a time, or
  accepts explicit caller-supplied weights).
- Lookahead leakage (excludes events published after ``as_of_utc`` by default).
- Channel conflation (keeps Tier A filings, Tier B media, Tier C social, and
  Tier D historical datasets strictly separated).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.models import NewsEvent, NewsEventTicker, NewsSentiment, Source

# Canonical channel mapping by source trust_tier
TIER_TO_CHANNEL: dict[str, str] = {
    "A": "filing_sentiment",
    "B": "media_sentiment",
    "C": "social_sentiment",
    "D": "historical_sentiment",
}

CHANNEL_TO_TIER: dict[str, str] = {v: k for k, v in TIER_TO_CHANNEL.items()}

VALID_LABELS = frozenset({"positive", "negative", "neutral"})


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_finite(val: float | int | None) -> bool:
    if val is None:
        return False
    try:
        return math.isfinite(float(val))
    except (TypeError, ValueError):
        return False


def _sanitize_score(score: float | None) -> float | None:
    if not _is_finite(score):
        return None
    return max(-1.0, min(1.0, float(score)))  # type: ignore[arg-type]


def exponential_decay_weight(
    age_hours: float,
    half_life_hours: float,
) -> float:
    """Compute exponential time-decay weight ``0.5 ** (age_hours / half_life_hours)``.

    Args:
        age_hours: Non-negative event age in hours relative to ``as_of_utc``.
        half_life_hours: Strictly positive half-life in hours.

    Returns:
        Weight in ``(0.0, 1.0]`` (returns 0.0 if age_hours is negative or non-finite).
    """
    if not _is_finite(half_life_hours) or half_life_hours <= 0.0:
        raise ValueError(f"half_life_hours must be finite and > 0, got {half_life_hours!r}")
    if not _is_finite(age_hours) or age_hours < 0.0:
        return 0.0
    exponent = -math.log(2.0) * float(age_hours) / float(half_life_hours)
    if exponent < -700.0:
        return 0.0
    return math.exp(exponent)


def buzz_weight(
    coverage_count: int | float | None,
    mode: str = "log1p",
) -> float:
    """Compute sublinear buzz weight from cluster ``coverage_count``.

    Keeps syndicated duplicates from dominating official single-source filings
    while still rewarding genuinely wide-coverage stories.

    - ``coverage_count <= 1`` -> ``1.0``
    - ``mode="log1p"`` -> ``1.0 + ln(1 + (coverage_count - 1))`` = ``1.0 + ln(coverage_count)``
    - ``mode="sqrt"`` -> ``sqrt(coverage_count)``
    - ``mode="none"`` -> ``1.0``
    """
    if mode == "none":
        return 1.0
    if not _is_finite(coverage_count) or coverage_count is None:
        return 1.0
    c = max(1.0, float(coverage_count))
    if mode == "log1p":
        return 1.0 + math.log(c)
    if mode == "sqrt":
        return math.sqrt(c)
    raise ValueError(f"Unknown buzz_mode {mode!r}; expected 'log1p', 'sqrt', or 'none'")


@dataclass(frozen=True)
class SentimentObservation:
    """Single scored event observation fed into channel-separated aggregation."""

    event_id: str
    published_at_utc: datetime
    score: float
    label: str
    trust_tier: str  # "A", "B", "C", or "D"
    coverage_count: int = 1
    confidence: float | None = None
    materiality: float | None = None
    timestamp_precision: str = "exact"
    model_name: str | None = None


@dataclass
class ChannelSentiment:
    """Aggregated exponentially decayed sentiment for a single trust-tier channel."""

    channel: str
    trust_tier: str
    score: float | None
    event_count: int
    effective_weight: float
    weighted_buzz: float
    pos_count: int
    neg_count: int
    neu_count: int
    avg_age_hours: float | None
    latest_event_utc: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "channel": self.channel,
            "trust_tier": self.trust_tier,
            "score": round(self.score, 6) if self.score is not None and math.isfinite(self.score) else None,
            "event_count": self.event_count,
            "effective_weight": round(self.effective_weight, 6) if math.isfinite(self.effective_weight) else 0.0,
            "weighted_buzz": round(self.weighted_buzz, 6) if math.isfinite(self.weighted_buzz) else 0.0,
            "pos_count": self.pos_count,
            "neg_count": self.neg_count,
            "neu_count": self.neu_count,
            "avg_age_hours": round(self.avg_age_hours, 3) if self.avg_age_hours is not None and math.isfinite(self.avg_age_hours) else None,
            "latest_event_utc": self.latest_event_utc,
        }


@dataclass
class AggregatedSentiment:
    """Channel-separated, time-decayed sentiment snapshot as of ``as_of_utc``."""

    as_of_utc: str
    half_life_hours: float
    buzz_mode: str
    model_name: str | None
    filing_sentiment: ChannelSentiment
    media_sentiment: ChannelSentiment
    social_sentiment: ChannelSentiment
    historical_sentiment: ChannelSentiment
    total_events_used: int
    channel_weights: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "as_of_utc": self.as_of_utc,
            "half_life_hours": self.half_life_hours,
            "half_life_days": round(self.half_life_hours / 24.0, 4),
            "buzz_mode": self.buzz_mode,
            "model_name": self.model_name,
            "total_events_used": self.total_events_used,
            "filing_sentiment": self.filing_sentiment.to_dict(),
            "media_sentiment": self.media_sentiment.to_dict(),
            "social_sentiment": self.social_sentiment.to_dict(),
            "historical_sentiment": self.historical_sentiment.to_dict(),
        }

    def weighted_composite(
        self,
        channel_weights: Mapping[str, float],
    ) -> float | None:
        """Optionally combine channels using EXPLICIT caller-supplied weights.

        No default/hardcoded blend weights exist. Missing channels are
        renormalized out across remaining active channels.
        """
        if not channel_weights:
            raise ValueError("channel_weights must be explicitly supplied and non-empty")
        channel_map = {
            "filing_sentiment": self.filing_sentiment,
            "media_sentiment": self.media_sentiment,
            "social_sentiment": self.social_sentiment,
            "historical_sentiment": self.historical_sentiment,
            "A": self.filing_sentiment,
            "B": self.media_sentiment,
            "C": self.social_sentiment,
            "D": self.historical_sentiment,
        }
        num = 0.0
        den = 0.0
        for key, raw_w in channel_weights.items():
            if not _is_finite(raw_w) or float(raw_w) <= 0.0:
                continue
            ch = channel_map.get(key)
            if ch is None or ch.score is None or not _is_finite(ch.score):
                continue
            w = float(raw_w)
            num += w * ch.score
            den += w
        if den <= 0.0:
            return None
        return max(-1.0, min(1.0, num / den))


def _resolve_half_life_hours(
    half_life_hours: float | None = None,
    half_life_days: float | None = None,
    default_hours: float = 72.0,
) -> float:
    if half_life_hours is not None and half_life_days is not None:
        raise ValueError("Specify either half_life_hours or half_life_days, not both")
    if half_life_days is not None:
        val = float(half_life_days) * 24.0
    elif half_life_hours is not None:
        val = float(half_life_hours)
    else:
        val = float(default_hours)
    if not _is_finite(val) or val <= 0.0:
        raise ValueError(f"Half-life must be finite and positive, got {val!r}")
    return val


def _aggregate_channel(
    obs_list: Sequence[SentimentObservation],
    *,
    channel: str,
    trust_tier: str,
    as_of: datetime,
    half_life_hours: float,
    buzz_mode: str,
    use_materiality: bool,
    use_confidence: bool,
    max_age_hours: float | None,
    exclude_future: bool,
) -> ChannelSentiment:
    w_sum = 0.0
    ws_sum = 0.0
    buzz_sum = 0.0
    age_w_sum = 0.0
    pos = neg = neu = 0
    used = 0
    latest_dt: datetime | None = None

    for obs in obs_list:
        score = _sanitize_score(obs.score)
        if score is None:
            continue

        pub_dt = _ensure_utc(obs.published_at_utc)
        age_hours = (as_of - pub_dt).total_seconds() / 3600.0
        if exclude_future and age_hours < 0.0:
            continue
        if age_hours < 0.0:
            age_hours = 0.0
        if max_age_hours is not None and age_hours > max_age_hours:
            continue

        tw = exponential_decay_weight(age_hours, half_life_hours)
        if tw <= 0.0:
            continue

        bw = buzz_weight(obs.coverage_count, mode=buzz_mode)
        w = tw * bw

        if use_materiality and _is_finite(obs.materiality) and obs.materiality is not None:
            mat = max(0.05, min(1.0, float(obs.materiality)))
            w *= mat

        if use_confidence and _is_finite(obs.confidence) and obs.confidence is not None:
            conf = max(0.05, min(1.0, float(obs.confidence)))
            w *= conf

        if w <= 0.0 or not math.isfinite(w):
            continue

        w_sum += w
        ws_sum += w * score
        buzz_sum += tw * bw
        age_w_sum += w * age_hours
        used += 1

        lbl = (obs.label or "").strip().lower()
        if lbl == "positive":
            pos += 1
        elif lbl == "negative":
            neg += 1
        else:
            neu += 1

        if latest_dt is None or pub_dt > latest_dt:
            latest_dt = pub_dt

    if used == 0 or w_sum <= 0.0:
        return ChannelSentiment(
            channel=channel,
            trust_tier=trust_tier,
            score=None,
            event_count=0,
            effective_weight=0.0,
            weighted_buzz=0.0,
            pos_count=0,
            neg_count=0,
            neu_count=0,
            avg_age_hours=None,
            latest_event_utc=None,
        )

    agg_score = max(-1.0, min(1.0, ws_sum / w_sum))
    return ChannelSentiment(
        channel=channel,
        trust_tier=trust_tier,
        score=agg_score if math.isfinite(agg_score) else None,
        event_count=used,
        effective_weight=w_sum,
        weighted_buzz=buzz_sum,
        pos_count=pos,
        neg_count=neg,
        neu_count=neu,
        avg_age_hours=(age_w_sum / w_sum) if w_sum > 0.0 else None,
        latest_event_utc=latest_dt.isoformat() if latest_dt is not None else None,
    )


def aggregate_events(
    observations: Iterable[SentimentObservation],
    *,
    as_of_utc: datetime,
    half_life_hours: float | None = None,
    half_life_days: float | None = None,
    buzz_mode: str = "log1p",
    use_materiality: bool = True,
    use_confidence: bool = False,
    max_age_hours: float | None = None,
    exclude_future: bool = True,
    exclude_date_only: bool = False,
    model_name: str | None = None,
) -> AggregatedSentiment:
    """Aggregate scored events into separate Tier A/B/C/D exponentially decayed channels.

    By default ``half_life_hours=72.0`` (3 days), ``buzz_mode="log1p"``,
    ``exclude_future=True`` (zero lookahead).
    """
    as_of = _ensure_utc(as_of_utc)
    hl_hours = _resolve_half_life_hours(half_life_hours, half_life_days)

    buckets: dict[str, list[SentimentObservation]] = {"A": [], "B": [], "C": [], "D": []}
    for obs in observations:
        if model_name is not None and obs.model_name is not None and obs.model_name != model_name:
            continue
        if exclude_date_only and obs.timestamp_precision == "date_only":
            continue
        tier = (obs.trust_tier or "").strip().upper()
        if tier not in buckets:
            continue
        buckets[tier].append(obs)

    kwargs = dict(
        as_of=as_of,
        half_life_hours=hl_hours,
        buzz_mode=buzz_mode,
        use_materiality=use_materiality,
        use_confidence=use_confidence,
        max_age_hours=max_age_hours,
        exclude_future=exclude_future,
    )

    filing = _aggregate_channel(buckets["A"], channel="filing_sentiment", trust_tier="A", **kwargs)
    media = _aggregate_channel(buckets["B"], channel="media_sentiment", trust_tier="B", **kwargs)
    social = _aggregate_channel(buckets["C"], channel="social_sentiment", trust_tier="C", **kwargs)
    historical = _aggregate_channel(buckets["D"], channel="historical_sentiment", trust_tier="D", **kwargs)

    return AggregatedSentiment(
        as_of_utc=as_of.isoformat(),
        half_life_hours=hl_hours,
        buzz_mode=buzz_mode,
        model_name=model_name,
        filing_sentiment=filing,
        media_sentiment=media,
        social_sentiment=social,
        historical_sentiment=historical,
        total_events_used=filing.event_count + media.event_count + social.event_count + historical.event_count,
    )


def load_ticker_observations(
    nsession: Session,
    ticker: str,
    model_name: str,
    *,
    model_version: str | None = None,
    as_of_utc: datetime | None = None,
    lookback_days: int | None = None,
    relevant_only: bool = True,
    exclude_duplicates: bool = True,
    exclude_date_only: bool = False,
) -> list[SentimentObservation]:
    """Query ``news.db`` for a ticker's scored events for a single model."""
    stmt = (
        select(
            NewsEvent.event_id,
            NewsEvent.published_at_utc,
            NewsEvent.coverage_count,
            NewsEvent.timestamp_precision,
            Source.trust_tier,
            NewsEventTicker.materiality,
            NewsSentiment.score,
            NewsSentiment.label,
            NewsSentiment.confidence,
            NewsSentiment.model_name,
        )
        .join(NewsEventTicker, NewsEventTicker.event_id == NewsEvent.event_id)
        .join(Source, Source.source_id == NewsEvent.source_id)
        .join(NewsSentiment, NewsSentiment.event_id == NewsEvent.event_id)
        .where(
            NewsEventTicker.ticker == ticker,
            NewsSentiment.model_name == model_name,
        )
    )
    if model_version is not None:
        stmt = stmt.where(NewsSentiment.model_version == model_version)
    if relevant_only:
        stmt = stmt.where(NewsEventTicker.is_relevant.is_(True))
    if exclude_duplicates:
        stmt = stmt.where(NewsEvent.is_duplicate.is_(False))
    if exclude_date_only:
        stmt = stmt.where(NewsEvent.timestamp_precision == "exact")
    if as_of_utc is not None:
        as_of = _ensure_utc(as_of_utc)
        stmt = stmt.where(NewsEvent.published_at_utc <= as_of)
        if lookback_days is not None and lookback_days > 0:
            from datetime import timedelta

            stmt = stmt.where(NewsEvent.published_at_utc >= as_of - timedelta(days=lookback_days))

    rows = nsession.execute(stmt).all()
    seen: set[str] = set()
    observations: list[SentimentObservation] = []
    for r in rows:
        event_id = r[0]
        if event_id in seen:
            continue
        seen.add(event_id)
        observations.append(
            SentimentObservation(
                event_id=event_id,
                published_at_utc=_ensure_utc(r[1]),
                coverage_count=int(r[2] or 1),
                timestamp_precision=str(r[3] or "exact"),
                trust_tier=str(r[4] or "B"),
                materiality=float(r[5]) if _is_finite(r[5]) else None,
                score=float(r[6]),
                label=str(r[7] or "neutral"),
                confidence=float(r[8]) if _is_finite(r[8]) else None,
                model_name=str(r[9]),
            )
        )
    return observations


def aggregate_ticker_channels(
    nsession: Session,
    ticker: str,
    model_name: str,
    *,
    as_of_utc: datetime | None = None,
    model_version: str | None = None,
    half_life_hours: float | None = None,
    half_life_days: float | None = None,
    buzz_mode: str = "log1p",
    use_materiality: bool = True,
    use_confidence: bool = False,
    lookback_days: int | None = 90,
    exclude_date_only: bool = False,
) -> AggregatedSentiment:
    """Convenience DB wrapper returning channel-separated decayed sentiment for a ticker."""
    as_of = _ensure_utc(as_of_utc) if as_of_utc is not None else datetime.now(timezone.utc)
    obs = load_ticker_observations(
        nsession,
        ticker=ticker,
        model_name=model_name,
        model_version=model_version,
        as_of_utc=as_of,
        lookback_days=lookback_days,
        exclude_date_only=exclude_date_only,
    )
    return aggregate_events(
        obs,
        as_of_utc=as_of,
        half_life_hours=half_life_hours,
        half_life_days=half_life_days,
        buzz_mode=buzz_mode,
        use_materiality=use_materiality,
        use_confidence=use_confidence,
        exclude_future=True,
        exclude_date_only=exclude_date_only,
        model_name=model_name,
    )

"""SQLAlchemy 2.0 ORM schemas split cleanly into TWO databases:

1. NewsBase  -> data/news.db   (or Postgres `news_db`):
   sources, news_events, news_event_tickers, news_sentiment, ingestion_runs, ingestion_dlq
2. MarketBase -> data/market.db (or Postgres `market_db`):
   securities, price_bars, attention_metrics
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class NewsBase(DeclarativeBase):
    """Dedicated database for all news, filings, social posts, sentiment & ingestion audit."""


class MarketBase(DeclarativeBase):
    """Dedicated database for security master, OHLCV price bars, and attention metrics."""


# ==============================================================================
# MARKET DATABASE (market.db)
# ==============================================================================

class Security(MarketBase):
    """Global Security Master keyed by ISIN (works across NSE/BSE/NYSE/NASDAQ)."""

    __tablename__ = "securities"

    isin: Mapped[str] = mapped_column(String(20), primary_key=True)
    market_code: Mapped[str] = mapped_column(String(10), index=True)
    primary_ticker: Mapped[str] = mapped_column(String(32), index=True, unique=True)
    exchange: Mapped[str] = mapped_column(String(16))
    nse_symbol: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    bse_scrip_code: Mapped[str | None] = mapped_column(String(16), index=True, nullable=True)
    company_name: Mapped[str] = mapped_column(String(256))
    sector: Mapped[str | None] = mapped_column(String(128), nullable=True)
    industry: Mapped[str | None] = mapped_column(String(128), nullable=True)
    benchmark_ticker: Mapped[str | None] = mapped_column(String(32), nullable=True)
    wiki_title: Mapped[str | None] = mapped_column(String(256), nullable=True)
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list)
    exclude_terms: Mapped[list[str]] = mapped_column(JSON, default=list)
    tier: Mapped[int] = mapped_column(Integer, default=1, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PriceBar(MarketBase):
    """OHLCV + optional NSE delivery percentage time-series."""

    __tablename__ = "price_bars"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    isin: Mapped[str] = mapped_column(ForeignKey("securities.isin"), index=True)
    ticker: Mapped[str] = mapped_column(String(32), index=True)
    market_code: Mapped[str] = mapped_column(String(10), index=True)
    timeframe: Mapped[str] = mapped_column(String(12))  # 1d, 1h, 15m, 5m
    bar_time_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    session_date: Mapped[str] = mapped_column(String(10), index=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    adj_close: Mapped[float | None] = mapped_column(Float, nullable=True)
    volume: Mapped[float | None] = mapped_column(Float, nullable=True)
    delivery_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_id: Mapped[str] = mapped_column(String(64), default="yfinance")

    __table_args__ = (
        UniqueConstraint("isin", "timeframe", "bar_time_utc", name="uq_price_bar"),
        Index("ix_price_bars_ticker_tf_date", "ticker", "timeframe", "session_date"),
    )


class AttentionMetric(MarketBase):
    """Non-headline retail/tech attention proxies (Wikipedia pageviews, HN hits, Trends)."""

    __tablename__ = "attention_metrics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    isin: Mapped[str] = mapped_column(ForeignKey("securities.isin"), index=True)
    ticker: Mapped[str] = mapped_column(String(32), index=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)  # logical ref to news.db sources
    metric_name: Mapped[str] = mapped_column(String(64))
    metric_date: Mapped[str] = mapped_column(String(10), index=True)
    observed_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    value: Mapped[float] = mapped_column(Float)
    raw_payload: Mapped[dict] = mapped_column(JSON, default=dict)

    __table_args__ = (
        UniqueConstraint("isin", "source_id", "metric_name", "metric_date", name="uq_attention_metric"),
    )


# ==============================================================================
# NEWS DATABASE (news.db)
# ==============================================================================

class Source(NewsBase):
    """Registry of every news, filing, regulatory, social, attention & dataset source."""

    __tablename__ = "sources"

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_name: Mapped[str] = mapped_column(String(256))
    source_type: Mapped[str] = mapped_column(String(48), index=True)
    trust_tier: Mapped[str] = mapped_column(String(8), index=True)  # A, B, C, D
    speed_class: Mapped[str] = mapped_column(String(24), default="realtime")
    market_scope: Mapped[str] = mapped_column(String(24), index=True)
    base_reliability: Mapped[float] = mapped_column(Float, default=0.75)
    fetch_mode: Mapped[str] = mapped_column(String(32))
    requires_key: Mapped[bool] = mapped_column(Boolean, default=False)
    env_key_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_fetch_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    total_ingested: Mapped[int] = mapped_column(Integer, default=0)
    total_errors: Mapped[int] = mapped_column(Integer, default=0)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)


class NewsEvent(NewsBase):
    """Canonical news/filing/social event — one row per unique article URL."""

    __tablename__ = "news_events"

    event_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.source_id"), index=True)
    publisher_name: Mapped[str] = mapped_column(String(160), index=True)
    published_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ingested_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    market_code: Mapped[str] = mapped_column(String(10), index=True)
    session_date: Mapped[str] = mapped_column(String(10), index=True)
    session_bucket: Mapped[str] = mapped_column(String(24), index=True)
    timestamp_precision: Mapped[str] = mapped_column(String(16), default="exact")
    title: Mapped[str] = mapped_column(Text)
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    canonical_url: Mapped[str] = mapped_column(Text)
    url_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    language: Mapped[str] = mapped_column(String(16), default="en")
    cluster_id: Mapped[str] = mapped_column(String(32), index=True)
    is_duplicate: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    coverage_count: Mapped[int] = mapped_column(Integer, default=1)
    source_event_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    raw_payload: Mapped[dict] = mapped_column(JSON, default=dict)

    ticker_links: Mapped[list["NewsEventTicker"]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )
    sentiments: Mapped[list["NewsSentiment"]] = relationship(
        back_populates="event", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_news_events_market_session", "market_code", "session_date"),
        Index("ix_news_events_source_pub", "source_id", "published_at_utc"),
    )


class NewsEventTicker(NewsBase):
    """Many-to-many link between a NewsEvent and every matched Security (ISIN)."""

    __tablename__ = "news_event_tickers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("news_events.event_id", ondelete="CASCADE"), index=True)
    isin: Mapped[str] = mapped_column(String(20), index=True)  # logical ref to market.db securities.isin
    ticker: Mapped[str] = mapped_column(String(32), index=True)
    match_method: Mapped[str] = mapped_column(String(32))
    match_term: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=True)
    is_relevant: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    relevance_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    materiality: Mapped[float | None] = mapped_column(Float, nullable=True)
    event_type: Mapped[str | None] = mapped_column(String(48), nullable=True)
    ai_checked: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_model: Mapped[str | None] = mapped_column(String(64), nullable=True)

    event: Mapped["NewsEvent"] = relationship(back_populates="ticker_links")

    __table_args__ = (
        UniqueConstraint("event_id", "isin", name="uq_news_event_ticker"),
    )


class NewsSentiment(NewsBase):
    """Model-versioned sentiment scores — never overwrites previous model runs."""

    __tablename__ = "news_sentiment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("news_events.event_id", ondelete="CASCADE"), index=True)
    model_name: Mapped[str] = mapped_column(String(64))
    model_version: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(16))
    score: Mapped[float] = mapped_column(Float)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    scored_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    event: Mapped["NewsEvent"] = relationship(back_populates="sentiments")

    __table_args__ = (
        UniqueConstraint("event_id", "model_name", "model_version", name="uq_event_sentiment_model"),
    )


class IngestionRun(NewsBase):
    """Operational telemetry for every ingestion run."""

    __tablename__ = "ingestion_runs"

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    market_code: Mapped[str] = mapped_column(String(10), index=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    started_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="running")
    fetched_count: Mapped[int] = mapped_column(Integer, default=0)
    inserted_count: Mapped[int] = mapped_column(Integer, default=0)
    dup_count: Mapped[int] = mapped_column(Integer, default=0)
    linked_count: Mapped[int] = mapped_column(Integer, default=0)
    dlq_count: Mapped[int] = mapped_column(Integer, default=0)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)


class IngestionDLQ(NewsBase):
    """Dead-letter / quarantine queue for malformed or unparseable records."""

    __tablename__ = "ingestion_dlq"

    dlq_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    failed_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    error_type: Mapped[str] = mapped_column(String(64))
    error_message: Mapped[str] = mapped_column(Text)
    raw_snippet: Mapped[str | None] = mapped_column(Text, nullable=True)

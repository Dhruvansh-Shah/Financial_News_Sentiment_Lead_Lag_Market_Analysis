"""Canonical Pydantic DTOs shared across ALL Market Packs and adapters."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


TimestampPrecision = Literal["exact", "date_only"]
SessionBucket = Literal["pre_market", "intraday", "after_hours", "weekend", "date_only"]


class RawNewsItem(BaseModel):
    """Normalized record emitted by every News/Filing/Social/Dataset adapter."""

    source_id: str
    publisher_name: str
    title: str
    canonical_url: str
    published_at_utc: datetime
    snippet: str | None = None
    language: str = "en"
    timestamp_precision: TimestampPrecision = "exact"
    source_event_id: str | None = None
    hinted_isins: list[str] = Field(default_factory=list)
    hinted_tickers: list[str] = Field(default_factory=list)
    match_method: str | None = None
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class RawPriceBar(BaseModel):
    """Normalized OHLCV bar emitted by any Price adapter."""

    isin: str
    ticker: str
    market_code: str
    timeframe: str
    bar_time_utc: datetime
    session_date: str
    open: float
    high: float
    low: float
    close: float
    adj_close: float | None = None
    volume: float | None = None
    delivery_pct: float | None = None
    source_id: str = "yfinance"


class RawAttentionPoint(BaseModel):
    """Normalized daily attention metric (Wikipedia pageviews, HN hits, etc.)."""

    isin: str
    ticker: str
    source_id: str
    metric_name: str
    metric_date: str
    value: float
    raw_payload: dict[str, Any] = Field(default_factory=dict)

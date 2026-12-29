"""Pydantic v2 response schemas for the Lead-Lag India (NSE/BSE) FastAPI backend.

All numeric fields are finite floats/ints or None (ZERO NaN / Infinity).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ClassificationType = Literal["follows_news", "priced_in", "overnight_gap", "mixed"]
StatusType = Literal["ready", "warming_up"]
HealthStatusType = Literal["ok", "degraded"]
SentimentLabelType = Literal["positive", "negative", "neutral"]


# ==============================================================================
# HEALTH
# ==============================================================================

class SentimentModelCount(BaseModel):
    model_name: str
    model_version: str
    count: int


class NewsDbCounts(BaseModel):
    sources: int = 0
    news_events: int = 0
    news_events_exact: int = 0
    news_events_date_only: int = 0
    news_event_tickers: int = 0
    news_sentiment: int = 0
    ingestion_runs: int = 0
    ingestion_dlq: int = 0


class NewsDbHealth(BaseModel):
    ok: bool
    path: str
    error: str | None = None
    counts: NewsDbCounts = Field(default_factory=NewsDbCounts)
    sentiment_models: list[SentimentModelCount] = Field(default_factory=list)


class MarketDbCounts(BaseModel):
    securities: int = 0
    securities_nifty50: int = 0
    price_bars_1d: int = 0
    price_bars_1h: int = 0
    delivery_pct_rows: int = 0
    attention_metrics: int = 0


class MarketDbHealth(BaseModel):
    ok: bool
    path: str
    error: str | None = None
    counts: MarketDbCounts = Field(default_factory=MarketDbCounts)


class DatabasesHealth(BaseModel):
    news_db: NewsDbHealth
    market_db: MarketDbHealth


class AnalyticsFilesStatus(BaseModel):
    proof_overview: bool = False
    model_weights: bool = False
    publishers: bool = False


class AnalyticsHealth(BaseModel):
    dir: str
    ready: bool = False
    files: AnalyticsFilesStatus = Field(default_factory=AnalyticsFilesStatus)
    ticker_files_count: int = 0


class StaleFeedWarning(BaseModel):
    source_id: str
    source_name: str
    trust_tier: str
    source_type: str | None = None
    last_status: str | None = None
    last_fetch_utc: str | None = None
    hours_since_fetch: float | None = None
    total_ingested: int = 0
    total_errors: int = 0
    reason: str


class HealthResponse(BaseModel):
    status: HealthStatusType
    generated_at_utc: str
    databases: DatabasesHealth
    analytics: AnalyticsHealth
    last_fetch_utc: str | None = None
    stale_feeds: list[StaleFeedWarning] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


# ==============================================================================
# SHARED ANALYTICS MODELS
# ==============================================================================

class CarPoint(BaseModel):
    day: int
    mean: float | None = None
    se: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    n: int = 0


class IntradayCarPoint(BaseModel):
    hour: int
    mean: float | None = None
    se: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    n: int = 0


class CarEventCounts(BaseModel):
    positive: int = 0
    negative: int = 0
    neutral: int = 0
    total: int = 0


class DailyCarSeries(BaseModel):
    precision: str = "all"
    window_days: list[int] = Field(default_factory=lambda: list(range(-5, 6)))
    positive: list[CarPoint] = Field(default_factory=list)
    negative: list[CarPoint] = Field(default_factory=list)
    neutral: list[CarPoint] = Field(default_factory=list)
    event_counts: CarEventCounts = Field(default_factory=CarEventCounts)


class IntradayCarSeries(BaseModel):
    window_hours: list[int] = Field(default_factory=lambda: list(range(-6, 13)))
    positive: list[IntradayCarPoint] = Field(default_factory=list)
    negative: list[IntradayCarPoint] = Field(default_factory=list)
    neutral: list[IntradayCarPoint] = Field(default_factory=list)
    event_counts: CarEventCounts = Field(default_factory=CarEventCounts)
    note: str | None = None


class TickerScoreSummary(BaseModel):
    ticker: str
    company_name: str | None = None
    sector: str | None = None
    tier: int | None = None
    classification: str | None = None
    score: float | None = None
    car_pre_m5_0: float | None = None
    car_post_0_p5: float | None = None
    t_stat: float | None = None
    p_value: float | None = None
    n_events: int | None = None
    latest_close: float | None = None


class PublisherEdge(BaseModel):
    source_id: str | None = None
    publisher_name: str
    trust_tier: str | None = None
    n_events: int = 0
    avg_abs_car_post: float | None = None
    pos_neg_spread: float | None = None
    hit_rate: float | None = None
    avg_lead_minutes: float | None = None
    edge_score: float | None = None


class ModelComparison(BaseModel):
    model_name: str
    model_version: str | None = None
    n_events: int = 0
    spearman_ic: float | None = None
    p_value: float | None = None
    hit_rate: float | None = None
    pos_neg_car_spread: float | None = None
    learned_weight: float | None = None
    oos_ic: float | None = None
    oos_r2: float | None = None


class ModelSummary(BaseModel):
    best_model: str | None = None
    learned_weights: dict[str, float | None] = Field(default_factory=dict)
    models: list[ModelComparison] = Field(default_factory=list)


# ==============================================================================
# PROOF OVERVIEW
# ==============================================================================

class ProofTotals(BaseModel):
    events_total: int = 0
    relevant_events: int = 0
    exact_events: int = 0
    date_only_events: int = 0
    official_filings: int = 0
    sources_active: int = 0
    securities_count: int = 0
    years_ohlcv: float | None = None
    ohlcv_start_date: str | None = None
    ohlcv_end_date: str | None = None
    sentiment_scored_count: int = 0


class ProofOverviewResponse(BaseModel):
    status: StatusType
    generated_at_utc: str | None = None
    totals: ProofTotals
    aggregate_car: DailyCarSeries | None = None
    top_news_followers: list[TickerScoreSummary] = Field(default_factory=list)
    top_priced_in: list[TickerScoreSummary] = Field(default_factory=list)
    publishers: list[PublisherEdge] = Field(default_factory=list)
    model_summary: ModelSummary | None = None
    note: str | None = None


# ==============================================================================
# TICKERS LIST
# ==============================================================================

class TickerListItem(BaseModel):
    ticker: str
    nse_symbol: str | None = None
    bse_scrip_code: str | None = None
    isin: str
    company_name: str
    sector: str | None = None
    industry: str | None = None
    tier: int
    exchange: str
    benchmark_ticker: str | None = None
    latest_close: float | None = None
    latest_adj_close: float | None = None
    latest_bar_date: str | None = None
    change_1d_pct: float | None = None
    delivery_pct: float | None = None
    delivery_date: str | None = None
    news_count: int = 0
    news_relevant_count: int = 0
    exact_news_count: int = 0
    filing_count: int = 0
    last_news_utc: str | None = None
    news_following_score: float | None = None
    news_classification: str | None = None
    car_post_0_p5: float | None = None
    t_stat: float | None = None


class TickersListResponse(BaseModel):
    count: int
    items: list[TickerListItem]


# ==============================================================================
# TICKER OVERVIEW
# ==============================================================================

class SecurityInfo(BaseModel):
    ticker: str
    nse_symbol: str | None = None
    bse_scrip_code: str | None = None
    isin: str
    company_name: str
    sector: str | None = None
    industry: str | None = None
    tier: int
    exchange: str
    benchmark_ticker: str | None = None
    wiki_title: str | None = None


class LatestMarketSnapshot(BaseModel):
    close: float | None = None
    adj_close: float | None = None
    bar_date: str | None = None
    change_1d_pct: float | None = None
    volume: float | None = None
    delivery_pct: float | None = None
    delivery_date: str | None = None
    wiki_views: float | None = None
    wiki_date: str | None = None
    wiki_zscore: float | None = None


class PriceBarPoint(BaseModel):
    date: str
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    adj_close: float | None = None
    volume: float | None = None
    delivery_pct: float | None = None


class DeliveryPoint(BaseModel):
    date: str
    delivery_pct: float | None = None


class AttentionPoint(BaseModel):
    date: str
    value: float | None = None
    zscore: float | None = None


class ChannelSentiment(BaseModel):
    score: float | None = None
    n_events: int = 0
    effective_weight: float = 0.0
    latest_event_utc: str | None = None


class ModelSentimentAggregate(BaseModel):
    score: float | None = None
    n: int = 0


class SentimentChannels(BaseModel):
    status: StatusType = "warming_up"
    half_life_days: float = 7.0
    filing_tier_a: ChannelSentiment = Field(default_factory=ChannelSentiment)
    media_tier_b: ChannelSentiment = Field(default_factory=ChannelSentiment)
    social_tier_c: ChannelSentiment = Field(default_factory=ChannelSentiment)
    by_model: dict[str, ModelSentimentAggregate] = Field(default_factory=dict)


class TickerNewsSummary(BaseModel):
    total: int = 0
    relevant: int = 0
    exact: int = 0
    date_only: int = 0
    filings_tier_a: int = 0
    media_tier_b: int = 0
    social_tier_c: int = 0
    last_event_utc: str | None = None


class TickerOverviewResponse(BaseModel):
    security: SecurityInfo
    latest: LatestMarketSnapshot
    price_series: list[PriceBarPoint] = Field(default_factory=list)
    delivery_series: list[DeliveryPoint] = Field(default_factory=list)
    attention_series: list[AttentionPoint] = Field(default_factory=list)
    sentiment_channels: SentimentChannels = Field(default_factory=SentimentChannels)
    news_following: TickerScoreSummary | None = None
    news_summary: TickerNewsSummary = Field(default_factory=TickerNewsSummary)


# ==============================================================================
# TICKER NEWS
# ==============================================================================

class ModelSentimentEntry(BaseModel):
    model_version: str | None = None
    label: str
    score: float | None = None
    confidence: float | None = None
    scored_at_utc: str | None = None


class NewsItem(BaseModel):
    event_id: str
    source_id: str
    source_name: str | None = None
    source_type: str | None = None
    trust_tier: str | None = None
    publisher_name: str
    title: str
    snippet: str | None = None
    canonical_url: str
    published_at_utc: str | None = None
    session_date: str | None = None
    session_bucket: str | None = None
    timestamp_precision: str | None = None
    coverage_count: int = 1
    is_duplicate: bool = False
    is_relevant: bool | None = None
    relevance_score: float | None = None
    materiality: float | None = None
    event_type: str | None = None
    match_method: str | None = None
    is_primary: bool = True
    sentiment: dict[str, ModelSentimentEntry] = Field(default_factory=dict)
    primary_sentiment_label: str | None = None
    primary_sentiment_score: float | None = None


class TickerNewsResponse(BaseModel):
    ticker: str
    total: int
    limit: int
    offset: int
    sentiment_status: StatusType
    items: list[NewsItem]


# ==============================================================================
# TICKER EVENT STUDY
# ==============================================================================

class CarGroupBreakdown(BaseModel):
    n_events: int = 0
    car_pre_m5_0: float | None = None
    car_post_0_p5: float | None = None
    pos_neg_spread: float | None = None
    positive: list[CarPoint] = Field(default_factory=list)
    negative: list[CarPoint] = Field(default_factory=list)
    neutral: list[CarPoint] = Field(default_factory=list)
    event_counts: CarEventCounts = Field(default_factory=CarEventCounts)


class TickerEventStudyResponse(BaseModel):
    ticker: str
    status: StatusType
    generated_at_utc: str | None = None
    precision: str
    news_following: TickerScoreSummary | None = None
    daily_car: DailyCarSeries | None = None
    intraday_car: IntradayCarSeries | None = None
    by_source_tier: dict[str, CarGroupBreakdown] | None = None
    by_event_type: dict[str, CarGroupBreakdown] | None = None
    model_comparison: list[ModelComparison] = Field(default_factory=list)
    learned_weights: dict[str, float | None] | None = None
    best_model: str | None = None
